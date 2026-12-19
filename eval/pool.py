"""Build one candidate snapshot, including evidence independent of the answers."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .phase2 import batch, verify_menu
from .run import DATA, ROOT, cases_from
from .sandbox import Worker, default_build, fingerprint, stage


def cases():
    entries = cases_from(DATA)
    for line in (DATA / "ranking.jsonl").read_text().splitlines():
        c = json.loads(line)
        if c["id"] in entries or not re.fullmatch("[a-z]{1,128}", c["pinyin"]) or not c["target"]:
            raise ValueError("invalid extra test")
        entries[c["id"]] = {**c, "suite": "ranking"}
    return entries


def complete(path):
    return bool(path["parts"]) and path["parts"][-1]["end"] == len(path["spelling"])


def evidence(shared, snapshots):
    # Only keep membership flags for the current pool, never a second full dictionary.
    terms = set()
    for snapshot in snapshots.values():
        for row in snapshot.values():
            for p in row["paths"][:32]:
                terms.add(p["text"])
                terms.update(x["text"] for x in p["parts"])
    found = set()
    for name in ("8105", "base", "ext", "tencent"):
        path = shared / "cn_dicts" / f"{name}.dict.yaml"
        with path.open(encoding="utf-8") as f:
            for line in f:
                word, sep, _ = line.partition("\t")
                if sep and word in terms:
                    found.add(word)
    return found


def make_menu(row, exact, terms):
    # Coverage comes from Rime preview, NOT from equality of character counts.
    # Further require a match when predictive word completion is turned off.
    observed = {(p["text"], p["spelling"]) for p in exact["paths"] if complete(p)}
    menu = []
    for p in row["paths"][:32]:
        text = p["text"]
        eligible = (complete(p) and (text, p["spelling"]) in observed
                    and re.fullmatch(r"[\u4e00-\u9fff]{1,32}", text) is not None)
        supported = text in terms or all(part["text"] in terms for part in p["parts"])
        menu.append({"text": text, "eligible": eligible, "supported": supported,
                     "initials": not any(v in row.get("pinyin", "") for v in "aeiouv"),
                     "trusted": p["source"] == "rime" and text in terms and not p["edit"],
                     "protected": p["protected"], "cost": p["cost"], "source": p["source"],
                     "original": p["index"]})
    return menu


def replay(keys, source, shared, binary, no_completion, practice):
    with TemporaryDirectory(prefix="ai-ime-rank-") as td:
        root = Path(td)
        assets = stage(source, shared, root / "snapshot")
        if no_completion:
            cfg = root / "snapshot/rime_ice.schema.yaml"
            text = cfg.read_text()
            section = re.search(r"^translator:\n((?:[ \t].*(?:\n|$))+)", text, re.M)
            if not section:
                raise ValueError("no translator")
            body = re.sub(r"^  enable_(?:word_)?completion:.*\n?", "", section[1], flags=re.M)
            cfg.write_text(text[:section.start(1)] +
                           "  enable_word_completion: false\n  enable_completion: false\n" +
                           body + text[section.end(1):])
            assets["sha256"][cfg.name] = fingerprint(cfg)
        w = Worker(root, binary, shared)
        result = {}
        for profile in ("empty", "learned") if practice else ("empty",):
            if profile == "learned":
                protocol = json.loads((DATA / "protocol.json").read_text())
                training = ["\t".join([r["pinyin"], *r["choices"]]) for r in protocol["practice"]]
                w.run(profile, "practice", training)
            base = batch(w, profile, keys)
            result[profile] = batch(w, profile, keys, "expand")
            verify_menu(base, result[profile])
        return result, {"assets": assets, "librime": w.version, "warnings": sorted(w.warnings),
                        "bubblewrap": bool(w.bwrap)}


def freeze(keys, shared=Path("/usr/share/rime-data"), source=None, binary=ROOT / "build/ime-replay",
           practice=True):
    source = source or default_build(shared)
    normal, info = replay(keys, source, shared, binary, False, practice)
    exact, ref = replay(keys, source, shared, binary, True, practice)
    terms = evidence(shared, normal)
    menus = {state: {k: make_menu(row, exact[state][k], terms) for k, row in group.items()}
             for state, group in normal.items()}
    return {"menus": menus, "normal": info, "without_completion": ref,
            "binary": fingerprint(binary), "dictionaries": {
                name: fingerprint(shared / "cn_dicts" / f"{name}.dict.yaml")
                for name in ("8105", "base", "ext", "tencent")}}
