"""Opt-in setup. The base install and typing worker do not require PyTorch or systemd."""
import os
from pathlib import Path
import subprocess

from frontend.install import base, command, copy
from personalization import adaptive

UNIT = Path.home()/".config/systemd/user/ai-ime-tune.service"
BODY = """# Managed by ai-ime
[Unit]
Description=AI IME local idle training
PartOf=graphical-session.target
After=graphical-session-pre.target
ConditionPathExists=%h/.local/share/ai-ime/train/schedule.py

[Service]
ExecStart=/usr/bin/python3 -I %h/.local/share/ai-ime/train/schedule.py
Nice=15
CPUQuota=150%
MemoryMax=1500M
UMask=0077
LimitCORE=0
NoNewPrivileges=yes
RestrictAddressFamilies=AF_UNIX
Restart=on-failure
RestartSec=30

[Install]
WantedBy=graphical-session.target
"""


def systemctl(*args):
    subprocess.run(["systemctl", "--user", *args], check=True, timeout=20)


def remove():
    if not UNIT.is_symlink() and UNIT.is_file() and UNIT.read_text() == BODY:
        systemctl("disable", "--now", UNIT.name)
        UNIT.unlink()
        systemctl("daemon-reload")
        (base/"idle-watch").unlink(missing_ok=True)
        for name in ("trainer.json", "tuning"):
            (base/"personal"/name).unlink(missing_ok=True)


def setup():
    os.umask(0o077)
    if not (base/"train/schedule.py").is_file():
        raise RuntimeError("请先执行 make install")
    if UNIT.is_symlink() or (UNIT.exists() and UNIT.read_text() != BODY):
        raise RuntimeError("systemd unit conflict")
    folder = base/"personal"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or (base/"idle-watch").is_symlink():
        raise RuntimeError("unexpected symlink")
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(BODY)
    copy(Path("build/idle-watch"), base/"idle-watch")
    adaptive.write(folder/"trainer.json", {"python": str(Path(".venv/bin/python").absolute())})
    systemctl("daemon-reload")
    systemctl("enable", UNIT.name)
    systemctl("restart", UNIT.name)
    subprocess.run([command, "tuning", "on"], check=True)


if __name__ == "__main__":
    setup()
