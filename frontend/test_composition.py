"""End-to-end tests for complete input paths, using only the disposable lab."""
from collections import Counter
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.lab_client import LabClient, ESC, BACKSPACE, DOWN, PAGE_DOWN, PAGE_UP
from personalization.store import Personal


def client_test(root):
    c = LabClient(root)
    c.activate()
    store = Personal(c.bundle/"personal")
    learning = c.bundle/"learning-off"
    pause = c.bundle/"paused"
    learning.touch()

    def enter(code, pre=""):
        c.panels.clear()
        c.commits.clear()
        c.anchor(pre)
        c.type_code(code, .022)
        c.wait(.035)
        words, cursor = c.visible()
        assert not cursor and not c.commits, (code, words, cursor, c.commits)
        return words

    def cancel():
        c.press(ESC)
        assert not c.commits
        c.call("Reset")

    def select(word, via=None):
        words, cursor = c.visible()
        assert word in words, (word, words)
        c.press(via if via else str(1+words.index(word)))
        assert c.commits == [word], (word, words, cursor, c.commits)

    def pages(n):
        words = list(c.visible()[0])
        for _ in range(n-1):
            c.press(PAGE_DOWN)
            words.extend(c.visible()[0])
        return words

    pause.touch()
    enter("djzs")
    raw = pages(4)
    cancel()
    pause.unlink()
    word = "电机转速"
    assert word in raw[7:], raw
    pre = "检查无人机的"
    visible = enter("djzs", pre)
    assert visible[0] == word and raw[0] in visible[:2], visible
    moved = pages(4)
    assert Counter(raw) == Counter(moved) and moved.count(word) == 1, (raw, moved)
    for _ in range(3):
        c.press(PAGE_UP)
    assert c.visible() == (visible, 0)
    select(word, " ")
    c.call("Reset")
    print("Native deep recall, unique item, paging and commit OK", flush=True)

    for prefix, code, expected in [
        ("", "woxianghuanyitaidianji", "我想换一台电机"),
        ("", "geishoujiyuechongzhi", "给手机余额充值"),
        ("", "qingyongshubiaodianji", "请用鼠标点击"),
        ("检查无人机的", "djzsbyz", "电机转速不一致"),
        ("导出飞控的", "feikongrizhi", "飞控日志"),
        ("过滤掉所有空白记录，只保留", "feikongrizhi", "非空日志"),
        ("传统", "qpai", "棋牌"),
        ("一行", "wren", "五人"),
        ("请在会议开始前", "qiandao", "签到"),
        ("", "zitaijiesuan", "姿态解算"),
        ("我想换一台 2207 ", "dianji", "电机"),
        ("我想换一台：", "dianji", "电机"),
        ("PX4 2207 ", "dianji", "电机"),
        ("之前在调试飞控。\n现在需要检查", "dianji", "电机"),
        ("之前在调试飞控。\n请用鼠标 ", "dianji", "点击"),
        ("打印 C++ 指针必须 ", "feikong", "非空"),
        ("文本"*3500+"请用鼠标 ", "dianji", "点击"),
        ("", "dianji", "点击"),
    ]:
        first = enter(code, prefix)
        assert first[0] == expected, (prefix[-20:], code, expected, first)
        cancel()
    assert "电机转速不一致" in enter("djzsbyz")[:3]
    cancel()
    # A submitted turn can leave a short topic only if this same field
    # acknowledged the actual commit and cleared itself after Return.
    enter("wurenji")
    select("无人机", " ")
    c.anchor("无人机")
    c.press(0xff0d)
    assert enter("dianji")[0] == "电机"
    cancel()
    assert enter("dianji")[0] == "点击"
    cancel()
    c.anchor("无人机")
    c.press(0xff0d)
    assert enter("dianji")[0] == "点击"  # no observed Rime commit
    cancel()
    assert not store.path.is_file()
    print("Sentence, split syllables, mixed input, submitted turn and clean field OK", flush=True)
    learning.unlink()

    enter("dianji", "我想换一台")
    c.press(DOWN)
    select("点击", " ")
    c.wait(1.08)
    assert store.preferred_words("dianji") == ["点击"]
    store.manage("reset")
    c.call("Reset")
    for code, word in (("zai","再"), ("de","地"), ("ta","她")):
        enter(code)
        select(word)
        c.wait(1.04)
        assert word in store.preferred_words(code), (code, store.preferred_words(code))
        c.call("Reset")
    print("Movement and one-character choices OK", flush=True)

    enter("dianij")
    select("电机")
    c.wait(1.04)
    assert store.repair_details("dianij") == [("dianji", "电机", "已确认")]
    c.call("Reset")
    for prefix, expected in [("", "电机"), ("请在下方", "点击"), ("请用鼠标", "点击"),
                             ("打开链接只需", "点击"),
                             ("我想换一台", "电机"), ("检查无人机的", "电机")]:
        words = enter("dianij", prefix)
        assert words[0] == expected, (prefix, words)
        cancel()
    print("Portable keyboard edit, independent word preference OK", flush=True)
    store.manage("reset")

    # A chosen fragment plus the remaining preedit is one whole phrase.
    enter("shubiaoyoujian")
    c.press(str(1 + c.visible()[0].index("鼠标")))
    assert not c.commits and c.visible()[0][0] == "右键"
    c.press(" ")
    assert c.commits == ["鼠标右键"]
    c.wait(1.07)
    assert store.term_details("sbyj") == ["鼠标右键"]
    c.call("Reset")
    store.manage("reset")

    # Retyping just the last word can fix a longer sentence in one step.
    full = "woxianghuanyitaidianji"
    # Deliberately override a plausible synthetic sentence. An explicit
    # preference must also take effect against non-Rime alternatives.
    assert enter(full)[0] == "我想换一台电机"
    select("我想换一台点击")
    c.wait(1.06)
    c.call("Reset")
    words = enter(full)
    assert words[:2] == ["我想换一台点击", "我想换一台电机"], (words, store.preferred_words(full))
    cancel()
    store.manage("rollback")
    assert enter(full)[0] == "我想换一台电机"
    cancel()

    enter(full)
    select("我想换一台点击")
    c.anchor("我想换一台点击")
    for remain in ("我想换一台点", "我想换一台"):
        c.press(BACKSPACE)
        c.anchor(remain)
    enter("dianji", "我想换一台")
    select("电机")
    c.wait(1.08)
    assert store.preferred_words(full) == ["我想换一台电机"], store.preferred_words(full)
    store.manage("rollback")
    assert not store.term_details(full)
    c.call("Reset")
    print("Segmented composition and long-phrase suffix correction OK", flush=True)

    term = "电机转速不一致"
    code = "djzsbyz"
    enter(code, pre)
    c.press(";", 8)
    for _ in range(120):
        if c.panels[-1][3]:
            break
        c.wait(.04)
    assert term in c.panels[-1][3][0][0], c.panels[-1]
    c.press(0xff0d, 4)
    assert c.commits == [term]
    c.wait(1.06)
    c.call("Reset")
    assert store.term_count() == 1, store.term_details(code)
    for key in (code, "dianjizsbyz", "dianjizhuansubuyizhi"):
        assert store.term_details(key) == [term], (key, store.term_details(key))
        words = enter(key, pre)
        assert term in words[:2], (key, words)
        cancel()
    control = Path(__file__).with_name("control.py")
    detail = subprocess.check_output([sys.executable, "-I", control, "stats", code], text=True)
    assert term in detail and pre not in detail
    store.manage("backup")
    store.manage("forget", term)
    store.manage("restore")
    assert not store.term_details(code)
    print("Explicit expansion, aliases, stats and forgetting across backups OK", flush=True)

    # This deliberately uncommon combination is absent from the topic vocabulary.
    # The two commits must be adjacent and both observed in this field.
    for iteration in range(2):
        enter("songshu")
        select("松鼠")
        enter("cangku", "松鼠")
        select("仓库")
        c.wait(1.12)
        c.call("Reset")
        assert ("松鼠仓库" in store.term_details("ssck")) == bool(iteration), store.term_details("ssck")
    for key in ("ssck", "songshuck", "songshucangku"):
        words = enter(key)
        assert "松鼠仓库" in words[:3], (key, words)
        cancel()
    learning.touch()
    assert "松鼠仓库" not in enter("ssck")
    cancel()
    learning.unlink()
    store.manage("rollback")
    assert "松鼠仓库" not in store.term_details("ssck")
    print("Two independent adjacent conversions, mixed recall, learning off, rollback OK", flush=True)
    c.close()


def run():
    from frontend.test_apps import lab
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=100)


if __name__ == "__main__":
    run() if len(sys.argv) == 1 else client_test(Path(sys.argv[1]))
