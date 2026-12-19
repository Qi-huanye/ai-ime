"""Synthetic pronunciation, menu and personal data only."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from frontend.lexicon import spelling_index
from frontend.sequence_cases import SLIPS, OTHER_SLIPS, SHORT, OTHER_SHORT, DAILY_SHORT
from personalization.edits import pattern
from personalization.store import Personal, domain
from service.correction import Spelling
from service.decoder import Contest, Decoder, Option
from service.initials import pack_chunks, unpack_chunks
from service.ranking import Page
from service.sentence import Fragment, Prefixes
from service.worker import feedback


class SequenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = Personal(root/"private")
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        words = {
            "我们": ("wo men", 800000), "学习": ("xue xi", 500000),
            "学系": ("xue xi", 190000), "拼音": ("pin yin", 200000),
            "汉字": ("han zi", 320000), "日常": ("ri chang", 180000),
            "交流": ("jiao liu", 260000), "讨论": ("tao lun", 100000),
            "天文观察": ("tian wen guan cha", 55000), "观察记录": ("guan cha ji lu", 38000),
            "网络": ("wang luo", 180000), "断了": ("duan le", 110000),
            "端了": ("duan le", 10000), "刚才": ("gang cai", 100000),
        }
        sounds = {c:s for w,(k,_) in words.items() for c,s in zip(w,k.split(),strict=True)}
        (root/"8105.dict.yaml").write_text("".join(f"{c}\t{s}\t500000\n" for c,s in sounds.items()))
        (root/"base.dict.yaml").write_text("".join(f"{w}\t{k}\t{f}\n" for w,(k,f) in words.items()))
        db.execute("CREATE TABLE phrases(word TEXT PRIMARY KEY, strong INTEGER)")
        db.executemany("INSERT INTO phrases VALUES (?,1)", [(w,) for w in words])
        with patch("frontend.lexicon.SOURCE", root):
            spelling_index(db)
        self.sp = Spelling(db)
        self.decoder = Decoder(self.sp)

    def test_index_and_complete_reading(self):
        repair = self.decoder.sentence
        for typo in ("xueix", "xuex", "xuexxi", "xueci"):
            self.assertIn(b"xuexi", set(repair.nearby(typo, False)))
            self.assertTrue(pattern(typo, "xuexi"))
        key = "womenxueixpinyin"
        menu = ["我们学拼音", "我们", "我", "拼音"]
        self.assertIsNone(self.decoder.search(key,menu,[],"","通用",{}))
        contest = self.decoder.search(key,menu,[],"","通用",{},correct=True)
        self.assertEqual(contest.options[0].word, "我们学习拼音")
        fix = contest.options[0].fix
        self.assertEqual((fix.offset,fix.typed,fix.code,fix.word), (5,"xueix","xuexi","学习"))
        self.assertNotIn(fix.typed,contest.request("8"))
        self.assertFalse(repair.suggest("womenxueixpinyinn", menu[0]))
        self.assertFalse(repair.suggest("womenxuexipinyin", "我们学习拼音"))
        self.assertFalse(repair.suggest("x"*65, "我们学拼音"))
        with patch.object(self.sp, "_maybe", return_value=True):
            self.assertIn(b"aba", set(repair.nearby("aab", True)))

    def test_fragment_rejection_and_rollback(self):
        msg = ["&","reject","xueix","xuexi","学习","我们",""]
        self.assertTrue(feedback(self.store, self.sp, msg, lambda pre,app: (pre,domain(pre))))
        self.assertLess(self.store.fragments(["xueix"])["xueix","xuexi","学习"], 0.)
        contest = self.decoder.search("womenxueixpinyin", ["我们学拼音","我们"], [], "",
                                      "通用", {}, correct=True, personal=self.store)
        self.assertNotIn("我们学习拼音", [o.word for o in contest.options] if contest else [])
        self.store.manage("rollback")
        self.assertFalse(self.store.fragments(["xueix"]))

    def test_third_position_requires_same_edit(self):
        words = ["我们学拼音", "我们", "拼音", "我"]
        opts = [Option("我们"+word+"拼音", -1, value, "typo", True,
                       Fragment(5, "xuei", code, word))
                for word,code,value in (("学习","xuexi",2.4), ("学系","xuexi",2.2),
                                         ("学艺","xueyi",2.0))]
        contest = Contest("我们", ["学拼音", "学习拼音","学系拼音","学艺拼音"], opts)
        fields = contest.choose(words, list(range(4)), [(-5.,-5.)]*4)
        self.assertEqual(len(fields),2)
        self.assertTrue(fields[0].startswith("%0:我们学习拼音:5:xuei:xuexi:"))
        self.assertTrue(fields[1].startswith("%2:我们学系拼音:5:xuei:xuexi:"))
        fallback = contest.choose(words, list(range(4)), None)
        self.assertEqual(fallback, [fields[0].replace("%0:", "%1:"), fields[1]])

    def test_prefix_lifetime_and_continuity(self):
        saved = Prefixes()
        def add(key, native, now, field=11):
            return saved.observe(self.sp, key, native, field, now)
        self.assertEqual(add("women", "我们", 1), {5:"我们"})
        self.assertEqual(add("womenx", "我们学", 2), {5:"我们"})
        self.assertFalse(add("womenxu", "我们学", 2.1, field=12))
        add("women", "我们", 3)
        self.assertFalse(add("womenx", "我们学", 7.01))
        add("women", "我们", 8)
        self.assertFalse(add("wom", "我们", 8.1))
        add("women", "我们", 9)
        saved.clear()
        self.assertFalse(saved.heads)

    def test_public_overlapping_chunks_keep_native_reachable(self):
        key, original = "twgcjl", "天文观察交流"
        target = "天文观察记录"
        self.assertFalse(self.db.execute("SELECT 1 FROM phrases WHERE word=?", (target,)).fetchone())
        menu = [original, "天文观察", "天文"]
        contest = self.decoder.search(key, menu, [], "", "通用", {})
        self.assertEqual(contest.choose(menu, [0,1,2], None), ["+0:"+target+":-1"])
        kept = self.decoder.search(key, menu, [], "", "通用", {original: 1.})
        self.assertEqual(kept.choose(menu, [0,1,2], None), ["+1:"+target+":-1"])
        partial = ["天文观察", "天文", "天"]
        learned = self.decoder.search(key, partial, [], "", "通用", {original: 1.})
        self.assertEqual(learned.choose(partial, [0,1,2], None), ["+0:"+original+":-1"])
        self.db.execute("INSERT INTO phrases VALUES (?,1)", (original,))
        contest = self.decoder.search(key, menu, [], "", "通用", {})
        self.assertFalse(contest and contest.choose(menu, [0,1,2],None)[0].startswith("+0:"))

    def test_compact_public_index(self):
        choices = {"我们":800000, "学习":500000}
        self.assertEqual(dict(unpack_chunks(2, pack_chunks(2,choices))), choices)
        self.assertEqual(dict(unpack_chunks(2, "我们:800000".encode())), {"我们":800000})
        with self.assertRaises(ValueError):
            list(unpack_chunks(2,b"\0abc"))

    def test_tied_initials_compare_contextual_likelihood(self):
        native = ["初始", "初", "吃", "出"]
        choices = ("城市地图", "超市地图")
        contest = Contest("打开", [native[0], *choices],
                          [Option(w, -1, 2., "joined", False) for w in choices])
        fields = contest.choose(native, list(range(4)), [(-6., -6.), (-4., -4.), (-4.4, -7.)])
        self.assertEqual(fields, ["+1:城市地图:-1"])
        native.append("处")
        expected = ["+1:城市地图:-1", "+2:超市地图:-1"]
        self.assertEqual(contest.choose(native, list(range(5)), None), expected)
        self.assertEqual(contest.choose(native, list(range(5)), [(-6., -6.), (-4., -4.), (-4.4, -7.)]),
                         expected)

    def test_homophone_guards(self):
        self.assertFalse(self.decoder.variants("gangcaiwangluoduanle", "刚才网络断了", "", "通用"))
        self.db.execute("INSERT INTO phrases VALUES ('观察记录表',1)")
        page = Page.create("11",["记录表","纪录表"],"观察", self.db)
        self.assertEqual(page.order()[0],0)
        self.db.execute("INSERT INTO phrases VALUES ('节点任务',1)")
        page = Page.create("4",["节点","节电"],"任务分配给空闲", self.db)
        self.assertEqual(page.order([(-5.,-6.5),(-5.,-8.2)])[0],0)
        self.assertEqual(page.order([(-7.,-6.5),(-4.,-8.2)])[0],1)

    def test_six_parts_one_transaction(self):
        items = [("women","我们"),("xuexi","学习"),("pinyin","拼音"),("hanzi","汉字"),
                 ("richang","日常"),("jiaoliu","交流")]
        full = "".join(w for k,w in items)
        left = [part for item in items[:-1] for part in item]
        def enter(previous, prefix):
            key,word = items[-1]
            return feedback(self.store,self.sp,["=","repeat",key,word,"",prefix,"",*previous],
                            lambda text,app: (text,domain(text)))
        for malformed in (left[1:], left*2, ["xuexi", *left[1:]]):
            self.assertFalse(enter(malformed,full[:-2]))
        self.assertFalse(enter(left,"技术"))
        self.assertFalse(self.store.recent_terms)
        self.assertFalse(enter(left,full[:-2]))
        self.assertFalse(self.store.path.exists())
        self.assertTrue(enter(left,full[:-2]))
        self.assertEqual(self.store.term_count(),5)
        for n in range(2,7):
            key = "".join(k for k,w in items[-n:])
            self.assertEqual(self.store.term_details(key), [full[-2*n:]])
        self.store.manage("rollback")
        self.assertEqual(self.store.term_count(),0)

    def test_paired_inputs_are_distinct_single_edits(self):
        for _, _, _, code, typed, _, _ in SLIPS+OTHER_SLIPS:
            self.assertTrue(pattern(typed,code))
        for _, text, code in SHORT+OTHER_SHORT+DAILY_SHORT:
            self.assertEqual(len(text),len(code))
