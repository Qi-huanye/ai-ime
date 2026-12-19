"""Measure private Fcitx key-to-panel scheduling, including model time."""
from math import ceil
from frontend.test_apps import lab, editor, sleep


def percentiles(values):
    values = sorted(values)
    return {q: values[ceil(len(values)*q/100)-1]/1000 for q in (50, 95, 99, 100)}


def main(typos=False):
    with lab(metrics=True) as args:
        root, _, x, _ = args
        _, wid = editor(*args, "mousepad", "我想换一台")
        codes = ("dianji", "yijian", "shijian", "gongshi", "lianxi", "chuxing",
                 "youjian", "yundong", "luyou", "chengshi")
        if typos:
            codes = ("dianij", "dianjizhuasu", "shubio", "shuruaf", "xueix",
                     "zhoongguo", "gongzup", "shuiugo", "pinyn", "zhonggup")
        for code in codes * 4:
            assert x("getwindowfocus") == wid
            x("type", "--delay", "42", code)
            x("key", "Escape")
        sleep(.2)
        lines = (root/"timing.log").read_text().splitlines()
        rows = [list(map(int, s.split()[1:])) for s in lines if s.startswith("AI_METRIC ")]
        pages = [list(map(int, s.split()[1:])) for s in lines if s.startswith("AI_PAGE ")]
        n = sum(map(len, codes))*4
        print("Key/UI pairs", len(rows), "of", n)
        print("eligible pages", len(pages), "scored", sum(p[1] for p in pages),
              "reordered", sum(p[2] for p in pages), "new top", sum(p[3] for p in pages))
        assert len(rows) >= n * .95 and len(pages) >= n * .8
        print("Key to panel", percentiles([row[0] for row in rows]), "ms")
        print("Page to decision", percentiles([p[0] for p in pages]), "ms")


if __name__ == "__main__":
    import sys
    main("--typos" in sys.argv)
