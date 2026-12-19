"""Compare real Fcitx5 panels in a clean user profile without committing test words."""
from collections import Counter
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.pool import cases
from frontend.lab_client import ESC, LabClient, PAGE_DOWN
from frontend.package import ROOT
from frontend.scenarios import CASES, HOLDOUT


# Written separately from the calibration suites. Each spelling has two
# everyday readings. Keep misses, including words absent from the first page.
FRESH = [
    ("zai", "我现在还", "在", "没听清，麻烦", "再"),
    ("wan", "作业已经写", "完", "周末出去", "玩"),
    ("dai", "出门记得", "带", "老师让我们耐心等", "待"),
    ("zuo", "今天晚上我来", "做", "找个地方先", "坐"),
    ("jian", "门口等你，明天", "见", "我把这段视频重新", "剪"),
    ("li", "从这里到家有三公", "里", "升旗时要敬", "礼"),
    ("renwu", "今天先完成这个", "任务", "他是故事里的主要", "人物"),
    ("jilu", "麻烦把讨论内容", "记录", "他又打破了世界", "纪录"),
    ("shijian", "今天下午你有", "时间", "这次突发", "事件"),
    ("yuyan", "我想多学一门", "语言", "没人能准确", "预言"),
    ("jijie", "秋天是收获的", "季节", "队伍已经在校门口", "集结"),
    ("youhua", "这个算法还可以继续", "优化", "墙上挂着一幅", "油画"),
    ("jiekou", "主板上还有两个空闲的", "接口", "别再给自己找", "借口"),
    ("tupian", "把相册里的那张", "图片", "显微镜下观察细胞", "涂片"),
    ("shangke", "老师已经开始", "上课", "这次考试的成绩还算", "尚可"),
    ("fangan", "大家一起讨论解决", "方案", "这种做法让我非常", "反感"),
    ("chongzhi", "手机余额不足，请及时", "充值", "忘记密码可以申请", "重置"),
    ("chengdu", "下个月坐高铁去", "成都", "这要看损坏的", "程度"),
    ("fanyi", "能帮我把这段英文", "翻译", "这里要找这个词的", "反义"),
    ("xinli", "最近在研究儿童", "心理", "这件事我一直记在", "心里"),
    ("huoche", "我明天准备坐", "火车", "这辆车是运货的大", "货车"),
    ("guoqi", "这盒牛奶已经", "过期", "操场上缓缓升起了", "国旗"),
    ("weizhi", "请发一下你的具体", "位置", "事故原因目前仍然", "未知"),
    ("xingming", "请告诉我你的真实", "姓名", "幸亏及时抢救才保住", "性命"),
]


def suites():
    yield "regression", [(r.get("prefix", ""), r["pinyin"], r["target"]) for r in cases().values()]
    yield "development", CASES
    yield "other spellings", HOLDOUT
    dialogues = []
    for line in (ROOT/"train/dialogue/scenes.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            code, _, answer, _, _, _, _, prefix, _ = line.split("|")
            dialogues.append((prefix, code, answer))
    yield "dialogue", dialogues
    yield "fresh", [(p, key, answer) for key, x, a, y, b in FRESH for p,answer in ((x,a),(y,b))]


def compare(root):
    client = LabClient(root)
    client.activate()
    (client.bundle/"learning-off").touch()

    def menu(prefix, code, raw=None):
        client.panels.clear()
        client.anchor(prefix)
        client.type_code(code, .016)
        client.wait(.018)
        words, selected = client.visible()
        assert selected == 0, (code, words, selected)
        if raw is not None and Counter(words) != Counter(raw):
            added = Counter(words) - Counter(raw)
            assert len(words) == len(raw) and 1 <= added.total() <= 2 and raw[0] in words[:2], (prefix, code, raw, words)
            client.press(PAGE_DOWN)
            spill, _ = client.visible()
            assert not (Counter(raw) - Counter(words+spill)), (code, words, spill)
        client.press(ESC, delay=.008)
        client.call("Reset")
        assert not client.commits
        return words

    pause = client.bundle/"paused"
    pause.touch()
    inputs = sorted({key for _, rows in suites() for _, key, _ in rows})
    original = {key: menu("", key) for key in inputs}
    pause.unlink()
    print("Original menus", len(original), flush=True)
    for label, rows in suites():
        base = ranked = gained = lost = present = changed = 0
        additions = available = 0
        before = after = 0.
        for prefix, code, answer in rows:
            raw = original[code]
            current = menu(prefix, code, raw)
            additions += Counter(raw) != Counter(current)
            available += answer in current
            if answer in raw:
                present += 1
                before += 1 / (raw.index(answer)+1)
            if answer in current:
                after += 1 / (current.index(answer)+1)
            base += raw[0] == answer
            ranked += current[0] == answer
            gained += raw[0] != answer and current[0] == answer
            lost += raw[0] == answer and current[0] != answer
            changed += current != raw
            if raw[0] == answer and current[0] != answer:
                print("Regression", prefix, code, answer, "->", current[0], flush=True)
        print(label, len(rows), "available", present, "->", available, "new words", additions, "top1", base, "->", ranked,
              "gains", gained, "losses", lost, "new order", changed,
              "MRR", round(before/len(rows),3), "->", round(after/len(rows),3), flush=True)
    client.close()
    pages = [line.split() for line in (root/"timing.log").read_text().splitlines()
             if line.startswith("AI_PAGE ")]
    print("All intermediate pages scored", sum(int(p[2]) for p in pages), "/", len(pages))


def run():
    from frontend.test_apps import lab
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=240)


if __name__ == "__main__":
    run() if len(sys.argv) == 1 else compare(Path(sys.argv[1]))
