"""CPU reranking adapter. Menu indices are always relative to the frozen input."""
import json
import math
import os
from pathlib import Path
import select
import subprocess
from time import perf_counter_ns

from .models import DEFAULT, ROOT, check

BINARY = ROOT / "build/ranker/release/ime-ranker"
BUDGET_MS = 5.0
POLICY = {"max_candidates": 4, "trusted_margin": 0.50, "margin": 0.25, "edit_penalty": 0.15,
          "max_candidate_chars": 12, "max_total_chars": 18, "initials_margin": 1.0}


def now_ms():
    return perf_counter_ns() / 1e6


def select_pool(menu, mode):
    """Refuse a partial/protected leader. Never introduce or synthesize a new item."""
    if not menu or menu[0]["protected"] or not menu[0]["eligible"]:
        return []
    pool = [i for i, item in enumerate(menu) if item["eligible"]]
    if mode in ("guarded", "compact"):
        # Prioritise independently attested terms over arbitrary concatenations.
        pool = [i for i in pool if i == 0 or menu[i]["supported"]][:POLICY["max_candidates"]]
        if mode == "compact":
            remaining = POLICY["max_candidate_chars"]
            for n, i in enumerate(pool):
                remaining -= len(menu[i]["text"])
                if remaining < 0:
                    pool = pool[:n]
                    break
    elif mode == "reference":
        pool = pool[:9]
    elif mode != "full":
        raise ValueError("Invalid ranking mode")
    return pool if len(pool) >= 2 else []


def decision(menu, pool, response, mode):
    if mode == "reference":
        idx = response["winner"]
        if type(idx) is not int or not 0 <= idx < len(pool):
            raise ValueError("invalid index")
        return pool[idx]
    scores = response["scores"]
    if len(scores) != len(pool) or not all(math.isfinite(s) for s in scores):
        raise ValueError("invalid scores")
    if mode == "full":
        return pool[max(range(len(pool)), key=scores.__getitem__)]
    adjusted = [s - menu[i]["cost"] * POLICY["edit_penalty"] for i, s in zip(pool, scores)]
    winner = max(range(len(pool)), key=adjusted.__getitem__)
    margin = POLICY["trusted_margin"] if menu[0]["trusted"] else POLICY["margin"]
    if mode == "compact" and menu[0].get("initials"):
        margin = POLICY["initials_margin"]
    return pool[winner] if adjusted[winner] - adjusted[0] >= margin else 0


class Ranker:
    """One request in flight. Late replies are drained, never applied to a new query."""
    def __init__(self, path=DEFAULT, name="4M", binary=BINARY):
        self.proc = None
        self.error = None
        self.pending = False
        started = now_ms()
        try:
            check(path, name)
            self.proc = subprocess.Popen([binary, path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         bufsize=0, stderr=subprocess.DEVNULL)
            ready = self._read(started + 5000)
            if ready.get("ready") is not True or ready["context"] < 32:
                raise ValueError("bad handshake")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.error = str(exc)
            self.close()
        self.load_ms = now_ms() - started

    def _read(self, deadline):
        # Worker emits a single compact response per request (< PIPE_BUF).
        stream = self.proc.stdout
        if not select.select([stream], [], [], max(0, deadline - now_ms()) / 1000)[0]:
            raise TimeoutError("CPU worker is busy")
        data = os.read(stream.fileno(), 4096)
        if not data.endswith(b"\n"):
            raise ValueError("incomplete reply")
        self.pending = False
        return json.loads(data)

    def memory_kib(self):
        fields = {}
        if self.proc is not None:
            for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
                if line.startswith(("VmRSS:", "VmHWM:")):
                    fields[line.split(":")[0]] = int(line.split()[1])
        return fields

    def rank(self, prefix, menu, mode="compact", budget=BUDGET_MS, measure=False):
        """In profiling mode retain late predictions for diagnostics, never promote them."""
        start = now_ms()
        def original(reason):
            return {"winner": 0, "reason": reason, "elapsed_ms": now_ms() - start}
        if self.proc is None:
            return original("unavailable")
        pool = select_pool(menu, mode)
        if not pool:
            return original("protected_or_insufficient")
        try:
            if self.pending:
                try:
                    self._read(start)
                except TimeoutError:
                    return original("busy")
            candidates = [menu[i]["text"] for i in pool]
            limit = POLICY["max_total_chars"] - sum(map(len, candidates)) if mode == "compact" else 32
            request = {"prefix": prefix[-limit:], "candidates": candidates,
                       "reference": mode == "reference", "trusted": menu[0]["trusted"]}
            data = (json.dumps(request, ensure_ascii=False) + "\n").encode()
            if len(data) > 4096 or os.write(self.proc.stdin.fileno(), data) != len(data):
                raise ValueError("request rejected")
            self.pending = True
            reply = self._read(start + (2000 if measure else budget))
            proposal = decision(menu, pool, reply["prediction"], mode)
            elapsed = now_ms() - start
            result = {"winner": proposal if elapsed <= budget else 0,
                      "reason": "ok" if elapsed <= budget else "timeout", "elapsed_ms": elapsed}
            if measure:
                result.update(proposal=proposal, pool=pool, prediction=reply["prediction"],
                              compute_us=reply["cpu_wall_us"])
            return result
        except TimeoutError:
            return original("timeout")
        except (OSError, ValueError, TypeError, IndexError, KeyError, OverflowError):
            self.close()
            return original("failed")

    def close(self):
        if self.proc is not None:
            proc, self.proc = self.proc, None
            proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.wait()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
