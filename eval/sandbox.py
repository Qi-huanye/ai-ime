"""Stage only compiled dictionary assets. Never pass the live user directory to librime."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


def default_build(shared):
    data = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
    deployed = data / "fcitx5/rime/build"
    if (deployed / "rime_ice.schema.yaml").is_file():
        return deployed
    return shared / "build"


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage(source, shared, dest, max_sentences=None):
    """Materialize a private, reusable snapshot. Do not copy live userdb or Lua."""
    schema = source / "rime_ice.schema.yaml"
    if not schema.is_file():
        raise ValueError(f"找不到已编译的雾凇方案 {schema}，请指定 --build-dir")
    text = schema.read_text(encoding="utf-8")
    match = re.search(r"^translator:\n((?:[ \t].*(?:\n|$))+)", text, re.M)
    if not match:
        raise ValueError("雾凇方案缺少 translator，需使用已部署的 build 目录")
    section = match[1]
    name = re.search(r'^  dictionary: "?([a-zA-Z0-9_-]+)"? *$', section, re.M)
    if not name:
        raise ValueError("不支持该字典名")
    dictionary = name[1]
    if max_sentences is not None:
        if not 1 <= max_sentences <= 64:
            raise ValueError("max_sentences 范围为 1～64")
        section = re.sub(r"^  max_sentences:.*\n?", "", section, flags=re.M)
        text = text[:match.start(1)] + f"  max_sentences: {max_sentences}\n" + section + text[match.end(1):]

    dest.mkdir()
    (dest / schema.name).write_text(text, encoding="utf-8")
    files = {"default.yaml", "melt_eng.schema.yaml", "radical_pinyin.schema.yaml",
             "melt_eng.prism.bin", "radical_pinyin.prism.bin", "rime_ice.prism.bin"}
    for name in (dictionary, "melt_eng", "radical_pinyin"):
        files.update(f"{name}.{ext}.bin" for ext in ("table", "reverse", "prism"))
    for filename in sorted(files):
        paths = [source / filename, shared / "build" / filename]
        existing = next((p for p in paths if p.is_file()), None)
        if existing is None:
            if filename == "default.yaml":
                (dest / filename).write_text("schema_list:\n  - schema: rime_ice\n", encoding="utf-8")
                continue
            raise ValueError(f"缺少静态词典文件 {filename}")
        # A copy-on-write clone where supported, never a writable link to live files.
        subprocess.run(["cp", "--reflink=auto", "--", existing, dest / filename], check=True)
    return {"dictionary": dictionary, "max_sentences_override": max_sentences,
            "sha256": {p.name: fingerprint(p) for p in sorted(dest.iterdir())}}


class Worker:
    def __init__(self, root, binary, shared):
        self.root = root.resolve()
        self.binary = binary.resolve()
        self.shared = shared.resolve()
        self.bwrap = shutil.which("bwrap")
        self.peak_rss_kib = None
        self.version = None
        self.warnings = set()

    def run(self, profile, mode, requests, *params):
        if not re.fullmatch(r"[a-z0-9_-]+", profile):
            raise ValueError("Invalid isolated profile")
        wd = self.root / profile
        if not wd.exists():
            wd.mkdir()
            (wd / ".ai-ime-sandbox").touch()
            (wd / "user").mkdir()
            (wd / "user/user.yaml").write_text("var:\n  previously_selected_schema: rime_ice\n")
            (wd / "build").symlink_to(self.root / "snapshot", target_is_directory=True)
        env = {"PATH": os.defpath, "HOME": str(wd), "LANG": "C.UTF-8",
               "XDG_DATA_HOME": str(wd / "data"), "XDG_CACHE_HOME": str(wd / "cache"),
               "XDG_CONFIG_HOME": str(wd / "config"), "TMPDIR": str(wd)}
        command = [self.binary, self.shared]
        if self.bwrap:
            # Only this profile is writable. Host home, session bus and network
            # stay outside the worker even when a scheme loads a Lua plugin.
            snapshot = self.root / "snapshot"
            command = [self.bwrap, "--die-with-parent", "--unshare-pid", "--unshare-net",
                       "--ro-bind", "/usr", "/usr", "--dev", "/dev", "--proc", "/proc"]
            for name in ("/bin", "/lib", "/lib64"):
                if Path(name).exists():
                    command += ["--ro-bind", name, name]
            command += ["--ro-bind", self.binary, "/replay", "--ro-bind", self.shared, "/shared",
                        "--ro-bind", snapshot, snapshot, "--bind", wd, wd,
                        "--chdir", wd, "--", "/replay", "/shared"]
        proc = subprocess.run([*command, mode, *map(str, params)],
                              input="\n".join(requests) + "\n", cwd=wd, env=env,
                              capture_output=True, encoding="utf-8", timeout=300)
        if proc.returncode:
            raise RuntimeError(f"{mode} 执行失败 ({proc.returncode})\n{proc.stderr[-1500:]}")
        for line in proc.stderr.splitlines():
            if line.strip():
                self.warnings.add(line.replace(str(self.root), "<sandbox>"))
        obj = json.loads(proc.stdout)
        self.version = obj.pop("librime")
        if mode == "bench":
            return obj
        self.peak_rss_kib = obj.get("peak_rss_kib")
        rows = obj["rows"]
        if [row["pinyin"] for row in rows] != [r.split("\t")[0] for r in requests]:
            raise RuntimeError("回放器输出与请求不一致")
        return rows
