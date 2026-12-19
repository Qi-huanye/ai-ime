"""Compare candidate generation in isolated Rime profiles. No labels go to the worker."""
import argparse
from datetime import datetime
import json
import math
import os
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .run import DATA, ROOT, SUITES, cases_from, evaluate, package_versions
from .sandbox import Worker, default_build, fingerprint, stage

MODES = {"base": "原始", "split": "分段", "expand": "分段＋纠错"}
REQUIRED = ("B1", "D1", "C1")
PINS = {"feikong": ["飞空", "飞控"], "dianji": ["电机", "典籍", "电极", "惦记", "电击"]}


def batch(worker, profile, keys, mode="replay", repeats=1):
    args = [] if mode == "replay" else [repeats]
    return {r["pinyin"]: r for r in worker.run(profile, mode, keys, *args)}


def verify_menu(base, enhanced):
    """A generated item must consume all its input. Raw commit indices never change."""
    for key, row in enhanced.items():
        raw, seen = [], set(base[key]["candidates"])
        if row["candidates"] != [p["text"] for p in row["paths"]]:
            raise ValueError(f"{key} 显示和路径不一致")
        for pos, path in enumerate(row["paths"]):
            if path["source"] == "rime":
                raw.append((path["index"], path["text"]))
                if path["protected"] and pos != path["index"]:
                    raise ValueError(f"{key} 置顶候选移动")
                continue
            if path["text"] in seen or path["index"] is not None:
                raise ValueError(f"{key} 重复候选或错误提交索引")
            seen.add(path["text"])
            end, text = 0, ""
            for part in path["parts"]:
                if part["start"] != end or part["end"] <= end:
                    raise ValueError(f"{key} 非连续分段")
                end = part["end"]
                text += part["text"]
            if end != len(path["spelling"]) or text != path["text"]:
                raise ValueError(f"{key} 路径未完整覆盖")
        if raw != list(enumerate(base[key]["candidates"])):
            raise ValueError(f"{key} 原候选内容、顺序或索引变化")


def pin_check(source, shared, binary):
    with TemporaryDirectory(prefix="ai-ime-pins-") as td:
        root = Path(td)
        stage(source, shared, root / "snapshot")
        cfg = root / "snapshot/rime_ice.schema.yaml"
        marker = "pin_cand_filter:\n"
        schema = cfg.read_text()
        if marker not in schema:
            raise ValueError("当前雾凇未启用 pin_cand_filter，无法验证置顶")
        entries = "".join(f'  - "{k}\\t{" ".join(words)}"\n' for k, words in PINS.items())
        cfg.write_text(schema.replace(marker, marker + entries, 1))
        worker = Worker(root, binary, shared)
        keys = [*PINS, "feikongrizhi", "dianjizhuasu"]
        before = batch(worker, "raw", keys)
        after = batch(worker, "enhanced", keys, "expand")
        verify_menu(before, after)
        checks = {}
        for k, words in PINS.items():
            n = len(words)
            if before[k]["candidates"][:n] != words or after[k]["protected_count"] < n:
                raise ValueError(f"{k} 临时置顶未生效")
            checks[k] = after[k]["candidates"][:n]
        return checks


def compare_ranks(rows, before, after, limit):
    result = {"gained": [], "lost": []}
    for key, states in rows.items():
        a, b = [(states[s]["rank_in_first_32"] or 33) <= limit for s in (before, after)]
        if a != b:
            result["gained" if b else "lost"].append(key)
    return result


