"""Private Wayland idle listener. Only its short-lived child imports torch."""
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from personalization import adaptive
from service.features import fallback_model, ranking_model
from train.automatic import fingerprint


def resources():
    # A laptop must be plugged in. Permit desktops without battery devices.
    try:
        devices = list(Path("/sys/class/power_supply").iterdir())
        if any((p/"type").read_text().strip() == "Battery" for p in devices):
            if not any((p/"online").is_file() and (p/"online").read_text().strip() == "1"
                       and (p/"type").read_text().strip() in ("Mains", "USB_PD", "USB")
                       for p in devices):
                return False
        available = next(int(s.split()[1]) for s in Path("/proc/meminfo").read_text().splitlines()
                         if s.startswith("MemAvailable:"))
        return available > 2*1024*1024 and os.getloadavg()[0] < max(2, len(os.sched_getaffinity(0))*.7)
    except (OSError, ValueError, StopIteration):
        return False


def due(root):
    if not adaptive.enabled(root):
        return False
    last = adaptive.read(root/"personal/result.json")
    if time.time() - last.get("time", 0) < 86400:
        return False
    _, train, test = adaptive.samples(root)
    return adaptive.ready(train, test) and fingerprint(train, test) != last.get("dataset")


def commit(root, tmp):
    folder = root/"personal"
    result = adaptive.read(tmp/"report.json")
    if not result or not adaptive.enabled(root):
        return False
    parent = ranking_model(root)
    _, train, test = adaptive.samples(root)
    if (not adaptive.ready(train, test) or result["parent"] != parent.name
            or result["dataset"] != fingerprint(train, test)):
        return False
    if result["accepted"]:
        path = folder/"active.json"
        state = adaptive.read(path)
        name = adaptive.SLOTS[int(parent.name == adaptive.SLOTS[0])]
        current = dict(name=name, sha256=result["sha256"])
        os.replace(tmp/"candidate.safetensors", folder/name)
        if not adaptive.checked(folder, current):
            raise ValueError("invalid candidate")
        previous = next((rec for rec in (state.get("current"), state.get("previous"))
                         if adaptive.checked(folder, rec) == parent), None)
        adaptive.write(path, dict(base=fallback_model(root).name, current=current, previous=previous))
    adaptive.write(folder/"result.json", dict(result, time=int(time.time())))
    return result["accepted"]


def interrupted(stream, timeout):
    # EOF (compositor exit) also cancels the round.
    return bool(select.select([stream], [], [], timeout)[0])


def attempt(stream):
    folder = ROOT/"personal"
    if not due(ROOT) or not resources():
        return
    python = adaptive.read(folder/"trainer.json")["python"]
    with TemporaryDirectory(prefix=".fit-", dir=folder) as tmp:
        with subprocess.Popen([python, "-I", ROOT/"train/automatic.py", tmp], start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            start = time.monotonic()
            while proc.poll() is None:
                if (interrupted(stream, .5) or not adaptive.enabled(ROOT)
                        or time.monotonic()-start > 180 or not resources()):
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    return
            if proc.returncode:
                print("Local fit failed. Retained previous model.", flush=True)
                return
        if interrupted(stream, 0) or not resources():
            return
        with adaptive.lock(folder):
            if not commit(ROOT, Path(tmp)):
                return
            cli = Path.home()/".local/bin/ai-ime"
            try:
                subprocess.run([cli, "tuning", "reload"], timeout=10, check=True)
            except (OSError, subprocess.SubprocessError):
                adaptive.rollback(folder)
                subprocess.run([cli, "tuning", "reload"], timeout=10, check=True)


def main():
    os.umask(0o077)
    with subprocess.Popen([ROOT/"idle-watch"], stdout=subprocess.PIPE, bufsize=0) as watcher:
        idle = False
        try:
            while True:
                if interrupted(watcher.stdout, 900 if idle else None):
                    event = watcher.stdout.read(1)
                    if not event:
                        return 1
                    idle = event == b"I"
                if idle:
                    attempt(watcher.stdout)
        finally:
            if watcher.poll() is None:
                watcher.terminate()


if __name__ == "__main__":
    sys.exit(main())
