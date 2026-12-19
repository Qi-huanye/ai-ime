"""Check repair, undo and learning end to end on isolated Fcitx and Rime instances."""
from collections import Counter
import os
from pathlib import Path
import signal
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.lab_client import LabClient, DOWN, UP, ESC, PAGE_DOWN, PAGE_UP, BACKSPACE, SURROUNDING
from frontend.test_contexts import PASSWORD, TERMINAL, SENSITIVE
from personalization.store import Personal

CTRL, ALT, DELETE, ENTER = 4, 8, 0xffff, 0xff0d


def client_test(root):
    c = LabClient(root)
    c.activate()
    personal = Personal(c.bundle/"personal")
    learning = c.bundle/"learning-off"
    correction = c.bundle/"correction-off"

    def start(key, previous=""):
        c.panels.clear()
        c.commits.clear()
        c.anchor(previous)
        c.type_code(key, delay=.016)
        c.wait(.025)
        words, cursor = c.visible()
        assert not cursor and len(words) == 7 and not c.commits, (key,words,cursor,c.commits)
        return words

    def cancel():
        c.press(ESC)
        assert not c.commits
        c.call("Reset")

    def learned():
        if not personal.path.exists():
            return {}
        with personal.db() as db:
            return {k: (code, word, edit, good, bad) for k, code, word, edit, good, bad in
                    db.execute("SELECT typed,code,word,pattern,positive,negative FROM repairs")}

    def select(expected, key=" "):
        c.press(key)
        assert c.commits == [expected], (key, expected, c.commits)
        assert not c.panels[-1][4], c.panels[-1]

    correction.touch()
    native = start("dianij")
    c.press(PAGE_DOWN)
    page2 = c.visible()[0]
    assert "电机" not in native and "点击" not in native
    cancel()
    correction.unlink()
    first = start("dianij")
    assert first[:3] == ["点击",native[0],"电机"], first
    c.press(PAGE_DOWN)
    second = c.visible()[0]
    assert Counter(native) <= Counter(first + second)
    assert Counter(second) == Counter(native[-2:]+page2[:5]), (second, page2)
    c.press(PAGE_UP)
    assert c.visible() == (first, 0)
    for i in range(1,9):
        c.press(DOWN)
        assert c.visible() == (first if i < 7 else second, i%7)
    for i in reversed(range(8)):
        c.press(UP)
        assert c.visible() == (first if i < 7 else second, i%7)
    cancel()
    start("dianij", "我想换一台")
    c.call("SetSurroundingText","suu","移动",2,1)
    c.wait(.05)
    assert "电机" not in c.visible()[0]
    cancel()
    print("Fixed width, complete original content, paging, highlighting and invalidation OK", flush=True)

    def last_page():
        rows = (root/"timing.log").read_text().splitlines()
        return next(s.split() for s in reversed(rows) if s.startswith("AI_PAGE "))

    # Force the 7 ms deadline on this lab's model only. The provisional
    # dictionary result must still be selectable, without any late reordering.
    binary = c.bundle/"ime-ranker"
    processes = [p for p in Path("/proc").glob("[0-9]*") if os.path.realpath(p/"exe") == str(binary)]
    assert len(processes) == 1
    fd = os.pidfd_open(int(processes[0].name))
    try:
        assert os.path.realpath(processes[0]/"exe") == str(binary)
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        try:
            fallback = start("dianij","我想换一台")
            assert last_page()[2] == "0" and fallback[:3] == first[:3], (last_page(),fallback)
            cancel()
            fallback = start("dianij","检查无人机的")
            assert last_page()[2] == "0" and fallback[:3] == ["电机",native[0],"点击"], (last_page(),fallback)
        finally:
            signal.pidfd_send_signal(fd, signal.SIGCONT)
    finally:
        os.close(fd)
    c.wait(.18)
    assert c.visible() == (fallback, 0)
    cancel()
    print("Delayed model keeps both repairs and never moves the displayed choices OK", flush=True)

    for prefix, key, target in [("我想换一台","dianij","电机"), ("请用鼠标","dianij","点击"),
                                  ("","dianjizhuasu","电机转速"), ("","shubio","鼠标"),
                                  ("","zhoongguo","中国"), ("","gongzup","工作"),
                                  ("","shuruaf","输入法"), ("","nihai","你还")]:
        for attempt in range(3):
            result = start(key, prefix)
            assert len(result) == len(set(result)), result
            c.wait(.04)
            assert c.visible() == (result, 0)
            row = last_page()
            cancel()
            if prefix and row[2] == "0":
                # A deadline is a valid dictionary fallback, never a model
                # success. Require a fresh, scored composition to pass.
                assert int(row[1]) >= 7000 and result[:3] == first[:3] and attempt < 2, (key,result,row)
                continue
            assert result[0] == target, (key,result,row)
            break
    assert not personal.path.exists()
    print("Context, missing, extra, neighbor, transposition, clean control OK", flush=True)

    # A quick undo and turning off learning must cancel in-flight updates.
    for undo in [(BACKSPACE,0), ("z",CTRL), None]:
        start("shuruaf")
        select("输入法", "1")
        if undo:
            c.press(*undo)
        else:
            learning.touch()
        c.wait(1.04)
        assert not personal.path.exists(), (undo, learned())
    start("dianjo")
    select("点击")
    c.wait(1.1)
    assert not personal.path.exists()
    learning.unlink()
    c.call("SetCapability","t",c.flags|TERMINAL)
    start("dianij")
    select("电机","3")
    c.wait(1.03)
    assert not personal.path.exists()
    for flag in [PASSWORD, SENSITIVE]:
        c.call("SetCapability","t",c.flags|flag)
        c.panels.clear()
        pages = (root/"timing.log").read_text().count("AI_PAGE ")
        c.type_code("dianij")
        assert (root/"timing.log").read_text().count("AI_PAGE ") == pages
        # Some frontends suppress even the original menu in a password field.
        if c.panels and c.panels[-1][4]:
            assert "电机" not in c.visible()[0]
        c.press(ESC)
        c.call("Reset")
    c.call("SetCapability","t",c.flags)
    print("Undo, disabled learning, terminal and sensitive-field boundaries OK", flush=True)

    # Accept two corrections faster than the grace period. Neither confirmation
    # may overwrite the other, even though both reset Rime's composition.
    start("dianij")
    select("电机","3")
    start("shuruaf")
    select("输入法")
    assert not personal.path.exists()
    c.wait(1.05)
    assert learned()["dianij"][:3] == ("dianji","电机","transpose:ij"), learned()
    assert 0 < learned()["shuruaf"][3] <= .25
    assert start("dianij")[0] == "电机"
    cancel()
    learning.touch()
    assert start("dianij")[0] == "点击"
    cancel()
    learning.unlink()
    assert start("dianij")[0] == "电机"
    c.press(DELETE, CTRL)
    assert "电机" not in c.visible()[0]
    cancel()
    assert learned()["dianij"][-1] > 0
    assert start("dianij")[0] == "点击"
    cancel()
    personal.manage("rollback")
    assert start("dianij")[0] == "电机"
    cancel()
    personal.manage("forget","电机")
    assert start("dianij")[0] == "点击"
    cancel()
    print("Fast consecutive confirmations, disable/enable, dismiss, rollback, forget OK", flush=True)

    # A correction that Rime already placed first must keep its original
    # object and still provide positive evidence when explicitly selected.
    assert start("shubioa")[0] == "鼠标"
    select("鼠标", "1")
    c.wait(1.04)
    assert learned()["shubioa"][:3] == ("shubiao", "鼠标", "transpose:oa"), learned()
    start("dianij")
    c.press(BACKSPACE)
    c.press(BACKSPACE)
    c.type_code("ji")
    select("电机", str(1+c.visible()[0].index("电机")))
    c.wait(1.04)
    assert learned()["dianij"][:2] == ("dianji", "电机")
    assert start("dianij")[0] == "电机"
    cancel()
    control = Path(__file__).with_name("control.py")
    detail = subprocess.check_output([sys.executable,"-I",control,"stats","dianij"],text=True)
    assert "dianij → dianji → 电机" in detail and "已确认" in detail and "输入法" not in detail
    # Valid words can also be an individual's typo. Keep the existing first
    # and allow a confirmed alternate without overwriting that clean reading.
    for direct in (False, True):
        c.call("SetCapability", "t", c.flags if direct else c.flags & ~SURROUNDING)
        before = start("nihai")
        assert before[0] == "你还" and "你好" not in before, before
        c.press(BACKSPACE)
        c.press("o")
        select("你好")
        c.wait(1.05)
        assert personal.repair_details("nihai") == [("nihao", "你好", "已确认")]
        assert start("nihai")[:2] == ["你还", "你好"]
        cancel()
        if not direct:
            personal.manage("rollback")
    print("An initially absent word is learned with or without client text OK", flush=True)
    # An unrecognized sound-alike should actually change its first slot
    # after explicit confirmation even if its pinyin can be segmented.
    assert start("zhonggou")[:2] == ["中狗","中国"]
    select("中国","2")
    c.wait(1.04)
    assert start("zhonggou")[0] == "中国"
    cancel()
    start("zhonf")
    c.press(BACKSPACE)
    c.type_code("gguo")
    select("中国")
    c.wait(1.04)
    assert learned()["zhonfguo"][:3] == ("zhongguo","中国","neighbor:fg"), learned()
    start("xueix")
    for _ in "xueix":
        c.press(BACKSPACE)
    c.type_code("xuexi")
    select("学习")
    c.wait(1.04)
    assert learned()["xueix"][:2] == ("xuexi","学习"), learned()
    print("Backspace repair, mid-word repair and retyping from empty OK", flush=True)

    # Manual expansion uses the same feedback path, including its actual
    # corrected spelling. A shortcut or unrelated rewrite is not a typo.
    start("dianjizhuasu")
    c.press(";",ALT)
    for _ in range(60):
        if c.panels[-1][3]:
            break
        c.wait(.05)
    assert "电机转速" in c.panels[-1][3][0][0], c.panels[-1]
    c.press(ENTER,CTRL)
    assert c.commits == ["电机转速"]
    c.wait(1.04)
    assert learned()["dianjizhuasu"][:3] == ("dianjizhuansu","电机转速","missing:n")
    count = len(learned())
    start("shubio")
    c.press(BACKSPACE)
    cancel()
    start("shubiao")
    select("鼠标")
    c.wait(1.05)
    assert len(learned()) == count, learned()
    start("shuruaf")
    c.press(",")
    assert "".join(c.commits) == "输入法，", c.commits
    c.close()
    print("Explicit Alt+semicolon, cancellation and punctuation OK", flush=True)


def run():
    from frontend.test_apps import lab
    with lab(metrics=True,client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=90)


if __name__ == "__main__":
    run() if len(sys.argv)==1 else client_test(Path(sys.argv[1]))
