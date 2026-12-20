"""Optional NumPy sanity check before fine-tuning. Never writes or trains weights."""
import json
import math
import numpy as np

from .models import DEFAULT, check
from .rank import Ranker


def load_fp32(path=DEFAULT):
    if path == DEFAULT:
        check(DEFAULT, "4M")
    data = path.read_bytes()
    n = int.from_bytes(data[:8], "little")
    header = json.loads(data[8:n+8])
    metadata = header.pop("__metadata__")
    config = json.loads(metadata["config"])
    vocab = {s: i for i, s in enumerate(json.loads(metadata["vocab"]))}
    arrays = {}
    for name, spec in header.items():
        a, b = spec["data_offsets"]
        dtype = {"F32": "<f4", "I8": "i1"}[spec["dtype"]]
        arrays[name] = np.frombuffer(data[n+8+a:n+8+b], dtype=dtype).reshape(spec["shape"])
    weights = {}
    for name, tensor in arrays.items():
        if name.endswith(".scale"):
            continue
        if tensor.dtype == np.int8:
            scale = arrays[name + ".scale"][:, None]
            fp = tensor.astype(np.float32) * scale
            requantized = np.rint(fp / scale).clip(-127, 127).astype(np.int8)
            if not np.array_equal(tensor, requantized):
                raise ValueError(name)
            weights[name] = fp
        else:
            weights[name] = tensor.copy()
    return config, vocab, weights


def score(config, vocab, weights, prefix, candidate):
    # Single causal sequence for checking the scoring boundary and shared output table.
    c = config["n_embd"]
    heads = config["n_head"]
    tokens = [vocab["<bos>"]] + [vocab.get(s, vocab["<unk>"]) for s in prefix + candidate]
    t = len(tokens) - 1
    if not 0 < t <= config["context"] or not candidate:
        raise ValueError("bad input length")
    emb = weights["tok.weight"]
    x = emb[tokens[:-1]] + weights["pos.weight"][:t]

    def norm(value, key):
        u = value - value.mean(axis=-1, keepdims=True)
        u /= np.sqrt((u * u).mean(axis=-1, keepdims=True) + 1e-5)
        return u * weights[key + ".weight"] + weights[key + ".bias"]

    def linear(value, key):
        return value @ weights[key + ".weight"].T + weights[key + ".bias"]

    for i in range(config["n_layer"]):
        block = f"blocks.{i}."
        qkv = linear(norm(x, block + "ln1"), block + "qkv")
        q, k, v = qkv.reshape(t, 3, heads, c // heads).transpose(1, 2, 0, 3)
        a = (q @ k.transpose(0, 2, 1)) / math.sqrt(c // heads)
        a[:, np.triu_indices(t, 1)[0], np.triu_indices(t, 1)[1]] = -np.inf
        a = np.exp(a - a.max(axis=-1, keepdims=True))
        attended = (a / a.sum(axis=-1, keepdims=True)) @ v
        x = x + linear(attended.transpose(1, 0, 2).reshape(t, c), block + "proj")
        z = linear(norm(x, block + "ln2"), block + "fc")
        erf = np.vectorize(math.erf, otypes=[np.float32])
        x = x + linear(z * 0.5 * (1 + erf(z / math.sqrt(2))), block + "out")
    logits = norm(x[len(prefix):], "ln_f") @ emb.T
    logits -= logits.max(axis=1, keepdims=True)
    labels = tokens[-len(candidate):]
    return float(np.mean(logits[np.arange(len(labels)), labels] - np.log(np.exp(logits).sum(axis=1))))


def main():
    cfg, vocab, weights = load_fp32()
    print(cfg, sum(x.size for x in weights.values()), "parameters")
    checks = [("刚试飞完，我想看看这架飞机上的", ["非空", "飞控"]),
              ("刚飞完，帮我导出一份", ["非空日志", "飞控日志"]),
              ("检查后发现四个", ["登记证书不要在", "电机转速不一致"]),
              ("调用函数之前，这个指针必须", ["非空", "飞控"])]
    errors = []
    with Ranker() as worker:
        if worker.error:
            raise RuntimeError(worker.error)
        for prefix, choices in checks:
            menu = [{"text": s, "eligible": True, "protected": False, "trusted": False} for s in choices]
            result = worker.rank(prefix, menu, mode="full", measure=True)
            ref = result["prediction"]["scores"]
            actual = [score(cfg, vocab, weights, prefix, s) for s in choices]
            errors.extend(abs(x - y) for x, y in zip(ref, actual))
            np.testing.assert_allclose(actual, ref, atol=1e-4, rtol=0)
    print(len(errors), "scores, max absolute error", max(errors))


if __name__ == "__main__":
    main()
