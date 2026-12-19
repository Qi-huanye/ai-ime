"""Synthetic HTML rendered by a fresh Chrome profile, inside a private network namespace."""
from frontend.test_apps import lab, sleep, monotonic, process, sp


def run(wayland=False):
    with lab(metrics=True, wayland=wayland) as args:
        root, env, x, stack = args
        assert not (root/".local/share/ai-ime/allow").exists()
        page = root/"editor.html"
        page.write_text("""<!DOCTYPE html><meta charset=utf-8><title>AI Test</title>
        <input id=t value="我想换一台" autofocus><input id=r><input type=password id=p>
        <script>
        t.oninput=()=>document.title='AI Test '+t.value;
        r.onfocus=()=>document.title='AI Test correction';
        r.oninput=()=>document.title='AI Test correction '+r.value;
        p.onfocus=()=>document.title='AI Test private';
        p.oninput=()=>document.title='AI Test password '+(p.value==='dianji'?'ok':'editing');
        </script>""")
        log = stack.enter_context((root/"chrome.log").open("wb"))
        flags = (["--ozone-platform=wayland", "--enable-wayland-ime",
                  "--wayland-text-input-version=3"] if wayland else ["--ozone-platform=x11", "--gtk-version=3"])
        browser = stack.enter_context(process(
            "unshare", "--user", "--map-current-user", "--net", "google-chrome-stable",
            "--user-data-dir="+str(root/"browser"), "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-sync", "--disable-gpu", "--disable-extensions",
            "--password-store=basic", *flags, "--app="+page.as_uri(),
            env=env, stderr=log, stdout=log))
        from frontend.test_wayland import focused_title
        def title():
            return focused_title(root, env) if wayland else x("getwindowname", wid)
        def wait_title(expected):
            end = monotonic()+3
            while monotonic()<end:
                if title() == expected:
                    return
                sleep(.055)
            raise AssertionError((expected, title()))
        end = monotonic()+12
        while monotonic()<end and browser.poll() is None:
            try:
                if not wayland:
                    wid = x("search","--onlyvisible","--name","^AI Test").splitlines()[-1]
                if title().startswith("AI Test"):
                    break
                sleep(.15)
            except (IndexError, sp.CalledProcessError):
                sleep(.2)
        else:
            raise RuntimeError((root/"chrome.log").read_text()[-600:])
        sleep(.6)
        if not wayland:
            x("windowfocus", "--sync", wid)
        x("key", "End")
        sleep(.3)
        assert title().startswith("AI Test") and (wayland or x("getwindowfocus") == wid)
        x("type", "--delay", "95", "shubiao")
        x("key", "space")
        sleep(.3)
        x("type", "--delay", "95", "youjian")
        sleep(.2)
        x("key", "space")
        sleep(.35)
        x("type", "--delay", "95", "shuruaf")
        sleep(.2)
        x("key", "space")
        sleep(.35)
        from frontend.test_retype import editor_check
        editor_check(root, x)
        wait_title("AI Test 我想换一台鼠标右键输入法你好")
        result = title()
        print("normal", result, flush=True)
        # Verify the saved correction in a new, empty field. The original
        # valid spelling stays first, the newly confirmed word is second.
        x("key", "Tab")
        wait_title("AI Test correction")
        x("type", "--delay", "95", "nihai")
        sleep(.12)
        x("key", "2")
        wait_title("AI Test correction 你好")
        count = (root/"timing.log").read_text().count("AI_METRIC ")
        x("key", "Tab")
        wait_title("AI Test private")
        sleep(.15)
        x("type", "--delay", "120", "dianji")
        wait_title("AI Test password ok")
        private = title()
        print("sensitive",private)
        events = [e for e in (root/"timing.log").read_text().splitlines() if e.startswith("AI_METRIC")]
        print("eligible events",len(events))
        assert "password ok" in private and len(events)==count
        assert "我想换一台鼠标右键输入法你好" in result and count > 0


if __name__ == "__main__":
    import sys
    run("--wayland" in sys.argv)
