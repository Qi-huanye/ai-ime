"""Choose the smallest update with at least one percentage point of validation gain."""
import json
from pathlib import Path
import torch
from safetensors.torch import load_file, save_file
from .fit import read, evaluate
from .data import DIR
from .network import CharLM, export
from eval.sandbox import fingerprint


def select_update():
    torch.set_num_threads(5)
    rows, menus = read()
    valid = [r for r in rows if r["split"] == "valid" and r["status"] == "ok"]
    report = json.loads((DIR/"fit.json").read_text())
    if fingerprint(DIR/"best-fp32.safetensors") != report["fp32_sha256"]:
        raise ValueError("checkpoint digest changed")
    base = CharLM().state_dict()
    trained = load_file(str(DIR/"best-fp32.safetensors"))
    net = CharLM().eval()
    results = {}
    for fraction in (0.125, 0.25, 0.5, 0.75, 1.0):
        net.load_state_dict({k: torch.lerp(base[k], trained[k], fraction) for k in base})
        metrics = evaluate(net, valid, menus)
        results[str(fraction)] = metrics
        print(fraction, metrics, flush=True)
        if (metrics["policy_hits"] - report["before"]["policy_hits"]) / len(valid) >= 0.01:
            break
    else:
        raise ValueError("no update passed the validation threshold")
    folder = DIR / "conservative"
    folder.mkdir(exist_ok=True)
    save_file(net.state_dict(), str(folder/"best-fp32.safetensors"))
    export(net, folder/"tuned.safetensors", report["examples_sha256"], report["selected"]["steps"])
    report.update(fraction=fraction, interpolation=results, fp32_sha256=fingerprint(folder/"best-fp32.safetensors"),
                  int8_sha256=fingerprint(folder/"tuned.safetensors"))
    (folder/"fit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    select_update()
