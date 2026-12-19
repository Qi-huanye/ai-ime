"""Measure whole first-page conversions, with a fresh profile and zero commits."""
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.benchmark import percentiles
from frontend.composition_cases import PAIRS, PHRASES, SENTENCES, EVERYDAY
from frontend.lab_client import ESC, LabClient


def suites():
    yield "同音词", [(prefix, key, word) for key, x, a, y, b in PAIRS
                    for prefix, word in ((x, a), (y, b))]
    for domain in ("日常", "工程"):
        for index, label in ((2, "全拼"), (3, "简拼")):
            yield domain + label, [("", row[index], row[1]) for row in PHRASES if row[0] == domain]
    for label, cases in (("整句", SENTENCES), ("另外的日常整句", EVERYDAY)):
        yield label, [("", key, target) for target, key in cases]


def compare(root, mode=""):
    client = LabClient(root)
    client.activate()
    (client.bundle/"learning-off").touch()

    def menu(prefix, key):
        client.panels.clear()
        client.anchor(prefix)
        client.type_code(key, .009 if mode == "--stress" else .016)
        client.wait(.025)
        words, cursor = client.visible()
        assert cursor == 0 and words, (key, words, cursor)
        client.press(ESC, delay=.005)
        client.call("Reset")
        assert not client.commits
        return words

    pause = client.bundle/"paused"
    from frontend.sequence_cases import suites as sequence_suites, stress
    if mode == "--stress":
        samples = stress(client.bundle)
    elif mode == "--sequences":
        samples = sequence_suites()
    else:
        samples = suites()
    for label, rows in samples:
        pause.touch()
        old = [menu(prefix, key) for prefix, key, _ in rows]
        pause.unlink()
        new = [menu(prefix, key) for prefix, key, _ in rows]
        gained = lost = 0
        for (prefix, key, target), a, b in zip(rows, old, new, strict=True):
            gained += b[0] == target != a[0]
            lost += a[0] == target != b[0]
            if b[0] != target:
                print("Regression" if a[0] == target else "Miss", prefix, key, target, a[0], "->", b[0],
                      "position", b.index(target)+1 if target in b else "-")
        def hits(menus, k):
            return sum(row[-1] in words[:k] for row, words in zip(rows, menus, strict=True))
        print(label, len(rows), "top1", hits(old, 1), "->", hits(new, 1), "page",
              hits(old, 7), "->", hits(new, 7), "gains", gained, "losses", lost, flush=True)
    assert not (client.bundle/"personal/preferences.sqlite3").exists()
    client.close()
    pages = [line.split() for line in (root/"timing.log").read_text().splitlines()
             if line.startswith("AI_PAGE ")]
    print("Intermediate pages scored", sum(int(p[2]) for p in pages), "/", len(pages),
          "decision ms", percentiles([int(p[1]) for p in pages]))


def run(mode=""):
    from frontend.test_apps import lab
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root),
                        *([mode] if mode else [])],
                       env=env, check=True, timeout=900 if mode == "--stress" else 310)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("lab_root", nargs="?", type=Path)
    group = parser.add_mutually_exclusive_group()
    for name in ("--sequences","--stress"):
        group.add_argument(name, dest="mode", action="store_const", const=name)
    args = parser.parse_args()
    if args.lab_root is None:
        run(args.mode)
    else:
        compare(args.lab_root, args.mode)
