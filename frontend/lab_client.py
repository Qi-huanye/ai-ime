"""A test client for a disposable bus. Never operate on the session bus."""
from pathlib import Path
import os
from time import monotonic, sleep

PREEDIT, SURROUNDING, CLIENT_UI = 2, 1 << 6, 1 << 39
ESC, LEFT, BACKSPACE = 0xff1b, 0xff51, 0xff08
UP, DOWN, PAGE_UP, PAGE_DOWN, TAB = 0xff52, 0xff54, 0xff55, 0xff56, 0xff09


class LabClient:
    def __init__(self, root, name="", panel=True):
        if (os.environ.get("DBUS_SESSION_BUS_ADDRESS") != "unix:path="+str(root/"DBUS_SESSION_BUS_ADDRESS")
                or os.environ.get("HOME") != str(root) or not (root/"timing.log").is_file()):
            raise RuntimeError("test client must run in the private lab")
        from gi.repository import GLib, Gio
        self.glib, self.gio = GLib, Gio
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.service = "org.fcitx.Fcitx5"
        self.interface = "org.fcitx.Fcitx.InputContext1"
        self.commits, self.panels = [], []
        self.root = Path(root)
        self.bundle = root/".local/share/ai-ime"
        options = [("program", name)] if name else []
        self.path, _ = self.bus.call_sync(
            self.service, "/org/freedesktop/portal/inputmethod", "org.fcitx.Fcitx.InputMethod1",
            "CreateInputContext", GLib.Variant("(a(ss))", (options,)), None,
            Gio.DBusCallFlags.NONE, 2500, None).unpack()
        self.bus.signal_subscribe(self.service, self.interface, "CommitString", self.path, None,
                                  Gio.DBusSignalFlags.NONE,
                                  lambda *args: self.commits.append(args[5].unpack()[0]))
        if panel:
            self.bus.signal_subscribe(self.service, self.interface, "UpdateClientSideUI", self.path,
                                      None, Gio.DBusSignalFlags.NONE,
                                      lambda *args: self.panels.append(args[5].unpack()))
        self.flags = PREEDIT | SURROUNDING | CLIENT_UI if panel else PREEDIT

    def call(self, method, signature="", *args):
        params = self.glib.Variant("("+signature+")", args) if args else None
        return self.bus.call_sync(self.service, self.path, self.interface, method, params, None,
                                  self.gio.DBusCallFlags.NONE, 2500, None)

    def wait(self, delay=.04):
        end = monotonic()+delay
        while True:
            while self.glib.MainContext.default().iteration(False):
                pass
            left = end - monotonic()
            if left <= 0:
                return
            sleep(min(.002, left))

    def activate(self):
        self.call("SetSupportedCapability", "t", (1 << 41)-1)
        self.call("SetCapability", "t", self.flags)
        self.call("FocusIn")
        self.wait()

    def anchor(self, prefix):
        self.call("SetSurroundingText", "suu", prefix, len(prefix), len(prefix))
        self.wait(.008)

    def key_event(self, key, release, state=0):
        sym = ord(key) if isinstance(key, str) else key
        self.call("ProcessKeyEvent", "uuubu", sym, 0, state, release, 0)

    def press(self, key, state=0, delay=.032):
        self.key_event(key, False, state)
        self.key_event(key, True, state)
        self.wait(delay)

    def type_code(self, code, delay=.032):
        for char in code:
            self.press(char, delay=delay)

    def visible(self):
        panel = self.panels[-1]
        assert panel[4] and not panel[3], panel  # no auxiliary suggestion
        assert [label.strip() for label, word in panel[4]] == [
            str((i+1) % 10) for i in range(len(panel[4]))]
        return [word for label, word in panel[4]], panel[5]

    def close(self):
        self.call("FocusOut")
        self.call("DestroyIC")
