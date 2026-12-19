import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from personalization.store import Personal, domain
from service.features import topic, contextual_order
from service.ranking import Page


class PersonalTest(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.p = Personal(self.root)
        self.pair = ["联系", "练习"]

    def best(self, scene="通用", prefix="我们", second=-1.3):
        page = Page.create("1", self.pair, prefix, bias=self.p.biases("lianxi", scene))
        return self.pair[page.order([(-1., -2.), (second, -2.)])[0]]

    def learn(self):
        self.assertTrue(self.p.learn("lianxi", "练习", "联系", "通用"))

    def test_scene_and_reset(self):
        self.assertEqual(self.best("通用"), "联系")
        self.assertFalse(self.p.path.exists())
        for _ in range(4):
            self.learn()
        self.assertEqual(self.best("通用"), "练习")
        self.assertEqual(self.best("办公"), "联系")
        self.assertEqual(self.p.manage("reset"), 0)
        self.assertEqual(self.best("通用"), "联系")
        with self.assertRaises(ValueError):
            self.p.manage("rollback")

    def test_protect(self):
        self.assertEqual(self.best(prefix=""), "联系")
        for _ in range(8):
            self.learn()
        self.assertEqual(self.best(second=-2.6), "联系")
        self.assertLessEqual(max(self.p.biases("lianxi", "通用").values()), 1.2)

    def test_snapshots(self):
        self.learn()
        self.p.manage("backup")
        self.learn()
        self.p.learn("yijian", "一件", "意见", "生活")
        self.assertEqual(self.p.manage("rollback"), 1)
        self.p.learn("yijian", "一件", "意见", "生活")
        self.assertEqual(self.p.manage("restore"), 1)
        self.assertEqual(self.p.manage("forget", "练习"), 0)
        self.assertEqual(self.p.manage("restore"), 0)
        self.assertFalse(self.p.biases("lianxi", "通用"))

    def test_decay(self):
        self.p.learn("lianxi", "练习", "联系", "通用", now=100)
        weight = self.p.biases("lianxi", "通用", now=100)["练习"]
        self.assertAlmostEqual(self.p.biases("lianxi", "通用", now=100+30*86400)["练习"], weight/2)
        self.assertEqual(self.p.path.stat().st_mode & 0o777, 0o600)

    def test_incompatible_and_invalid(self):
        for word in ("我的私人长句", "abc", "123", "联系"):
            self.assertFalse(self.p.learn("lianxi", word, "联系", "通用"))
        self.assertFalse(self.p.path.exists())
        with sqlite3.connect(self.p.path) as db:
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(ValueError):
            self.learn()

    def test_hint(self):
        self.assertEqual(domain("项 目 报 告"), "办公")
        for age, expected in [(0,"办公"), (62,"")]:
            (self.root/"topic.json").write_text(json.dumps(
                dict(domain="办公", app="editor", created=time.time()-age)))
            self.assertEqual(topic(self.root, "editor"), expected)
            self.assertFalse(topic(self.root, "other"))

    def test_general_expansion(self):
        words = ["一间", "一件", "意见"]
        self.assertEqual(contextual_order(self.root, words, ""), words)
        self.assertEqual(contextual_order(self.root, words, "买了"), words)
        with patch("subprocess.run") as proc:
            proc.return_value.stdout = "ready\n" + "\n".join(
                json.dumps({"prediction":{"scores":[n, 0]}}) for n in [-4,-4,-3,-4,-8,-12])
            self.assertEqual(contextual_order(self.root, words, "买了"), ["一件","一间","意见"])

    def test_phrase_priority_and_ties(self):
        page = Page.create("12", ["一件", "意见", "一间"], "提出")
        page.phrases = {"意见": 2}
        scores = [(-1., -2.), (-2., -2.), (-3., -2.)]
        self.assertEqual(page.order(scores)[0], 1)
        page.phrases["一间"] = 2
        self.assertEqual(page.order(scores)[0], 0)

    def test_without_context(self):
        for _ in range(4):
            self.learn()
        self.assertEqual(self.best(prefix="", second=-3.), "练习")
