"""Post-commit backspace and retyping on isolated Fcitx clients and editors."""
from pathlib import Path
import subprocess
import sys
from time import sleep

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.lab_client import LabClient, SURROUNDING, BACKSPACE, ESC, LEFT
from frontend.test_contexts import TERMINAL, SENSITIVE
from personalization.store import Personal

EXPECTED = [("nihao", "你好", "已确认")]


def editor_check(root, x, tail=False):
    """Use only lab()'s private X server. Let the app do its own deletion."""
    store = Personal(root/".local/share/ai-ime/personal")
    assert not store.repair_details("nihai")
    x("type", "--delay", "85", "nihai")
    x("key", "space")
    sleep(.25)
    for _ in range(1 if tail else 2):
        x("key", "BackSpace")
        sleep(.08)
    x("type", "--delay", "85", "hao" if tail else "nihao")
    x("key", "space")
    sleep(1.13)
    pair = store.repair_details("nihai")
    print("after commit", "suffix" if tail else "whole word", pair, flush=True)
    assert pair == EXPECTED


def client_test(root):
    c = LabClient(root)
    c.activate()
    store = Personal(c.bundle/"personal")
    learning = c.bundle/"learning-off"
    auto = c.bundle/"correction-off"
    prefix = "今天"

    def field(direct=True, extra=0):
        c.call("Reset")
        c.call("SetCapability", "t", (c.flags if direct else c.flags & ~SURROUNDING) | extra)
        if direct:
            c.anchor(prefix)
        c.wait(.015)

    def type_code(code):
        c.panels.clear()
        c.commits.clear()
        c.type_code(code, delay=.016)
        c.wait(.015)
        return c.visible()[0]

    def commit(code, target, explicit=False):
        words = type_code(code)
        assert target in words, (code, words)
        i = words.index(target)
        c.press(str(i+1) if explicit or i else " ", delay=.018)
        assert c.commits == [target], (code, words, c.commits)

    def start(direct=True):
        field(direct)
        commit("nihai", "你还")
        if direct:
            c.anchor(prefix+"你还")

    def delete(text="你还", keep=0, direct=True, reset=False):
        for i in range(len(text)-1, keep-1, -1):
            c.press(BACKSPACE, delay=.012)
            if reset:
                c.call("Reset")
            if direct:
                c.anchor(prefix+text[:i])

    def verified():
        c.wait(1.06)
        assert store.repair_details("nihai") == EXPECTED, store.repair_details("nihai")
        field()
        c.anchor("")
        words = type_code("nihai")
        assert words[:2] == ["你还", "你好"], words
        c.press(ESC)
        store.manage("rollback")
        assert not store.repair_details("nihai")

    for direct in (True, False):
        for keep in (0, 1):
            start(direct)
            delete(keep=keep, direct=direct, reset=direct)
            commit("hao" if keep else "nihao", "好" if keep else "你好")
            verified()
    print("Whole word and suffix, with and without surrounding text OK", flush=True)

    # An explicit replacement is a single action. It must not also train
    # the numeric alternative or mix feedback for two adjacent commits.
    field()
    c.anchor("")
    commit("dianji", "点击")
    c.anchor("点击")
    for text in ("点", ""):
        c.press(BACKSPACE)
        c.anchor(text)
    commit("dianji", "电机", True)
    c.wait(1.06)
    assert store.preferred_words("dianji") == ["电机"]
    assert not store.repair_details("dianji")
    with store.db() as db:
        assert db.execute("SELECT sum(confirmations) FROM prefs WHERE code='dianji'").fetchone()[0] == 1
    assert type_code("dianji")[0] == "电机"
    c.press(ESC)
    control = Path(__file__).with_name("control.py")
    detail = subprocess.check_output([sys.executable,"-I",control,"stats","dianji"],text=True)
    assert "dianji → 电机" in detail and "同拼音偏好" in detail
    store.manage("rollback")
    assert not store.preferred_words("dianji")
    print("Same spelling, verified homophones, one update and one undo OK", flush=True)

    # A previous automatic correction may already have passed its grace
    # period. Replace just its feedback and preserve the older snapshot.
    field()
    c.anchor("")
    commit("dianij","点击")
    c.anchor("点击")
    c.wait(1.05)
    assert store.repair_details("dianij") == [("dianji", "点击", "空格弱反馈")]
    for text in ("点", ""):
        c.press(BACKSPACE)
        c.anchor(text)
    commit("dianji","电机",True)
    c.wait(1.05)
    assert set(store.repair_details("dianij")) == {
        ("dianji","点击","已降权"), ("dianji","电机","已确认")}, store.repair_details("dianij")
    assert type_code("dianij")[0] == "电机"
    c.press(ESC)
    store.manage("rollback")
    assert store.repair_details("dianij") == [("dianji","点击","空格弱反馈")]
    store.manage("reset")
    print("Replacing an already recorded automatic fix OK", flush=True)

    # Turning off automatic repair does not disable independent learning.
    auto.touch()
    start()
    delete()
    commit("nihao", "你好")
    auto.unlink()
    verified()
    print("Learning independent of repair display OK", flush=True)

    def rejected(label):
        c.wait(1.05)
        assert not store.repair_details("nihai"), label

    for case in ("move", "paste", "selection", "focus", "extra", "reset", "cancel", "unrelated",
                 "same", "disabled", "undo", "remove", "missing-ack", "wrong-buffer",
                 "no-backspace", "no-cursor-move", "ctrl-backspace", "terminal", "sensitive"):
        direct = case != "no-cursor-move"
        if case=="disabled":
            learning.touch()
        if case=="terminal":
            field(extra=TERMINAL)
            commit("nihai","你还")
            c.anchor(prefix+"你还")
        else:
            start(direct)
        if case=="move":
            c.press(LEFT)
        if case=="no-cursor-move":
            c.call("SetCursorRect", "iiii", 10,5,1,10)
            c.call("SetCursorRect", "iiii", 120,4,1,10)
        if case=="focus":
            c.call("FocusOut")
            c.call("FocusIn")
        if case=="selection":
            c.call("SetSurroundingText", "suu", prefix+"你还",len(prefix)+2,len(prefix))
        if case=="sensitive":
            c.call("SetCapability", "t", c.flags | SENSITIVE)
            c.call("SetCapability", "t", c.flags)
        if case=="ctrl-backspace":
            c.press(BACKSPACE,4)
            c.anchor(prefix)
        elif case=="no-backspace":
            c.anchor(prefix)
        elif case=="missing-ack":
            delete(direct=False)
        else:
            delete(direct=direct)
        if case=="extra":
            c.press(BACKSPACE)
        if case=="paste":
            c.press("v",4)
        if case=="cancel":
            c.press("n")
            c.press(ESC)
        if case=="reset":
            c.call("Reset")
        if case=="wrong-buffer":
            c.anchor("昨天")
        if case=="unrelated":
            commit("zhongguo","中国")
        elif case=="same":
            commit("nihai","你还")
        else:
            commit("nihao","你好")
        if case=="undo":
            c.press("z",4)
        if case=="remove":
            c.press(BACKSPACE)
        if case=="disabled":
            learning.unlink()
        rejected("rejected " + case)
    print("Focus, navigation, paste, selection, conflicting text, undo, privacy and unrelated edits OK", flush=True)

    # Multiple backspaces must not pop the previous word's confirmation.
    field(False)
    commit("shuruaf","输入法",True)
    commit("nihai","你还")
    delete(direct=False)
    commit("nihao","你好")
    c.wait(1.1)
    assert store.repair_details("shuruaf") == [("shurufa","输入法","已确认")]
    assert store.repair_details("nihai")==EXPECTED
    store.manage("reset")
    print("Earlier confirmations survive multiple backspaces OK", flush=True)

    start()
    c.wait(8.1)
    delete()
    commit("nihao","你好")
    rejected("old commit")
    start()
    delete()
    c.wait(8.1)
    commit("nihao","你好")
    rejected("late replacement")
    c.close()
    print("Both deadlines OK", flush=True)


def run():
    from frontend.test_apps import lab
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=135)


if __name__ == "__main__":
    run() if len(sys.argv) == 1 else client_test(Path(sys.argv[1]))
