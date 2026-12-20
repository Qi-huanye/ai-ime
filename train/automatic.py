"""Idle-only CPU fit and validation. The child cannot select a deployed model."""
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import socket
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from eval.models import check
from personalization import adaptive
from service.features import ranking_model
from service.ranking import Page


def public_cases():
    groups = defaultdict(list)
    for line in (ROOT/"train/dialogue/scenes.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            code, _, word, _, _, _, _, prompt, _ = line.split("|")
            groups[code].append((prompt, word))
    cases = []
    for pair in groups.values():
        for (prefix, word), (_, rival) in (pair, pair[::-1]):
            cases.append(dict(prefix=prefix[-12:], choices=[rival, word], target=word))
    if len(cases) != 160:
        raise ValueError("missing controls")
    return cases


def replay(root, path, cases):
    """Use the real quantized page scorer and sorting policy, with habits held out."""
    hits = []
    db = sqlite3.connect((root/"completion.db").as_uri()+"?mode=ro", uri=True)
    try:
        client, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with client, child:
            client.settimeout(3)
            with subprocess.Popen([root/"ime-ranker", path, "--page"], stdin=child,
                                  stderr=subprocess.DEVNULL) as proc:
                child.close()
                try:
                    for i, row in enumerate(cases):
                        prefix = row["prefix"]
                        page = Page.create(str(i), row["choices"], prefix, db)
                        client.send(page.request(prefix).encode())
                        order = page.response(client.recv(2048).decode()).split("\t")
                        hits.append(page.words[int(order[1])] == row["target"])
                finally:
                    if proc.poll() is None:
                        proc.terminate()
    finally:
        db.close()
    return hits


def better(old, new, private):
    if len(old) != len(new) or len(old) != private+160 or private < adaptive.MIN_TEST:
        return False
    # No new errors on a previously correct personal or general control.
    return (sum(new[:private]) > sum(old[:private])
            and not any(a and not b for a, b in zip(old, new)))


def fit(root, parent, train, path):
    import torch
    from train.network import CharLM, encode, export, step

    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(81)
    net = CharLM(parent)
    net.requires_grad_(False)
    last = net.blocks[-1]
    last.requires_grad_(True)
    opt = torch.optim.AdamW(last.parameters(), lr=3e-5, weight_decay=0.)
    rng = random.Random(81)
    steps = 0
    for _ in range(2):
        rng.shuffle(train)
        for start in range(0, len(train), 12):
            batch = encode(net, train[start:start+12])
            opt.zero_grad(set_to_none=True)
            loss, _, _ = step(net, batch)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(last.parameters(), .5, error_if_nonfinite=True)
            opt.step()
            steps += 1
    export(net, path, "private", steps, "local confirmed choices",
           template=root/"reranker-4M.safetensors")


def fingerprint(train, test):
    return sha256(json.dumps([train, test], sort_keys=True).encode()).hexdigest()


def run(root, tmp):
    check(root/"reranker-4M.safetensors", "4M")
    _, train, test = adaptive.samples(root)
    if not adaptive.enabled(root) or not adaptive.ready(train, test):
        return
    parent = ranking_model(root)
    path = tmp/"candidate.safetensors"
    controls = public_cases()
    # Exclude exact control examples from training, even on a coincidental match.
    held = {(r["prefix"], r["target"]) for r in test + controls}
    usable = [r for r in train if (r["prefix"], r["target"]) not in held]
    if not adaptive.ready(usable, test):
        return
    fit(root, parent, usable, path)
    old = replay(root, parent, test+controls)
    new = replay(root, path, test+controls)
    n = len(test)
    adaptive.write(tmp/"report.json", dict(accepted=better(old, new, n), parent=parent.name,
                   dataset=fingerprint(train, test), train=len(usable), test=n,
                   personal=[sum(old[:n]), sum(new[:n])], general=[sum(old[n:]), sum(new[n:])],
                   sha256=sha256(path.read_bytes()).hexdigest()))


if __name__ == "__main__":
    os.umask(0o077)
    run(ROOT, Path(sys.argv[1]))
