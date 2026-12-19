"""Full-parameter CPU fine-tuning. The test split is never scored during selection."""
import argparse
import json
import math
import random
from collections import Counter
from time import perf_counter

import torch
from safetensors.torch import save_file, load_file
from eval.rank import select_pool, decision
from eval.sandbox import fingerprint
from .data import DIR, SEED, assert_disjoint
from .network import CharLM, encode, step, export


def read():
    rows = [json.loads(s) for s in (DIR/"examples.jsonl").read_text().splitlines()]
    assert_disjoint(rows)
    menus = json.loads((DIR/"menus.json").read_text())["menus"]
    for r in rows:
        menu = menus[r["pinyin"]]
        indices = select_pool(menu, "compact")
        if indices != r["indices"] or [menu[i]["text"] for i in indices] != r["choices"]:
            raise ValueError("candidate snapshot does not match scoring policy")
    return rows, menus


def batches(rows, size):
    for i in range(0, len(rows), size):
        yield rows[i:i+size]


@torch.no_grad()
def predict(model, rows):
    values, losses = [], []
    for group in batches(rows, 48):
        _, loss, scores = step(model, encode(model, group))
        losses.append(float(loss) * len(group))
        values.extend(v[:len(row["choices"])] for row, v in zip(group, scores.tolist()))
    return values, sum(losses) / len(rows)


def evaluate(model, rows, menus):
    values, loss = predict(model, rows)
    correct = raw = 0
    for row, scores in zip(rows, values):
        menu = menus[row["pinyin"]]
        pick = decision(menu, row["indices"], {"scores": scores}, "compact")
        correct += menu[pick]["text"] == row["target"]
        raw += row["choices"][scores.index(max(scores))] == row["target"]
    return {"n": len(rows), "policy_hits": correct, "raw_hits": raw, "ce": loss}


def fit(args):
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    torch.manual_seed(SEED)
    rng = random.Random(SEED)
    rows, menus = read()
    train = [r for r in rows if r["split"] == "train" and r["status"] == "ok"]
    valid = [r for r in rows if r["split"] == "valid" and r["status"] == "ok"]
    rng.shuffle(train)
    rare = [r for r in train if r["task"] != "全拼"][:args.limit//3]
    train = rare + [r for r in train if r["task"] == "全拼"][:args.limit-len(rare)]
    rng.shuffle(train)
    if len(train) < 2000 or not valid:
        raise ValueError("insufficient eligible groups")
    report = {"settings": vars(args), "seed": SEED, "torch": torch.__version__,
              "examples_sha256": fingerprint(DIR/"examples.jsonl"),
              "menus_sha256": fingerprint(DIR/"menus.json"),
              "train_count": len(train), "tasks": dict(Counter(r["task"] for r in train)),
              "nonleader": sum(r["target"] != r["choices"][0] for r in train), "history": []}
    print(report, flush=True)
    net = CharLM()
    params = sum(p.numel() for p in net.parameters() if p.requires_grad)
    if params != 4254720:
        raise ValueError("incorrect model shape")
    # Sanity-check alignment on training examples using the deployed Rust scorer.
    from eval.rank import Ranker
    checks = train[:8]
    scores, _ = predict(net, checks)
    errors = []
    with Ranker() as base:
        for r, fp in zip(checks, scores):
            out = base.rank(r["prefix"], menus[r["pinyin"]], "compact", measure=True)
            ref = out["prediction"]["scores"]
            errors.extend(abs(x-y) for x, y in zip(ref, fp, strict=True))
    report["max_initial_error"] = max(errors)
    if max(errors) > 0.0002:
        raise ValueError("forward verification failed")
    report["before"] = evaluate(net, valid, menus)
    print("before", report["before"], "max score error", max(errors), flush=True)
    optimizer = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=0.01, foreach=True)
    steps = 0
    best = None
    total_steps = args.epochs * math.ceil(len(train) / args.batch)
    start = perf_counter()
    for epoch in range(1, args.epochs + 1):
        rng.shuffle(train)
        net.train()
        running = 0
        for group in batches(train, args.batch):
            steps += 1
            rate = args.lr * min(steps / 10, 1.0) * (1 - 0.8 * steps / total_steps)
            optimizer.param_groups[0]["lr"] = rate
            optimizer.zero_grad(set_to_none=True)
            loss, ce, _ = step(net, encode(net, group))
            loss.backward()
            norm = torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0, error_if_nonfinite=True)
            if steps == 1:
                if not norm.item() or any(p.grad is None for p in net.parameters()):
                    raise ValueError("missing gradient")
                report["first_grad_norm"] = norm.item()
            optimizer.step()
            running += ce.item() * len(group)
            if steps % 25 == 0:
                print(steps, "/", total_steps, "elapsed", round(perf_counter()-start, 1), flush=True)
        result = evaluate(net.eval(), valid, menus)
        result.update(epoch=epoch, train_ce=running/len(train), steps=steps)
        report["history"].append(result)
        print(result, flush=True)
        metric = (result["policy_hits"], -result["ce"])
        if best is None or metric > best:
            best = metric
            report["selected"] = result
            save_file(net.state_dict(), str(DIR/"best-fp32.safetensors"))
    net.load_state_dict(load_file(str(DIR/"best-fp32.safetensors")))
    export(net, DIR/"tuned.safetensors", report["examples_sha256"], report["selected"]["steps"])
    report["seconds"] = perf_counter() - start
    report["int8_sha256"] = fingerprint(DIR/"tuned.safetensors")
    report["fp32_sha256"] = fingerprint(DIR/"best-fp32.safetensors")
    (DIR/"fit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print("saved", report["int8_sha256"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--limit", type=int, default=4096)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--batch", type=int, default=32)
    fit(parser.parse_args())
