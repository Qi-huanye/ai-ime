import itertools
import sqlite3
import unittest

from service.ranking import Page


class NativePageTest(unittest.TestCase):
    def test_full_permutation(self):
        p = Page.create("17", ["点击","电机","电极","典籍","电击","惦记","奠基"], "这台")
        self.assertEqual(p.request("这台"), "17\t这台\t点击\t电机\t电极\t典籍\t电击\t惦记\t奠基")
        values = [(-6.,-4.),(-3.,-5.),(-5.,-3.),(-6.,-6.),(-5.,-6.),(-4.,-2.),(-6.,-4.)]
        self.assertEqual(p.order(values)[:3], [1, 0, 4])
        for scores in (values, None):
            self.assertEqual(sorted(p.order(scores)), list(range(7)))
        packed = p.response("17" + "".join(f"\t{x}:{y}" for x,y in values))
        self.assertEqual(packed, "17\t" + "\t".join(map(str, p.order(values))))

    def test_tail_even_without_promotion(self):
        p = Page.create("1", ["词语", "辞语", "词余", "词域"], "常用")
        self.assertEqual(p.order([(-2.,-4.),(-6.,-4.),(-4.,-4.),(-3.,-4.)]), [0,3,2,1])
        self.assertEqual(Page.create("1", p.words, "").order([(-8.,-8.),(-2.,-2.),
                                                             (-5.,-5.),(-2.,-2.)])[0], 0)

    def test_single_char_short_long_and_mixed(self):
        p = Page.create("8", ["在","再","-","bye","在那里","再哪里","在这一刻"], "下次")
        self.assertEqual(p.slots, [0,1,4,5,6])
        self.assertEqual(p.order([(-6.,-5.),(-1.,-5.),(-7.,-5.),(-4.,-5.),(-1.,-5.)]),
                         [1,0,2,3,5,4,6])
        self.assertEqual(p.request("下次"), "8\t下次\t在\t再\t在那里\t再哪里\t在这一刻")
        p = Page.create("1", ["一边","一边","一遍","一","🛫","-"], "再读")
        for values in itertools.permutations([(-6.,-5.),(-7.,-5.),(-3.,-5.),(-1.,-5.)]):
            order = p.order(values)
            self.assertEqual(order[3:], [3,4,5])
            self.assertEqual(sorted(order), list(range(6)))

    def test_lexicon(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE phrases(word TEXT PRIMARY KEY, strong INT)")
        db.executemany("INSERT INTO phrases VALUES (?,1)", [("手机"+str(i),) for i in range(300)])
        db.executemany("INSERT INTO phrases VALUES (?,1)", [("手机话费",),("充值手机话费",),("花费",)])
        p = Page.create("1", ["花费","化肥","话费"], "充值手机", db)
        self.assertEqual(p.phrases, {"话费":4})
        self.assertEqual(p.known, {"花费"})
        self.assertEqual(p.order(), [2,0,1])
        self.assertEqual(p.response(), "~1\t2\t0\t1")
        db.execute("INSERT INTO phrases VALUES ('手机',0)")
        p = Page.create("1", ["几","机"], "手", db)
        self.assertFalse(p.phrases)

    def test_invalid_and_stale(self):
        for words in (["词"], ["-","abc"], ["输入"] * 11, ["字"*25, "词"]):
            with self.assertRaises(ValueError):
                Page.create("1", words, "前文")
        p = Page.create("1", ["相同", "不同"], "前文")
        for raw in ("1", "2\t-1:-1\t-2:-2","1\tnan:1\t1:1","1\tinf:1\t1:1",
                    "1\t2:2", "1\t1:0\t4:4\t5:5", "1\t2\t1:1"):
            with self.assertRaises(ValueError):
                p.response(raw)
