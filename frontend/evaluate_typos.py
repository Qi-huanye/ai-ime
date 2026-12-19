"""Compare live panels with correction off/on. Read only the generated test split."""
from collections import Counter
import json
from pathlib import Path
import random
import re
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.lab_client import LabClient, ESC
from frontend.package import ROOT

TASKS = ("换位", "漏键", "多键", "邻键")
DATA = ROOT/"build/finetune/examples.jsonl"


def no_context():
    """A separate sample of everyday words without the dictionary phrase prompt."""
    from frontend.lexicon import SOURCE
    from frontend.evaluate import suites
    from personalization.edits import NEAR
    blocked = {key for _, rows in suites() for _, key, _ in rows}
    with DATA.open() as f:
        for row in map(json.loads, f):
            blocked.update((row["family"],row["pinyin"]))
    choices = {}
    with (SOURCE/"base.dict.yaml").open() as f:
        for line in f:
            parts = line.rstrip().split("\t")
            if len(parts) != 3 or not parts[2].isdigit() or int(parts[2]) < 100000:
                continue
            word, code = parts[0], parts[1].replace(" ", "")
            if (code in blocked or not re.fullmatch("[a-z]{5,14}", code)
                    or not re.fullmatch("[一-鿿]{2,4}", word)):
                continue
            if code not in choices or int(parts[2]) > choices[code][0]:
                choices[code] = int(parts[2]), word
    rng = random.Random(417511)
    keys = sorted(choices)
    rng.shuffle(keys)
    rows = []
    for key in keys:
        task = TASKS[len(rows) % len(TASKS)]
        i = rng.randrange(1, len(key)-1)
        x, char, y = key[:i], key[i], key[i+1:]
        typed = {"换位":x+y[0]+char+y[1:], "漏键":x+y, "多键":x+char+char+y,
                 "邻键":x+rng.choice(NEAR[char])+y}[task]
        if typed == key or typed in blocked:
            continue
        blocked.add(typed)
        rows.append(dict(task=task, pinyin=typed, prefix="", target=choices[key][1]))
        if len(rows) == 160:
            break
    if len(rows) != 160:
        raise ValueError("insufficient vocabulary for no-context sample")
    return rows


def compare(root, plain):
    c = LabClient(root)
    c.activate()
    (c.bundle/"learning-off").touch()
    switch = c.bundle/"correction-off"

    def menu(prefix, code):
        assert re.fullmatch("[a-z]{1,32}", code)
        c.panels.clear()
        c.anchor(prefix)
        c.type_code(code, delay=.007)
        c.wait(.013)
        if c.panels and c.panels[-1][4]:
            words, pos = c.visible()
            assert pos == 0
        else:
            words = []
        c.press(ESC, delay=.002)
        c.call("Reset")
        assert not c.commits
        return words

    def report(label, counts):
        n = counts["n"]
        print(label, n, "top1", counts["old1"], "->", counts["new1"],
              "top3", counts["old3"], "->", counts["new3"],
              "page", counts["old7"], "->", counts["new7"],
              "gains", counts["plus"], "losses", counts["minus"],
              "changed sets", counts["changed"], "empty", counts["empty"], flush=True)

    if plain:
        rows = no_context()
        tasks = TASKS
    else:
        with DATA.open() as f:
            rows = [r for r in map(json.loads, f) if r["split"] == "test"]
        tasks = (*TASKS, "全拼", "混拼", "简拼")
    total = Counter()
    for task in tasks:
        counts = Counter()
        group = [row for row in rows if row["task"] == task]
        cases = list(dict.fromkeys((r["prefix"], r["pinyin"]) for r in group))
        switch.touch()
        native = {k: menu(*k) for k in cases}
        switch.unlink()
        enhanced = {k: menu(*k) for k in cases}
        for row in group:
            pair = row["prefix"], row["pinyin"]
            target = row["target"]
            old, new = native[pair], enhanced[pair]
            counts["n"] += 1
            counts["empty"] += not old or not new
            for k in (1, 3, 7):
                counts[f"old{k}"] += target in old[:k]
                counts[f"new{k}"] += target in new[:k]
            counts["plus"] += target in new[:1] and target not in old[:1]
            counts["minus"] += target in old[:1] and target not in new[:1]
            counts["changed"] += Counter(old) != Counter(new)
        report(task, counts)
        if task in TASKS:
            total.update(counts)
    report("no context" if plain else "typos", total)
    assert not (c.bundle/"personal/preferences.sqlite3").exists()
    c.close()


def run(plain):
    from frontend.test_apps import lab
    if not DATA.is_file():
        raise SystemExit("Run make train-data first.")
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root), "plain" if plain else "context"],
                       env=env, check=True, timeout=650)


if __name__ == "__main__":
    run("--plain" in sys.argv) if len(sys.argv)<3 else compare(Path(sys.argv[1]),sys.argv[2]=="plain")
