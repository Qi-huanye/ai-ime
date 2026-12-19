"""Storage, decoder and private protocol tests independent of desktop state."""
from pathlib import Path
import sqlite3
import tempfile
import unittest

from personalization.store import Personal, domain, matches_reading
from service.correction import Repair, Spelling
from service.decoder import Contest, Decoder, Option
from service.ranking import Page
from service.worker import feedback


def context(text, app):
    return text, domain(text)


class CompositionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Personal(Path(folder.name)/"private")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE readings(han TEXT, sound TEXT);
            CREATE TABLE spell_filter(bits BLOB);
            INSERT INTO spell_filter VALUES (zeroblob(128));
            CREATE TABLE phrases(word TEXT PRIMARY KEY, strong INTEGER);
            CREATE TABLE spell(code BLOB PRIMARY KEY, choices BLOB);
        """)
        words = {"松鼠仓库": "song shu cang ku", "电机转速不一致": "dian ji zhuan su bu yi zhi",
                 "点击": "dian ji", "等级证书": "deng ji zheng shu", "在再": "zai zai",
                 "银行": "yin hang", "行为": "xing wei", "鼠标": "shu biao",
                 "调试": "tiao shi", "仓鼠": "cang shu", "提醒": "ti xing",
                 "选择": "xuan ze"}
        for word, sounds in words.items():
            db.executemany("INSERT INTO readings VALUES (?,?)", zip(word, sounds.split()))
        self.sp = Spelling(db)
        self.d = Decoder(self.sp)
        self.word = "松鼠仓库"

    def select(self, mode="manual", key="ssck", word="松鼠仓库", rival="", prefix="", *left):
        return feedback(self.store, self.sp,
                        ["=",mode,key,word,rival,prefix,"",*left], context)

    def test_complete_reading_only(self):
        sounds = ("song","shu","cang","ku")
        for key in ("ssck","songshucangku","soshuck","songscangku"):
            self.assertTrue(matches_reading(key,sounds))
            self.assertEqual(self.sp.reading(self.word,key), sounds)
        for key in ("sck","songshucang","songshucangkux","宋","sskc","-"):
            self.assertFalse(self.select(key=key))
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.sp.reading("银行","yinhang"), ("yin","hang"))
        self.assertEqual(self.sp.reading("行为","xingwei"), ("xing","wei"))

    def test_aliases_and_competitors(self):
        self.assertTrue(self.select())
        for k in ("ssck","songshuck","songshucangku"):
            self.assertIn(self.word, self.store.recall(k))
            self.assertEqual(self.store.term_details(k), [self.word])
        self.assertEqual(self.store.term_count(), 1)
        self.assertFalse(self.store.term_details("sskc"))
        self.assertTrue(self.select("pick","dianji","电机","点击","无人机"))
        self.assertEqual(self.store.preferred_words("dianji"), ["电机"])
        self.assertNotIn("电机", self.store.recall("dj", "技术"))
        self.assertIn("电机", self.store.recall("dj", "硬件"))
        self.assertNotIn("无人机".encode(), self.store.path.read_bytes())

    def test_personal_index_undo_and_forget(self):
        self.select()
        self.store.manage("backup")
        self.select("dismiss")
        self.assertLess(self.store.recall("ssck")[self.word], 0)
        self.store.manage("rollback")
        self.assertEqual(self.store.term_details("ssck"), [self.word])
        self.store.manage("forget", self.word)
        self.store.manage("restore")
        self.assertFalse(self.store.term_details("ssck"))
        self.select()
        self.store.manage("reset")
        self.assertFalse(self.store.term_count())
        self.assertFalse(self.store.recall("ssck"))
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_old_database_with_only_original_preferences(self):
        self.store.learn("dianji", "电机", "点击", "硬件")
        self.store.manage("backup")
        with self.store.db() as db:
            for name in ("terms", "repair_scene"):
                for suffix in ("", "_backup", "_previous"):
                    db.execute(f"DROP TABLE {name}{suffix}")
        self.assertTrue(self.select())
        self.store.manage("restore")
        self.assertEqual(self.store.preferred_words("dianji"), ["电机"])
        self.assertFalse(self.store.term_count())

    def test_repeated_confirmation_is_bounded(self):
        self.assertFalse(self.select("repeat"))
        self.assertFalse(self.store.path.exists())
        self.assertTrue(self.select("repeat"))
        self.assertEqual(self.store.term_count(), 1)
        self.assertFalse(self.store.repeated("松鼠", ("song","shu"), "办公", 1))
        self.assertFalse(self.store.repeated("松鼠", ("song","shu"), "办公", 1802))
        self.assertTrue(self.store.repeated("松鼠", ("song","shu"), "办公", 1803))
        self.assertFalse(self.select("repeat", "zai", "在"))
        for n in range(300):
            self.store.repeated(str(n), (), "通用")
        self.assertLessEqual(len(self.store.recent_terms), 256)
        self.assertTrue(all(isinstance(h, int) for h in self.store.recent_terms))

    def test_adjacent_only_and_no_mismatched_reading(self):
        for i in range(2):
            self.assertFalse(self.select("repeat","cangku","仓库","","鼠标","songshu","松鼠"))
            self.assertFalse(self.select("repeat","cangku","仓库","","松鼠","song","松鼠"))
        self.assertFalse(self.store.path.exists())
        for i in range(2):
            self.assertEqual(bool(self.select("repeat","cangku","仓库","","松鼠","songshu","松鼠")),
                             bool(i))
        self.assertEqual(self.store.term_details("ssck"), [self.word])

    def test_single_character_reselection(self):
        self.assertTrue(self.select("pick","zai","再","在"))
        self.assertEqual(self.store.preferred_words("zai"), ["再"])
        self.assertTrue(feedback(self.store,self.sp,
                                 ["^","zai","zai","再","0","zai","在","",""], context))
        self.assertEqual(self.store.preferred_words("zai"), ["在"])
        self.assertFalse(self.store.term_count())

    def test_edit_and_word_scope_separate(self):
        self.assertTrue(feedback(self.store,self.sp,
                                 ["&","pick","dianij","dianji","电机","无人机",""], context))
        _, raw, patterns = self.store.hints("dianij","技术",True,contextual=True)
        self.assertGreater(patterns["transpose:ij"], 0)
        self.assertGreater(raw["dianji","电机"], .4)
        self.assertEqual(raw.meaning["dianji","电机"], 0.)
        _, local, _ = self.store.hints("dianij","硬件",True,contextual=True)
        self.assertGreater(local.meaning["dianji","电机"], .4)
        self.store.manage("rollback")
        self.assertFalse(self.store.hints("dianij","硬件",True,contextual=True)[1])

    def test_cross_page_index_and_generated_code(self):
        words = ["等级证书", "等级"]
        c = self.d.search("djzs",words,["仓鼠","电机转速"],"无人机","硬件",{})
        self.assertEqual(c.choose(words,[0,1],None), ["+0:电机转速:3"])
        self.assertIsNone(self.d.search("ssck",words,[],"","通用",{"选择":2.}))
        self.select()
        c = self.d.search("ssck",words,[],"","通用",self.store.recall("ssck"))
        self.assertEqual(c.choose(words,[0,1],None), ["+0:松鼠仓库:-1"])
        self.assertIsNone(self.d.search("ssck",words,[],"","通用",{self.word:-1.}))

    def test_two_score_groups_reject_stale_and_malformed(self):
        page = Page.create("37",["点击","电机"],"检查")
        page.contest = Contest("检查", ["点击","电机转速"],
                               [Option("电机转速",-1,2.,"remembered",True)])
        req = page.request("检查")
        self.assertEqual(req.count("\x1e"),1)
        self.assertNotIn("dianji",req)
        result = "37\t-4:-3\t-4:-3"
        self.assertTrue(page.response(result+"\x1e"+result).endswith("+0:电机转速:-1"))
        for extra in ("1\t-4:-3\t-4:-3","37\t-2:-3","37\tnan:1\t-3:2"):
            with self.assertRaises(ValueError):
                page.response(result+"\x1e"+extra)

    def test_deep_native_beats_duplicate_typo(self):
        page = Page.create("4", ["前排","球拍"], "传统")
        page.contest = Contest("传统", ["前排","棋牌"], [Option("棋牌",8,1.8,"deep",True)])
        page.repairs = [Repair("棋牌","qipai",5.,False)]
        self.assertEqual(page.response(), "~4\t0\t1\t+0:棋牌:8")

    def test_explicit_choice_also_controls_synthesized_competitors(self):
        page = Page.create("8", ["原词","备选"], "这个", bias={"原词":.32, "新词":-.21})
        page.contest = Contest("这个", ["原词","新词","心词"],
                               [Option("新词",-1,2.,"public",True),
                                Option("心词",-1,1.9,"public",True)])
        self.assertTrue(page.response().endswith("+1:新词:-1"))
        page.bias.clear()
        self.assertTrue(page.response().endswith("+0:新词:-1"))

    def test_latest_scene_wins(self):
        self.assertEqual(domain("测试无人机然后使用鼠标"),"技术")
        self.assertEqual(domain("收到邮件请检查无人机"),"硬件")
        self.assertEqual(domain("修好电机去买菜做饭"),"生活")

    def test_near_tie_protects_topic_but_allows_strong_evidence(self):
        page = Page.create("42", ["签到", "前导"], "开会前")
        page.topical = {"签到": .83}
        self.assertEqual(page.order([(-6.6, -5.9), (-6.55, -7.85)]), [0, 1])
        self.assertEqual(page.order([(-6.6, -5.9), (-4., -7.85)]), [1, 0])

    def test_late_model_keeps_topic_within_the_same_edit(self):
        page = Page.create("43", ["低矮", "堤岸"], "检查无人机的")
        page.topical = {"电机": .83, "点击": -.24}
        page.repairs = [Repair("点击", "dianji", 4.77, True), Repair("电机", "dianji", 4.03, True)]
        self.assertIn("@0:电机:dianji", page.response())
        page.repairs.append(Repair("奠基", "dianji", 2., True))
        self.assertIn("@0:电机:dianji", page.response())
        page.repairs.append(Repair("电影", "dianying", 2., False))
        self.assertIn("@0:点击:dianji", page.response())
