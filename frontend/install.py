"""Install only AI IME files under the current account. Never edit Fcitx profiles."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory, NamedTemporaryFile

from eval.models import ROOT, check
from frontend.package import bundle, FILES, SOURCES, BUILD

home = Path.home()
share = home/".local/share"
base = share/"ai-ime"
addon = share/"fcitx5/addon/aiime.conf"
command = home/".local/bin/ai-ime"
launcher = share/"applications/ai-ime.desktop"
previous = base/".previous"
entries = {"aiime.conf": addon, "control.py": command, "ai-ime.desktop": launcher}
targets = {**{name: base/name for name in (*FILES, *SOURCES, "ime-replay")}, **entries}
# Keep the 0.3 spelling index only inside its rollback snapshot.
targets["homophones.tsv"] = base/"homophones.tsv"
marker = base/".managed"
legacy = "c9709257d19c535cfec57acdf8b9f260b0a1b5073a9d751888723e45597d3241"


def copy(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        shutil.copy2(src, temp)
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def prepare(path):
    check(BUILD/"reranker-4M.safetensors", "4M")
    bundle(path)
    shutil.copyfile(ROOT/"frontend/control.py", path/"control.py")
    (path/"control.py").chmod(0o700)
    (path/"aiime.conf").write_text((ROOT/"frontend/aiime.conf").read_text().replace(
        "Library=libaiime", f"Library={base}/libaiime"))
    desktop = path/"ai-ime.desktop"
    desktop.write_text(f"""[Desktop Entry]
Type=Application
Name=AI IME 输入偏好
Comment=所有应用的本地选词、拼音纠错、个人学习与短语续写
Icon=preferences-desktop-keyboard
Exec="{command}" settings
Terminal=false
Categories=Settings;
Actions=Demo;

[Desktop Action Demo]
Name=打开试用文档
Exec="{command}" demo
""")
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", desktop], check=True)


def apply(source):
    for name, dest in targets.items():
        if (source/name).is_file():
            copy(source/name, dest)
        else:
            dest.unlink(missing_ok=True)


def install(action="install", refresh=True):
    if os.getuid() == 0 or Path(os.environ.get("XDG_DATA_HOME") or share) != share:
        raise RuntimeError("requires a regular account with the default XDG data directory")
    os.umask(0o077)
    if base.is_symlink() or previous.is_symlink() or any(p.is_symlink() for p in targets.values()):
        raise RuntimeError("unexpected symbolic link")
    existing = marker.is_file()
    if not existing and (base/"libaiime.so").is_file():
        existing = (sha256((base/"libaiime.so").read_bytes()).hexdigest() == legacy
                    and addon.is_file() and f"Library={base}/libaiime" in addon.read_text()
                    and command.is_file() and launcher.is_file())
    if not existing and (action != "install" or any(p.exists() for p in targets.values())):
        raise RuntimeError("unknown installation or destination conflict")
    if not existing and base.exists() and any(p.name not in
            {"personal", "paused", "completion", "learning-off", "correction-off", "allow", ".legacy-0.2"} for p in base.iterdir()):
        raise RuntimeError("unmanaged destination")
    if previous.exists() and not (previous/".saved").is_file():
        raise RuntimeError("unmanaged backup directory")
    if action == "rollback" and not (previous/"libaiime.so").is_file():
        raise RuntimeError("no installed version to restore")
    if action == "uninstall" or (action == "rollback" and not (previous/"train/schedule.py").exists()):
        from train.setup import remove
        remove()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=base) as td:
        temp = Path(td)
        new = temp/"new"
        old = temp/"old"
        old.mkdir()
        if action == "install":
            prepare(new)
        elif action == "rollback":
            new = previous
        else:
            new.mkdir()
        for name, dest in targets.items():
            if dest.is_file():
                copy(dest, old/name)
        (old/".saved").touch()
        try:
            apply(new)
            # Only 0.2 used a directory of granted application IDs. Move it
            # with the saved program for rollback, never consult it at run time.
            legacy_list = base/"allow"
            if action == "rollback" and (new/"allow").is_dir():
                if os.path.lexists(legacy_list):
                    raise RuntimeError("conflicting legacy preference backup")
                os.replace(new/"allow", legacy_list)
            elif action != "uninstall" and legacy_list.is_dir() and not legacy_list.is_symlink():
                if existing:
                    os.replace(legacy_list, old/"allow")
                elif not (base/".legacy-0.2").exists():
                    os.replace(legacy_list, base/".legacy-0.2")
            # Rotating the 0.2 rollback snapshot must not discard its
            # retired user preferences. Never consult this archive for activation.
            retired = previous/"allow"
            archive = base/".legacy-0.2"
            if (action == "install" and retired.is_dir() and not retired.is_symlink()
                    and not os.path.lexists(archive)):
                os.replace(retired, archive)
        except BaseException:
            apply(old)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        if action == "uninstall":
            (base/"topic.json").unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
            for d in ("service", "eval", "personalization", "train/dialogue", "train"):
                folder = base/d
                if (folder/"__pycache__").is_dir():
                    shutil.rmtree(folder/"__pycache__")
                if folder.exists() and not any(folder.iterdir()):
                    folder.rmdir()
        else:
            if existing:
                os.replace(old, previous)
            marker.touch(mode=0o600)
    print(action, base)
    if refresh:
        subprocess.run(["busctl", "--user", "call", "org.fcitx.Fcitx5", "/controller",
                        "org.fcitx.Fcitx.Controller1", "Restart" if existing else "Refresh"],
                       check=True, timeout=12)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=["install", "rollback", "uninstall"], default="install")
    parser.add_argument("--no-refresh", action="store_true")
    args = parser.parse_args()
    install(args.action, not args.no_refresh)
