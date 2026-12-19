#!/usr/bin/python3 -I
"""User-level controls. These switches apply at the next composition."""
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess as sp
import sys
import tempfile
import time

bundle = Path.home()/".local/share/ai-ime"
sys.path.insert(0, str(bundle))
from personalization.store import Personal, domain, DOMAINS

flags = {"enabled": ("paused", False), "learning": ("learning-off", False),
         "correction": ("correction-off", False),
         "completion": ("completion", True)}


def toggle(name, new=None):
    file, positive = flags[name]
    path = bundle/file
    if new is not None:
        if new == positive:
            path.touch(mode=0o600)
        else:
            path.unlink(missing_ok=True)
    return path.exists() == positive


def recognize():
    region = sp.check_output(["slurp"], text=True, timeout=45).strip()
    if not re.fullmatch(r"-?\d+,-?\d+ \d+x\d+", region):
        raise ValueError("选区无效")
    w, h = map(int, region.split()[1].split("x"))
    if not 0 < w*h <= 4000000:
        raise ValueError("请框选较小区域")
    pixels = sp.check_output(["grim", "-s", "1", "-g", region, "-"], timeout=4)
    return domain(sp.check_output(["tesseract", "stdin", "stdout", "-l", "chi_sim+eng",
                                   "--psm", "6"], input=pixels, timeout=10).decode())


def set_topic(app, category=None):
    path = bundle/"topic.json"
    if not toggle("enabled"):
        raise ValueError("请先开启 AI IME")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}", app):
        raise ValueError("请为临时主题指定有效的 Fcitx5 应用标识")
    if category is None:
        category = recognize()
    if category == "通用":
        path.unlink(missing_ok=True)
        print("无明确主题，已清除提示")
        return
    if category not in DOMAINS:
        raise ValueError("可选主题为 " + "、".join(DOMAINS))
    with tempfile.NamedTemporaryFile(dir=bundle, mode="w", delete=False) as f:
        json.dump(dict(app=app, domain=category, created=time.time()), f)
    os.replace(f.name, path)
    print(app, category, "仅影响该应用，60 秒后失效")


def settings():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk
    win = Gtk.Window(title="AI IME · 输入偏好")
    win.set_border_width(22)
    win.set_default_size(420, -1)
    win.connect("destroy", Gtk.main_quit)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=13)
    win.add(box)
    def label(text):
        return Gtk.Label(label=text, xalign=0)
    for key, caption in [("enabled","智能调整原生候选顺序"), ("correction","把拼音纠错直接排进候选栏"),
                         ("learning","在本机学习个人词库、选词、纠错和退格重打"),
                         ("completion","显示短语续写，按 Tab 接受")]:
        line = Gtk.Box()
        line.pack_start(label(caption), True, True, 0)
        switch = Gtk.Switch(active=toggle(key))
        switch.connect("notify::active", lambda s, prop, name=key: toggle(name, s.get_active()))
        line.add(switch)
        box.add(line)
    box.add(Gtk.Separator())
    box.add(label("适用于所有通过 Fcitx5 使用 Rime 的普通输入框。"))
    box.add(label("支持整句、简拼和混拼。切换输入框即清空临时语境。"))
    box.add(label("密码和标记为敏感的输入框自动停用增强。"))
    buttons = Gtk.Box(spacing=8)
    test = Gtk.Button(label="打开试用文档")
    test.connect("clicked", lambda *_: sp.Popen([sys.argv[0], "demo"]))
    buttons.pack_end(test, False, False, 0)
    box.add(buttons)
    win.show_all()
    Gtk.main()


def session_counts(processes):
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return
    def parent(pid):
        status = Path("/proc", str(pid), "status").read_text()
        return int(re.search(r"^PPid:\s*(\d+)", status, flags=re.M)[1])
    for pid in processes:
        try:
            fcitx = parent(parent(int(pid)))
            path = Path(runtime)/f"ai-ime-{fcitx}.counts"
            if path.is_symlink() or not path.is_file() or path.stat().st_size != 32:
                continue
            total, scored, changed, first = struct.unpack("=4Q", path.read_bytes())
            print(f"本次 Fcitx5 会话  模型按时评分 {scored}/{total} 页"
                  f"  顺序变化 {changed} 页  其中首选变化 {first} 页")
            return
        except (OSError, ValueError, TypeError, struct.error):
            continue


def running_rankers():
    """Match only this account's installed page scorer, never a replay or test."""
    processes = sp.run(["pgrep", "-u", str(os.getuid()), "-f", "^"+re.escape(str(bundle/"ime-ranker"))+" "],
                       capture_output=True, text=True).stdout.split()
    paths = {str(bundle/"reranker-4M.safetensors"): "base",
             str(bundle/"personal"/"reranker-4M-mixed.safetensors"): "mixed"}
    for p in processes:
        try:
            proc = Path("/proc", p)
            argv = (proc/"cmdline").read_bytes().decode().split("\0")
            if len(argv) == 4 and argv[0] == str(bundle/"ime-ranker") and argv[2] == "--page" and argv[1] in paths:
                yield int(p), paths[argv[1]]
        except (OSError, UnicodeError):
            continue


