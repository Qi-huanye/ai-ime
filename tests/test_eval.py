import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

from eval.run import DATA, ROOT, SUITES, cases_from, compare, evaluate, measure, score
from eval.sandbox import Worker, default_build, stage

BINARY = Path(os.environ.get("AI_IME_REPLAY", ROOT / "build/ime-replay")).resolve()
SHARED = Path("/usr/share/rime-data")


class Scoring(unittest.TestCase):
    def test_rank_cutoffs(self):
        cases = {k: {"suite": "replay", "pinyin": "a", "target": k}
                 for k in ("1", "7", "8", "32", "33")}
        raw = {"initial": {"a": {"candidates": list(map(str, range(1, 34)))}}}
        rows, totals, _ = evaluate(cases, raw)
        self.assertEqual(totals["replay"]["initial"], {"n": 5, "top1": 1, "top7": 2, "top32": 4})
        self.assertIsNone(rows["33"]["initial"]["rank_in_first_32"])

    def test_exact_match(self):
        self.assertIsNone(score([], "飞控")["first"])
        self.assertEqual(score(["飞控", "日志"], "飞控日志")["result"], "未召回")
        self.assertEqual(score(["非空", "飞控", "飞控"], "飞控")["rank_in_first_32"], 2)

    def test_both_directions(self):
        cases = {k: {"pinyin": "a", "target": k, "suite": "context"} for k in ["甲", "乙"]}
        _, _, changes = evaluate(cases, {"initial": {"a": {"candidates": ["甲"]}},
                                         "after_practice": {"a": {"candidates": ["乙"]}}})
        self.assertEqual(changes, {"improved": ["乙"], "regressed": ["甲"]})

    def test_reference_drift(self):
        ref = {"cases": {"A": {"initial": {"first": "甲", "rank_in_first_32": 1}}}, "practice": []}
        self.assertEqual(compare({"A": {"initial": score(["乙"], "甲")}}, [], ref), ["A/initial"])
        self.assertEqual(compare({"A": {"initial": score(["甲"], "甲")}}, [], ref), [])

    def test_invalid_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            row = {"id": "A", "task": "词", "pinyin": "ci", "target": "词"}
            for name in SUITES:
                (data / (name + ".jsonl")).write_text(json.dumps(row))
            with self.assertRaisesRegex(ValueError, "重复"):
                cases_from(data)
            (data / "replay.jsonl").write_text(json.dumps({**row, "pinyin": "ci\t词"}))
            with self.assertRaisesRegex(ValueError, "replay.jsonl"):
                cases_from(data)

    def test_protocol(self):
        cases = cases_from(DATA)
        ref = json.loads((DATA / "reference.json").read_text())
        self.assertTrue(set(ref["cases"]) <= set(cases))
        self.assertTrue(all("candidates" not in c for c in cases.values()))
        order = json.loads((DATA / "protocol.json").read_text())["latency_order"]
        self.assertEqual(sum(map(len, order)), 103)


class NativeReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.source = default_build(SHARED)
        stage(cls.source, SHARED, cls.root / "snapshot")
        cls.worker = Worker(cls.root, BINARY, SHARED)

    def test_bubblewrap_hides_host_files(self):
        if not self.worker.bwrap:
            self.skipTest("Bubblewrap not installed")
        sentinel = self.root / "private.userdb"
        sentinel.write_text("private")
        probe = self.root / "probe"
        forbidden = [sentinel, Path.home() / ".local/share/fcitx5/rime"]
        probe.write_text("#!/bin/sh\nset -eu\n" + "".join(
            f"test ! -e {shlex.quote(str(path))}\n" for path in forbidden)
            + "test -r build/rime_ice.schema.yaml\ntest -w user\n"
            + """echo '{"librime":"probe","rows":[{"pinyin":"a"}]}'\n""")
        probe.chmod(0o700)
        worker = Worker(self.root, probe, SHARED)
        worker.run("sandbox-test", "replay", ["a"])
        self.assertEqual(worker.version, "probe")

    def test_refuses_unisolated_run(self):
        result = subprocess.run([BINARY, SHARED, "replay"], input="ci\n", text=True,
                                capture_output=True, cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("private sandbox", result.stderr)

    def test_private_learning(self):
        def candidates(profile):
            row, = self.worker.run(profile, "replay", ["feikong"])
            self.assertEqual(len(row["key_us"]), 7)
            return row["candidates"]
        before = candidates("empty")
        self.assertGreaterEqual(len(before), 2)
        self.assertLessEqual(len(before), 32)
        target = before[1]
        result, = self.worker.run("trained", "practice", ["feikong\t" + target])
        self.assertEqual(result["commit"], target)
        self.assertEqual(result["steps"][0]["rank"], 2)
        self.assertEqual(candidates("trained")[0], target)
        self.assertEqual(candidates("empty"), before)
        self.assertFalse(any((self.root / "snapshot").glob("*.userdb")))

    def test_missing_path_aborts(self):
        with self.assertRaisesRegex(RuntimeError, "Practice path unavailable"):
            self.worker.run("invalid", "practice", ["ci\t__missing__"])

    def test_bench(self):
        data = measure(self.worker, ["ci"], 1, 2)
        self.assertEqual(set(data), {"7", "32"})
        for run, in data.values():
            self.assertEqual(run["n"], 4)
            self.assertGreater(run["peak_rss_kib"], 0)
            self.assertLessEqual(run["p50_us"], run["p99_us"])

    def test_override_only_affects_snapshot(self):
        schema = self.source / "rime_ice.schema.yaml"
        old = schema.read_bytes()
        dest = self.root / "modified"
        stage(self.source, SHARED, dest, 5)
        self.assertIn("  max_sentences: 5\n", (dest / schema.name).read_text())
        self.assertEqual(schema.read_bytes(), old)