def run(binary, source, shared, repeats):
    cases = cases_from(DATA)
    keys = list(dict.fromkeys(c["pinyin"] for c in cases.values()))
    protocol = json.loads((DATA / "protocol.json").read_text())
    controls = {}
    for count in (5, 10, 20):
        with TemporaryDirectory(prefix="ai-ime-control-") as td:
            root = Path(td)
            stage(source, shared, root / "snapshot", count)
            controls[str(count)] = batch(Worker(root, binary, shared), "control", keys)
    with TemporaryDirectory(prefix="ai-ime-compare-") as td:
        root = Path(td)
        assets = stage(source, shared, root / "snapshot")
        worker = Worker(root, binary, shared)
        raw = {"base": batch(worker, "base", keys), **controls}
        for mode in ("split", "expand"):
            raw[mode] = batch(worker, mode, keys, mode, repeats if mode == "expand" else 1)
            verify_menu(raw["base"], raw[mode])
        peak = worker.peak_rss_kib
        again = batch(worker, "expand", keys)
        if any(again[k]["candidates"] != raw["base"][k]["candidates"] for k in keys):
            raise ValueError("搜索后重启的原始候选发生变化")
        training = ["\t".join([s["pinyin"], *s["choices"]]) for s in protocol["practice"]]
        worker.run("trained", "practice", training)
        raw["learned"] = batch(worker, "trained", keys)
        raw["learned_expand"] = batch(worker, "trained", keys, "expand")
        verify_menu(raw["learned"], raw["learned_expand"])
        if any(fingerprint(root / "snapshot" / f) != h for f, h in assets["sha256"].items()):
            raise ValueError("快照被修改")
    scores, totals, _ = evaluate(cases, raw)
    delta = {a: {str(k): compare_ranks(scores, a, b, k) for k in (1, 7, 32)}
             for a, b in (("base", "expand"), ("learned", "learned_expand"))}
    missing = [k for k in REQUIRED if not scores[k]["expand"]["rank_in_first_32"]]
    def percentiles(metric):
        times = sorted(t for r in raw["expand"].values() for t in r[metric])
        return {str(i): times[math.ceil(i * len(times) / 100) - 1] / 1000 for i in (50, 95, 99)}

    dictionaries = {name: fingerprint(shared / "cn_dicts" / f"{name}.dict.yaml")
                    for name in ("8105", "base", "ext", "tencent")}
    return {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "packages": package_versions(), "binary": fingerprint(binary), "assets": assets,
            "dictionaries": dictionaries, "librime": worker.version,
            "isolation": "Bubblewrap" if worker.bwrap else "独立临时目录", "warnings": sorted(worker.warnings),
            "pins": pin_check(source, shared, binary), "missing": missing, "cases": cases, "scores": scores,
            "totals": totals, "delta": delta, "raw": raw, "expand_ms": percentiles("expand_us"),
            "final_key_ms": percentiles("final_key_us"),
            "repeats": repeats, "peak_rss_kib": peak}


def markdown(r):
    lines = ["# 第二阶段 · 候选生成与纠错", "",
             f'{r["time"]} · librime {r["librime"]} · {r["assets"]["dictionary"]} · {r["isolation"]}',
             "", "## 空学习库下的完整目标排名", "",
             "| 输入 | 目标 | 原始 | 造句 5 / 10 / 20 | 分段 | 分段＋纠错 | 生成过程 |",
             "|---|---|---:|---|---:|---:|---|"]
    for k in REQUIRED:
        c = r["cases"][k]
        ranks = {s: x["rank_in_first_32"] or "—" for s, x in r["scores"][k].items()}
        rank = ranks["expand"]
        route = "未召回"
        if rank != "—":
            path = r["raw"]["expand"][c["pinyin"]]["paths"][rank - 1]
            route = (" → ".join(f'{p["text"]}（第 {p["index"]+1} 项）' for p in path["parts"])
                     if not path["edit"] else path["spelling"])
        lines.append(f'| {c["pinyin"]} | {c["target"]} | {ranks["base"]} | '
                     f'{ranks["5"]} / {ranks["10"]} / {ranks["20"]} | {ranks["split"]} | {rank} | {route} |')
    lines.extend(["", "— 表示完整目标未进前 32。造句对照只修改临时方案的 max_sentences。"
                  "引擎只接收拼音，答案只用于评分。", "", "## 各组命中数", "",
                  "| 题组 | 方案 | 首选 | 前 7 | 前 32 |", "|---|---|---:|---:|---:|"])
    for suite, title in SUITES.items():
        for mode, label in MODES.items():
            counts = r["totals"][suite][mode]
            nums = [f'{counts[f"top{i}"]}/{counts["n"]}' for i in (1, 7, 32)]
            lines.append(f'| {title} | {label} | ' + " | ".join(nums) + " |")
    lines += ["", "同一拼音的不同语境共用候选，各组有重叠。保留原首选，语义排序留给第三阶段。", "",
              "## 回归检查", ""]
    for mode, label in [("base", "空库"), ("learned", "两句练习后")]:
        for k, change in r["delta"][mode].items():
            lines.append(f'- {label}前 {k} 项，新增 {"、".join(change["gained"]) or "无"}，'
                         f'丢失 {"、".join(change["lost"]) or "无"}。')
    for key, words in r["pins"].items():
        lines.append(f'- 临时置顶 {key}　{"、".join(words)}，增强前后位置相同。')
    lines += ["- 已核对原候选顺序和提交索引，新增路径连续且覆盖完整拼音。搜索后重启再测，原候选未变化。",
              "", "## 性能", "",
              f'{len(r["raw"]["base"])} 种完整输入，每种重复 {r["repeats"]} 次。候选扩展耗时为 '
              + "，".join(f'P{p} {x:.3f} ms' for p, x in r["expand_ms"].items())
              + f'。回放进程峰值 RSS {r["peak_rss_kib"]/1024:.1f} MiB。',
              "", "从最后一个字母按下到得到完整列表，"
              + "，".join(f'P{p} {x:.3f} ms' for p, x in r["final_key_ms"].items()) + "。",
              "", "扩展耗时包含后缀查询、纠错和合并。最后一键耗时另含 Rime 处理和原始候选覆盖区间提取。两者均未计启动、词典建索引、界面与模型。"
              "内存含 Rime、搜索索引和测试结果。"]
    if r["warnings"]:
        lines += ["", "## 运行警告", "", *r["warnings"]]
    lines += ["", "## 逐题完整目标排名", "", "| ID | 输入 | 目标 | 原始 | 增强 | 练习后原始 | 练习后增强 |",
              "|---|---|---|---:|---:|---:|---:|"]
    for k, case in r["cases"].items():
        ranks = [str(r["scores"][k][s]["rank_in_first_32"] or "—")
                 for s in ("base", "expand", "learned", "learned_expand")]
        lines.append(f'| {k} | {case["pinyin"]} | {case["target"]} | ' + ' | '.join(ranks) + ' |')
    return "\n".join(lines) + "\n"


