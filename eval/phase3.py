"""Freeze Phase 2 menus and evaluate local CPU scoring without target leakage."""
import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .context import compose
from .models import DIALOGUE, DEFAULT, MODELS, ROOT, TUNED, DAMPED, fetch
from .pool import cases, freeze
from .rank import BINARY, BUDGET_MS, POLICY, Ranker
from .sandbox import fingerprint

LABELS = {"compact": "限长策略", "reference": "官方决策", "full": "全部可比项", "guarded": "保护策略"}
GROUPS = {"previous": "原 50 题", "ranking": "新增 30 题", "replay": "核心", "daily": "日常",
          "context": "环境题仅前缀", "all": "合计"}


def summarize(records):
    calls = [r for r in records if r["reason"] in ("ok", "timeout")]
    latencies = sorted(r["elapsed_ms"] for r in calls)
    n = len(calls)
    def ids(kind):
        return sorted({r["id"] for r in records if r[kind]})
    return {"n": len(records), "calls": n, "timely": sum(r["reason"] == "ok" for r in calls),
            "baseline": sum(r["base"] for r in records), "unlimited": sum(r["correct"] for r in records),
            "actual": sum(r["effective"] for r in records), "present": sum(r["present"] for r in records),
            "improved": ids("improved"), "regressed": ids("regressed"),
            "timely_improved": sum(r["effective"] and not r["base"] for r in records),
            "timely_regressed": sum(r["base"] and not r["effective"] for r in records),
            "applied": sum(r["winner"] != 0 for r in records),
            "percentiles_ms": {str(p): latencies[math.ceil(n * p / 100) - 1] if n else None
                               for p in (50, 95, 99)}}


def by_group(records, cases):
    groups = {}
    for group in GROUPS:
        selected = [r for r in records if group == "all" or cases[r["id"]]["suite"] == group
                    or (group == "previous" and cases[r["id"]]["suite"] != "ranking")]
        groups[group] = summarize(selected)
    for field in ("task", "length"):
        labels = {k: c["task"] if field == "task" else
                  "1-2" if len(c["target"]) <= 2 else "3-4" if len(c["target"]) <= 4 else "5+"
                  for k, c in cases.items()}
        for label in sorted(set(labels.values())):
            groups[field + "/" + label] = summarize([r for r in records if labels[r["id"]] == label])
    return groups


def trial(worker, menus, cases, mode, rounds):
    records = []
    details = {}
    for turn in range(rounds):
        for k, c in cases.items():
            menu = menus[c["pinyin"]]
            # The target is consulted only after inference.
            out = worker.rank(c["prefix"], menu, mode, measure=True)
            if out["reason"] not in ("ok", "protected_or_insufficient", "timeout") or (
                    out["reason"] == "timeout" and "proposal" not in out):
                raise RuntimeError(f'{k} 模型进程异常 {out["reason"]}')
            choice = out.get("proposal", 0)
            text = menu[choice]["text"]
            base = menu[0]["text"] == c["target"]
            correct = text == c["target"]
            if not turn:
                details[k] = {"before": menu[0]["text"], "proposal": text,
                              "indices": out.get("pool", []), "result": out.get("prediction")}
            elif details[k]["proposal"] != text:
                raise RuntimeError(f"{k} 重复评测结果不一致")
            records.append({"id": k, "base": base, "correct": correct, "improved": correct and not base,
                            "regressed": base and not correct, "effective": menu[out["winner"]]["text"] == c["target"],
                            "present": any(p["text"] == c["target"] for p in menu),
                            **{key: out[key] for key in ("winner", "reason", "elapsed_ms")}})
    return {"groups": by_group(records, cases), "details": details, "runs": records}


def run_model(name, path, data, frozen, rounds):
    revision, size, sha = MODELS[name]
    result = {"revision": revision, "bytes": size, "sha256": sha, "states": {}}
    for state, menus in frozen["menus"].items():
        result["states"][state] = {}
        for mode in ("compact", "guarded", "reference", "full"):
            with Ranker(path, name) as worker:
                if worker.error:
                    raise RuntimeError(worker.error)
                trial_result = trial(worker, menus, data, mode, rounds)
                trial_result.update(load_ms=worker.load_ms, memory_kib=worker.memory_kib())
                result["states"][state][mode] = trial_result
    return result


