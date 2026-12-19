import os
from pathlib import Path
import tempfile
import unittest

from eval.phase2 import batch, compare_ranks, pin_check, verify_menu
from eval.run import ROOT
from eval.sandbox import Worker, default_build, stage

BINARY = Path(os.getenv("AI_IME_REPLAY", ROOT / "build/ime-replay"))
SHARED = Path("/usr/share/rime-data")


class CandidateSearch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        stage(default_build(SHARED), SHARED, root / "snapshot")
        cls.worker = Worker(root, BINARY, SHARED)
        cls.keys = ["feikongrizhi", "djzsbyz", "dianjizhuasu", "djzhuansubyz",
                    "dianjizhuansu", "dianji", "nihao", "xiexiein"]
        cls.before = batch(cls.worker, "control", cls.keys)
        cls.after = batch(cls.worker, "enhanced", cls.keys, "expand")

    def path(self, key, target):
        row = self.after[key]
        i = row["candidates"][:32].index(target)
        return row["paths"][i]

    def test_real_recall(self):
        for k, goal in [("feikongrizhi", "飞控日志"), ("djzsbyz", "电机转速不一致"),
                        ("djzhuansubyz", "电机转速不一致")]:
            p = self.path(k, goal)
            if goal not in self.before[k]["candidates"]:
                self.assertEqual(p["source"], "split")
                self.assertGreaterEqual(len(p["parts"]), 2)
                self.assertEqual(p["cost"], 0)

    def test_insert(self):
        path = self.path("dianjizhuasu", "电机转速")
        if path["source"] != "rime":
            self.assertEqual(path["edit"], "insert")
            self.assertEqual(path["spelling"], "dianjizhuansu")
            self.assertEqual(path["offset"], 10)

    def test_preserves_originals(self):
        verify_menu(self.before, self.after)
        for key in self.keys:
            self.assertEqual(self.before[key]["candidates"][0], self.after[key]["candidates"][0])

    def test_no_learning(self):
        again = batch(self.worker, "enhanced", self.keys)
        for key in self.keys:
            self.assertEqual(self.before[key]["candidates"], again[key]["candidates"])

    def test_real_pins(self):
        self.assertEqual(len(pin_check(default_build(SHARED), SHARED, BINARY)["dianji"]), 5)

    def test_gate_flags_lost_rank(self):
        rows = {"test": {"a": {"rank_in_first_32": 7}, "b": {"rank_in_first_32": 8}}}
        self.assertEqual(compare_ranks(rows, "a", "b", 7)["lost"], ["test"])
        self.assertEqual(compare_ranks(rows, "a", "b", 32)["lost"], [])