def query(binary, source, shared, keys):
    """Interactive examples do not read answers or create reports."""
    if not all(re.fullmatch("[a-z]{1,128}", k) for k in keys):
        raise ValueError("请输入 1～128 个小写拼音字母")
    with TemporaryDirectory(prefix="ai-ime-query-") as td:
        root = Path(td)
        stage(source, shared, root / "snapshot")
        worker = Worker(root, binary, shared)
        for row in worker.run("query", "expand", keys, 1):
            print(row["pinyin"], "　原首选", row["candidates"][0] if row["candidates"] else "空")
            for i, path in enumerate(row["paths"][:32], 1):
                if path["source"] == "rime":
                    continue
                detail = path["spelling"] if path["edit"] else " ＋ ".join(
                    part["text"] for part in path["parts"])
                print(f'  第 {i} 项　{path["text"]}　（{detail}）')
            if all(p["source"] == "rime" for p in row["paths"][:32]):
                print("  前 32 项无新增候选")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path(os.getenv("AI_IME_REPLAY", ROOT / "build/ime-replay")))
    parser.add_argument("--shared", type=Path, default=Path("/usr/share/rime-data"))
    parser.add_argument("--build-dir", type=Path)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    parser.add_argument("--query", nargs="+", help="仅打印输入拼音的新增候选及来源")
    args = parser.parse_args()
    if not 1 <= args.repeats <= 100:
        parser.error("repeats 需为 1～100")
    try:
        source = args.build_dir or default_build(args.shared)
        if args.query:
            return query(args.binary, source, args.shared, args.query)
        report = run(args.binary, source, args.shared, args.repeats)
        folder = args.output / datetime.now().strftime("phase2-%Y%m%d-%H%M%S-%f")
        folder.mkdir(parents=True)
        (folder / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        summary = markdown(report)
        (folder / "summary.md").write_text(summary)
        print(summary.split("## 运行警告")[0].split("## 逐题")[0], folder)
        if report["missing"] or any(v["lost"] for d in report["delta"].values() for v in d.values()):
            parser.exit(1, "存在验收目标缺失或原有命中退化\n")
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as err:
        parser.exit(2, f"评测失败　{err}\n")


if __name__ == "__main__":
    main()