def change_model(name):
    import signal
    from service.features import mixed_model
    if name == "mixed" and not mixed_model(bundle):
        sys.exit("混合模型未安装或校验失败，保留当前选择。")
    flag = bundle/"personal"/"use-mixed"
    if flag.is_symlink() or flag.parent.is_symlink():
        sys.exit("模型选项路径无效。")
    if name == "mixed":
        flag.touch(mode=0o600)
    else:
        flag.unlink(missing_ok=True)
    # Closing the scorer's socket lets the worker exit cleanly. Fcitx
    # reconnects in place, retaining its session and untouched Rime state.
    switched = False
    for pid, current in running_rankers():
        if current == name:
            continue
        try:
            fd = os.pidfd_open(pid)
            try:
                if (pid, current) in running_rankers():
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
                    switched = True
            finally:
                os.close(fd)
        except ProcessLookupError:
            pass
    if switched:
        end = time.monotonic()+5
        while time.monotonic() < end:
            time.sleep(.1)
            if any(model == name for _, model in running_rankers()):
                break
        else:
            sys.exit("模型选择已保存，本次会话未确认重载。")
    main(["status"])


def main(args):
    os.umask(0o077)
    match args:
        case [] | ["status"]:
            rankers = list(running_rankers())
            processes = [pid for pid, _ in rankers]
            print("AI IME", "已暂停" if not toggle("enabled") else "运行中" if processes else "未加载")
            print("自动纠错", "开" if toggle("correction") else "关", "  个人学习", "开" if toggle("learning") else "关", "  续写", "开" if toggle("completion") else "关")
            print("适用范围  所有应用的普通输入框（Fcitx5 + Rime）")
            if rankers:
                print("当前模型", "混合 4M" if rankers[0][1] == "mixed" else "原版 4M")
            session_counts(processes)
        case ["model", "base" | "mixed" as name]:
            change_model(name)
        case ["on" | "off" as state]:
            toggle("enabled", state == "on")
        case ["completion" | "learning" | "correction" as key, "on" | "off" as state]:
            toggle(key, state == "on")
        case ["topic", "clear"]:
            (bundle/"topic.json").unlink(missing_ok=True)
        case ["topic", name, category]:
            set_topic(name, category)
        case ["ocr", name]:
            set_topic(name)
        case ["stats", typed]:
            personal = Personal(bundle/"personal")
            pairs = personal.repair_details(typed) if 4 <= len(typed) <= 24 else []
            choices = personal.preferred_words(typed)
            terms = personal.term_details(typed)
            if not pairs and not choices and not terms:
                print("此拼音还没有本机纠错或选词记录")
            for code, word, state in pairs:
                print(typed, "→", code, "→", word, " ", state)
            for word in choices:
                print(typed, "→", word, "  同拼音偏好")
            for word in terms:
                if word not in choices:
                    print(typed, "→", word, "  个人词库")
        case ["stats" | "backup" | "restore" | "rollback" | "reset"] | ["forget", _]:
            personal = Personal(bundle/"personal")
            print("已学习的词与场景组合数", personal.manage(*args), "  纠错组合数", personal.repair_count(),
                  "  个人词库条数", personal.term_count())
            if args == ["stats"]:
                totals = personal.repair_totals()
                names = {"missing":"漏键", "extra":"多键", "neighbor":"邻键", "transpose":"换位"}
                print("  ".join(f"{name} {totals.get(kind, 0)}" for kind,name in names.items()))
        case ["settings"]:
            settings()
        case ["demo"]:
            if not toggle("enabled"):
                sys.exit("请先执行 ai-ime on 开启 AI IME")
            directory = Path.home()/".cache/ai-ime"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", prefix="AI-IME-", suffix=".txt", dir=directory,
                                             delete=False, encoding="utf-8") as f:
                f.write("我想换一台")
            os.environ.update(GTK_IM_MODULE="fcitx", GDK_BACKEND="x11")
            os.execl("/usr/bin/mousepad", "mousepad", "--disable-server", "--line=1", "--column=5", f.name)
        case _:
            sys.exit("ai-ime status|model base/mixed|settings|demo|on|off|learning on/off|correction on/off|completion on/off|"
                     "topic APP 主题|topic clear|ocr APP|stats [拼音]|backup|restore|rollback|forget 词|reset")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (ValueError, OSError, sqlite3.Error, sp.SubprocessError) as error:
        sys.exit(str(error))
