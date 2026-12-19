"""Build paired homophone examples using the actual compact Rime shortlist."""
from collections import Counter, defaultdict
from pathlib import Path
import json
import random

from eval.context import compose
from eval.models import ROOT
from eval.pool import cases, freeze
from eval.rank import POLICY, select_pool

SOURCE = Path(__file__).with_name("scenes.txt")
DIR = ROOT / "build/dialogue"
SEED = 1220


def scenes():
    pairs = defaultdict(list)
    for line in SOURCE.read_text().splitlines():
        if line.startswith("#") or not line:
            continue
        key, domain, target, question, topic, a, b, c, followup = line.split("|")
        pairs[key].append(dict(target=target, domain=domain, question=question, topic=topic,
                               a=a, b=b, c=c, followup=followup))
    for key, pair in pairs.items():
        if len(pair) != 2 or pair[0]["target"] == pair[1]["target"]:
            raise ValueError(f"invalid pair {key}")
        for scene in pair:
            for field in ("question", "topic", "a", "b", "c", "followup"):
                if not scene[field] or any(s["target"] in scene[field] for s in pair):
                    raise ValueError(f"empty cue or answer in {key} {field}")
    return pairs


def prompts(scene, other, split):
    # Each template is used for BOTH senses. The typed text is identical
    # for the environmental pairs, so only external context can separate them.
    if split == "train":
        for field in ("a", "b"):
            yield "current", scene[field], "", ""
        for reply in ("", "你说的是", "应该是", "我指的是"):
            yield "message", reply, scene["question"], ""
        for reply in ("", "应该是", "这里是"):
            yield "topic", reply, "", scene["topic"]
        yield "conflict", scene["a"], other["question"], ""
        yield "conflict", scene["b"], "", other["topic"]
    else:
        yield "current", scene["c"], "", ""
        yield "message", "说的是", scene["followup"], ""
        if split != "seen":
            yield "topic", "说的是", "", scene["topic"]
        yield "conflict", scene["c"], other["followup"], ""


def generate(pairs, menus):
    keys = sorted(pairs)
    random.Random(SEED).shuffle(keys)
    rows = []
    exposures = set()
    for i, key in enumerate(keys):
        splits = ("train", "seen") if i < 54 else ("valid",) if i < 64 else ("unseen",)
        menu = menus[key]
        indices = select_pool(menu, "compact")
        choices = [menu[j]["text"] for j in indices]
        limit = POLICY["max_total_chars"] - sum(map(len, choices))
        for split in splits:
            left, right = pairs[key]
            variants = zip(prompts(left, right, split), prompts(right, left, split), strict=True)
            for j, pair in enumerate(variants):
                group = []
                for scene, (task, current, previous, topic) in zip((left, right), pair):
                    prefix = compose(current, previous, topic)[-limit:]
                    if scene["target"] not in choices:
                        raise ValueError(f"unreachable {key} {choices}")
                    group.append(dict(split=split, suite="dialogue", pinyin=key,
                                      pair_id=f"{split}-{key}-{j}", task=task, current=current,
                                      previous=previous, topic=topic, prefix=prefix, choices=choices,
                                      indices=indices, target=scene["target"], domain=scene["domain"]))
                if group[0]["prefix"] == group[1]["prefix"]:
                    raise ValueError(f"indistinguishable {group}")
                # Long current messages can consume the entire compact budget.
                if any((key, r["prefix"]) in exposures or (task == "conflict" and len(r["current"]) + 2 >= limit) for r in group):
                    if task == "conflict":
                        continue
                    raise ValueError(f"duplicate effective cue {key} {task}")
                for r in group:
                    exposures.add((key, r["prefix"]))
                rows.extend(group)
    return rows


def build():
    pairs = scenes()
    regress = list(cases().values())
    old = ROOT / "build/finetune/examples.jsonl"
    if old.exists():
        regress.extend(r for r in map(json.loads, old.read_text().splitlines()) if r["split"] == "test")
    targets = {s["target"] for pair in pairs.values() for s in pair}
    if any(r["pinyin"] in pairs or r["target"] in targets for r in regress):
        raise ValueError("overlap with regression data")
    frozen = freeze(sorted(pairs), practice=False)
    return write(pairs, frozen)


def write(pairs, frozen):
    rows = generate(pairs, frozen["menus"]["empty"])
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR/"frozen.json").write_text(json.dumps(frozen, ensure_ascii=False))
    (DIR/"rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows))
    print(Counter((r["split"], r["task"]) for r in rows))


def read():
    frozen = json.loads((DIR/"frozen.json").read_text())
    menus = frozen["menus"]["empty"]
    rows = [json.loads(s) for s in (DIR/"rows.jsonl").read_text().splitlines()]
    if rows != generate(scenes(), menus):
        raise ValueError("stale examples, run python3 -m train.dialogue.data")
    return rows, menus


def chat_checks(rows):
    """Post-training sensitivity check. Never passed to fit or model selection."""
    index = {r["pinyin"]: r for r in rows if r["split"] in ("seen", "unseen")}
    exposed = {(r["pinyin"], r["prefix"]) for r in rows}
    added = []
    for line in SOURCE.with_name("chat_check.txt").read_text().splitlines():
        if line.startswith("#"):
            continue
        key, current, a, t, b, u = line.split("|")
        ref = index.pop(key)
        limit = POLICY["max_total_chars"] - sum(map(len, ref["choices"]))
        if {t, u} != {r["target"] for r in rows if r["pinyin"] == key}:
            raise ValueError(f"wrong answers for {key}")
        for msg, target in ((a, t), (b, u)):
            prefix = compose(current, msg)[-limit:]
            if any(w in msg+current for w in (t, u)) or (key, prefix) in exposed:
                raise ValueError(f"duplicate or leaked clue {key}")
            exposed.add((key, prefix))
            added.append(dict(pinyin=key, prefix=prefix, current=current, previous=msg,
                              pair_id=key, suite="dialogue", task="message",
                              target=target, split=ref["split"]))
    return added


if __name__ == "__main__":
    build()
