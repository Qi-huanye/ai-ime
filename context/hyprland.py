"""Minimal Hyprland adapter. Retain window identity and approved topic tags only."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import subprocess


@dataclass(frozen=True)
class Window:
    address: str
    app: str
    pid: int
    topic: str


def identify(data, app, pid, topics):
    if (not app or not pid or not isinstance(data, dict) or not data.get("address")
            or data.get("pid") != pid or data.get("class") != app):
        return None
    title = data.get("title", "")
    if not isinstance(title, str) or any(t in title.casefold() for t in
                                          ("incognito", "private browsing", "隐私窗口", "无痕")):
        return None
    return Window(data["address"], app, pid, topics.get(title, ""))


def active(app, pid, topics):
    try:
        data = subprocess.check_output(["hyprctl", "-j", "activewindow"], timeout=.5,
                                       stderr=subprocess.DEVNULL)
        return identify(json.loads(data), app, pid, topics)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class Events:
    """Use fileno() in an event loop. Never retain payloads such as raw titles."""
    def __init__(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.partial = False
        try:
            path = Path(os.environ["XDG_RUNTIME_DIR"])/"hypr"/os.environ["HYPRLAND_INSTANCE_SIGNATURE"]
            self.sock.settimeout(.5)
            self.sock.connect(str(path/".socket2.sock"))
            self.sock.setblocking(False)
        except (KeyError, OSError):
            self.sock.close()

    def fileno(self):
        return self.sock.fileno()

    def drain(self):
        if self.fileno() < 0:
            return {"disconnected"}
        changes = set()
        for _ in range(32):
            try:
                data = self.sock.recv(8192)
            except BlockingIOError:
                break
            except OSError:
                data = b""
            if not data:
                self.sock.close()
                return {"disconnected"}
            lines = data.split(b"\n")
            if self.partial:
                lines = lines[1:]
            self.partial = not data.endswith(b"\n")
            if self.partial:
                changes.add("fragment")
                lines = lines[:-1]
            for line in lines:
                kind = line.partition(b">>")[0]
                if kind in (b"activewindow", b"activewindowv2", b"windowtitle", b"windowtitlev2",
                            b"closewindow", b"workspace", b"focusedmon"):
                    changes.add(kind.decode())
        else:
            changes.add("overflow")
        return changes

    def close(self):
        self.sock.close()
