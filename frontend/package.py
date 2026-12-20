from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT/"build/context"
FILES = ("libaiime.so", "ime-ranker", "reranker-4M.safetensors", "completion.db")
SOURCES = ("personalization/style.py", "personalization/adaptive.py",
           "train/__init__.py", "train/network.py", "train/automatic.py", "train/schedule.py",
           "train/dialogue/scenes.txt", "eval/models.py", "eval/rank.py", "eval/verify_4m.py",
           "service/__init__.py", "service/worker.py", "service/ranking.py", "service/features.py",
           "service/correction.py", "service/decoder.py", "service/initials.py", "service/sentence.py",
           "personalization/vocabulary.py", "eval/__init__.py",
           "eval/sandbox.py", "personalization/__init__.py", "personalization/edits.py", "personalization/store.py")


def bundle(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in FILES:
        shutil.copy2(BUILD/name, path/name)
    shutil.copy2(ROOT/"build/ime-replay", path/"ime-replay")
    for name in SOURCES:
        (path/name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT/name, path/name)
