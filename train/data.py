"""Build a local, reproducible cloze experiment from static Rime phrases."""
import json
from collections import Counter, defaultdict
from pathlib import Path
import random
import re

from eval.pool import cases, freeze
from eval.rank import select_pool
from eval.sandbox import fingerprint
from eval.models import ROOT

DIR = ROOT / "build/finetune"
DICT = Path("/usr/share/rime-data/cn_dicts")
SEED = 1219


def tokens():
    with (ROOT / "models/reranker-4M.safetensors").open("rb") as f:
        meta = json.loads(f.read(int.from_bytes(f.read(8), "little")))["__metadata__"]
    return set(json.loads(meta["vocab"]))


def entries(name):
    with (DICT / (name + ".dict.yaml")).open(encoding="utf8") as file:
        for line in file:
            fields = line.rstrip().split("\t")
            if len(fields) != 3 or not fields[2].isdigit():
                continue
            text, code, freq = fields
            syllables = code.split()
            if len(text) == len(syllables) and re.fullmatch("[a-z ]+", code):
                yield text, tuple(syllables), int(freq)


def seeds():
    rng = random.Random(SEED)
    protected = list(cases().values())
    blocked = {c["pinyin"] for c in protected}
    blocked_words = {c["target"] for c in protected}
    chars = tokens()
    readings = defaultdict(dict)
    for text, parts, freq in entries("base"):
        if len(parts) in (2, 3) and freq >= 300 and set(text) <= chars:
            readings["".join(parts)][text] = freq
    # Keep genuine ambiguities. One family is always assigned to a single split.
    usable = {k: set(sorted(words, key=words.get, reverse=True)[:4])
              for k, words in readings.items() if len(words) >= 2 and k not in blocked}
    groups = defaultdict(lambda: defaultdict(list))
    for source in ("base", "ext"):
        for text, parts, freq in entries(source):
            if not 4 <= len(text) <= 10 or not set(text) <= chars:
                continue
            if source == "base" and freq < 25:
                continue
            for n in (2, 3):
                target = text[-n:]
                key = "".join(parts[-n:])
                if (target in usable.get(key, ()) and target not in blocked_words
                        and len(text) >= n + 2 and len(set(target)) > 1):
                    groups[key][target].append((text[:-n], parts[-n:], source))
                    break
    order = sorted(groups)
    rng.shuffle(order)
    order.sort(key=lambda k: (-min(2, len(groups[k])), -min(6, sum(map(len, groups[k].values())))))
    chosen = order[:1300]
    rng.shuffle(chosen)
    # Exclude dynamic date and clock translator shortcuts from synthetic spellings.
    used = set(blocked) | set(chosen) | {"dt", "sj", "ts", "rq", "rqen", "rqzh", "xq"}
    assigned = {}
    records = []
    for index, k in enumerate(chosen):
        split = "valid" if index % 10 == 0 else "test" if index % 10 == 1 else "train"
        unique = set()
        family = []
        for word, rows in sorted(groups[k].items()):
            if assigned.setdefault(word, k) != k:
                continue
            rng.shuffle(rows)
            for pre, parts, source in rows:
                if (pre, word) in unique or target_repeats(pre, word):
                    continue
                unique.add((pre, word))
                family.append(dict(split=split, family=k, pinyin=k, source=source, prefix=pre,
                                   target=word, task="全拼", syllables=parts))
                if sum(row["target"] == word for row in family) >= 4:
                    break
        if not family:
            continue
        records.extend(family)
        # Try one alternate spelling per family, always in the same split.
        # A spelling can never be borrowed by another split or family.
        parts = family[0]["syllables"]
        j = rng.randrange(1, len(k)-1)
        keyboard = next(row for row in ("qwertyuiop", "asdfghjkl", "zxcvbnm") if k[j] in row)
        pos = keyboard.index(k[j])
        adjacent = keyboard[pos + 1 if pos + 1 < len(keyboard) else pos - 1]
        variants = [("简拼", "".join(x[0] for x in parts)), ("混拼", parts[0][0]+"".join(parts[1:])),
                    ("漏键", k[:j]+k[j+1:]), ("换位", k[:j]+k[j+1]+k[j]+k[j+2:]),
                    ("多键", k[:j]+k[j]+k[j:]), ("邻键", k[:j]+adjacent+k[j+1:])]
        task, derived = variants[(index//10 + index%10) % len(variants)]
        if derived not in used:
            used.add(derived)
            records.extend({**row, "task": task, "pinyin": derived} for row in family
                           if row["syllables"] == parts)
    # Discard contradictory labels, including conflicts after prefix truncation.
    count = Counter((r["pinyin"], r["prefix"][-6:]) for r in records)
    records = [r for r in records if count[r["pinyin"], r["prefix"][-6:]] == 1]
    return records


def target_repeats(prefix, word):
    return word in prefix or prefix.endswith(word[0])


def assert_disjoint(rows):
    protected = list(cases().values())
    for field in ("pinyin", "target", "family"):
        blocked = {r["pinyin" if field == "family" else field] for r in protected}
        seen = {}
        for r in rows:
            if r[field] in blocked or seen.setdefault(r[field], r["split"]) != r["split"]:
                raise ValueError(f"overlap in {field}")


def collect(rows):
    keys = sorted({row["pinyin"] for row in rows})
    print(len(rows), "prompts,", len(keys), "keys", flush=True)
    menus = {}
    cache = DIR / "menus.json"
    if cache.exists():
        old = json.loads(cache.read_text())
        if old["binary"] == fingerprint(ROOT/"build/ime-replay"):
            part = old
            menus = {k: old["menus"][k] for k in keys if k in old["menus"]}
            keys = [k for k in keys if k not in menus]
    # Verify snapshot identity even if every key is cached.
    if menus:
        keys.append(next(iter(menus)))
    for start in range(0, len(keys), 240):
        part = freeze(keys[start:start+240], practice=False)
        if menus and (part["normal"]["assets"] != old["normal"]["assets"] or
                      part["dictionaries"] != old["dictionaries"] or
                      part["normal"]["librime"] != old["normal"]["librime"]):
            raise ValueError("Rime environment changed; rebuild the local menu cache")
        old = part
        menus.update(part["menus"]["empty"])
        print(len(menus), "keys replayed", flush=True)
    for row in rows:
        menu = menus[row["pinyin"]]
        pool = select_pool(menu, "compact")
        row["choices"] = [menu[i]["text"] for i in pool]
        row["indices"] = pool
        row["status"] = ("ok" if row["target"] in row["choices"] else
                         "not_shortlisted" if any(p["text"] == row["target"] for p in menu)
                         else "not_generated")
    snapshot = {"menus": menus, "normal": part["normal"], "dictionaries": part["dictionaries"],
                "binary": part["binary"], "seed": SEED}
    (DIR / "menus.json").write_text(json.dumps(snapshot, ensure_ascii=False))
    out = DIR / "examples.jsonl"
    out.write_text("".join(json.dumps(row, ensure_ascii=False)+"\n" for row in rows))
    print(fingerprint(out), Counter((r["split"], r["status"]) for r in rows))


if __name__ == "__main__":
    DIR.mkdir(exist_ok=True, parents=True)
    rows = seeds()
    assert_disjoint(rows)
    collect(rows)
