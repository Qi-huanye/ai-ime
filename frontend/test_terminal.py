"""Run a read-only test prompt instead of a shell in Ghostty under Xvfb."""
from frontend.test_apps import lab, sleep, monotonic, process, sp


def main():
    with lab(metrics=True) as args:
        root, env, x, stack = args
        target = root/"result"
        prompt = root/"prompt.py"
        prompt.write_text('from pathlib import Path\nfrom time import sleep\n'
                          'word = input("我想换一台")\n'
                          'Path(__file__).with_name("result").write_text(word)\nsleep(2)\n')
        log = stack.enter_context((root/"terminal.log").open("wb"))
        child = stack.enter_context(process(
            "ghostty", "--config-default-files=false", "--gtk-single-instance=false",
            "--title=AI-Terminal-Lab", "-e", "/usr/bin/python3", str(prompt), cwd=root,
            env=dict(env, LIBGL_ALWAYS_SOFTWARE="1", GSK_RENDERER="gl"), stdout=log,stderr=log))
        end = monotonic()+10
        while monotonic()<end and child.poll() is None:
            try:
                wid = x("search","--onlyvisible","--name","AI-Terminal-Lab").splitlines()[-1]
                break
            except (sp.CalledProcessError, IndexError):
                sleep(.2)
        else:
            raise RuntimeError((root/"terminal.log").read_text()[-550:])
        x("windowfocus", "--sync",wid)
        sleep(.8)
        assert x("getwindowfocus") == wid
        x("type","--delay","95","shubiao")
        x("key","space")
        sleep(.3)
        x("type","--delay","95","youjian")
        x("key","space")
        sleep(.25)
        x("type","--delay","95","xueix")
        x("key","space")
        sleep(.3)
        x("key","Return")
        sleep(.6)
        result = target.read_text().strip()
        print("terminal",result)
        assert result == "鼠标右键学习"
        assert "AI_METRIC" in (root/"timing.log").read_text()


if __name__ == "__main__":
    main()
