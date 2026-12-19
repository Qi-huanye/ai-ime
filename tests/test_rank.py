from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
import unittest

from eval.models import DEFAULT
from eval.phase3 import summarize
from eval.pool import cases, make_menu
from eval.rank import BINARY, Ranker, decision, select_pool


def item(text, **kw):
    return {"text": text, "protected": False, "eligible": True, "supported": True,
            "trusted": False, "cost": 0, **kw}


class RankingRules(unittest.TestCase):
    def test_no_cross_split_spellings(self):
        data = cases()
        previous = {r["pinyin"] for r in data.values() if r["suite"] != "ranking"}
        additional = {r["pinyin"] for r in data.values() if r["suite"] == "ranking"}
        self.assertFalse(previous & additional)

    def test_coverage_does_not_use_character_count(self):
        def path(text, end):
            return {"text": text, "spelling": "xian", "source": "rime", "parts": [{"text": text, "end": end}],
                    "edit": "", "protected": False, "cost": 0, "index": 0}
        options = [path("现", 4), path("西安", 4), path("西", 2), path("现代化", 4)]
        menu = make_menu({"paths": options}, {"paths": options[:2]}, {"现", "西安"})
        self.assertEqual(select_pool(menu, "guarded"), [0, 1])
        self.assertEqual(select_pool(menu, "full"), [0, 1])

    def test_pins_and_partial_leader(self):
        for first in [item("甲", protected=True), item("甲", eligible=False)]:
            for mode in ["reference", "full", "guarded"]:
                self.assertFalse(select_pool([first, item("乙")], mode))

    def test_compact_budget_and_confidence(self):
        self.assertEqual(select_pool([item("词条" * 4), item("短语" * 3)], "compact"), [])
        menu = [item("登记证书", initials=True), item("电机转速"), item("其他术语"), item("尾项")]
        pool = select_pool(menu, "compact")
        self.assertEqual(pool, [0, 1, 2])
        self.assertEqual(decision(menu, pool, {"scores": [-2, -1.1, -3]}, "compact"), 0)
        self.assertEqual(decision(menu, pool, {"scores": [-2, -0.9, -3]}, "compact"), 1)

    def test_margin_and_original_index(self):
        menu = [item("甲", trusted=True), item("乙", supported=False), item("丙", cost=1)]
        pool = select_pool(menu, "guarded")
        self.assertEqual(pool, [0, 2])
        self.assertEqual(decision(menu, pool, {"scores": [-2, -1.4]}, "guarded"), 0)
        self.assertEqual(decision(menu, pool, {"scores": [-2, -1.2]}, "guarded"), 2)
        with self.assertRaises(ValueError):
            decision(menu, pool, {"scores": [0, float("nan")]}, "guarded")
        with self.assertRaises(ValueError):
            decision(menu, pool, {"winner": -1}, "reference")

    def test_missing_and_damaged_weights(self):
        with TemporaryDirectory() as d:
            model = Path(d) / "model"
            for _ in range(2):
                with Ranker(path=model) as worker:
                    self.assertEqual(worker.rank("无", [item("甲"), item("乙")])["winner"], 0)
                    self.assertIsNotNone(worker.error)
                model.write_bytes(b"corrupt")

    def test_timeouts_are_not_wins(self):
        row = {"id": "X", "reason": "timeout", "elapsed_ms": 7, "base": False, "correct": True,
               "effective": False, "present": True, "improved": True, "regressed": False, "winner": 0}
        summary = summarize([row])
        self.assertEqual(summary["unlimited"], 1)
        self.assertEqual(summary["timely"], 0)
        self.assertEqual(summary["actual"], 0)


@unittest.skipUnless(DEFAULT.is_file() and BINARY.is_file(), "run make model ranker")
class RealScoring(unittest.TestCase):
    def setUp(self):
        self.worker = Ranker()
        self.addCleanup(self.worker.close)
        self.assertIsNone(self.worker.error)
        self.menu = [item("非空"), item("飞控")]

    def test_real_score_and_reference(self):
        result = self.worker.rank("这架飞机上的", self.menu, budget=500, measure=True)
        self.assertEqual(len(result["prediction"]["scores"]), 2)
        self.menu[0]["trusted"] = True
        self.assertEqual(self.worker.rank("已提交", self.menu, "reference", 500)["winner"], 0)

    def test_late_result_is_discarded(self):
        self.assertEqual(self.worker.rank("正在试飞", self.menu, budget=0)["reason"], "timeout")
        sleep(0.05)
        self.menu[0]["trusted"] = True
        next_result = self.worker.rank("检查指针", self.menu, "reference", 500)
        self.assertEqual(next_result["reason"], "ok")
        self.assertEqual(next_result["winner"], 0)

    def test_dead_process_falls_back(self):
        self.worker.proc.kill()
        self.worker.proc.wait()
        result = self.worker.rank("测试", self.menu)
        self.assertEqual(result["winner"], 0)
        self.assertEqual(result["reason"], "failed")