def run(rounds, compare):
    data = cases()
    frozen = freeze(list(dict.fromkeys(c["pinyin"] for c in data.values())))
    models = {"4M": run_model("4M", DEFAULT, data, frozen, rounds)}
    if compare:
        with TemporaryDirectory(prefix="ai-ime-control-") as t:
            other = Path(t) / "control.safetensors"
            fetch(other, "25M")
            models["25M"] = run_model("25M", other, data, frozen, rounds)
    return {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "rounds": rounds, "policy": POLICY, "deadline_ms": BUDGET_MS, "models": models,
            "cases": data, "pool": frozen, "backend": "chinese-ime-lm 0.2.1, CPU, INT8",
            "binary_sha256": fingerprint(BINARY), "binary_bytes": BINARY.stat().st_size,
            "pool_sha256": fingerprint_json(frozen["menus"]),
            "cases_sha256": fingerprint_json(data),
            "cpu": next((line.split(":", 1)[-1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                         if line.startswith("model name")), "unknown")}


def fingerprint_json(obj):
    import hashlib
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def ratio(hits, total):
    return f"{hits/total:.1%}" if total else "—"


def markdown(report):
    rounds = report["rounds"]
    states = report["models"]["4M"]["states"]
    primary = states["empty"]["compact"]
    loc = primary["groups"]["all"]
    lines = ["# 第三阶段 · CPU 候选排序", "",
             f'{report["time"]} · {report["cpu"]} · {report["backend"]}',
             "", "## 4M 限长策略", "",
             "每题只提供该题已输入的前缀和第二阶段前 32 项，未传入目标、历史消息、应用名或项目主题。"
             "原 50 题用于开发，新增 30 题使用其他拼音。全是小规模人工测试，无法代表日常准确率。",
             "", "| 题组 | 原首选 | 不限时 | 改对 / 改错 | 5 ms 内实际命中率 |",
             "|---|---:|---:|---:|---:|"]
    for group, label in GROUPS.items():
        r = primary["groups"][group]
        n = r["n"] // rounds
        lines.append(f'| {label} | {r["baseline"]//rounds}/{n} | {r["unlimited"]//rounds}/{n} | '
                     f'{len(r["improved"])} / {len(r["regressed"])} | {ratio(r["actual"],r["n"])} |')
    lines += ["", "核心、日常和环境为原 50 题的分组。上表为空学习库。改对和改错按不限时结果逐题计数，"
              "最后一列按每次请求实测时间将超时的结果回退。", "",
              f'前 32 项中含目标的题有 {loc["present"]//rounds} 道，'
              f'这些题不限时首选命中率为 {ratio(loc["unlimited"],loc["present"])}。'
              f'全部 {loc["n"]} 次决策中，发起 {loc["calls"]} 次评分，{loc["timely"]} 次按时返回，'
              f'{loc["applied"]} 次实际改变首选。按时改对 {loc["timely_improved"]} 次，改错 {loc["timely_regressed"]} 次。',
              "", "## 同池对照", "",
              "| 词库 | 模型 | 方案 | 不限时首选 | 改对 / 改错 | 5 ms 回退后 | 按时返回 | P50 / P95 / P99 (ms) | 峰值 RSS (MiB) |",
              "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for state, title in (("empty", "空库"), ("learned", "练习后")):
        for name, model in report["models"].items():
            for mode in LABELS:
                entry = model["states"][state][mode]
                r = entry["groups"]["all"]
                p = " / ".join(f"{x:.2f}" if x is not None else "—" for x in r["percentiles_ms"].values())
                lines.append(f'| {title} | {name} | {LABELS[mode]} | {r["unlimited"]//rounds}/{r["n"]//rounds} | '
                             f'{len(r["improved"])} / {len(r["regressed"])} | {ratio(r["actual"],r["n"])} | '
                             f'{ratio(r["timely"],r["calls"])} | {p} | {entry["memory_kib"]["VmHWM"]/1024:.1f} |')
    learned = states["learned"]["compact"]["groups"]["all"]
    lines += ["", f'练习组按第二阶段方案分段提交两句后重启，原始首选命中 {learned["baseline"]//rounds}/{learned["n"]//rounds}。'
              "每种输入状态独立固定候选，所有模型共享同一批输入，未将练习结果混入空库。", "",
              "- 官方决策使用 best_where 和最多 9 个可比项。完整词典命中由本机静态词典成员关系估计，不能识别全部 Rime 内部来源。",
              "- 全部可比项按平均每字对数概率取最大值。两种方案均过滤受保护的首选、未覆盖全拼音、依赖预测补全和非基本汉字的项。",
              "- 保护策略保留原首选并最多加入 3 个有静态词典支持的候选。每单位纠错成本扣 0.15，超过首选至少 0.25 才提升，可信词典首选要求 0.50。阈值是实验初值。",
              "- 限长策略在保护策略上进一步限制候选合计 12 个字，连同最近前缀最多 18 个字。若放不下两个候选则沿用原首选。纯辅音简拼要求 1.0 分优势。新增策略参考了前一轮误例，未独立验证泛化。",
              f'- 每题重复 {rounds} 次，每次新建评分会话。按时比例仅统计进入评分接口的请求，含官方接口内部放弃重排。'
              "计时从已有候选及词典标记开始，包含筛选、进程通信、前缀编码、CPU 推理和决策。每次保留迟到的建议作诊断，超过预算按原首选计分。"
              "未包括离线证据生成、加载模型、第二阶段回放及界面渲染。",
              "- RSS 为单独运行的排序工作进程，含模型及临时缓冲，不含 Python 评测器和 Rime。", "",
              "## 模型与复现", "",
              f'排序程序 {report["binary_bytes"]:,} 字节。候选快照 SHA-256 为 `{report["pool_sha256"]}`。'
              "原始路径的 Rime 索引保留在 results.json 的 pool.menus，分组统计含输入类型和字数。"]
    for name, model in report["models"].items():
        lines += ["", f'[{name} 模型卡](https://huggingface.co/msime/pinyin-ime-reranker-{name}/tree/{model["revision"]}) · '
                  f'{model["bytes"]:,} 字节 · SHA-256 `{model["sha256"]}`。']
    lines += ["", "推理使用 [chinese-ime-lm 0.2.1](https://docs.rs/chinese-ime-lm/0.2.1/chinese_ime_lm/)。"
              "4M 常驻磁盘，25M 仅在显式对照时下载到临时目录。", "",
              "## 空库逐题结果", "",
              "| ID | 拼音 | 目标 | 原首选 | 4M 不限时 | 进入评分的候选数 |", "|---|---|---|---|---|---:|"]
    for k, c in report["cases"].items():
        row = primary["details"][k]
        lines.append(f'| {k} | {c["pinyin"]} | {c["target"]} | {row["before"]} | {row["proposal"]} | {len(row["indices"])} |')
    if report["pool"]["normal"]["warnings"]:
        lines += ["", "## Rime 回放警告", "", *report["pool"]["normal"]["warnings"]]
    return "\n".join(lines) + "\n"


def query(prefix, key, tuned=False, damped=False, dialogue=False):
    if not key or not key.isascii() or not key.isalpha() or not key.islower() or len(key) > 128:
        raise ValueError("请输入 1～128 个小写拼音字母")
    menu = freeze([key], practice=False)["menus"]["empty"][key]
    if not menu:
        print("原引擎无候选")
        return
    path, name = (DEFAULT, "4M")
    if dialogue:
        path, name = DIALOGUE, "dialogue"
    elif damped:
        path, name = DAMPED, "damped"
    elif tuned:
        path, name = TUNED, "local"
    with Ranker(path, name) as worker:
        out = worker.rank(prefix, menu)
    print(f'原首选「{menu[0]["text"]}」　实际首选「{menu[out["winner"]]["text"]}」'
          f'　{out["elapsed_ms"]:.2f} ms　{out["reason"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--compare-25m", action="store_true", help="download a temporary 25M control")
    parser.add_argument("--query", nargs=2, metavar=("PREFIX", "PINYIN"))
    experimental = parser.add_mutually_exclusive_group()
    experimental.add_argument("--damped", action="store_true", help="use reduced-update weights in --query")
    experimental.add_argument("--tuned", action="store_true", help="use registered experimental weights in --query")
    experimental.add_argument("--dialogue", action="store_true", help="使用对话实验模型")
    context = parser.add_mutually_exclusive_group()
    context.add_argument("--previous", default="", help="手动指定上一条消息")
    context.add_argument("--topic", default="", help="手动指定窗口主题")
    args = parser.parse_args()
    if (args.tuned or args.damped or args.dialogue or args.previous or args.topic) and not args.query:
        parser.error("指定实验模型或上下文需配合 --query")
    if not 1 <= args.rounds <= 50:
        parser.error("rounds 需为 1～50")
    try:
        if args.query:
            prefix, key = args.query
            return query(compose(prefix, args.previous, args.topic), key,
                         tuned=args.tuned, damped=args.damped, dialogue=args.dialogue)
        report = run(args.rounds, args.compare_25m)
        path = ROOT / "reports" / datetime.now().strftime("phase3-%Y%m%d-%H%M%S-%f")
        path.mkdir(parents=True)
        (path / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        summary = markdown(report)
        (path / "summary.md").write_text(summary)
        print(summary.split("- 官方决策")[0], path)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"评测失败　{exc}\n")


if __name__ == "__main__":
    main()
