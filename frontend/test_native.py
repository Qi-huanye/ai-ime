"""Read real client-side Fcitx panels and compare them with Rime's commits."""
from pathlib import Path
import signal
import os
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from frontend.lab_client import LabClient, ESC, BACKSPACE, UP, DOWN, PAGE_DOWN, PAGE_UP, TAB


def client_test(root):
    c = LabClient(root)
    (c.bundle/"learning-off").touch()
    c.activate()

    def enter(prefix="我想换一台", code="dianji", delay=.018):
        c.commits.clear()
        c.panels.clear()
        c.anchor(prefix)
        c.type_code(code, delay=delay)
        c.wait(.02)
        return c.visible()

    def cancel():
        c.press(ESC)
        assert not c.commits
        c.call("Reset")

    flag = c.bundle/"paused"
    flag.touch()
    base, cursor = enter()
    assert cursor == 0 and base[:2] == ["点击", "电机"]
    c.press(PAGE_DOWN)
    second, _ = c.visible()
    cancel()
    flag.unlink()

    # Exercise a press, a delayed release and another update of the same menu.
    enter(code="dianj")
    c.panels.clear()
    c.key_event("i", False)
    c.wait(.12)
    ranked, cursor = c.visible()
    c.key_event("i", True)
    c.wait(.1)
    assert sorted(base) == sorted(ranked) and ranked[:2] == ["电机", "点击"] and cursor == 0
    assert ranked[2:] != base[2:], (ranked, base)
    assert len(c.panels) >= 1
    for panel in c.panels:
        assert not panel[3] and [w for _, w in panel[4]] == ranked and panel[5] == 0, panel
    print("original", base, "ranked", ranked, "no late jumps", flush=True)
    for key in (UP, PAGE_UP):
        c.press(key)
        assert c.visible() == (ranked, 0), (key, c.visible())
    c.press(DOWN)
    c.press(PAGE_UP)
    assert c.visible() == (ranked, 0), c.visible()
    for _ in range(4):
        c.press("n", 4)
    assert c.visible() == (ranked, 4), c.visible()
    for _ in range(4):
        c.press("p", 4)
    assert c.visible() == (ranked, 0), c.visible()
    for key, cursor in [(DOWN, 1), (DOWN, 2), (UP, 1), (TAB, 2), (UP, 1), (UP, 0)]:
        c.press(key)
        assert c.visible() == (ranked, cursor), (key, c.visible())
    c.press(PAGE_DOWN)
    page2, cursor = c.visible()
    assert sorted(page2) == sorted(second) and cursor == 0 and c.panels[-1][-2]
    c.press(PAGE_UP)
    assert c.visible() == (ranked, 0), c.visible()
    print("arrows, Tab, page down/up", page2, flush=True)
    c.press(BACKSPACE)
    c.press("i")
    assert c.visible() == (ranked, 0), (c.visible(), [s for s in (root/"timing.log").read_text().splitlines() if "AI_PAGE" in s][-5:])
    c.press("a")
    c.press(BACKSPACE)
    assert c.visible() == (ranked, 0), (c.visible(), [s for s in (root/"timing.log").read_text().splitlines() if "AI_PAGE" in s][-5:])
    cancel()
    # Very fast typing must discard stale prefixes. No response may move a
    # published page, even under load or while another key is arriving.
    fast, cursor = enter(delay=.001)
    assert sorted(fast) == sorted(base) and not cursor, fast
    c.wait(.16)
    assert c.visible() == (fast, cursor)
    print("rapid typing", fast, flush=True)
    cancel()

    def tested_cases():
        for prefix, code, answer in [
            ("请用鼠标", "dianji", "点击"), ("请点击鼠标", "youjian", "右键"),
            ("请查收", "youjian", "邮件"), ("我想买", "yijian", "一件"),
            ("这架四旋翼用哪款", "feikong", "飞控"), ("传进去的指针必须", "feikong", "非空")]:
            choices, cursor = enter(prefix, code)
            assert choices[cursor] == answer, (prefix, code, choices)
            cancel()
    tested_cases()
    print("context contrasts OK", flush=True)

    # Stop exactly this lab's isolated scorer. A late answer after a fallback
    # cannot move any displayed item, even when the release arrives later.
    binary = c.bundle/"ime-ranker"
    procs = [p for p in Path("/proc").glob("[0-9]*") if p.is_dir() and
             os.path.realpath(p/"exe") == str(binary)]
    assert len(procs) == 1, procs
    pid = int(procs[0].name)
    os.kill(pid, signal.SIGSTOP)
    try:
        fallback, _ = enter()
        assert fallback == base, fallback
    finally:
        os.kill(pid, signal.SIGCONT)
    c.wait(.18)
    assert c.visible()[0] == fallback
    cancel()
    recovered = enter()[0]
    assert recovered == ranked, (recovered, procs[0].is_dir(), [s for s in (root/"timing.log").read_text().splitlines() if "AI_PAGE" in s][-12:])
    cancel()
    print("deadline, stale reply and recovery OK", flush=True)

    # Simulate a backend crash. The Fcitx process and native IM must stay up.
    os.kill(pid, signal.SIGTERM)
    c.wait(.95)
    assert enter()[0] == ranked
    cancel()
    print("worker restart OK", flush=True)

    # Rime may keep part of a sentence in the preedit. The selected fragment
    # belongs to the current composition even without surrounding text.
    choices, _ = enter("", "shubiaoyoujian")
    c.press(str(1+choices.index("鼠标")))
    assert not c.commits and c.visible()[0][0] == "右键", c.visible()
    c.press(" ")
    assert c.commits == ["鼠标右键"], c.commits
    c.call("Reset")
    print("partial conversion preserved and reranked", flush=True)

    # Explicit selections change Rime's lab-only user dictionary. Re-read the
    # current display each time instead of assuming its unlearned order.
    for movement, key in [([], str(i)) for i in range(1, 8)] + [
            ([], " "), ([DOWN], " "), ([TAB, DOWN], " "), ([PAGE_DOWN], "1"),
            ([PAGE_DOWN], " "), ([PAGE_DOWN, PAGE_UP], "1")]:
        enter()
        for direction in movement:
            c.press(direction)
        visible, highlighted = c.visible()
        expected = visible[highlighted if key == " " else int(key) - 1]
        c.press(key)
        assert c.commits == [expected], (movement, key, visible, expected, c.commits)
        c.call("Reset")
    print("number keys, space and page selection agree with every displayed word", flush=True)
    counters = list(root.glob("ai-ime-*.counts"))
    if counters:  # Only available on a private tmpfs.
        assert len(counters) == 1 and counters[0].stat().st_size == 32
        assert counters[0].stat().st_mode & 0o777 == 0o600
        control = Path(__file__).with_name("control.py")
        result = subprocess.check_output([sys.executable, "-I", control, "status"], text=True)
        assert "模型按时评分" in result and "0/0 页" not in result and "电机" not in result
        print("session totals OK", flush=True)
    c.close()


def run():
    from frontend.test_apps import lab
    with lab(metrics=True, client_ui=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=60)


if __name__ == "__main__":
    run() if len(sys.argv)==1 else client_test(Path(sys.argv[1]))
