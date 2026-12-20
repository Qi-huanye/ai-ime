"""Private Fcitx subprocess. Only the inherited socket, no listener or desktop bus."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from pathlib import Path
import re
import select
import socket
import signal
import sqlite3
import subprocess
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from personalization.store import Personal, SCOPES, domain
from service.decoder import Decoder, affinity
from service.features import completion, expand, topic, ranking_model
from service.ranking import Page
from service.correction import Spelling
from service.sentence import Prefixes


def compounds(store, spelling, context, prefix, app, left, word, reading):
    """Verify each committed part before counting any suffix of this chain."""
    if not (2 <= len(left) <= 10 and len(left) % 2 == 0 and 2 <= len(word) <= 6):
        return []
    parts = list(zip(left[::2], left[1::2]))
    previous = "".join(part for _, part in parts)
    if not prefix.endswith(previous) or len(previous) + len(word) > 12:
        return []
    verified = []
    for code, part in parts:
        sounds = spelling.reading(part, code)
        if not sounds or not 2 <= len(part) <= 6:
            return []
        verified.append((part, sounds))
    joined = []
    for part, sounds in reversed(verified):
        prefix = prefix[:-len(part)]
        word, reading = part + word, sounds + reading
        if sum(map(len, reading)) > 64:
            break
        # Use the topic before the first part, as it will appear at recall.
        scene = context(prefix, app)[1]
        if store.repeated(word, reading, scene):
            joined.append((word, reading, scene))
    return joined


def feedback(store, spelling, parts, context):
    """Apply at most one learning step for this confirmed commit."""
    if parts[0] == "^":
        _, typed, original, old, kept, entered, word, prefix, app, *fallback = parts
        if not spelling or not re.fullmatch("(?:[0-9]|1[01])", kept):
            return False
        result = spelling.replacement(typed, original, old, int(kept), entered, word)
        if result:
            code, target = result
            scene = context(prefix, app)[1]
            if code != typed:
                replaced = (original, old) if original != typed else None
                return store.learn_repair(typed, code, target, replaced=replaced, scene=scene)
            if original != typed:
                return store.learn_repair(typed, original, old, accepted=False, scene=scene)
            reading = spelling.reading(target, typed)
            return store.learn(typed, target, old, scene, reselected=True, reading=reading,
                               prefix=prefix, same_reading=reading == spelling.reading(old, typed))
        # An unrelated rewrite can still be an independent, explicit pick.
        if not fallback:
            return False
        parts = fallback
    if parts[0] == "+":
        _, key, value, rival, prefix, app = parts
        parts = ["=", "pick", key, value, rival, prefix, app]
    if parts[0] == "=" and spelling:
        _, action, key, word, rival, prefix, app, *left = parts
        if action not in ("pick", "manual", "compose", "repeat", "dismiss"):
            return False
        reading = spelling.reading(word, key)
        if not reading or len(word) > 12:
            return False
        scene = context(prefix, app)[1]
        joined = ()
        if left and action in ("repeat", "compose", "pick"):
            joined = compounds(store, spelling, context, prefix, app, left, word, reading)
        if action == "repeat":
            if not (3 <= len(word) <= 8 and store.repeated(word, reading, scene)):
                if joined:
                    return store.learn(key, word, "", scene, reading=reading, phrase_only=True,
                                       joined=joined, only_joined=True)
                return False
        other = spelling.reading(rival, key) if (action in ("pick", "compose") and
                                                 rival != word and len(rival) == len(word)) else None
        compare = bool(other)
        if len(word) == 1 and not compare:
            return False
        return store.learn(key, word, rival, scene, reading=reading, phrase_only=not compare,
                           dismiss=action == "dismiss", joined=joined, prefix=prefix, same_reading=reading == other)
    if parts[0] == "&" and spelling:
        _, source, typed, code, word, *extra = parts
        scene = context(*extra[:2])[1] if len(extra) >= 2 else "通用"
        if source in ("pick", "edit", "space", "reject"):
            pair = spelling.confirmed(typed, code, word, source == "edit")
            if pair:
                return store.learn_repair(*pair, accepted=source != "reject",
                                          passive=source == "space", scene=scene)
            if source == "edit" and len(extra) > 2 and extra[2] == "=":
                return feedback(store, spelling, extra[2:], context)
    return False


def launch(model):
    scorer, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with child:
        proc = subprocess.Popen([ROOT/"ime-ranker", model, "--page"],
                                stdin=child, stderr=subprocess.DEVNULL)
    return scorer, proc


def switch_model():
    # Warm the replacement before retiring the current scorer. This internal
    # probe carries no typing data and never reaches the Fcitx candidate panel.
    new, process = launch(ranking_model(ROOT))
    try:
        new.settimeout(2)
        new.send("0\t\t一\t二".encode())
        if not new.recv(2048).startswith(b"0\t"):
            raise ValueError("scorer unavailable")
        new.settimeout(None)
        return new, process
    except (OSError, ValueError):
        new.close()
        process.terminate()
        process.wait()
        raise


def main():
    os.umask(0o077)
    host = socket.socket(fileno=0)
    store = Personal(ROOT/"personal")
    def enabled(name):
        return (not (ROOT/"learning-off").exists() if name == "learning" else (ROOT/name).is_file()) and not (ROOT/"paused").exists()
    def send(data):
        try:
            host.send(data.encode(), socket.MSG_DONTWAIT)
        except OSError:
            pass
    def context(prefix, app):
        prefix = "" if prefix == "-" else prefix
        app, _, recent = app.partition("|")
        scene = domain(prefix)
        if scene == "通用":
            hint = topic(ROOT, app) if app and len(prefix) <= 5 else ""
            if not hint and recent in SCOPES and recent != "通用":
                hint = recent
            if hint:
                return (hint + "，" + prefix if len(prefix) <= 5 else prefix), hint
        return prefix, scene
    def extra(tag, key, prefix):
        try:
            choices = expand(ROOT, key, prefix, with_codes=True)
        except Exception:
            choices = []
        send("\t".join([tag, *choices]))
    model = ROOT/"reranker-4M.safetensors"
    if sha256(model.read_bytes()).hexdigest() != "86ac529510cb3b4968a5e6ade83ec8080f5b34a0a681e75c362accbbd387d1c1":
        return
    model = ranking_model(ROOT)
    wake, notify = socket.socketpair()
    notify.setblocking(False)
    signal.signal(signal.SIGUSR1, lambda *_: None)
    signal.set_wakeup_fd(notify.fileno())
    scorer, proc = launch(model)
    db = sqlite3.connect((ROOT/"completion.db").as_uri()+"?mode=ro", uri=True)
    db.execute("PRAGMA mmap_size=67108864")
    try:
        spelling = Spelling(db)
    except (sqlite3.Error, TypeError):
        spelling = None  # Keep native ranking available during upgrades.
    decoder = Decoder(spelling) if spelling else None
    prefixes = Prefixes()
    active = queued = running = None
    expires = 0
    pending = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            while True:
                if (active or running) and monotonic() >= expires:
                    active = queued = running = None
                timeout = .05 if active or running else None
                if prefixes.last is not None:
                    timeout = min(timeout or 4., max(0., prefixes.until-monotonic()))
                read, _, _ = select.select([host, scorer, wake], [], [], timeout)
                if wake in read:
                    wake.recv(1024)
                    try:
                        replacement, process = switch_model()
                    except (OSError, ValueError):
                        continue
                    scorer.close()
                    proc.terminate()
                    proc.wait()
                    scorer, proc = replacement, process
                    active = queued = running = None
                    continue
                if prefixes.last is not None and monotonic() >= prefixes.until:
                    prefixes.clear()
                for conn in read:
                    try:
                        packet = conn.recv(2048)
                    except ConnectionResetError:
                        return
                    if not packet:
                        return
                    try:
                        if packet == b"!" and conn is host:
                            prefixes.clear()
                            active = queued = running = None
                            scorer.send(b"!", socket.MSG_DONTWAIT)
                            continue
                        if (ROOT/"paused").exists():
                            prefixes.clear()
                            store.recent_terms.clear()
                            active = queued = running = None
                            continue
                        raw = packet.decode()
                        parts = raw.split("\t")
                        tag = parts[0]
                        if conn is scorer:
                            if running != tag:
                                continue
                            running = None
                            if not active or monotonic() >= expires:
                                active = queued = None
                            elif queued is not None:
                                scorer.send(queued, socket.MSG_DONTWAIT)
                                running, queued = active.tag, None
                            elif active.tag == tag:
                                send(active.response(raw))
                                active = None
                        elif tag in ("+", "&", "^", "="):
                            if enabled("learning"):
                                feedback(store, spelling, parts, context)
                        elif tag.startswith("?"):
                            if not pending or pending.done():
                                pending = pool.submit(extra, tag, parts[1], context(parts[2], parts[3])[0])
                            else:
                                send(tag)
                        elif tag.startswith("*"):
                            if enabled("completion"):
                                send(tag+"\t"+completion(ROOT, parts[1]))
                        else:
                            tag, key, prefix, app, mode, *words = parts
                            if not re.fullmatch("[a-z]{1,96}", key) or not re.fullmatch("[一-鿿，]{0,12}", prefix):
                                continue
                            prefix, scene = context(prefix, app)
                            mode, recall, tail = mode.partition("@")
                            deep = tail.split(",") if tail else []
                            if len(deep) > 24 or any(not re.fullmatch("[一-鿿]{1,24}|-", w) for w in deep):
                                continue
                            active = Page.create(tag, words, prefix)
                            if scene != "通用":
                                active.topical = {w: affinity(prefix, w, scene) for w in words}
                            # The one-bit marker avoids sending the old word
                            # to the ranker while a replacement is being typed.
                            active.retyped = mode in ("P!", "N!") and enabled("learning")
                            mode = mode.removesuffix("!")
                            correct = (spelling and mode in ("P", "T") and 4 <= len(key) <= 64
                                       and not (ROOT/"correction-off").exists())
                            can_fix = correct and len(key) <= 24
                            exact, patterns, learned = {}, {}, {}
                            if mode in ("P", "N") and enabled("learning"):
                                try:
                                    active.bias, exact, patterns, learned = store.hints(
                                        key, scene, can_fix, include_terms=True, contextual=bool(prefix), prefix=prefix)
                                    for word, weight in learned.items():
                                        if (len(word) >= 3 and weight > 0 and word in words and
                                                active.bias.get(word, 0.) >= 0):
                                            active.bias[word] = max(active.bias.get(word, 0.), min(1.2, .4*weight))
                                except (OSError, ValueError, sqlite3.Error):
                                    pass
                            else:
                                store.recent_terms.clear()
                            if can_fix:
                                active.lookup(db, prefix)
                                active.repairs = tuple(spelling.propose(
                                    key, words, prefix, exact, patterns, active.phrases))
                                if active.topical is not None:
                                    active.topical.update((r.word, affinity(prefix, r.word, scene))
                                                          for r in active.repairs)
                            heads = None
                            if recall and correct and mode == "P" and not active.retyped:
                                heads = prefixes.observe(spelling, key, words[0], hash((app, prefix)), monotonic())
                            else:
                                prefixes.clear()
                            if recall and decoder and mode in ("P", "N") and not active.retyped:
                                active.contest = decoder.search(
                                    key, words, deep, prefix, scene, learned, correct=bool(correct),
                                    personal=store if enabled("learning") else None, prefixes=heads)
                            # The same 4M scorer sees both native and corrected readings.
                            expires = monotonic() + .05
                            # Under burst input retain only the newest waiting
                            # page. Old menus must not delay the last keystroke.
                            if running is None:
                                scorer.send(active.request(prefix).encode(), socket.MSG_DONTWAIT)
                                running, queued = tag, None
                            else:
                                queued = active.request(prefix).encode()
                            if not can_fix:
                                active.lookup(db, prefix)
                            if active.phrases or active.bias or active.repairs or active.contest:
                                send(active.response())
                    except (ValueError, IndexError, OSError, sqlite3.Error):
                        continue
                    finally:
                        packet = raw = parts = key = prefix = app = words = None
                        word = exact = patterns = learned = tail = deep = mode = None
        finally:
            signal.set_wakeup_fd(-1)
            wake.close()
            notify.close()
            db.close()
            scorer.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait()


if __name__ == "__main__":
    try:
        main()
    except (OSError, sqlite3.Error):
        # Fcitx keeps the original input engine. Never log the request on failure.
        sys.exit(1)
