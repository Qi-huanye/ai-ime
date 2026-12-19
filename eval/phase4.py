"""Offline comparison on fixed synthetic inputs. No desktop APIs are called."""
from datetime import datetime
import json

from context.session import Grant, Scope, Session
from eval.models import DEFAULT, DIALOGUE, ROOT
from eval.pool import cases, freeze
from eval.phase3 import trial, fingerprint_json
from eval.rank import Ranker
from eval.sandbox import fingerprint


def prepare(rows, enabled):
    session = Session()
    data = {}
    for key, row in rows.items():
        app = row.get("app") or "fixture"
        scope = Scope(app, "test", "entry", key)
        grant = Grant(app, surrounding=True, messages=enabled, topics=enabled)
        ticket = session.begin(scope, grant, row["prefix"], sensitive=False)
        session.collect(ticket, message=lambda: row.get("previous_message"), topic=lambda: row.get("topic"))
        data[key] = dict(row, prefix=session.prefix(ticket))
    return data


def suites():
    yield "original", {k: r for k, r in cases().items() if r["suite"] == "context"}
    # Additional data is optional. No dependence on training packages for the fixed 12 cases.
    from train.dialogue.data import DIR, read, chat_checks
    if (DIR/"rows.jsonl").exists():
        rows, _ = read()
        for label, source in (("unseen", rows), ("chat", chat_checks(rows))):
            yield label, {str(i): dict(r, prefix=r["current"], previous_message=r["previous"])
                          for i, r in enumerate(source) if r["split"] == "unseen"}


def evaluate():
    tests = dict(suites())
    keys = sorted({r["pinyin"] for data in tests.values() for r in data.values()})
    menus = freeze(keys, practice=False)["menus"]["empty"]
    report = {"pool_sha256": fingerprint_json(menus), "results": {}}
    for name, path in (("4M", DEFAULT), ("dialogue", DIALOGUE)):
        if path == DIALOGUE and not path.exists():
            continue
        with Ranker(path, name) as worker:
            if worker.error:
                raise RuntimeError(worker.error)
            results = report["results"][name] = {"sha256": fingerprint(path)}
            for label, data in tests.items():
                by_mode = {}
                for mode in ("current", "context"):
                    inputs = prepare(data, mode == "context")
                    run = trial(worker, menus, inputs, "compact", 1)
                    groups = run["groups"]
                    # Report paired outcomes, never infer the target from the task label.
                    pairs = {}
                    for key, row in data.items():
                        if label == "original" and row["task"] == "环境对照":
                            pair = row["group"]
                        elif row["task"] in ("message", "topic"):
                            pair = row["pair_id"]
                        else:
                            continue
                        pairs.setdefault(pair, []).append(run["details"][key]["proposal"] == row["target"])
                    if any(len(pair) != 2 for pair in pairs.values()):
                        raise ValueError("incomplete pair")
                    record = dict(summary=groups["all"], pairs=[sum(map(all, pairs.values())), len(pairs)],
                                  tasks={k: [v["unlimited"], v["n"]] for k, v in groups.items()
                                         if k.startswith("task/")}, inputs_sha256=fingerprint_json(inputs),
                                  runs=run["runs"])
                    by_mode[mode] = record
                    s = record["summary"]
                    print(name, label, mode, s["unlimited"], s["actual"], "/", s["n"],
                          "pairs", record["pairs"], record["tasks"])
                results[label] = by_mode
    return report


if __name__ == "__main__":
    report = evaluate()
    path = ROOT/"reports"/datetime.now().strftime("phase4-%Y%m%d-%H%M%S-%f")
    path.mkdir(parents=True)
    (path/"results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n")
    print(path)
