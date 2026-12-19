"""Exercise the actual addon and Rime through disposable D-Bus input contexts.

The client only runs on the private lab bus. The metric contains timing and a
one-bit recommendation indicator, no text. Cancel the second word to avoid
Rime learning it across test cases.
"""
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

PREEDIT, SURROUNDING = 2, 1 << 6
PASSWORD, SENSITIVE, DISABLE = 1 << 3, 1 << 36, 1 << 40
EMAIL, URL, NUMBER, DIGIT, DIALABLE = 1 << 7, 1 << 12, 1 << 14, 1 << 8, 1 << 13
TERMINAL = 1 << 32
ESC, LEFT, BACKSPACE = 0xff1b, 0xff51, 0xff08


def client_test(root):
    if (os.environ.get("DBUS_SESSION_BUS_ADDRESS") != "unix:path="+str(root/"DBUS_SESSION_BUS_ADDRESS")
            or os.environ.get("HOME") != str(root) or not (root/"timing.log").is_file()):
        raise RuntimeError("test client must run in the private lab")
    from gi.repository import GLib, Gio
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    service = "org.fcitx.Fcitx5"
    interface = "org.fcitx.Fcitx.InputContext1"

    def call(method, signature="", *args):
        params = GLib.Variant("("+signature+")", args) if args else None
        return bus.call_sync(service, client, interface, method, params, None,
                             Gio.DBusCallFlags.NONE, 2500, None)

    def wait(delay=.04):
        end = monotonic()+delay
        while monotonic() < end:
            while GLib.MainContext.default().iteration(False):
                pass
            sleep(.002)

    def create(name):
        options = [("program", name)] if name else []
        path, _ = bus.call_sync(
            service, "/org/freedesktop/portal/inputmethod", "org.fcitx.Fcitx.InputMethod1",
            "CreateInputContext", GLib.Variant("(a(ss))", (options,)), None,
            Gio.DBusCallFlags.NONE, 2500, None).unpack()
        bus.signal_subscribe(service, interface, "CommitString", path, None,
                             Gio.DBusSignalFlags.NONE,
                             lambda *args: commits.append(args[5].unpack()[0]))
        return path

    def activate():
        # Explicit negotiation is required before SetCapability for bits >=40.
        call("SetSupportedCapability", "t", (1 << 41)-1)
        call("SetCapability", "t", PREEDIT)
        call("FocusIn")
        wait()

    def press(key, state=0):
        sym = ord(key) if isinstance(key, str) else key
        for release in (False, True):
            call("ProcessKeyEvent", "uuubu", sym, 0, state, release, 0)
        wait(.032)

    def type_code(code):
        for char in code:
            press(char)

    def mouse():
        commits.clear()
        type_code("shubiao ")
        assert commits == ["鼠标"], commits

    def metrics():
        return [int(line.split()[-1]) for line in (root/"timing.log").read_text().splitlines()
                if line.startswith("AI_METRIC ")]

    def check(label, expected, enabled=True):
        n = len(metrics())
        pages = (root/"timing.log").read_text().count("AI_PAGE ")
        type_code("youjian")
        changes = metrics()[n:]
        press(ESC)
        print(label, "eligible", len(changes), "promotions", sum(changes), flush=True)
        if not enabled or label == "selection":
            assert (root/"timing.log").read_text().count("AI_PAGE ") == pages, label
        assert bool(changes) == enabled, label
        assert bool(sum(changes)) == expected, label

    bundle = root/".local/share/ai-ime"
    assert not (bundle/"allow").exists()
    commits = []
    anonymous, unknown = create(""), create("no registration/未知")
    client = anonymous
    activate()
    check("empty", False)
    mouse()
    check("recent", True)
    mouse()
    call("Reset")
    wait()
    check("reset", False)
    mouse()
    call("FocusOut")
    client = unknown
    activate()
    check("other-context", False)
    mouse()
    check("unnamed-or-unusual-id", True)
    for key in [LEFT, BACKSPACE]:
        mouse()
        press(key)
        check("move-or-edit", False)
    mouse()
    call("SetCursorRect", "iiii", 40,10,1,20)
    wait()
    call("SetCursorRect", "iiii", 5,10,1,20)
    wait()
    check("pointer-move", False)
    mouse()
    wait(6.1)
    check("expired", False)
    mouse()
    call("SetCapability", "t", PREEDIT | SURROUNDING)
    call("SetSurroundingText", "suu", "", 0, 0)
    wait()
    check("empty-field", False)
    call("SetSurroundingText", "suu", "请点击鼠标", 5, 5)
    wait()
    check("real-caret", True)
    call("SetSurroundingText", "suu", "请点击鼠标", 5, 2)
    wait()
    check("selection", False)
    call("SetSurroundingText", "suu", "请点击鼠标", 5, 5)
    wait()
    (bundle/"paused").touch()
    check("pause", False, False)
    (bundle/"paused").unlink()
    for flag in [PASSWORD, SENSITIVE, DISABLE, EMAIL, URL, NUMBER, DIGIT, DIALABLE]:
        call("SetCapability", "t", PREEDIT | SURROUNDING | flag)
        call("SetSurroundingText", "suu", "请点击鼠标", 5, 5)
        wait()
        check(f"blocked-{flag}", False, False)
        call("Reset")
        wait()
    call("SetCapability", "t", PREEDIT | TERMINAL | SURROUNDING)
    call("SetSurroundingText", "suu", "请点击鼠标", 5, 5)
    wait()
    check("terminal-no-shell-buffer", False)
    mouse()
    check("terminal-recent", True)
    call("FocusOut")
    wait()
    db = bundle/"personal/preferences.sqlite3"
    assert not db.exists()

    # No app name or surrounding text. Use only the Rime menu and recent commits.
    client = anonymous
    activate()
    commits.clear()
    type_code("dianjizhuasu")
    press(";", 1 << 3)  # Alt
    wait(1.5)
    press(0xff0d, 1 << 2)  # Ctrl+Return
    assert commits == ["电机转速"], commits
    print("correction without surrounding text OK", flush=True)
    call("Reset")
    (bundle/"completion").touch()
    commits.clear()
    type_code("rengong ")
    wait(.6)
    press(0xff09)  # Tab
    assert commits == ["人工", "智能"], commits
    print("completion without surrounding text OK", flush=True)
    (bundle/"completion").unlink()
    call("Reset")
    # Start from an empty context: the deliberate choice of item 2 must
    # be learnable without an app name or a preceding sentence.
    commits.clear()
    type_code("dianji2")
    assert commits == ["电机"], commits
    wait(1.2)
    import sqlite3
    assert db.is_file()
    with sqlite3.connect(db) as data:
        learned = data.execute("SELECT word FROM prefs WHERE confirmations>0").fetchall()
        assert learned == [("电机",)], learned
    print("manual learning without surrounding text OK", flush=True)
    call("FocusOut")


def run():
    from frontend.test_apps import lab
    with lab(metrics=True) as (root, env, _, _):
        subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), str(root)],
                       env=env, check=True, timeout=60)


if __name__ == "__main__":
    if len(sys.argv)==1:
        run()
    else:
        client_test(Path(sys.argv[1]))
