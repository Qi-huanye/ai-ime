"""Use temporary Rime data, Xvfb, and a real editor to test optional paths."""
from frontend.test_apps import lab, editor, saved, sleep
from personalization.store import Personal


def run(mode):
    with lab() as args:
        root, _, x, _ = args
        base = root/".local/share/ai-ime"
        if mode == "complete":
            (base/"completion").touch()
        if mode == "reject":
            (base/"learning-off").touch()
        prefix="检查无人机的" if mode=="initials" else "我想换一台"
        doc, wid = editor(*args, "mousepad", prefix)
        def type_code(code):
            x("type", "--delay", "80", code)
            sleep(.15)
        def press(key):
            x("key", key)
            sleep(.1)
        expected = ""
        if mode in ("learn","reject","undo","undo-shortcut"):
            type_code("dianji")
            press("2")
            if mode == "undo":
                press("BackSpace")
            if mode == "undo-shortcut":
                press("ctrl+z")
            sleep(1.15)
            db=Personal(base/"personal")
            learned = db.manage("stats") if db.path.exists() else 0
            print(mode,"stored",learned,flush=True)
            assert learned == int(mode=="learn")
            expected = {"undo":"点", "undo-shortcut":""}.get(mode,"点击")
        elif mode == "complete":
            type_code("rengong")
            press("space")
            sleep(.6)
            press("Tab")
            expected = "人工智能"
        elif mode in ("repair", "initials"):
            type_code("dianjizhuasu" if mode=="repair" else "djzsbyz")
            press("alt+semicolon")
            sleep(2)
            press("ctrl+Return")
            expected = "电机转速" if mode=="repair" else "电机转速不一致"
        else:
            raise ValueError(mode)
        press("ctrl+s")
        sleep(.3)
        print(mode,repr(saved(doc)),flush=True)
        assert saved(doc)==prefix+expected


if __name__ == "__main__":
    import sys
    for name in sys.argv[1:] or ("learn","undo","undo-shortcut","reject","complete","repair","initials"):
        run(name)
