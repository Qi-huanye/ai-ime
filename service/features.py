"""Only explicitly requested expansion runs a separate, short-lived librime process."""
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import time

from personalization.store import SCOPES

ROOT = Path(__file__).resolve().parents[1]


def mixed_model(root):
    """An optional local experiment. The release keeps its pinned base model."""
    from hashlib import sha256
    folder = root/"personal"
    weight = folder/"reranker-4M-mixed.safetensors"
    try:
        if (not folder.is_symlink() and not weight.is_symlink() and weight.is_file()
                and weight.stat().st_size == 4486632
                and sha256(weight.read_bytes()).hexdigest() ==
                "477fb1c3251a058d0d245085a8bf30a767b5775aa0da3b7adfe54d1c9b2b9672"):
            return weight
    except OSError:
        pass
    return None


def ranking_model(root):
    from personalization.adaptive import selected
    return selected(root, fallback_model(root))


def fallback_model(root):
    if (root/"personal"/"use-mixed").is_file():
        local = mixed_model(root)
        if local:
            return local
    return root/"reranker-4M.safetensors"


def topic(root, app):
    try:
        item = json.loads((root/"topic.json").read_text())
        if app and item["app"] == app and item["domain"] in SCOPES and 0 <= time() - item["created"] < 60:
            return item["domain"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return ""


def completion(root, text):
    if not re.fullmatch("[一-鿿]{2,12}", text):
        return ""
    db = sqlite3.connect((root/"completion.db").as_uri()+"?mode=ro", uri=True)
    try:
        for size in range(min(len(text), 5), 1, -1):
            row = db.execute("SELECT tail FROM next WHERE head=?", (text[-size:],)).fetchone()
            if row and re.fullmatch("[一-鿿]{1,5}", row[0]):
                return row[0]
    finally:
        db.close()
    return ""


def expand(root, key, prefix="", with_codes=False):
    from eval.sandbox import stage, Worker
    if not re.fullmatch("[a-z]{4,32}", key):
        return []
    shared = Path("/usr/share/rime-data")
    source = root.parent/"fcitx5/rime/build"
    with TemporaryDirectory(prefix="ai-ime-search-") as tmp:
        place = Path(tmp)
        stage(source, shared, place/"snapshot")
        worker = Worker(place, root/"ime-replay", shared)
        if not worker.bwrap:
            return []
        row = worker.run("temp", "expand", [key], 1)[0]
        items = {}
        for p in row["paths"]:
            if (p["source"] != "rime" and re.fullmatch("[一-鿿]{2,24}", p["text"])
                    and re.fullmatch("[a-z]{3,33}", p["spelling"])):
                items.setdefault(p["text"], p["spelling"])
        words = contextual_order(root, list(items)[:8], prefix)
        return [w + ":" + items[w] for w in words] if with_codes else words


def contextual_order(root, words, prefix):
    """Reward how much the actual prefix helps each phrase over its neutral reading."""
    import subprocess
    if not prefix or prefix == "-" or len(words) < 2:
        return words
    # Explicit expansion only. Keep comparisons between phrases of equal length.
    positions = [i for i, word in enumerate(words) if len(word) == len(words[0])]
    if len(positions) < 2:
        return words
    queries = [json.dumps(dict(prefix=text, candidates=[words[i], words[0]],
                               trusted=False, reference=False)) + "\n"
               for i in positions for text in (prefix, "")]
    try:
        result = subprocess.run([root/"ime-ranker", ranking_model(root)],
                                input="".join(queries), capture_output=True, text=True,
                                check=True, timeout=2)
        scores = [json.loads(line)["prediction"]["scores"][0] for line in result.stdout.splitlines()[1:]]
        gains = {i: scores[n] - scores[n+1] - i * .02
                 for i, n in zip(positions, range(0, len(queries), 2))
                 if scores[n] >= scores[0] - 1.25}
        best = max(gains, key=gains.get)
        if gains[best] > gains[0] + .2 and gains[best] > 0:
            return [words[best], *words[:best], *words[best+1:]]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, IndexError, KeyError):
        pass
    return words


def lexical_evidence(db, prefix, words):
    """Check this page only. A frequent head can have thousands of unrelated endings."""
    if db is None or not prefix or not words:
        return {}, None
    words = set(words)
    pairs = [(prefix[-n:] + word, word, n) for word in words
             for n in range(1, min(5, len(prefix), 9 - len(word)) + 1)]
    names = list(words | {p[0] for p in pairs})
    query = "SELECT word, strong FROM phrases WHERE word IN (" + ",".join("?" for _ in names) + ")"
    hits = dict(db.execute(query, names))
    return ({word: size for term, word, size in pairs if hits.get(term)}, hits.keys() & words)
