"""Offline, reproducible Rime recall and ranking baseline."""
import argparse
from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import tempfile

from .sandbox import Worker, default_build, fingerprint, stage

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "eval/data"
SUITES = {"replay": "核心回放", "daily": "日常输入", "context": "环境对照"}
STATES = {"initial": "空库", "control": "未练习复测", "after_practice": "练习后"}


def cases_from(data):
    cases = {}
    for suite in SUITES:
        path = data / (suite + ".jsonl")
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError(f"{path} 没有样例")
        for n, line in enumerate(lines, 1):
            row = json.loads(line)
            if (not all(isinstance(row.get(k), str) and row[k].strip()
                        for k in ("id", "pinyin", "target", "task"))
                    or not re.fullmatch("[a-z]{1,128}", row["pinyin"])
                    or row["id"] in cases):
                raise ValueError(f"{path} 第 {n} 行无效或 ID 重复")
            cases[row["id"]] = {**row, "suite": suite}
    return cases


def score(words, target):
    pool = words[:32]
    rank = pool.index(target) + 1 if target in pool else None
    return {"first": pool[0] if pool else None, "rank_in_first_32": rank,
            "result": "未召回" if not rank else "首选正确" if rank == 1 else "已召回未排首位"}


def evaluate(cases, raw):
    rows = {}
    for key, case in cases.items():
        rows[key] = {state: score(batch[case["pinyin"]]["candidates"], case["target"])
                     for state, batch in raw.items()}
    totals = {}
    for suite in SUITES:
        group = [rows[k] for k, case in cases.items() if case["suite"] == suite]
        totals[suite] = {}
        for state in raw:
            ranks = [r[state]["rank_in_first_32"] or 33 for r in group]
            totals[suite][state] = {"n": len(group), **{
                f"top{k}": sum(r <= k for r in ranks) for k in (1, 7, 32)}}
    changes = {"improved": [], "regressed": []}
    if "after_practice" in raw:
        for key, row in rows.items():
            before, after = (row[s]["rank_in_first_32"] == 1 for s in ("initial", "after_practice"))
            if before != after:
                changes["improved" if after else "regressed"].append(key)
    return rows, totals, changes


def compare(rows, practice, reference):
    diff = []
    for key, states in reference["cases"].items():
        for state, expected in states.items():
            actual = rows.get(key, {}).get(state, {})
            if any(actual.get(k) != v or k not in actual for k, v in expected.items()):
                diff.append(f"{key}/{state}")
    paths = [{"pinyin": r["pinyin"], "select_in_order": [
        {"rank": s["rank"], "text": s["text"]} for s in r["steps"]]} for r in practice]
    if paths != reference["practice"]:
        diff.append("practice")
    return diff


def measure(worker, order, runs, rounds):
    metrics = defaultdict(list)
    for i in range(runs):
        for limit in ((7, 32) if i % 2 == 0 else (32, 7)):
            result = worker.run(f"b{limit}-{i}", "bench", order, limit, rounds)
            if result["n"] != sum(map(len, order)) * rounds:
                raise RuntimeError("计时样本数不符")
            metrics[str(limit)].append(result)
    return dict(metrics)


def package_versions():
    if not shutil.which("pacman"):
        return {}
    versions = subprocess.run(["pacman", "-Q", "fcitx5", "fcitx5-rime", "librime",
                               "rime-ice-git", "rime-ice", "opencc"],
                              capture_output=True, text=True)
    return dict(line.split(maxsplit=1) for line in versions.stdout.splitlines() if " " in line)


def collect(args):
    cases = cases_from(DATA)
    protocol = json.loads((DATA / "protocol.json").read_text())
    reference = json.loads((DATA / "reference.json").read_text())
    keys = list(dict.fromkeys(c["pinyin"] for c in cases.values()))
    with tempfile.TemporaryDirectory(prefix="ai-ime-") as tmp:
        root = Path(tmp)
        snapshot = root / "snapshot"
        assets = stage(args.build_dir or default_build(args.shared), args.shared,
                       snapshot, args.max_sentences)
        worker = Worker(root, args.binary, args.shared)

        def replay(profile):
            return {r["pinyin"]: r for r in worker.run(profile, "replay", keys)}

        raw = {"initial": replay("control"), "control": replay("control")}
        drift = [k for k in keys if raw["initial"][k]["candidates"] != raw["control"][k]["candidates"]]
        practice = []
        if not args.no_practice:
            training = ["\t".join([r["pinyin"], *r["choices"]]) for r in protocol["practice"]]
            practice = worker.run("practice", "practice", training)
            raw["after_practice"] = replay("practice")
        rows, totals, changes = evaluate(cases, raw)
        diff = None if args.no_practice else compare(rows, practice, reference)
        bench = measure(worker, protocol["latency_order"], args.runs, args.rounds)
        if assets["sha256"] != {p.name: fingerprint(p) for p in snapshot.iterdir()}:
            raise RuntimeError("测试期间静态词典快照发生变化")
        return {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "isolation": "bubblewrap" if worker.bwrap else "temporary profile",
                "packages": package_versions(), "binary_sha256": fingerprint(args.binary),
                "librime": worker.version, "assets": assets, "warnings": sorted(worker.warnings),
                "fixtures_sha256": {p.name: fingerprint(p) for p in sorted(DATA.glob("*.json*"))},
                "protocol": protocol, "cases": cases, "scores": rows, "raw": raw,
                "totals": totals, "changes": changes, "practice": practice, "control_drift": drift,
                "reference_diff": diff, "benchmark": bench, "rounds": args.rounds, "runs": args.runs}


