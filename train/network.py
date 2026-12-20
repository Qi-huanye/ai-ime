"""Trainable character LM matching the pinned 4M CPU scorer."""
from pathlib import Path
import json
import torch
from torch import nn
import torch.nn.functional as F
from safetensors.torch import save_file

from eval.models import DEFAULT, MODELS
from eval.verify_4m import load_fp32
from eval.rank import POLICY


class Block(nn.Module):
    def __init__(self, width, heads):
        super().__init__()
        self.heads = heads
        self.ln1 = nn.LayerNorm(width)
        self.ln2 = nn.LayerNorm(width)
        self.qkv = nn.Linear(width, width * 3)
        self.proj = nn.Linear(width, width)
        self.fc = nn.Linear(width, width * 4)
        self.out = nn.Linear(width * 4, width)

    def forward(self, x):
        b, t, w = x.shape
        q, k, v = self.qkv(self.ln1(x)).view(b, t, 3, self.heads, w // self.heads).permute(2, 0, 3, 1, 4)
        att = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        y = x + self.proj(att.transpose(1, 2).reshape(b, t, w))
        return y + self.out(F.gelu(self.fc(self.ln2(y))))


class CharLM(nn.Module):
    def __init__(self, path=DEFAULT):
        super().__init__()
        cfg, self.vocab, weights = load_fp32(path)
        width = cfg["n_embd"]
        self.tok = nn.Embedding(cfg["vocab"], width)
        self.pos = nn.Embedding(cfg["context"], width)
        self.blocks = nn.Sequential(*(Block(width, cfg["n_head"]) for _ in range(cfg["n_layer"])))
        self.ln_f = nn.LayerNorm(width)
        self.load_state_dict({k: torch.from_numpy(v) for k, v in weights.items()}, strict=True)

    def forward(self, ids, positions, labels, group, sizes):
        hidden = self.tok(ids) + self.pos.weight[:ids.shape[1]]
        encoded = self.ln_f(self.blocks(hidden))
        # Only project positions that predict a candidate character. The prefix
        # does receive gradient through causal attention, but is never a label.
        logits = F.linear(encoded.flatten(0, 1)[positions], self.tok.weight)
        score = -F.cross_entropy(logits, labels, reduction="none")
        return score.new_zeros(sizes.size()).index_add_(0, group, score) / sizes


def encode(model, rows):
    """Ragged groups of 2..4 candidates. A BOS predicts the first token at empty context."""
    sequences, positions, labels, group, sizes, slots, targets = [], [], [], [], [], [], []
    vocab = model.vocab
    for i, row in enumerate(rows):
        choices = row["choices"]
        limit = POLICY["max_total_chars"] - sum(map(len, choices))
        if not (2 <= len(choices) <= 4 and limit > 0):
            raise ValueError("invalid candidate group")
        prefix = row["prefix"][-limit:]
        targets.append(choices.index(row["target"]))
        for j, word in enumerate(choices):
            seq = [vocab["<bos>"]] + [vocab.get(ch, vocab["<unk>"]) for ch in prefix+word]
            start = len(prefix)
            group.extend([len(sequences)] * len(word))
            positions.extend(range(start, start + len(word)))
            labels.extend(seq[start+1:])
            sequences.append(seq[:-1])
            sizes.append(len(word))
            slots.append(i * 4 + j)
    width = max(map(len, sequences))
    padded = [s + [0] * (width-len(s)) for s in sequences]
    pos = [g * width + p for g, p in zip(group, positions)]
    return tuple(torch.tensor(x, dtype=torch.long) for x in (padded, pos, labels, group, sizes, slots, targets))


def step(model, batch):
    values = model(*batch[:5])
    slots, targets = batch[-2:]
    scores = values.new_full((len(targets) * 4,), -torch.inf).scatter(0, slots, values).view(-1, 4)
    # A small target language loss keeps absolute probabilities from drifting.
    ranking = F.cross_entropy(scores, targets)
    nll = -scores.gather(1, targets[:, None]).mean()
    return ranking + 0.1 * nll, ranking.detach(), scores


def export(model, path, dataset_hash, updates, source="Rime Ice dictionary phrases", *, template=DEFAULT):
    path = Path(path)
    if path.resolve() in (DEFAULT.resolve(), template.resolve()):
        raise ValueError("refusing to overwrite base model")
    with template.open("rb") as f:
        header = json.loads(f.read(int.from_bytes(f.read(8), "little")))
    meta = header["__metadata__"].copy()
    meta["base_validation_loss"] = meta.pop("validation_loss")
    meta["fine_tuning_steps"] = str(updates)
    meta["base_sha256"] = MODELS["4M"][2]
    meta["dataset_sha256"] = dataset_hash
    meta["attribution"] += f" Local experimental fine-tune on {source} and isolated Rime candidates. Not cleared for redistribution."
    out = {}
    for name, param in model.state_dict().items():
        x = param.cpu().float().contiguous()
        if not torch.isfinite(x).all():
            raise ValueError("non-finite parameter")
        if header[name]["dtype"] == "I8":
            scale = x.abs().amax(dim=1).clamp_min(1e-8) / 127
            out[name] = torch.round(x / scale[:, None]).clamp(-127, 127).to(torch.int8)
            out[name+".scale"] = scale
        else:
            out[name] = x
    if set(out) != set(header) - {"__metadata__"}:
        raise ValueError("export tensor mismatch")
    save_file(out, str(path), metadata=meta)
