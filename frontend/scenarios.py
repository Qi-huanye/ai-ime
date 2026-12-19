"""Dig into same-spelling ambiguities on synthetic text. Keep misses in the report."""
from frontend.test_apps import lab, editor, saved, sleep

CASES = [
    ("我们保持", "lianxi", "联系"), ("每天都要多加", "lianxi", "练习"),
    ("请查收", "youjian", "邮件"), ("请点击鼠标", "youjian", "右键"),
    ("最近我想买", "yijian", "一件"), ("大家可以提出", "yijian", "意见"),
    ("我们终于达成", "gongshi", "共识"), ("代入数学", "gongshi", "公式"),
    ("把分数先", "yuefen", "约分"), ("现在是几", "yuefen", "月份"),
    ("设定闹钟", "tixing", "提醒"), ("考试常见", "tixing", "题型"),
    ("一起去逛", "gongyuan", "公园"), ("这件事发生于", "gongyuan", "公元"),
    ("我去充值手机", "huafei", "话费"), ("这次旅行的", "huafei", "花费"),
]


HOLDOUT = [
    ("小朋友要学会", "chengshi", "诚实"), ("我住在这座", "chengshi", "城市"),
    ("请填写收货", "dizhi", "地址"), ("老师带我们考察当地的", "dizhi", "地质"),
    ("这次比赛出现了严重", "shiwu", "失误"), ("冰箱里还有很多", "shiwu", "食物"),
    ("队员们向国旗", "jingli", "敬礼"), ("我想找一下部门", "jingli", "经理"),
    ("我们决定改成", "buxing", "步行"), ("这样做肯定", "buxing", "不行"),
    ("保护环境需要大家共同", "nuli", "努力"), ("古代的", "nuli", "奴隶"),
    ("真是个好", "zhuyi", "主意"), ("过马路一定要", "zhuyi", "注意"),
    ("出门前先查一下", "tianqi", "天气"), ("这家店出售中药", "tianqi", "田七"),
]


def run(active, cases):
    results = []
    with lab() as args:
        root, _, x, stack = args
        if not active:
            (root/".local/share/ai-ime/paused").touch()
        for prefix, code, gold in cases:
            from contextlib import ExitStack
            with ExitStack() as window:
                doc, wid = editor(root, args[1], x, window, "mousepad", prefix)
                assert x("getwindowfocus") == wid
                x("type", "--delay", "78", code)
                sleep(.12)
                x("key", "space")
                sleep(.16)
                x("key", "ctrl+s")
                sleep(.2)
                text = saved(doc)
                assert text.startswith(prefix) and text != prefix
                results.append(text[len(prefix):])
                print("CASE", active, prefix, code, gold, results[-1], flush=True)
    return results


if __name__ == "__main__":
    import sys
    cases = HOLDOUT if "--holdout" in sys.argv else CASES
    baseline, enhanced = run(False, cases), run(True, cases)
    for col in (baseline, enhanced):
        print("TOTAL", sum(word == case[2] for word, case in zip(col, cases)), len(cases))