def markdown(r):
    diff = r["reference_diff"]
    status = "跳过" if diff is None else "、".join(diff) or "全部一致"
    packages = " · ".join(f"{name} {v}" for name, v in r["packages"].items())
    lines = ["# ai-ime 第一阶段基线", "", packages, "",
             f'{r["time"]} · librime {r["librime"]} · {r["assets"]["dictionary"]} · {r["isolation"]} · '
             f'{len(r["cases"])} 题，{len(r["raw"]["initial"])} 种拼音。',
             f'未练习复测中有 {len(r["control_drift"])} 种拼音的候选发生变化。历史对照结果为{status}。',
             "", "## 完整目标命中率", "",
             "| 题组 | 状态 | 首选 | 前 7 | 前 32 |", "|---|---|---:|---:|---:|"]
    for suite, states in r["totals"].items():
        for state, counts in states.items():
            n = counts["n"]
            cells = [f"{x}/{n} ({x/n:.1%})" for x in (counts[f"top{k}"] for k in (1, 7, 32))]
            lines.append(f"| {SUITES[suite]} | {STATES[state]} | " + " | ".join(cells) + " |")
    lines.extend(["", "仅输入拼音，按完整候选精确匹配。各组有重叠，环境题用于观察同音歧义，未向引擎提供上下文。"])
    if r["assets"]["max_sentences_override"] is not None:
        lines.append(f'本轮覆盖 max_sentences 为 {r["assets"]["max_sentences_override"]}。')
    if r["practice"]:
        lines.extend(["", "## 各练习一次，重启后评分", ""])
        for path in r["practice"]:
            steps = " → ".join(f'{s["text"]}（第 {s["rank"]} 项）' for s in path["steps"])
            lines.append(f'- {path["pinyin"]}　{steps}，提交“{path["commit"]}”。')
        for kind, label in (("improved", "首选改对"), ("regressed", "原本正确、练习后排错")):
            ids = r["changes"][kind]
            lines.append(f'- {label} {len(ids)} 题　' + ("、".join(ids) or "无"))
    lines.extend(["", "## 逐键耗时", "",
                  f'每档 {r["runs"]} 个独立进程，每个预热 3 轮后测 {r["rounds"]} 轮。'
                  "各分位数及每键 CPU 时间取各进程中位数，内存取最高峰值。", "",
                  "| 提取上限 | 总键数 | P50 (ms) | P95 (ms) | P99 (ms) | CPU (ms/键) | 峰值 RSS (MiB) |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for limit, runs in r["benchmark"].items():
        ms = [median(x[f"p{p}_us"] for x in runs) / 1000 for p in (50, 95, 99)]
        cpu = median(x["cpu_ms"] / x["n"] for x in runs)
        peak = max(x["peak_rss_kib"] for x in runs) / 1024
        lines.append(f'| {limit} | {sum(x["n"] for x in runs)} | {ms[0]:.3f} | {ms[1]:.3f} | '
                     f'{ms[2]:.3f} | {cpu:.3f} | {peak:.1f} |')
    lines.extend(["", "计时覆盖 librime 按键处理和候选提取。CPU 时间含清空输入，RSS 含词典和库。"
                  "未接入 AI、Fcitx5 候选窗或桌面渲染。"])
    if r["warnings"]:
        lines.extend(["", "## 运行警告", "", *["- " + msg for msg in r["warnings"]]])
    lines.extend(["", "## 逐题结果", "", "括号内为目标排名，— 表示前 32 项未出现。", "",
                  "| ID | 拼音 | 目标 | " + " | ".join(STATES[s] + "首选" for s in r["raw"]) + " |",
                  "|---|---|---|" + "---|" * len(r["raw"])])
    for key, row in r["scores"].items():
        case = r["cases"][key]
        cells = [f'{v["first"] or "空"} ({v["rank_in_first_32"] or "—"})' for v in row.values()]
        lines.append(f'| {key} | {case["pinyin"]} | {case["target"]} | ' + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared", type=Path, default=Path("/usr/share/rime-data"))
    parser.add_argument("--build-dir", type=Path, help="已部署的 Rime build 目录")
    parser.add_argument("--binary", type=Path, default=Path(os.getenv("AI_IME_REPLAY", ROOT / "build/ime-replay")))
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    parser.add_argument("--rounds", type=int, default=30)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--max-sentences", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-practice", action="store_true")
    mode.add_argument("--check-reference", action="store_true")
    args = parser.parse_args()
    if not (1 <= args.rounds <= 1000 and 1 <= args.runs <= 20):
        parser.error("rounds 必须为 1～1000，runs 必须为 1～20")
    try:
        report = collect(args)
        folder = args.output / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        folder.mkdir(parents=True)
        (folder / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        summary = markdown(report)
        (folder / "summary.md").write_text(summary)
        print(summary.split("## 逐题结果")[0], folder)
        if report["control_drift"] or (args.check_reference and report["reference_diff"]):
            parser.exit(1, "对照检查失败，详见 results.json\n")
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"评测失败　{exc}\n")


if __name__ == "__main__":
    main()
