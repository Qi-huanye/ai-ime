"""Run with the training virtual environment, separately from the standard library suite."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import torch
from safetensors import safe_open
from .data import DIR, assert_disjoint
from .network import CharLM, encode, export, step
from eval.models import DEFAULT
from eval.rank import Ranker


class Training(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        torch.set_num_threads(3)
        cls.net = CharLM()
        cls.rows = [dict(prefix="快递员正在派送", choices=["包裹", "包过"], target="包裹"),
                    dict(prefix="明早我们去", choices=["公园", "公元", "供源"], target="公园")]

    def test_forward_and_label_independence(self):
        batch = encode(self.net, self.rows)
        _, _, scores = step(self.net, batch)
        changed = [dict(r, target=r["choices"][1]) for r in self.rows]
        _, _, other = step(self.net, encode(self.net, changed))
        torch.testing.assert_close(scores, other)
        with Ranker() as worker:
            for k, row in enumerate(self.rows):
                menu = [dict(text=w, eligible=True, protected=False, trusted=False) for w in row["choices"]]
                ref = worker.rank(row["prefix"], menu, "full", measure=True)["prediction"]["scores"]
                torch.testing.assert_close(scores[k, :len(menu)], torch.tensor(ref), rtol=0, atol=2e-4)

    def test_context_contrast(self):
        from .dialogue.fit import contrast
        labels = torch.tensor([0, 1])
        good = torch.tensor([[3., 0.], [0., 3.]], requires_grad=True)
        static = torch.tensor([[3., 0.], [3., 0.]])
        self.assertLess(contrast(good, labels), contrast(static, labels))
        contrast(good, labels).backward()
        self.assertTrue(torch.isfinite(good.grad).all())
        self.assertLess(good.grad[0, 0], 0)

    def test_gradient(self):
        self.net.zero_grad()
        loss, _, _ = step(self.net, encode(self.net, self.rows))
        loss.backward()
        self.assertTrue(all(p.grad is not None and torch.isfinite(p.grad).all()
                            for p in self.net.parameters()))
        self.assertGreater(self.net.tok.weight.grad.norm().item(), 0)

    def test_split_guards(self):
        with self.assertRaises(ValueError):
            assert_disjoint([dict(pinyin="feikong", family="notused", target="测试", split="train")])
        with self.assertRaises(ValueError):
            assert_disjoint([dict(pinyin=key, family="together", target=key, split=state)
                             for key, state in [("kone", "test"), ("ktwo", "train")]])

    def test_export(self):
        with self.assertRaises(ValueError):
            export(self.net, DEFAULT, "sample", 0)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"trial.safetensors"
            export(self.net, path, "sample", 0)
            with safe_open(path, framework="pt") as f, safe_open(DEFAULT, framework="pt") as base:
                self.assertEqual(set(f.keys()), set(base.keys()))
                self.assertIn(base.metadata()["attribution"], f.metadata()["attribution"])
                self.assertTrue(all(torch.equal(f.get_tensor(k), base.get_tensor(k))
                                    for k in f.keys() if f.get_tensor(k).dtype == torch.int8))

    @unittest.skipUnless((DIR/"examples.jsonl").is_file(), "dataset not generated")
    def test_real_data(self):
        rows = [json.loads(line) for line in (DIR/"examples.jsonl").read_text().splitlines()]
        assert_disjoint(rows)
        self.assertEqual(len(rows), len({(r["pinyin"],r["prefix"][-6:]) for r in rows}))
        self.assertTrue(all((r["target"] in r["choices"]) == (r["status"] == "ok") for r in rows))


if __name__ == "__main__":
    unittest.main()
