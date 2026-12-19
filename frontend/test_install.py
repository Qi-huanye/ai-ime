"""Smoke-test the user install in a disposable HOME without contacting live Fcitx."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

from frontend.package import ROOT


def check():
    with TemporaryDirectory(prefix="ai-ime-install-") as tmp:
        env = dict(HOME=tmp, LANG="C.UTF-8", PATH="/usr/bin:/bin")
        base = Path(tmp)/".local/share/ai-ime"
        exe = Path(tmp)/".local/bin/ai-ime"
        addon = base.parent/"fcitx5/addon/aiime.conf"

        def run(*args):
            return subprocess.check_output(args, env=env, cwd=ROOT, text=True, timeout=30)

        def install(action="install"):
            run(sys.executable, "-m", "frontend.install", action, "--no-refresh")

        install()
        assert not (base/"allow").exists()
        assert "所有应用" in run(exe, "status")
        assert "自动纠错 开" in run(exe, "status")
        assert "纠错组合数 0" in run(exe, "stats")
        run(exe, "correction", "off")
        run(exe, "learning", "off")
        run(exe, "completion", "on")
        run(exe, "topic", "arbitrary-editor", "办公")
        assert (base/"topic.json").is_file()
        run(exe, "topic", "clear")
        run(exe, "backup")
        # Imitate an older managed layout. The old executable and preferences
        # must travel together when switching back to the previous version.
        obsolete = base/"homophones.tsv"
        obsolete.write_text("previous version")
        old = base/"allow"
        old.mkdir()
        (old/"previous-editor").touch()
        exe.write_text("#!/bin/sh\necho old-version\n")
        install()
        assert not old.exists() and "所有应用" in run(exe, "status")
        assert not obsolete.exists() and (base/"service/ranking.py").is_file()
        install("rollback")
        assert run(exe).strip() == "old-version" and (old/"previous-editor").exists()
        assert obsolete.read_text() == "previous version"
        install("rollback")
        assert "所有应用" in run(exe, "status") and not old.exists() and not obsolete.exists()
        install()
        assert (base/".legacy-0.2/previous-editor").is_file()
        assert not old.exists() and not obsolete.exists()
        for step in ["install", "rollback", "uninstall", "install"]:
            install(step)
            if step == "uninstall":
                assert not (exe.exists() or addon.exists() or (base/"libaiime.so").exists())
            else:
                status = run(exe, "status")
                assert "所有应用" in status and "个人学习 关" in status and "续写 开" in status
                assert "自动纠错 关" in status and not old.exists()
                run(exe, "restore")
        run(exe, "reset")
        install("uninstall")
        print("Install, migrate, rollback, reinstall and preferences OK")


if __name__ == "__main__":
    check()
