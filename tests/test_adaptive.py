from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from personalization import adaptive
from personalization.store import Personal
from service.features import ranking_model
from service.worker import feedback, Spelling
from train.automatic import better, fingerprint
from train.schedule import commit, due, interrupted


class Reading(Spelling):
    def __init__(self):
        self.sounds = {c: [s] for c,s in zip("练习联系", ("lian","xi","lian","xi"))}


class Habits(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root/"personal"
        self.folder.mkdir()
        self.store = Personal(self.folder)
        (self.folder/"tuning").touch()

    def pick(self, prefix, reverse=False, retype=False):
        word, rival = ("联系","练习") if reverse else ("练习","联系")
        msg = (["^","lianxi","lianxi",rival,"0","lianxi",word,prefix,""] if retype
               else ["=","pick","lianxi",word,rival,prefix,""])
        self.assertTrue(feedback(self.store, Reading(), msg, lambda s, a: (s, "通用")))

    def test_opposite_same_scene(self):
        self.pick("今天需要")
        self.pick("请帮我", True)
        for prefix,word in (("今天需要","练习"),("请帮我","联系")):
            bias = self.store.hints("lianxi","通用",prefix=prefix)[0]
            self.assertEqual(max(bias,key=bias.get), word)
            self.assertFalse(self.store.hints("lianxi","硬件",prefix=prefix)[0])
        self.assertFalse(any(adaptive.samples(self.root)[1:]))
        self.pick("今天需要")
        self.pick("请帮我", True, True)
        count, a, b = adaptive.samples(self.root)
        self.assertEqual((count,len(a+b)), (2,2))
        self.assertFalse(a and b)
        self.assertFalse(due(self.root))

    def test_private_prefix_and_deletion(self):
        self.pick("隐私内容甲乙", retype=True)
        self.pick("我需要", retype=True)
        for text in ["隐私内容","内容甲乙","需要"]:
            self.assertFalse(text.encode() in self.store.path.read_bytes())
        n, a, b = adaptive.samples(self.root)
        self.assertEqual((n,len(a+b)), (2,1))
        self.store.manage("rollback")
        self.assertEqual(adaptive.samples(self.root)[0], 1)
        self.store.manage("backup")
        self.store.manage("forget","联系")
        self.store.manage("restore")
        self.assertEqual(adaptive.samples(self.root)[0], 0)

    def test_conflict_and_age(self):
        self.pick("明天需要", retype=True)
        self.pick("昨天需要", True, True)
        self.assertFalse(any(adaptive.samples(self.root)[1:]))
        with self.store.db() as conn:
            conn.execute("UPDATE contexts SET changed=1")
        self.assertEqual(adaptive.samples(self.root)[0], 0)

    def test_gates(self):
        old = [False]*16 + [True]*160
        new = [True] + old[1:]
        self.assertTrue(better(old,new,16))
        self.assertFalse(better(old,old,16))
        self.assertFalse(better(old,new[:-1]+[False],16))
        self.assertFalse(better(old,new[:-1],16))

    def test_idle_interrupt(self):
        a, b = os.pipe()
        try:
            self.assertFalse(interrupted(a,0))
            os.write(b,b"R")
            self.assertTrue(interrupted(a,0))
            os.read(a,1)
            os.close(b)
            self.assertTrue(interrupted(a,0))
        finally:
            os.close(a)

    @patch("train.schedule.adaptive.ready", return_value=True)
    def test_atomic_switch_and_invalidation(self, _ready):
        basis = ranking_model(self.root)
        for i in range(2):
            data = bytes([i])*4486280
            report = dict(accepted=True, parent=ranking_model(self.root).name,
                          dataset=fingerprint([],[]),sha256=sha256(data).hexdigest())
            adaptive.write(self.root/"report.json",report)
            (self.root/"candidate.safetensors").write_bytes(data)
            (self.root/"learning-off").touch()
            self.assertFalse(commit(self.root,self.root))
            self.assertEqual(ranking_model(self.root),basis)
            (self.root/"learning-off").unlink()
            self.assertTrue(commit(self.root,self.root))
            self.assertEqual(ranking_model(self.root).name,adaptive.SLOTS[i])
        (self.folder/adaptive.SLOTS[1]).write_bytes(b"bad")
        self.assertEqual(ranking_model(self.root).name,adaptive.SLOTS[0])
        adaptive.rollback(self.folder)
        self.assertEqual(ranking_model(self.root).name,adaptive.SLOTS[0])
        adaptive.invalidate(self.folder)
        self.assertEqual(ranking_model(self.root),basis)
        self.assertFalse(list(self.folder.glob("*.safetensors")))
