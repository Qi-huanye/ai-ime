"""Run desktop adapters on one synthetic GTK process in private D-Bus sessions."""
from contextlib import contextmanager, ExitStack
import json
import os
import select
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from context.hyprland import Events, active
from context.session import Grant, Scope, Session
from eval.models import DEFAULT, DIALOGUE
from eval.pool import freeze
from eval.rank import Ranker

APP = "ai-ime-probe"
TOPICS = {"AI IME · 环境测试": "门面", "AI IME · 电路测试": "电路"}
ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def process(*args, **kwargs):
    child = subprocess.Popen(args, **kwargs)
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream:
                stream.close()


@contextmanager
def desktop():
    with TemporaryDirectory(prefix="ai-ime-session-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        addon = root/"fcitx5/addon"
        addon.mkdir(parents=True)
        (addon/"aiimecontext.conf").write_bytes((ROOT/"context/aiimecontext.conf").read_bytes())
        wayland = Path(os.environ["XDG_RUNTIME_DIR"])/os.environ["WAYLAND_DISPLAY"]
        env = dict(PATH="/usr/bin:/bin", HOME=tmp, XDG_RUNTIME_DIR=tmp, LANG="C.UTF-8",
                   GIO_USE_VFS="local", GSETTINGS_BACKEND="memory", AI_IME_FIXTURE="1")
        for name, config in (("DBUS_SESSION_BUS_ADDRESS", "--session"),
                             ("AT_SPI_BUS_ADDRESS", "--config-file=/usr/share/defaults/at-spi2/accessibility.conf")):
            env[name] = f"unix:path={tmp}/{name}"
            bus = stack.enter_context(process("dbus-daemon", config, "--nofork", "--print-address=1",
                                              f"--address=unix:path={tmp}/{name}", env=env,
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))
            env[name] = bus.stdout.readline().decode().strip()
            if not env[name].startswith(f"unix:path={tmp}/"):
                raise RuntimeError("private bus unavailable")
        rx, tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        stack.enter_context(rx)
        stack.enter_context(tx)
        fc = dict(env, FCITX_DATA_HOME=tmp, FCITX_DATA_DIRS=f"{tmp}/fcitx5:/usr/share/fcitx5",
                  FCITX_ADDON_DIRS=f"{ROOT}/build/context:/usr/lib/fcitx5",
                  AI_IME_CONTEXT_FD=str(tx.fileno()), AI_IME_CONTEXT_APP=APP)
        stack.enter_context(process("fcitx5", "-D", "-k", "--verbose=default=1", "--disable=all",
                                    "--enable=keyboard,dbus,dbusfrontend,aiimecontext",
                                    env=fc, stderr=subprocess.DEVNULL, pass_fds=[tx.fileno()]))
        tx.close()
        rx.settimeout(3)
        if rx.recv(256) != b"ready":
            raise RuntimeError("private Fcitx5 observer unavailable")
        gtk = dict(env, WAYLAND_DISPLAY=str(wayland), GDK_BACKEND="wayland", GTK_IM_MODULE="gtk-im-context-simple",
                   NO_AT_BRIDGE="0")
        window = stack.enter_context(process(sys.executable, "-m", "context.fixture", env=gtk,
                                            cwd=ROOT, stdin=subprocess.PIPE))
        yield window, rx, env


def label_text(pid, env):
    try:
        return subprocess.check_output([sys.executable, "-m", "context.accessibility", str(pid),
                                        "ai-ime-previous"], cwd=ROOT, env=env, timeout=1,
                                       stderr=subprocess.DEVNULL).decode()
    except (subprocess.SubprocessError, OSError, UnicodeError):
        return ""


def receive(rx, expected):
    end = monotonic() + 2
    while monotonic() < end:
        rx.settimeout(max(.01, end - monotonic()))
        msg = rx.recv(256)
        if msg == b"clear":
            continue
        if msg != expected:
            raise RuntimeError("unexpected input state, discarded")
        return msg.removeprefix(b"text:").decode()
    raise RuntimeError("input context unavailable")


def check_window(events, app, topic):
    deadline = monotonic() + 1
    changed = set()
    while monotonic() < deadline:
        changed.update(events.drain())
        window = active(APP, app.pid, TOPICS)
        if window and window.topic == topic and changed and not events.drain():
            return window, changed
        sleep(.025)
    raise RuntimeError("expected test window or Hyprland events missing")


def probe():
    menu = freeze(["dianzu"], practice=False)["menus"]["empty"]["dianzu"]
    grant = Grant(APP, surrounding=True, messages=True, topics=True)
    session = Session()
    with ExitStack() as stack:
        models = {"4M": stack.enter_context(Ranker(DEFAULT, "4M"))}
        if DIALOGUE.exists():
            models["dialogue"] = stack.enter_context(Ranker(DIALOGUE, "dialogue"))
        if any(w.error for w in models.values()):
            raise RuntimeError("scorer unavailable")
        events = Events()
        stack.callback(events.close)
        if events.fileno() < 0:
            raise RuntimeError("Hyprland event socket unavailable")
        app, rx, env = stack.enter_context(desktop())
        checks = []
        for i, (topic, previous, expected) in enumerate((
                ("门面", "盘下这个门面，一个月得交多少钱？", "店租"),
                ("电路", "现在电流超标了，串多少欧合适？", "电阻"))):
            if i:
                app.stdin.write(b"next\n")
                app.stdin.flush()
            current = receive(rx, "text:先算一下".encode())
            window, changes = check_window(events, app, topic)
            session.clear()
            scope = Scope(APP, window.address, "entry", topic)
            ticket = session.begin(scope, grant, current, sensitive=False)

            def unchanged():
                return (app.poll() is None and not events.drain()
                        and not select.select([rx], [], [], 0)[0]
                        and active(APP, app.pid, TOPICS) == window)

            if not unchanged():
                session.clear()
                raise RuntimeError("test window lost focus")
            session.collect(ticket, message=lambda: label_text(app.pid, env), topic=lambda: window.topic)
            if session.previous != previous:
                raise RuntimeError("missing or stale accessible message")
            answers = {}
            for name, worker in models.items():
                result = session.rank(ticket, worker, menu, unchanged=unchanged, measure=True)
                if result["reason"] not in ("ok", "timeout"):
                    raise RuntimeError("input, window or worker changed during inference")
                answers[name] = dict(correct=menu[result["winner"]]["text"] == expected,
                                     proposal_correct=menu[result["proposal"]]["text"] == expected,
                                     ms=round(result["elapsed_ms"], 3), status=result["reason"])
            checks.append(dict(events=sorted(changes), prefix_ok=True, message_ok=True, results=answers))
        app.stdin.write(b"password\n")
        app.stdin.flush()
        receive(rx, b"blocked")
        session.clear()
        if session.prefix(ticket) is not None:
            raise RuntimeError("stale context on sensitive field")
        return dict(checks=checks, password_blocked=True)


if __name__ == "__main__":
    from datetime import datetime
    result = probe()
    path = ROOT/"reports"/datetime.now().strftime("context-probe-%Y%m%d-%H%M%S-%f")
    path.mkdir(parents=True)
    summary = json.dumps(result, ensure_ascii=False, indent=2)
    (path/"results.json").write_text(summary+"\n")
    print(summary, path)
