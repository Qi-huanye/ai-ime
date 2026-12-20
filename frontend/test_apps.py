"""End-to-end synthetic typing on an isolated Xvfb server, never on the host display."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import secrets
import shutil
import subprocess as sp
import sys
import zipfile
from xml.etree import ElementTree
from tempfile import TemporaryDirectory
from time import sleep, time, monotonic

from context.probe import process, ROOT
from eval.sandbox import stage, default_build


@contextmanager
def lab(missing=False, metrics=False, wayland=False, client_ui=False):
    with TemporaryDirectory(prefix="ai-ime-app-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        env = dict(PATH="/usr/bin:/bin", HOME=tmp, XDG_RUNTIME_DIR=tmp, LANG="C.UTF-8",
                   GIO_USE_VFS="local", GSETTINGS_BACKEND="memory", GTK_IM_MODULE="fcitx",
                   GDK_BACKEND="x11", SAL_USE_VCLPLUGIN="gtk3", XAUTHORITY=tmp+"/xauth")
        for name, config in (("DBUS_SESSION_BUS_ADDRESS", "--session"),
                             ("AT_SPI_BUS_ADDRESS", "--config-file=/usr/share/defaults/at-spi2/accessibility.conf")):
            env[name] = f"unix:path={tmp}/{name}"
            bus = stack.enter_context(process("dbus-daemon", config, "--nofork", "--print-address=1",
                                              f"--address={env[name]}", env=env,
                                              stdout=sp.PIPE, stderr=sp.DEVNULL))
            if not bus.stdout.readline().decode().startswith(env[name]):
                raise RuntimeError("private bus unavailable")
        display = f":{secrets.randbelow(20000)+100}"
        auth = root/"xauth"
        auth.touch(mode=0o600)
        sp.run(["xauth", "add", display, ".", secrets.token_hex(16)], env=env, check=True)
        xvfb = shutil.which("Xvfb") or ROOT/"build/xvfb/usr/bin/Xvfb"
        server = stack.enter_context(process(xvfb, display, "-screen", "0", "1200x768x24",
                                         "-nolisten", "tcp", "-auth", str(auth), env=env))
        env["DISPLAY"] = display
        def x(*args):
            if server.poll() is not None or env["DISPLAY"] != display:
                raise RuntimeError("virtual display lost")
            return sp.check_output(["xdotool", *args], env=env, timeout=4, stderr=sp.DEVNULL).decode().strip()
        sleep(.25)
        x("getdisplaygeometry")
        data = root/".local/share/fcitx5"
        config = root/".config/fcitx5"
        (config/"conf").mkdir(parents=True)
        (data/"addon").mkdir(parents=True)
        (config/"profile").write_text("[Groups/0]\nName=Trial\nDefault Layout=us\nDefaultIM=rime\n"
                                      "[Groups/0/Items/0]\nName=rime\n[GroupOrder]\n0=Trial\n")
        (config/"conf/rime.conf").write_text('PreeditMode="Embed preedit text"\n')
        (config/"config").write_text("[Behavior]\nActiveByDefault=True\n")
        rime = data/"rime"
        rime.mkdir()
        shared = Path("/usr/share/rime-data")
        stage(default_build(shared), shared, rime/"build")
        (rime/"user.yaml").write_text(f"var:\n  previously_selected_schema: rime_ice\n  last_build_time: {int(time())}\n")
        version = sp.check_output(["pkg-config", "--modversion", "rime"], text=True).strip()
        (rime/"installation.yaml").write_text(f'distribution_code_name: "fcitx-rime"\ndistribution_version: 5.1.17\nrime_version: {version}\ninstallation_id: trial\n')
        from frontend.package import bundle as stage_bundle
        bundle = root/".local/share/ai-ime"
        stage_bundle(bundle)
        if os.environ.get("AI_IME_TEST_MIXED") == "1":
            # An explicit test run may use the pinned local experimental
            # weights. Never copy preferences, text or a user dictionary.
            from service.features import mixed_model
            weight = mixed_model(Path.home()/".local/share/ai-ime")
            if not weight:
                raise RuntimeError("mixed 4M unavailable")
            target = bundle/"personal"
            target.mkdir(mode=0o700)
            shutil.copy2(weight, target/weight.name)
            (target/"use-mixed").touch(mode=0o600)
        if missing:
            (bundle/"ime-ranker").unlink()
        conf = (ROOT/"frontend/aiime.conf").read_text().replace("Library=libaiime",f"Library={bundle}/libaiime")
        (data/"addon/aiime.conf").write_text(conf)
        client_env = env
        addons = "keyboard,dbus,dbusfrontend,rime,aiime,classicui,"
        if wayland:
            from frontend.test_wayland import nested
            client_env = nested(root, env, x, stack)
            addons += "wayland,waylandim"
        else:
            addons += "xcb"
        fc = client_env.copy()
        if client_ui:
            fc["FCITX_X11_USE_CLIENT_SIDE_UI"]="1"
        log = None
        if metrics:
            fc["AI_IME_LAB_TIMING"] = "1"
            log = stack.enter_context((root/"timing.log").open("wb"))
        daemon = stack.enter_context(process("fcitx5", "-D", "-k", "--disable=all",
                                "--enable="+addons,
                                env=fc, cwd=root, stderr=log))
        sleep(.65)
        if daemon.poll() is not None:
            raise RuntimeError("private Fcitx5 failed")
        yield root, client_env, x, stack


def editor(root, env, x, stack, app, text):
    doc = root/f"{app}-test.txt"
    doc.write_text(text)
    if app == "mousepad":
        cmd = ["mousepad", "--disable-server", str(doc)]
    else:
        office = ["/usr/bin/soffice", "-env:UserInstallation="+(root/"lo").as_uri(),
                  "--norestore", "--nofirststartwizard"]
        sp.run([*office, "--headless", "--convert-to", "odt", str(doc)],
               env=env, cwd=root, timeout=20, check=True)
        doc = doc.with_suffix(".odt")
        cmd = [*office, "--writer", str(doc)]
    child = stack.enter_context(process(*cmd, env=env, cwd=root))
    end = monotonic()+10
    while monotonic()<end and child.poll() is None:
        try:
            wid = x("search", "--onlyvisible", "--name", doc.name).splitlines()[-1]
            x("windowfocus", "--sync", wid)
            sleep(1.6 if app == "writer" else .35)
            if app=="writer":
                x("key","Escape")
                sleep(.3)
                x("windowfocus", "--sync", wid)
            x("key", "ctrl+End")
            sleep(.2)
            return doc, wid
        except (sp.CalledProcessError, IndexError):
            sleep(.15)
    raise RuntimeError(f"{app} failed to open synthetic document")


def saved(doc):
    if doc.suffix == ".txt":
        return doc.read_text().strip()
    with zipfile.ZipFile(doc) as f:
        tree = ElementTree.fromstring(f.read("content.xml"))
        return "".join(tree.find(".//{*}body").itertext()).strip()


def check(app, select="space", paused=False, expected="电机", prefix="我想换一台", late=False, missing=False, code="dianji"):
    with lab(missing) as args:
        root, _, x, _ = args
        if paused:
            (root/".local/share/ai-ime/paused").touch()
        doc, wid = editor(*args, app, prefix)
        if x("getwindowfocus") != wid:
            raise RuntimeError("test editor not focused")
        if late:
            x("type", "--delay", "100", "dianj")
            sleep(2.2)
            x("type", "i")
        else:
            x("type", "--delay", "100", code)
        sleep(.25)
        x("key", select)
        sleep(.25)
        if code == "dianjizhuasu":
            from frontend.test_retype import editor_check
            editor_check(root, x, tail=app == "mousepad")
            expected += "你好"
        x("key", "ctrl+s")
        sleep(.7)
        result = saved(doc)
        print(app, select, "paused" if paused else "late" if late else "missing" if missing else "enabled", repr(result), flush=True)
        if result != prefix + expected:
            raise AssertionError(f"expected {prefix + expected}")


if __name__ == "__main__":
    for app in sys.argv[1:] or ("mousepad", "writer"):
        check(app)
        check(app, code="dianjizhuasu", expected="电机转速")
    if not sys.argv[1:]:
        check("mousepad", select="1", expected="电机")
        check("mousepad", select="2", expected="点击")
        check("mousepad", paused=True, expected="点击")
        check("mousepad", prefix="请用鼠标", expected="点击")
        check("mousepad", late=True, expected="电机")
        check("mousepad", missing=True, expected="点击")
