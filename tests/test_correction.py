import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from frontend.lexicon import spelling_index
from personalization.edits import edits, pattern
from personalization.store import Personal
from service.correction import Spelling, choose
from service.ranking import Page
from service.worker import feedback


class RepairTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.store = Personal(root/"personal")
        readings = dict(点="dian", 击="ji", 电="dian", 机="ji", 转="zhuan", 速="su",
                        你="ni", 好="hao", 还="hai", 输="shu", 入="ru", 法="fa",
                        中="zhong", 国="guo", 狗="gou", 抓="zhua", 打="da", 低="di", 矮="ai", 就="jiu")
        (root/"8105.dict.yaml").write_text("".join(f"{w}\t{s}\t1000\n" for w,s in readings.items()))
        (root/"base.dict.yaml").write_text(
            "电机\tdian ji\t237940\n点击\tdian ji\t501162\n转速\tzhuan su\t116955\n"
            "你好\tni hao\t332885\n你还\tni hai\t363690\n输入法\tshu ru fa\t121505\n"
            "中国\tzhong guo\t500000\n打击\tda ji\t550000\n")
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        with patch("frontend.lexicon.SOURCE", root):
            spelling_index(self.db)
        self.db.execute("CREATE TABLE phrases(word TEXT PRIMARY KEY, strong INTEGER)")
        self.db.executemany("INSERT INTO phrases VALUES (?,1)", [(w,) for w in ("电机转速", "点击", "你还")])
        self.sp = Spelling(self.db)

    def test_edits(self):
        for typed, code, edit in [("dianij", "dianji", "transpose:ij"),
                                  ("dianjo", "dianji", "neighbor:oi"),
                                  ("pinyn", "pinyin", "missing:i"),
                                  ("dianjii", "dianji", "extra:i")]:
            self.assertEqual(pattern(typed,code), edit)
            self.assertIn(code, set(edits(typed)))
        for code in ("dianji", "dianzz", "dianxa", "dianj1", "1234", "", "a"*30):
            self.assertFalse(pattern("dianji", code))

    def test_retyped(self):
        self.assertEqual(self.sp.confirmed("dianij", "dianji", "电机", True),
                         ("dianij", "dianji", "电机"))
        self.assertEqual(self.sp.confirmed("zhonf", "zhongguo", "中国", True),
                         ("zhonfguo", "zhongguo", "中国"))
        self.assertFalse(self.sp.confirmed("dianj", "dianji", "点击", True))
        self.assertFalse(self.sp.confirmed("dianij", "dianji", "你好", True))
        self.assertFalse(self.sp.confirmed("dianij", "dianji", "xyz"))
        self.assertFalse(self.sp.confirmed("dianij", "dianji", "这是一段完整的私人对话"))
        self.assertFalse(self.sp.confirmed("dianij", "shurufa", "输入法"))

    def replace(self, typed, old, code, word, kept=0, original=None, fallback=()):
        fields = ["^", typed, original or typed, old, str(kept), code, word, "电机", "", *fallback]
        return feedback(self.store, self.sp, fields, lambda text, app: (text, "硬件"))

    def test_after_commit_full_and_tail(self):
        for kept, code, word in [(0,"nihao","你好"), (1,"hao","好")]:
            self.assertTrue(self.replace("nihai","你还",code,word,kept))
            self.assertEqual(self.store.repair_details("nihai"), [("nihao","你好","已确认")])
            self.assertFalse(self.store.preferred_words("nihao"))
            self.assertNotIn("你还".encode(), self.store.path.read_bytes())
            self.store.manage("rollback")
            self.assertFalse(self.store.repair_details("nihai"))
        self.assertTrue(self.replace("dianjizhuasu","电机抓速","zhuansu","转速",2))
        self.assertEqual(self.store.repair_details("dianjizhuasu"),
                         [("dianjizhuansu","电机转速","已确认")])

    def test_after_commit_homophones(self):
        self.assertTrue(self.replace("dianji","点击","dianji","电机"))
        self.assertEqual(self.store.preferred_words("dianji"), ["电机"])
        self.assertFalse(self.store.repair_details("dianji"))
        self.assertGreater(self.store.biases("dianji","硬件")["电机"], 0)
        self.assertFalse(self.store.biases("dianji","办公"))
        self.assertTrue(self.replace("dianji","电机","dianji","点击"))
        self.assertEqual(self.store.preferred_words("dianji"), ["点击"])
        self.store.manage("rollback")
        self.assertEqual(self.store.preferred_words("dianji"), ["电机"])
        self.store.manage("forget","电机")
        self.assertFalse(self.store.preferred_words("dianji"))

    def test_after_commit_overrules_previous_repair_once(self):
        self.store.learn_repair("dianij","dianji","点击")
        self.assertTrue(self.replace("dianij","点击","dianji","电机",original="dianji",
                                     fallback=["+","dianji","电机","点击","",""]))
        self.assertFalse(self.store.preferred_words("dianji"))
        self.assertCountEqual(self.store.repair_details("dianij"),
                              [("dianji","电机","已确认"), ("dianji","点击","已降权")])
        self.store.manage("rollback")
        self.assertEqual(self.store.repair_details("dianij"), [("dianji","点击","已确认")])
        self.assertTrue(self.replace("nihai","你好","nihai","你还",original="nihao"))
        self.assertEqual(self.store.repair_details("nihai"), [("nihao","你好","已降权")])

    def test_after_commit_reject_unrelated_or_ambiguous(self):
        for args in [("nihai","你还","zhongguo","中国"), ("nihai","你还","nihao","你还"),
                     ("nihai","你还","nihao","电机"), ("nihai","你还","hao","好",2),
                     ("nihai","你还","hao","好",-1), ("nihai","你还","hao","好",1,"nihao"),
                     ("nihai","你还","nihao","好",1), ("nihai","你还","hao","abc",1),
                     ("nihai","中国","nihai","你还"), ("dianji","点击","dianji","点击"),
                     ("nihai","你还","nihao","你好","1.0"), ("nihai","你还","nihao","你好",0,"bad")]:
            self.assertFalse(self.replace(*args), args)
        # Two possible divisions of an invented polyphonic input must be
        # rejected, even when one split produces a plausible correction.
        self.sp.sounds["你"].append("nih")
        self.sp.sounds["还"].append("ai")
        self.assertFalse(self.replace("nihai","你还","hao","好",1))
        self.assertFalse(self.store.path.exists())

    def test_after_commit_unrelated_rewrite_keeps_independent_pick(self):
        self.assertTrue(self.replace("nihai","你还","dianji","电机",
                                     fallback=["+","dianji","电机","点击","",""]))
        self.assertEqual(self.store.preferred_words("dianji"), ["电机"])
        self.assertFalse(self.store.repair_details("nihai"))
        self.assertFalse(self.store.repair_count())

    def test_after_commit_likelihood_guard(self):
        page = Page.create("8", ["你好","-","拟好","你"], "我想换一台电机转速")
        scores = [(-5.87,-4.02), (-8.81,-8.54), (-1.,-1.)]
        self.assertEqual(page.order(scores)[0], 2)
        page.retyped = True
        self.assertEqual(page.order(scores)[0], 0)
        page.bias["拟好"] = .6
        self.assertEqual(page.order(scores)[0], 2)
        page.bias.clear()
        page.phrases["拟好"] = 2
        self.assertEqual(page.order(scores)[0], 2)

    def test_confirmed_choice_against_neutral_score(self):
        page = Page.create("8", ["实验","食盐"], "明天要做酸碱滴定")
        scores = [(-6.,-3.), (-6.18,-6.37)]
        self.assertEqual(page.order(scores)[0], 1)
        page.bias = {"实验": .39, "食盐": -.31}
        self.assertEqual(page.order(scores)[0], 0)
        self.assertEqual(page.order([(-7.,-3.), (-6.,-6.37)])[0], 1)
        page.phrases["食盐"] = 2
        self.assertEqual(page.order(scores)[0], 1)

    def test_decoder(self):
        for typed, word in [("dianij", "点击"), ("dianjo", "点击"), ("shuruaf", "输入法"),
                            ("zhoongguo", "中国"), ("dianjizhuasu", "电机转速")]:
            actual = self.sp.propose(typed, ["低矮你就", "低矮"])
            self.assertTrue(actual and actual[0].word == word, (typed, actual))
        for key, leader in [("dianji", "点击"), ("dianj", "点击"), ("nihai","你还"),
                            ("djzsbyz", "点击"), ("NIHAO", "点击"), ("x"*45, "点击"),
                            ("shuruaf", "-")]:
            self.assertFalse(self.sp.propose(key, [leader, "低矮"]))
        self.db.execute("INSERT INTO phrases VALUES ('跟你问候你好',1)")
        self.assertFalse(self.sp.propose("nihai", ["你还", "你好"], prefix="跟你问候"))
        result = self.sp.propose("nihai", ["你还", "你好"], exact={("nihao", "你好"):5})
        self.assertFalse(result[0].front)

    def test_uncommon_native_after_explicit_confirmation(self):
        for typed, native, code, target in [("zhonggou","中狗","zhongguo","中国"),
                                            ("dianjizhuasu","电机抓速","dianjizhuansu","电机转速")]:
            words = [native, "低矮"]
            self.assertFalse(self.sp.propose(typed, words)[0].front)
            self.assertFalse(self.sp.propose(typed, words, exact={(code,target):.25})[0].front)
            fixed = self.sp.propose(typed, words, exact={(code,target):1.})
            self.assertEqual(fixed[0].word, target)
            self.assertTrue(fixed[0].front)

    def test_transfer_to_new_word(self):
        words = ["低矮", "低"]
        self.assertEqual(self.sp.propose("diaji", words)[0].word, "打击")
        for _ in range(3):
            self.store.learn_repair("dianjizhuasu","dianjizhuansu","电机转速")
        _, pairs, hints = self.store.hints("diaji","通用",True)
        self.assertEqual(pairs, {})
        self.assertEqual(self.sp.propose("diaji", words, patterns=hints)[0].word, "点击")

    def test_context_and_protocol(self):
        words = ["低矮你就", "低矮", "迪奥", "堤岸"]
        p = Page.create("9", words, "我想换一台")
        p.repairs = self.sp.propose("dianij", words)
        request = p.request("我想换一台")
        self.assertNotIn("dian", request)
        self.assertIn("点击\t电机", request)
        self.assertIn("@0:点击:dianji", p.response())
        self.assertIn("@0:电机:dianji", p.response("9"+"\t-1:-1"*4+"\t-5:-4\t-2:-6"))
        with self.assertRaises(ValueError):
            p.response("9"+"\t-1:-1"*4+"\t-5:-4\tnan:-6")
        self.assertEqual(choose(p.repairs, ["点击","电机"], [0,1], {}), ["@R:点击:dianji"])

    def test_transfer_and_rejection(self):
        def proposals():
            _, exact, hints = self.store.hints("dianij", "通用", True)
            return self.sp.propose("dianij", ["低矮你就", "低矮"], exact=exact, patterns=hints)
        self.assertEqual(proposals()[0].word, "点击")
        self.assertTrue(self.store.learn_repair("dianij", "dianji", "电机"))
        self.assertEqual(proposals()[0].word, "电机")
        self.assertEqual(self.store.repair_details("dianij"), [("dianji","电机","已确认")])
        with self.assertRaises(ValueError):
            self.store.repair_details("%")
        self.assertEqual(self.store.repair_totals(), {"transpose":1})
        _, pairs, patterns = self.store.hints("shouij", "办公", True)
        self.assertFalse(pairs)
        self.assertGreater(patterns["transpose:ij"], 0.)
        self.store.learn_repair("dianij", "dianji", "电机", False)
        self.assertNotIn("电机", [p.word for p in proposals()])
        self.assertFalse(self.store.learn_repair("dianij", "dianji", "abc"))
        self.assertFalse(self.store.learn_repair("dianji", "dianji", "电机"))

    def test_recovery_decay_and_clear(self):
        self.store.learn("lianxi", "练习", "联系", "通用")
        self.store.learn_repair("dianij", "dianji", "电机", now=100)
        pair = ("dianji","电机")
        self.assertAlmostEqual(self.store.hints("dianij","通用",True,100+30*86400)[1][pair], .5)
        self.store.manage("backup")
        self.store.learn_repair("shuruaf", "shurufa", "输入法")
        self.assertEqual(self.store.repair_count(), 2)
        self.assertEqual(self.store.manage("rollback"), 1)
        self.assertEqual(self.store.repair_count(), 1)
        self.store.learn_repair("shuruaf", "shurufa", "输入法")
        self.store.manage("restore")
        self.assertEqual(self.store.repair_count(), 1)
        self.store.manage("forget", "电机")
        self.store.manage("restore")
        self.assertEqual(self.store.repair_count(), 0)
        self.store.manage("reset")
        with self.store.db() as db:
            for table in ("repairs", "repairs_previous", "repairs_backup", "prefs"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_passive_cap(self):
        for i in range(5):
            self.store.learn_repair("dianij", "dianji", "电机", passive=True)
        self.assertLessEqual(self.store.hints("dianij","通用",True)[1]["dianji","电机"], .25)

    def test_upgrade(self):
        self.store.learn("lianxi","练习","联系","通用")
        self.store.manage("backup")
        with self.store.db() as db:
            for table in ("repairs", "repairs_previous", "repairs_backup"):
                db.execute(f"DROP TABLE {table}")
        self.assertEqual(self.store.manage("stats"), 1)
        self.store.learn_repair("dianij", "dianji", "电机")
        self.assertEqual(self.store.manage("restore"), 1)
        self.assertEqual(self.store.repair_count(), 0)
