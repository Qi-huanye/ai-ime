"""Exercise real Fcitx hot reload with private slots and a disposable profile."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frontend.test_apps import lab
from personalization import adaptive
from service.features import fallback_model


def choice(home):
    from frontend.lab_client import LabClient
    c = LabClient(home)
    c.activate()
    c.anchor("我想换一台")
    c.type_code("dianji")
    words, _ = c.visible()
    assert set(words[:2]) == {"电机","点击"}, words
    c.press("2")
    assert c.commits == [words[1]]
    c.anchor("我想换一台"+words[1])
    c.wait(1.15)
    c.close()


def run():
    with lab(metrics=True, client_ui=True) as (home, env, _, _):
        root = home/".local/share/ai-ime"
        folder = root/"personal"
        folder.mkdir(mode=0o700, exist_ok=True)
        cli = Path(__file__).with_name("control.py")

        def command(*args):
            return subprocess.check_output(["/usr/bin/python3", "-I", cli, *args], env=env, text=True, timeout=10)

        original = command("status")
        assert "运行中" in original, original
        subprocess.run([sys.executable, "-I", Path(__file__).resolve(), home], env=env,
                       check=True, timeout=10)
        assert adaptive.samples(root) == (1, [], [])
        print("Verified native pick learned one context, no single-pick training")
        base = fallback_model(root)
        label = "混合 4M" if "mixed" in base.name else "原版 4M"
        model = folder/adaptive.SLOTS[0]
        shutil.copy2(base, model)
        adaptive.write(folder/"active.json", dict(base=base.name,
                       current=dict(name=model.name, sha256=sha256(model.read_bytes()).hexdigest())))
        (folder/"tuning").touch()
        command("tuning", "reload")
        assert "个人 4M" in command("status")
        command("learning", "off")
        assert label in command("status")
        command("learning", "on")
        assert "个人 4M" in command("status")
        assert label in command("tuning", "rollback")
        print("Isolated Fcitx personal model reload, pause, resume and rollback OK")


if __name__ == "__main__":
    run() if len(sys.argv)==1 else choice(Path(sys.argv[1]))
