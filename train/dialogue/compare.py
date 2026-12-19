"""Compare registered INT8 models with identical inputs and a context ablation."""
from collections import defaultdict
from datetime import datetime
import json

from eval.context import compose
from eval.models import ROOT, DEFAULT, TUNED, DAMPED, DIALOGUE
from eval.phase3 import fingerprint_json, trial
from eval.pool import cases, freeze
from eval.rank import BINARY, Ranker
from eval.sandbox import fingerprint
from .data import DIR, chat_checks, read

WEIGHTS = {"4M": DEFAULT, "local": TUNED, "damped": DAMPED, "dialogue": DIALOGUE}


def datasets(rows, menus):
    for split in ("seen", "unseen"):
        group = {str(i): r for i, r in enumerate(rows) if r["split"] == split}
        yield split, group, menus
        yield split+"_off", {i: dict(r, prefix=r["current"]) for i, r in group.items()}, menus
    chats = chat_checks(rows)
    for split in ("seen", "unseen"):
        yield "chat_"+split, {str(i): r for i, r in enumerate(chats) if r["split"] == split}, menus
    data = cases()
    reg = freeze(sorted({r["pinyin"] for r in data.values()}))["menus"]
    for state, menu in reg.items():
        yield state, data, menu
    yield "context", {k: dict(r, prefix=compose(r["prefix"], r["previous_message"] or "", r["topic"] or ""))
                      for k, r in data.items() if r["suite"] == "context"}, reg["empty"]
    old = ROOT/"build/finetune"
    if (old/"examples.jsonl").exists() and (old/"menus.json").exists():
        old_rows = map(json.loads, (old/"examples.jsonl").read_text().splitlines())
        test = {str(i): dict(r, suite="dictionary") for i, r in enumerate(old_rows) if r["split"] == "test"}
        for f in ("pinyin", "target"):
            if {r[f] for r in rows} & {r[f] for r in test.values()}:
                raise ValueError(f"overlap on {f}")
        yield "dictionary", test, json.loads((old/"menus.json").read_text())["menus"]


def pair_score(data, details, task):
    hits = defaultdict(list)
    for k, row in data.items():
        if row["task"] == task:
            hits[row["pair_id"]].append(details[k]["proposal"] == row["target"])
    if any(len(pair) != 2 for pair in hits.values()):
        raise ValueError("partial pair")
    return [sum(map(all, hits.values())), len(hits)]


def markdown(report):
    labels = {"seen": "见过的拼音，新表达", "seen_off": "同上，关闭环境",
              "unseen": "未见拼音", "unseen_off": "同上，关闭环境",
              "chat_seen": "追加自然回复，已见", "chat_unseen": "追加自然回复，未见",
              "empty": "旧题空库", "learned": "旧题练习后", "context": "旧环境题，加上文",
              "dictionary": "原独立词组"}
    names = {"4M": "原版", "local": "上轮", "damped": "上轮减半", "dialogue": "本轮"}
    models = list(report["models"])
    header = " | ".join(names[m] for m in models)
    lines = ["# 对话微调离线复测", "", "各模型列为不限时首选命中数。末两列仅统计本轮 INT8，单位为题和毫秒。",
             "", f"| 题组 | 总数 | {header} | 5 ms 内含回退 | 评分 P95 |",
             "|---|" + "---:|" * (len(models)+3)]
    for label, result in report["results"].items():
        metrics = [result["scores"][name]["groups"]["all"] for name in models]
        new = result["scores"]["dialogue"]["groups"]["all"]
        cells = [labels[label], new["n"], *(m["unlimited"] for m in metrics),
                 new["actual"], round(new["percentiles_ms"]["95"], 3)]
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    lines += ["", "## 两个上下文均选对的组数", "", f"| 题组 | 总组数 | {header} |",
              "|---|"+"---:|"*(len(models)+1)]
    for label, result in report["results"].items():
        for task, title in (("message", "消息"), ("topic", "主题")):
            values = [result["scores"][m]["pairs"][task] for m in models]
            if values[0][1]:
                cells = [labels[label]+" "+title, values[0][1], *(v[0] for v in values)]
                lines.append("| " + " | ".join(map(str, cells)) + " |")
    return "\n".join(lines)+"\n"


def compare():
    rows, menus = read()
    fit = json.loads(DIALOGUE.with_suffix(".json").read_text())
    if fit["rows_sha256"] != fingerprint(DIR/"rows.jsonl"):
        raise ValueError("model trained on different rows")
    report = dict(fit=fit, binary=fingerprint(BINARY), models={}, results={})
    for name, path in WEIGHTS.items():
        if path.exists():
            report["models"][name] = fingerprint(path)
    for label, data, pool in datasets(rows, menus):
        result = dict(data=data, pool_sha256=fingerprint_json(pool), scores={})
        for name in report["models"]:
            with Ranker(WEIGHTS[name], name) as worker:
                if worker.error:
                    raise RuntimeError(worker.error)
                out = trial(worker, pool, data, "compact", 1)
                out["memory"] = worker.memory_kib()
                out["pairs"] = {task: pair_score(data, out["details"], task)
                                for task in ("message", "topic")}
                result["scores"][name] = out
        report["results"][label] = result
        print(label, {n: (s["groups"]["all"]["unlimited"], s["groups"]["all"]["actual"])
                      for n, s in result["scores"].items()}, flush=True)
    path = ROOT/"reports"/datetime.now().strftime("dialogue-%Y%m%d-%H%M%S-%f")
    path.mkdir(parents=True)
    (path/"results.json").write_text(json.dumps(report, ensure_ascii=False)+"\n")
    (path/"summary.md").write_text(markdown(report))
    print(path)


if __name__ == "__main__":
    compare()
