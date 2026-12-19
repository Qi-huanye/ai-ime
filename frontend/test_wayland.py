"""Native Wayland GTK input through a nested compositor on our private Xvfb.

Only the parent Xvfb accepts test keystrokes. Both buses and all display
sockets are private, and Sway only uses its X11 backend (no seat devices).
"""
from pathlib import Path
import shutil
import subprocess as sp
from time import monotonic, sleep

from context.probe import ROOT, process


def nested(root, env, x, stack):
    config = root/"sway.conf"
    config.write_text("xwayland disable\nfocus_follows_mouse no\n")
    compositor_env = dict(env, WLR_BACKENDS="x11", WLR_RENDERER="pixman", WLR_X11_OUTPUTS="1")
    sway = shutil.which("sway")
    if not sway:
        sway = str(ROOT/"build/sway/usr/bin/sway")
        compositor_env["LD_LIBRARY_PATH"] = str(ROOT/"build/sway/usr/lib")
    log = stack.enter_context((root/"sway.log").open("wb"))
    server = stack.enter_context(process(sway, "-c", str(config), env=compositor_env, cwd=root,
                                         stdout=log, stderr=log))
    end = monotonic()+5
    while monotonic() < end and server.poll() is None:
        sockets = [p for p in root.glob("wayland-*") if p.is_socket()]
        try:
            wid = x("search", "--onlyvisible", "--class", ".*").splitlines()[-1]
            if len(sockets)==1:
                x("windowfocus", "--sync", wid)
                break
        except (sp.CalledProcessError, IndexError):
            pass
        sleep(.1)
    else:
        raise RuntimeError((root/"sway.log").read_text()[-750:])
    assert Path(env["XDG_RUNTIME_DIR"]) == root
    native = dict(env, WAYLAND_DISPLAY=sockets[0].name, GDK_BACKEND="wayland",
                  GTK_IM_MODULE="wayland", XDG_SESSION_TYPE="wayland", XDG_CURRENT_DESKTOP="sway")
    native.pop("DISPLAY")
    return native


def run():
    from frontend.test_apps import lab, saved
    with lab(metrics=True, wayland=True) as (root, env, x, stack):
        doc = root/"test.txt"
        doc.write_text("我想换一台")
        editor = stack.enter_context(process("mousepad", "--disable-server", str(doc),
                                             env=env, cwd=root))
        sleep(1)
        assert editor.poll() is None
        x("key","ctrl+End")
        sleep(.3)
        x("type","--delay","100","dianji")
        x("key","space")
        sleep(.35)
        x("type","--delay","95","shuruaf")
        x("key","space")
        sleep(.35)
        from frontend.test_retype import editor_check
        editor_check(root, x, tail=True)
        x("key","ctrl+s")
        sleep(.4)
        result = saved(doc)
        metrics = (root/"timing.log").read_text()
        print("Wayland",repr(result), "eligible",metrics.count("AI_METRIC "))
        if result != "我想换一台电机输入法你好":
            print(metrics[-1800:])
            print((root/"sway.log").read_text()[-500:])
        assert result == "我想换一台电机输入法你好" and "AI_METRIC " in metrics


def focused_title(root, env):
    """Inspect only the test compositor under this temporary directory."""
    import json
    sock, = [p for p in root.glob("sway-ipc.*.sock") if p.is_socket()]
    msg = shutil.which("swaymsg") or ROOT/"build/sway/usr/bin/swaymsg"
    tree = json.loads(sp.check_output([msg, "-s", str(sock), "-t", "get_tree", "-r"],
                                        env=env, timeout=2))
    nodes = [tree]
    while nodes:
        node = nodes.pop()
        if node.get("focused"):
            return node.get("name", "") or ""
        nodes.extend(node.get("nodes", []))
        nodes.extend(node.get("floating_nodes", []))
    return ""


if __name__ == "__main__":
    run()
