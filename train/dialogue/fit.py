"""Paired context fine-tune, starting from the pinned original 4M."""
import json
import random
from time import perf_counter

import torch
from torch.nn import functional as F
from safetensors.torch import load_file, save_file

from eval.models import DIALOGUE, MODELS, check
from eval.sandbox import fingerprint
from train.fit import batches, evaluate
from train.network import CharLM, encode, step, export
from .data import DIR, SEED, SOURCE, read

EPOCHS, PAIRS, LR = 6, 16, 3e-5


def contrast(scores, labels):
    # Reward flipping the relative preference when the context switches.
    positive = scores.gather(1, labels[:, None])
    opposite = scores.gather(1, labels.reshape(-1, 2).flip(1).reshape(-1, 1))
    gap = (positive - opposite).reshape(-1, 2).sum(dim=1)
    return F.softplus(1.0 - gap).mean()


def fit():
    torch.set_num_threads(6)
    torch.set_num_interop_threads(1)
    torch.manual_seed(SEED)
    rng = random.Random(SEED)
    rows, menus = read()
    train = [r for r in rows if r["split"] == "train"]
    valid = [r for r in rows if r["split"] == "valid"]
    pairs = list(batches(train, 2))
    for left, right in pairs:
        if left["pair_id"] != right["pair_id"] or left["choices"] != right["choices"]:
            raise ValueError("unpaired training group")
    net = CharLM()
    optimizer = torch.optim.AdamW(net.parameters(), lr=LR, weight_decay=0.01, foreach=True)
    report = dict(base=MODELS["4M"][2], torch=torch.__version__, seed=SEED, batch_pairs=PAIRS,
                  lr=LR, epochs=EPOCHS, train_count=len(train), source_sha256=fingerprint(SOURCE),
                  rows_sha256=fingerprint(DIR/"rows.jsonl"), before=evaluate(net.eval(), valid, menus),
                  history=[], parameters=sum(p.numel() for p in net.parameters()))
    print("initial", report["before"], flush=True)
    steps = 0
    start = perf_counter()
    best_path = DIR/"best.safetensors"
    for epoch in range(1, EPOCHS+1):
        rng.shuffle(pairs)
        net.train()
        running = 0.
        for batch in batches(pairs, PAIRS):
            group = [row for pair in batch for row in pair]
            steps += 1
            optimizer.param_groups[0]["lr"] = LR * min(steps / 10, 1.) * (1 - 0.8*(epoch-1)/EPOCHS)
            optimizer.zero_grad(set_to_none=True)
            encoded = encode(net, group)
            loss, ce, scores = step(net, encoded)
            loss = loss + 0.3 * contrast(scores, encoded[-1])
            loss.backward()
            norm = torch.nn.utils.clip_grad_norm_(net.parameters(), 1., error_if_nonfinite=True)
            if steps == 1:
                if not norm.item() or any(p.grad is None for p in net.parameters()):
                    raise ValueError("missing gradient")
                report["first_grad_norm"] = norm.item()
            optimizer.step()
            running += ce.item() * len(group)
        result = dict(evaluate(net.eval(), valid, menus), epoch=epoch, steps=steps,
                      train_ce=running/len(train))
        report["history"].append(result)
        print(result, flush=True)
        if epoch == 1 or (result["policy_hits"], -result["ce"]) > (best["policy_hits"], -best["ce"]):
            best = result
            save_file(net.state_dict(), str(best_path))
    net.load_state_dict(load_file(str(best_path)))
    report.update(seconds=perf_counter()-start, best=best)
    export(net, DIALOGUE, report["rows_sha256"], best["steps"], "synthetic paired dialogue scenes")
    report.update(size=DIALOGUE.stat().st_size, int8_sha256=fingerprint(DIALOGUE))
    DIALOGUE.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    check(DIALOGUE, "dialogue")
    print("selected", best, "seconds", report["seconds"])


if __name__ == "__main__":
    fit()
