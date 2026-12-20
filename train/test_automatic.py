"""Real CPU update, INT8 export and Rust validation in an isolated installation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import subprocess
import sys
import sqlite3
import time
import unittest
from unittest.mock import patch

from personalization import adaptive, style
from personalization.store import Personal
from service.correction import Spelling
from train.automatic import ROOT, public_cases
from train import schedule
from frontend.package import bundle


class Training(unittest.TestCase):
    def test_local_round(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle(root)
            folder = root/"personal"
            folder.mkdir(mode=0o700)
            (folder/"tuning").touch()
            p = Personal(folder)
            db = sqlite3.connect(root/"completion.db")
            sp = Spelling(db)
            lines = (ROOT/"train/dialogue/scenes.txt").read_text().splitlines()[1:]
            with p.db() as conn:
                for i, row in enumerate(public_cases()):
                    if i%2:
                        continue
                    word = row["target"]
                    code = lines[i].split("|")[0]
                    rival = row["choices"][0]
                    if not sp.reading(word, code) or not sp.reading(rival, code):
                        continue
                    for prefix in ("我想", "需要"):
                        style.remember(conn, code, "通用", prefix, code, word, rival,
                                       True, int(time.time()))
            db.close()
            self.assertTrue(schedule.due(root))
            adaptive.write(folder/"trainer.json", {"python":sys.executable})
            a, b = os.pipe()
            try:
                # Input resumed during a fit. Nothing can be published.
                os.write(b, b"R")
                with patch.object(schedule, "ROOT",root), patch.object(schedule,"resources",return_value=True):
                    schedule.attempt(a)
                self.assertFalse((folder/"active.json").exists())
                self.assertFalse((folder/"result.json").exists())
                self.assertFalse(list(folder.glob(".fit-*")))
            finally:
                os.close(a)
                os.close(b)
            subprocess.run([sys.executable, "-I", root/"train/automatic.py", root],
                           check=True, timeout=90)
            result = adaptive.read(root/"report.json")
            self.assertGreaterEqual(result["train"], 48)
            self.assertGreaterEqual(result["test"], 16)
            self.assertNotEqual((root/"candidate.safetensors").read_bytes(),
                                (root/"reranker-4M.safetensors").read_bytes())
            self.assertEqual(schedule.commit(root, root), result["accepted"])
            self.assertFalse(schedule.due(root))
            print({k:result[k] for k in ("train","test","personal","general","accepted")})


if __name__ == "__main__":
    unittest.main()
