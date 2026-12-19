"""Evaluate the selected epoch once on untouched spelling families and the original regression set."""
from collections import Counter
from datetime import datetime
import argparse
import json
import shutil

import torch
from safetensors.torch import load_file

from eval.models import DEFAULT, DAMPED, MODELS, ROOT, TUNED
from eval.phase3 import fingerprint_json, trial
from eval.pool import cases, freeze
from eval.rank import BINARY, Ranker, decision, select_pool
from eval.sandbox import fingerprint
from .data import DIR
from .fit import predict, read
from .network import CharLM


def register(fit, folder, destination):
    for name, digest in (("examples.jsonl", "examples_sha256"), ("menus.json", "menus_sha256"),
                         ("best-fp32.safetensors", "fp32_sha256"), ("tuned.safetensors", "int8_sha256")):
        if fingerprint((folder if name.endswith(".safetensors") else DIR)/name) != fit[digest]:
            raise ValueError(f"training artifact changed: {name}")
    tmp = destination.with_suffix(".tmp")
    shutil.copyfile(folder/"tuned.safetensors", tmp)
    tmp.replace(destination)
    manifest = {**fit, "size": destination.stat().st_size, "base": MODELS["4M"][2]}
    destination.with_suffix(".json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def compare(data, menus, net, rounds, destination):
    # Full denominator includes failed generation, missing shortlist and protected leaders.
    group = {}
    for name, path in (("4M", DEFAULT), ("local", destination)):
        with Ranker(path, "damped" if path == DAMPED else name) as worker:
            if worker.error:
                raise RuntimeError(worker.error)
            out = trial(worker, menus, data, "compact", rounds)
            group[name] = {"summary": out["groups"]["all"], "metrics": out["groups"],
                           "memory": worker.memory_kib(), "load_ms": worker.load_ms,
                           "details": out["details"], "runs": out["runs"]}
    # Use identical candidate indices and guard rules for the FP32 checkpoint.
    # The extra label here is a placeholder for batching, not the held-out answer.
    prepared = []
    for k, row in data.items():
        menu = menus[row["pinyin"]]
        inds = select_pool(menu, "compact")
        if inds:
            words = [menu[i]["text"] for i in inds]
            prepared.append(dict(id=k, prefix=row["prefix"], choices=words, target=words[0]))
    values, _ = predict(net, prepared)
    fp = {k: menu[0]["text"] for k, menu in ((k, menus[r["pinyin"]]) for k, r in data.items())}
    for row, scores in zip(prepared, values, strict=True):
        k = row["id"]
        menu = menus[data[k]["pinyin"]]
        winner = decision(menu, select_pool(menu, "compact"), {"scores": scores}, "compact")
        fp[k] = menu[winner]["text"]
    details = {}
    for k, row in data.items():
        before = group["4M"]["details"][k]
        after = group["local"]["details"][k]
        if before["indices"] != after["indices"]:
            raise RuntimeError("model comparison used unequal pools")
        details[k] = {"base": before["before"], "original": before["proposal"],
                      "float": fp[k], "tuned": after["proposal"], "gold": row["target"],
                      "task": row["task"], "key": row["pinyin"], "prefix": row["prefix"]}
    def stats(rows):
        counts = {name: sum(r[name] == r["gold"] for r in rows)
                  for name in ("base", "original", "float", "tuned")}
        counts.update(n=len(rows), gains=sum(r["original"] != r["gold"] == r["tuned"] for r in rows),
                      losses=sum(r["original"] == r["gold"] != r["tuned"] for r in rows),
                      quant_changes=sum(r["float"] != r["tuned"] for r in rows))
        return counts
    group["summary"] = stats(list(details.values()))
    group["tasks"] = {t: stats([r for r in details.values() if r["task"] == t])
                      for t in sorted({r["task"] for r in details.values()})}
    group["decisions"] = details
    return group


def report_text(r):
    cfg = r["fit"]
    lines = ["# 4M 专项微调实测", "", f'{r["time"]} · PyTorch {cfg["torch"]} · CPU · 4,254,720 个可训练参数',
             "", "## 训练与选轮", "",
             f'从原始 INT8 权重按行还原，词表与输出投影共享。使用 {cfg["train_count"]} 组真实候选，'
             f'其中 {cfg["nonleader"]} 组答案原本不在首位。全参数 AdamW，学习率上限 {cfg["settings"]["lr"]}，'
             f'每批 {cfg["settings"]["batch"]} 组，训练约 {cfg["seconds"]:.1f} 秒。按验证集首选命中选第 {cfg["selected"]["epoch"]} 轮，同分时取排序损失较低者。',
             "", "训练构成为" + "、".join(f'{k} {v} 组' for k, v in cfg["tasks"].items()) + "。", "",
             "| 轮次 | 训练排序损失 | 验证排序损失 | 验证命中 |", "|---|---:|---:|---:|"]
    for i, row in enumerate([cfg["before"], *cfg["history"]]):
        training = f'{row["train_ce"]:.4f}' if i else "—"
        lines.append(f'| {i} | {training} | {row["ce"]:.4f} | {row["policy_hits"]}/{row["n"]} |')
    lines += ["", "验证集只统计目标进评分短名单的样本。以下测试保留未生成和未入围的样本。"
              "三个模型使用相同候选、短名单及决策阈值。改对、改错均相对于原始 4M。", "",
              "## 不限时首选命中数", "",
              "| 数据 | 题数 | 不用模型 | 原 4M | 微调 FP32 | 微调 INT8 | 改对 | 改错 | 量化改变首选 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    labels = {"test": "独立词组", "empty": "原题空库", "learned": "原题练习后"}
    for name, label in labels.items():
        grp = r["results"][name]
        for title, s in [(label, grp["summary"]), *([] if name != "test" else grp["tasks"].items())]:
            lines.append(f'| {title} | ' + " | ".join(str(s[k]) for k in
                         ("n", "base", "original", "float", "tuned", "gains", "losses", "quant_changes")) + " |")
    lines += ["", "## CPU 计时与超时回退", "",
              "| 数据 | INT8 | 5 ms 回退后命中 | 按时返回 | P95 (ms) | 峰值 RSS (MiB) |",
              "|---|---|---:|---:|---:|---:|"]
    for name, label in labels.items():
        for model, model_label in (("4M", "原版"), ("local", "微调")):
            entry = r["results"][name][model]
            s = entry["summary"]
            lines.append(f'| {label} | {model_label} | {s["actual"]}/{s["n"]} ({s["actual"]/s["n"]:.1%}) | '
                         f'{s["timely"]}/{s["calls"]} | {s["percentiles_ms"]["95"]:.3f} | {entry["memory"]["VmHWM"]/1024:.1f} |')
    lines += ["", "独立词组每题一次，原有 80 题空库及练习后各五次。每次都完整计入输赢，只有进入模型的请求计按时率。"
              "使用 CPU 独立评分进程，含通信，不含取词、加载、桌面显示。超时沿用原引擎首选。", "",
              "## 数据边界", "",
              "使用本机雾凇 base 和 ext 中带注音的词组，将前部作前缀、最后两三个字作目标。拼音家族、目标词跨集合隔离。"
              "原 80 题的拼音和目标词均未进入微调数据。过滤相同拼音与近端前缀冲突的标签。"
              "同一词组可能派生多个拼写，题目并非相互独立。没有采集私人输入。原预训练所见内容未知。"
              "词典补全与真实聊天有差距，权重和派生数据仅供本机实验，尚未核查再发布条件。", "",
              "| 集合 | 目标入围 | 已生成未入围 | 未生成 |", "|---|---:|---:|---:|"]
    for split, c in r["counts"].items():
        lines.append(f'| {split} | {c.get("ok",0)} | {c.get("not_shortlisted",0)} | {c.get("not_generated",0)} |')
    lines += ["", "## 原有回归题的变化", ""]
    for name in ("empty", "learned"):
        changed = [f'{k}（{d["original"]} → {d["tuned"]}，目标为{d["gold"]}）'
                   for k, d in r["results"][name]["decisions"].items() if d["original"] != d["tuned"]]
        lines.append(f'- {labels[name]}　' + ("、".join(changed) or "无变化"))
    lines += ["", f'微调 INT8 文件共 {r["bytes"]:,} 字节。校验值为 {cfg["int8_sha256"]}。']
    if "fraction" in cfg:
        lines[0] = "# 4M 缩小更新幅度的追加实验"
        lines[2:2] = [f'沿用第 {cfg["selected"]["epoch"]} 轮浮点参数，保留 {cfg["fraction"]:.0%} 更新量后重新量化。'
                      '在验证集上按 12.5%、25%、50%、75%、100% 顺序，选第一个提升至少 1 个百分点的比例。'
                      '本实验在观察到全量更新的回归后追加，重复使用相同测试集，属于探索性结果。下表中的微调版均指缩小更新后的版本。', ""]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--damped", action="store_true")
    args = parser.parse_args()
    folder = DIR/"conservative" if args.damped else DIR
    destination = DAMPED if args.damped else TUNED
    torch.set_num_threads(4)
    rows, menus = read()
    cfg = json.loads((folder/"fit.json").read_text())
    register(cfg, folder, destination)
    net = CharLM()
    net.load_state_dict(load_file(str(folder/"best-fp32.safetensors")))
    net.eval()
    data = cases()
    pool = freeze(list(dict.fromkeys(c["pinyin"] for c in data.values())))
    held = {f"T{i}": {**r, "suite": "test"} for i, r in enumerate(rows) if r["split"] == "test"}
    stats = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
             "fit": cfg, "bytes": destination.stat().st_size, "original": MODELS["4M"][2],
             "ranker": fingerprint(BINARY), "regression_pool_sha256": fingerprint_json(pool["menus"]),
             "counts": {s: dict(Counter(r["status"] for r in rows if r["split"] == s))
                        for s in ("train", "valid", "test")}, "results": {}}
    for group, m, c, repeats in [("test", menus, held, 1), ("empty", pool["menus"]["empty"], data, 5),
                                 ("learned", pool["menus"]["learned"], data, 5)]:
        result = compare(c, m, net, repeats, destination)
        stats["results"][group] = result
        print(group, result["summary"], flush=True)
    out = ROOT/"reports"/datetime.now().strftime("tuned-%Y%m%d-%H%M%S-%f")
    out.mkdir()
    (out/"results.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2)+"\n")
    (out/"summary.md").write_text(report_text(stats))
    print(out)


if __name__ == "__main__":
    main()
