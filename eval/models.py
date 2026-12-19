"""Explicit, revision-pinned model fetch. Evaluation and queries work offline."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .sandbox import fingerprint

ROOT = Path(__file__).resolve().parents[1]
MODELS = {
    "4M": ("9b1234ccf92e1033ce4b77af0b96e04cfbbd53e7", 4486280,
           "86ac529510cb3b4968a5e6ade83ec8080f5b34a0a681e75c362accbbd387d1c1"),
    "25M": ("6f0fcec3563ddf0441d5d000bbc2d5bca5111f36", 25480184,
            "0a6ecba69bf1d39c7eb49549c716477dd6c03fdf05757773e1f50435262fb469"),
}
DEFAULT = ROOT / "models/reranker-4M.safetensors"


TUNED = ROOT / "models/reranker-4M-local.safetensors"
DIALOGUE = ROOT / "models/reranker-4M-dialogue.safetensors"
DAMPED = ROOT / "models/reranker-4M-damped.safetensors"


def check(path, name):
    registered = {"local": TUNED, "damped": DAMPED, "dialogue": DIALOGUE}.get(name)
    if registered is not None:
        meta = json.loads(registered.with_suffix(".json").read_text())
        if not isinstance(meta, dict) or meta.get("base") != MODELS["4M"][2]:
            raise ValueError("无效的实验权重来源")
        size, sha = meta.get("size"), meta.get("int8_sha256")
    else:
        _, size, sha = MODELS[name]
    if path.stat().st_size != size or fingerprint(path) != sha:
        raise ValueError(f"{path} 校验失败")


def fetch(path, name):
    if path.exists():
        check(path, name)
        return
    revision, size, _ = MODELS[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://huggingface.co/msime/pinyin-ime-reranker-{name}/resolve/{revision}/sentence-model.safetensors"
    with TemporaryDirectory(dir=path.parent) as td:
        tmp = Path(td) / "weights"
        subprocess.run(["curl", "-fsSL", "--proto", "=https", "--max-filesize", str(size),
                        "--retry", "2", "--max-time", "120", url, "-o", tmp], check=True)
        check(tmp, name)
        tmp.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    fetch(DEFAULT, "4M")
    print(DEFAULT, DEFAULT.stat().st_size, "bytes")
