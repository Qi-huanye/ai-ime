"""No torch on the typing path. Model selection and sample admission use stdlib only."""
from contextlib import contextmanager
import fcntl
from collections import defaultdict
from hashlib import sha256
import json
import os
import re
import sqlite3
from tempfile import NamedTemporaryFile
import time

from .style import LABELS

MIN_TRAIN, MIN_TEST = 48, 16
SLOTS = ("personal-a.safetensors", "personal-b.safetensors")


def enabled(root):
    return ((root/"personal/tuning").is_file() and not (root/"learning-off").exists()
            and not (root/"paused").exists())


def samples(root):
    """One unambiguous winner per template and full spelling, no raw history."""
    path = root/"personal/preferences.sqlite3"
    if not path.is_file():
        return 0, [], []
    db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.2)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='contexts'").fetchone():
            return 0, [], []
        rows = db.execute("SELECT frame,full,word,rival,votes FROM contexts WHERE changed>=?",
                          (int(time.time())-90*86400,)).fetchall()
    finally:
        db.close()
    groups = defaultdict(lambda: defaultdict(int))
    for label, code, word, rival, votes in rows:
        if (label in LABELS and re.fullmatch("[a-z]{1,24}", code) and 1 <= votes <= 12
                and len(word) == len(rival) and word != rival
                and re.fullmatch("[一-鿿]{1,4}", word) and re.fullmatch("[一-鿿]{1,4}", rival)):
            groups[code, LABELS[label]][word, rival] += votes
    train, test = [], []
    for (code, prefix), pairs in sorted(groups.items()):
        if len({w for w, _ in pairs}) != 1 or sum(pairs.values()) < 2:
            continue
        word, rival = max(sorted(pairs), key=pairs.get)
        # The same pinyin always belongs to one side even across successive rounds.
        target = test if sha256(code.encode()).digest()[0] < 64 else train
        target.append(dict(prefix=prefix, choices=[rival, word], target=word, pinyin=code))
    return len(rows), train, test


def ready(train, test):
    return (len(train) >= MIN_TRAIN and len(test) >= MIN_TEST and
            len({r["pinyin"] for r in train}) >= 24 and len({r["pinyin"] for r in test}) >= 8)


def read(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError):
        return {}


def write(path, data):
    with NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)


def checked(folder, record):
    if not isinstance(record, dict) or record.get("name") not in SLOTS:
        return None
    path = folder/record["name"]
    try:
        if (not folder.is_symlink() and not path.is_symlink() and path.is_file()
                and 4_480_000 <= path.stat().st_size <= 4_500_000
                and sha256(path.read_bytes()).hexdigest() == record.get("sha256")):
            return path
    except OSError:
        pass
    return None


def selected(root, fallback):
    folder = root/"personal"
    if enabled(root):
        state = read(folder/"active.json")
        if state.get("base") == fallback.name:
            for key in ("current", "previous"):
                model = checked(folder, state.get(key))
                if model:
                    return model
    return fallback


def invalidate(folder):
    for name in ("active.json", "result.json", *SLOTS):
        (folder/name).unlink(missing_ok=True)


def rollback(folder):
    state = read(folder/"active.json")
    if not state.get("current"):
        raise ValueError("没有已启用的个人微调版本")
    if checked(folder, state.get("previous")):
        write(folder/"active.json", dict(base=state["base"], current=state["previous"]))
    else:
        (folder/"active.json").unlink()


@contextmanager
def lock(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder/"tuning.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield
