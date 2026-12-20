"""Deterministic source-only distribution. Include no generated data or executables."""
import gzip
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "ai-ime-0.8.0"
FILES = [".gitignore", "CMakeLists.txt", "Makefile", "README.md", "PLAN.md", "CONTRIBUTING.md",
         "LICENSE", "THIRD_PARTY.md", "ranker/Cargo.toml", "ranker/Cargo.lock", "train/requirements.txt", "train/idle.c",
         "train/dialogue/scenes.txt", "train/dialogue/chat_check.txt",
         "context/aiimecontext.conf", "frontend/aiime.conf", "tools/release.py"]
PATTERNS = ["core/*.cpp", "core/*.hpp", "ranker/src/*.rs", "docs/*.md", "tests/*.cpp",
            "tests/dict/*.dict.yaml", "eval/*.cpp", "eval/data/*.json", "eval/data/*.jsonl",
            "frontend/*.cpp", "frontend/*.hpp", "context/*.cpp"]
PACKAGES = ["eval", "train", "train/dialogue", "tests", "context", "personalization", "frontend", "service"]
SCREENSHOTS = {"docs/assets/motor.png", "docs/assets/click.png"}


def main():
    paths = {ROOT/f for f in (*FILES, *SCREENSHOTS)}
    for pattern in PATTERNS + [p+"/*.py" for p in PACKAGES]:
        paths.update(ROOT.glob(pattern))
    folder = ROOT/"dist"
    folder.mkdir(exist_ok=True)
    out = folder/(PREFIX+".tar.gz")
    with out.open("wb") as target, gzip.GzipFile(fileobj=target, mode="wb", filename="", mtime=0) as data, \
            tarfile.open(fileobj=data, mode="w") as tar:
        for path in sorted(paths):
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT) or path.stat().st_size > 1024*1024:
                raise ValueError(path)
            body = path.read_bytes()
            if path.relative_to(ROOT).as_posix() in SCREENSHOTS:
                if not body.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError(path)
            else:
                text = body.decode("utf-8")
                if str(Path.home()) + "/" in text or chr(0) in text:
                    raise ValueError(path)
            info = tarfile.TarInfo(PREFIX+"/"+path.relative_to(ROOT).as_posix())
            info.size = len(body)
            tar.addfile(info, BytesIO(body))
    digest = sha256(out.read_bytes()).hexdigest()
    print(len(paths), "files", out, digest)
    out.with_suffix(".gz.sha256").write_text(f"{digest}  {out.name}\n")


if __name__ == "__main__":
    main()
