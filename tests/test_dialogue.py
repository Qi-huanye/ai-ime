import unittest

from eval.context import compose
from eval.models import DIALOGUE, check
from eval.pool import cases
from eval.rank import POLICY
from train.dialogue.data import DIR, chat_checks, read, scenes


class Dialogue(unittest.TestCase):
    def test_context(self):
        self.assertEqual(compose("好的"), "好的")
        self.assertEqual(compose("", topic="邮件"), "邮件")
        self.assertEqual(compose("好的", "在吗？", "邮件"), "在吗，好的")

    def test_sources(self):
        pairs = scenes()
        self.assertGreaterEqual(len(pairs), 80)
        self.assertFalse(set(pairs) & {r["pinyin"] for r in cases().values()})
        self.assertFalse({s["target"] for pair in pairs.values() for s in pair} &
                         {r["target"] for r in cases().values()})

    @unittest.skipUnless((DIR/"rows.jsonl").exists(), "requires dialogue-data")
    def test_paired_split(self):
        rows, _ = read()
        keys = {s: {r["pinyin"] for r in rows if r["split"] == s}
                for s in ("train", "valid", "seen", "unseen")}
        self.assertEqual(keys["train"], keys["seen"])
        self.assertFalse(keys["train"] & (keys["valid"] | keys["unseen"]))
        self.assertFalse(keys["valid"] & keys["unseen"])
        self.assertEqual(len({(r["pinyin"], r["prefix"]) for r in rows}), len(rows))
        for left, right in zip(rows[::2], rows[1::2], strict=True):
            self.assertEqual(left["pair_id"], right["pair_id"])
            self.assertEqual(left["choices"], right["choices"])
            self.assertNotEqual(left["target"], right["target"])
            if left["task"] in ("message", "topic"):
                self.assertEqual(left["current"], right["current"])
            for r in (left, right):
                self.assertIn(r["target"], r["choices"])
                self.assertNotIn(r["target"], r["prefix"])
                self.assertLessEqual(len(r["prefix"])+sum(map(len, r["choices"])), POLICY["max_total_chars"])
        self.assertEqual(len(chat_checks(rows)), 64)

    @unittest.skipUnless(DIALOGUE.exists(), "requires dialogue-fit")
    def test_registered(self):
        check(DIALOGUE, "dialogue")
        with self.assertRaises(ValueError):
            check(DIALOGUE, "4M")
