"""Short-lived GTK window containing synthetic text only. Used by the private probe."""
import os
import sys

if os.environ.get("AI_IME_FIXTURE") != "1":
    raise SystemExit("Use python3 -m context.probe")

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("FcitxG", "1.0")
from gi.repository import GLib, Gtk, FcitxG

GLib.set_prgname("ai-ime-probe")
window = Gtk.Window(title="AI IME · 环境测试")
window.set_default_size(420, 100)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=16)
window.add(box)
label = Gtk.Label(label="盘下这个门面，一个月得交多少钱？")
label.get_accessible().set_name("ai-ime-previous")
entry = Gtk.Entry()
entry.set_text("先算一下右侧不应读取")
entry.set_position(4)
box.add(label)
box.add(entry)
window.connect("destroy", Gtk.main_quit)
window.connect("key-press-event", lambda *_: True)
entry.connect("insert-text", lambda widget, *_: widget.stop_emission_by_name("insert-text"))
window.show_all()
entry.grab_focus()
entry.select_region(4, 4)


# Explicit client for this controlled widget. The GTK IM module may omit surrounding text.
client = FcitxG.Client.new()
client.set_program("ai-ime-probe")
SURROUNDING, PASSWORD = 1 << 6, 1 << 3


def sync(*_):
    if not client.is_valid():
        return
    if not entry.has_focus():
        client.focus_out()
        return
    client.set_capability(SURROUNDING if entry.get_visibility() else (PASSWORD | SURROUNDING))
    client.focus_in()
    if entry.get_visibility():
        client.set_surrounding_text(entry.get_text(), entry.get_position(), entry.get_position())
    else:
        # Test the guard even for clients that supply text in password mode.
        client.set_surrounding_text("synthetic", 9, 9)


client.connect("connected", sync)
entry.connect("notify::has-focus", sync)


def command(*_):
    line = sys.stdin.readline().strip()
    if not line:
        Gtk.main_quit()
        return False
    if line == "next":
        window.set_title("AI IME · 电路测试")
        label.set_text("现在电流超标了，串多少欧合适？")
        entry.set_position(3)
        entry.set_position(4)
    if line == "password":
        entry.set_visibility(False)
        entry.set_position(4)
    sync()
    return True


GLib.io_add_watch(sys.stdin, GLib.IO_IN | GLib.IO_HUP, command)
GLib.timeout_add_seconds(12, lambda: Gtk.main_quit() or False)
Gtk.main()
