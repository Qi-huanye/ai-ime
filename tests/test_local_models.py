"""Optional smoke checks of the registered, local-only experimental weights."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from eval.models import DAMPED, DEFAULT, TUNED, check
from eval.rank import BINARY, Ranker


class LocalWeights(unittest.TestCase):
    @unittest.skipUnless(DEFAULT.exists() and TUNED.exists() and DAMPED.exists() and BINARY.exists(),
                         "local experiments not built")
    def test_registered_models(self):
        for name, path in (("local", TUNED), ("damped", DAMPED)):
            with self.subTest(name=name):
                check(path, name)
                self.assertLess(path.stat().st_size, 20_000_000)
                with self.assertRaises(ValueError):
                    check(path, "4M")
                with Ranker(path, name) as worker:
                    self.assertIsNone(worker.error)
                    menu = [dict(text=t, eligible=True, protected=False, trusted=False)
                            for t in ("转速", "转诉")]
                    result = worker.rank("检测", menu, "full", 500, measure=True)
                    self.assertEqual(result["reason"], "ok")
                    self.assertEqual(len(result["prediction"]["scores"]), 2)
        check(DEFAULT, "4M")

    def test_invalid_local_model(self):
        with TemporaryDirectory() as d:
            corrupt = Path(d) / "bad.safetensors"
            corrupt.write_bytes(b"invalid")
            with Ranker(corrupt, "local") as worker:
                self.assertIsNotNone(worker.error)
                self.assertEqual(worker.rank("测试", [])["winner"], 0)
