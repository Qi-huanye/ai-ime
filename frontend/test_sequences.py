"""Check complete conversions in a disposable, empty Fcitx and Rime profile."""
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.lab_client import LabClient, ESC, PAGE_DOWN, BACKSPACE
from personalization.store import Personal


def client_test(root):
    c = LabClient(root)
    c.activate()
    p = Personal(c.bundle/"personal")

    def read(prefix, code):
        c.panels.clear()
        c.commits.clear()
        c.anchor(prefix)
        c.type_code(code, .02)
        c.wait(.032)
        words, cursor = c.visible()
        assert not c.commits and cursor == 0, (code, words, cursor)
        return words

    def cancel():
        c.press(ESC)
        c.call("Reset")

    pause, off = c.bundle/"paused", c.bundle/"correction-off"
    typed, target = "nizaixueixshenme", "你在学习什么"
    pause.touch()
    raw = read("", typed)
    cancel()
    pause.unlink()
    off.touch()
    assert target not in read("", typed)
    cancel()
    off.unlink()
    words = read("", typed)
    assert words[:2] == [target, raw[0]] and len(words) == len(raw), words
    c.press(" ")
    assert c.commits == [target], c.commits
    c.wait(1.05)
    assert not p.path.exists()
    c.call("Reset")
    assert read("", typed)[0] == target
    c.press("1")
    c.press(BACKSPACE)
    c.wait(1.05)
    assert not p.path.exists()
    c.call("Reset")
    assert read("", typed)[0] == target
    c.press("1")
    assert c.commits == [target]
    c.wait(1.05)
    assert p.repair_details("xueix") == [("xuexi", "学习", "已确认")]
    assert not p.repair_details(typed) and not p.term_count()
    assert target.encode() not in p.path.read_bytes()
    c.call("Reset")
    assert read("", typed)[0] == target
    c.press(0xffff, 4)  # Ctrl+Delete
    assert target not in c.visible()[0]
    cancel()
    assert target not in read("", typed)
    cancel()
    p.manage("rollback")
    assert read("", typed)[0] == target
    cancel()
    p.manage("reset")
    print("Sentence repair: native recovery, off, space, undo, fragment-only feedback and dismissal OK",
          flush=True)

    # Two meanings for one repaired spelling. A dictionary-only fallback
    # keeps Rime first. A successful promotion keeps it second. The third
    # slot must feed back its own word regardless of the model deadline.
    ambiguous = "shoudaoxiaoxijidejishiuhifu"
    pause.touch()
    original = read("", ambiguous)[0]
    cancel()
    pause.unlink()
    choices = read("", ambiguous)
    assert original in choices[:2] and set(choices[:3]) == {
        original, "收到消息记得及时回复", "收到消息记得及时恢复"}, choices
    c.press("3")
    assert c.commits == [choices[2]], c.commits
    c.wait(1.05)
    actual = p.repair_details("uhifu")
    assert actual == [("huifu", choices[2][-2:], "已确认")], (choices, actual)
    p.manage("reset")
    c.call("Reset")
    print("Two repairs share one spelling, original and numbered feedback retained OK", flush=True)

    tests = [
        ("", "gangcaiwangluoduanle", "刚才网络断了"),
        ("", "qingquerenyixiadizgiduibudui", "请确认一下地址对不对"),
        ("我已经在整理", "hydbsx", "会议待办事项"),
        ("服务器提示", "wlljcs", "网络连接超时"),
        ("软件升级之后", "sjkljsb", "数据库连接失败"),
    ]
    for pre, code, expected in tests:
        words = read(pre, code)
        assert expected in words[:2] and words.count(expected) == 1, (code, words)
        if code == "gangcaiwangluoduanle":
            assert words[0] == expected
        if len(code) > 24:
            assert len(code) <= 64
            c.press(str(words.index(expected)+1))
            assert c.commits == [expected], c.commits
            c.wait(1.05)
            assert p.repair_details("dizgi") == [("dizhi","地址","已确认")]
            with p.db() as db:
                assert db.execute("SELECT typed FROM repairs").fetchall() == [("dizgi",)]
            p.manage("reset")
            c.call("Reset")
        else:
            cancel()
    print("Clean native, long sentence, public abbreviation and overlapping chunks OK", flush=True)

    # Do not replace the original when two dictionary combinations have
    # equal support. Check commit and learning of the second expansion.
    prefix, key = "我已经申请", "shtk"
    pause.touch()
    raw = read(prefix, key)
    cancel()
    pause.unlink()
    choices = read(prefix, key)
    assert choices[0] == raw[0] and set(choices[1:3]) == {"售后退款", "审核退款"}, choices
    assert len(choices) == len(raw)
    c.press("3")
    assert c.commits == [choices[2]], c.commits
    c.wait(1.05)
    c.call("Reset")
    assert p.term_details(key) == [choices[2]], p.term_details(key)
    assert read(prefix, key)[0] == choices[2]
    cancel()
    p.manage("reset")
    print("Tied initials keep the native leader and learn the chosen expansion OK", flush=True)

    def enter_parts(prefix, parts, interrupt=None, lose_focus=False):
        for i, (key, word) in enumerate(parts):
            if interrupt == i:
                if lose_focus:
                    c.call("FocusOut")
                    c.activate()
                else:
                    c.call("Reset")
            choices = read(prefix, key)
            for _ in range(3):
                if word in choices or not c.panels[-1][-1]:
                    break
                c.press(PAGE_DOWN)
                choices = c.visible()[0]
            assert word in choices, (key, word, choices)
            c.press(str(choices.index(word)+1))
            assert c.commits == [word], c.commits
            prefix += word
            c.anchor(prefix)
        c.wait(1.08)
        c.call("Reset")

    meetings = [("huiyi","会议"), ("daiban","待办"), ("shixiang","事项")]
    database = [("shujuku","数据库"), ("lianjie","连接"), ("shibai","失败")]
    for prefix, code, parts in [("我已经在整理","hydbsx",meetings),
                                ("软件升级之后","sjkljsb",database)]:
        target = "".join(t for _, t in parts)
        for i in range(2):
            enter_parts(prefix, parts)
            assert bool(p.term_details(code)) == bool(i), (i, p.term_details(code))
        assert p.term_details(code) == [target]
        for alias in (code, parts[0][0] + code[len(parts[0][1]):], "".join(k for k,_ in parts)):
            words = read(prefix, alias)
            assert target == words[0], (alias, words)
            cancel()
        assert p.term_details(parts[1][0]+parts[2][0]) == [parts[1][1]+parts[2][1]]
        p.manage("rollback")
        assert not p.term_details(code) and not p.term_details(parts[1][0]+parts[2][0])
        p.manage("reset")
        print("Confirmed sequence, exact / mixed / initials and one-step undo OK", code, flush=True)
    for lose_focus in (False, True):
        for _ in range(2):
            enter_parts("", meetings, interrupt=2, lose_focus=lose_focus)
        assert not p.term_details("hydbsx")
        p.manage("reset")
    for _ in range(2):
        enter_parts("", [("xiangmu","项目"), *meetings])
    assert p.term_details("xmhydbsx") == ["项目会议待办事项"]
    p.manage("forget", "项目会议待办事项")
    assert not p.term_details("xmhydbsx")
    print("Interrupted chain ignored, four parts, scoped forgetting OK", flush=True)
    c.close()


def run():
    from frontend.test_apps import lab
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=130)


if __name__ == "__main__":
    run() if len(sys.argv) == 1 else client_test(Path(sys.argv[1]))
