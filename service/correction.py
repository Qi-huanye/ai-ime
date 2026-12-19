"""Local, bounded one-edit spelling search for the native candidate page."""
from dataclasses import dataclass
import math
import re
from zlib import crc32

from personalization.edits import edits, pattern
from service.features import lexical_evidence

HAN = re.compile("[一-鿿]{2,6}")
INPUT = re.compile("[a-z]{4,24}")
COST = {"missing": 0., "extra": 0., "transpose": .86, "neighbor": .23}


@dataclass(frozen=True)
class Repair:
    word: str
    code: str
    score: float
    front: bool

    def field(self, pos):
        return f"@{pos}:{self.word}:{self.code}"


def choose(options, words, order, scores, topical=None):
    """Only confident corrections can take space. Keep the previous first nearby."""
    if not options:
        return []
    # The model may miss the UI deadline. A topic can still disambiguate
    # homophones of one verified repair, never authorize a different edit.
    use_topic = not scores and topical and all(o.code == options[0].code for o in options)
    def value(item):
        # Compare the context gain between homophones, not word lengths.
        if use_topic:
            return item.score + topical.get(item.word, 0.)
        a, b = scores.get(item.word, (0., 0.))
        return item.score + min(1.8, max(-1.8, a - .8*b)) if scores else item.score

    best = max(options, key=value)
    leader = words[order[0]]
    if best.word == leader:
        # Keep Rime's original selection path when it already found the fix.
        # This is a feedback hint only, never an extra menu item.
        return [best.field("R")] if best.front else []
    # A close contest between distinct spellings should not take space.
    close = any(o.code != best.code and value(o) > value(best) - .26 for o in options)
    first = int(not best.front or close)
    out = [best.field(first)]
    # Two readings of the same repair can be useful (点击/电机). Never
    # push the old leader past slot 2. Don't manufacture a second spelling.
    others = [o for o in options if o.code == best.code and o.word not in (best.word, leader)
              and (value(o) >= value(best) - 2.4 or o.score >= 3.6)]
    if others and len(words) >= 4:
        out.append(max(others, key=value).field(2))
    return out


class Spelling:
    def __init__(self, db):
        self.db = db
        self.bits = db.execute("SELECT bits FROM spell_filter").fetchone()[0]
        self.sounds = {}
        for c, sound in db.execute("SELECT han,sound FROM readings"):
            self.sounds.setdefault(c, []).append(sound)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='primary_sound'").fetchone():
            for ch, first in db.execute("SELECT han,sound FROM primary_sound"):
                if ch in self.sounds and first in self.sounds[ch]:
                    self.sounds[ch].remove(first)
                    self.sounds[ch].insert(0, first)
        self.syllables = {s for row in self.sounds.values() for s in row}

    def reading(self, word, key, mixed=True):
        """Align all letters to all characters. Prefer full syllables to initials."""
        if (not re.fullmatch("[一-鿿]{1,24}", word) or not re.fullmatch("[a-z]{1,96}", key)
                or not len(word) <= len(key) <= 6*len(word)):
            return ()
        paths = {0: (0, ())}
        for n, ch in enumerate(word):
            tail = len(word)-1-n
            next_paths = {}
            for rank, sound in enumerate(self.sounds.get(ch, ())):
                for i, (score, parts) in paths.items():
                    if not key.startswith(sound[0], i):
                        continue
                    minimum = 1 if mixed else len(sound)
                    for k in range(min(len(sound), len(key)-tail-i), minimum-1, -1):
                        end = i+k
                        if end+6*tail < len(key) or not key.startswith(sound[:k], i):
                            continue
                        value = score + (24 if k == len(sound) else 2 if k == 1 else 0) - rank
                        if end not in next_paths or next_paths[end][0] < value:
                            next_paths[end] = value, (*parts, sound)
            if not next_paths:
                return ()
            paths = next_paths
        return paths.get(len(key), (0, ()))[1]

    def _ends(self, word, code, short=False):
        spans = {0}
        for char in word:
            sounds = self.sounds.get(char, ())
            if short:
                sounds = {s[:n] for s in sounds for n in range(1, len(s)+1)}
            spans = {i+len(s) for i in spans for s in sounds if code.startswith(s, i)}
            if not spans:
                break
        return spans

    def matches(self, word, code, short=False):
        """Check an entire reading, including polyphonic characters."""
        if not HAN.fullmatch(word) or not re.fullmatch("[a-z]{3,24}", code):
            return False
        return len(code) in self._ends(word, code, short)

    def replacement(self, typed, original, old, kept, entered, word):
        """Validate a new Rime commit replacing all or the end of the last one.

        'typed' is the physical spelling. 'original' may be a confirmed
        automatic repair. A partial deletion must have a unique syllable split.
        Never guess a missing suffix from an already committed word.
        """
        if (not re.fullmatch("[a-z]{1,64}", typed) or not re.fullmatch("[一-鿿]{1,12}", old)
                or not 0 <= kept < len(old) or not re.fullmatch("[a-z]{1,64}", entered)
                or not re.fullmatch("[一-鿿]{1,12}", word)):
            return None
        if original != typed and not self.confirmed(typed, original, old):
            return None
        target = old[:kept] + word
        if old == target or not re.fullmatch("[一-鿿]{1,12}", target):
            return None
        code = entered
        if kept:
            splits = [i for i in self._ends(old[:kept], original)
                      if len(original)-i in self._ends(old[kept:], original[i:])]
            if len(splits) != 1 or len(entered) not in self._ends(word, entered):
                return None
            code = original[:splits[0]] + entered
        if not self.reading(target, code, mixed=code == typed):
            return None
        if code == typed:
            # The user either switched homophones or restored a valid
            # reading after an unwanted automatic correction.
            if original == typed and not self.reading(old, typed):
                return None
        elif not HAN.fullmatch(target) or not pattern(typed, code):
            return None
        return code, target

    def confirmed(self, typed, code, word, retyped=False):
        if not self.matches(word, code) or not INPUT.fullmatch(typed) or typed == code:
            return None
        if retyped and code.startswith(typed):
            # Erasing and re-entering the same letters before continuing is common.
            return None
        if pattern(typed, code):
            return typed, code, word
        if retyped:
            # A slip was fixed before the word was complete. Only reconstruct
            # the untyped suffix if there is one unambiguous edit.
            variants = set()
            for length in (len(typed), len(typed)-1, len(typed)+1):
                if length >= len(code):
                    continue
                attempt = typed + code[length:]
                if pattern(attempt, code) and not typed.endswith(code[length:]):
                    variants.add(attempt)
            if len(variants) > 1:
                # Prefer a replacement over inventing an insertion/deletion.
                variants = {v for v in variants if len(v) == len(code)}
            if len(variants) == 1:
                return variants.pop(), code, word
        return None

    def _maybe(self, data):
        h = crc32(data)
        return self.bits[(h >> 3) % len(self.bits)] & (1 << (h & 7))

    def _lookup(self, codes):
        candidates = set()
        for code in codes:
            key = code.encode()
            if self._maybe(key):
                candidates.add(key)
        if not candidates:
            return {}
        query = "SELECT code,choices FROM spell WHERE code IN (" + ",".join("?" * len(candidates)) + ")"
        data = self.db.execute(query, tuple(candidates))
        return {k.decode(): [(w, int(f)) for item in v.decode().split()
                             for w, f in [item.split(":")]] for k, v in data}

    def _pairs(self, key, chunks):
        # Only combine two full words that also occur together in the public
        # dictionary. Never synthesize a sentence from unrelated fragments.
        splits = [(key[:i], key[i:]) for i in range(3, len(key)-2)]
        sides = [(a, b, flip) for x, y in splits for a, b, flip in
                 ((x, y, False), (y, x, True)) if a in chunks]
        if not sides:
            return {}
        found = {}
        for prefix, rest, flip in sides[:6]:
            for corrected, choices in self._lookup(edits(rest)).items():
                left, right = (corrected, prefix) if flip else (prefix, corrected)
                a, b = (choices, chunks[prefix]) if flip else (chunks[prefix], choices)
                for x, u in a[:3]:
                    for y, v in b[:3]:
                        if len(x+y) <= 6:
                            found[x+y] = (left+right, int(math.sqrt(u*v)))
        if not found:
            return {}
        names = sorted(found, key=lambda w: found[w][1], reverse=True)[:64]
        sql = "SELECT word FROM phrases WHERE word IN (" + ",".join("?" * len(names)) + ")"
        out = {}
        for (word,) in self.db.execute(sql, names):
            code, freq = found[word]
            out.setdefault(code, []).append((word, freq))
        return out

    def propose(self, key, words, prefix="", exact=None, patterns=None, evidence=None):
        if (not INPUT.fullmatch(key) or not set(key).intersection("aeiouv")
                or key in self.syllables or not words or words[0] == "-"):
            return []
        exact, patterns = exact or {}, patterns or {}
        learned = {pair for pair, n in exact.items() if n >= .4}
        chunks = self._lookup([key])
        common = bool(chunks and chunks[key][0][1] >= 50000)
        if chunks and not learned and (common or len(prefix) < 2):
            return []
        native = words[0]
        known = self.db.execute("SELECT 1 FROM phrases WHERE word=?", (native,)).fetchone()
        valid = bool(chunks) or self.matches(native, key)
        short = self.matches(native, key, short=True)
        # Clean pinyin and established abbreviations keep their native choices.
        protected = bool(chunks or (known and short))
        if protected and not learned and len(prefix) < 2:
            return []
        if evidence is None:
            evidence, _ = lexical_evidence(self.db, prefix, [w for w in words if w != "-"])
        if not learned and max(evidence.values(), default=0) >= 2 and protected:
            return []
        if (not learned and len(native) > 6 and len(key) >= 18 and
                self.reading(native, key, mixed=False)):
            # Longer than the repair dictionary's maximum word length.
            # Shorter full parses can still hide a misspelling.
            return []
        if len(key) >= 7:
            chunks = self._lookup([s for i in range(3, len(key)-2) for s in (key[:i], key[i:])])
            if any(key[:i] in chunks and key[i:] in chunks for i in range(3, len(key)-2)):
                if not learned:
                    return []
                valid = protected = True
        candidates = self._lookup(edits(key))
        if len(key) >= 7 and chunks and not known:
            candidates.update(self._pairs(key, chunks))
        for code, word in learned:
            if self.matches(word, code) and pattern(key, code):
                candidates.setdefault(code, []).append((word, 150000))
        pool = {}
        for code, items in candidates.items():
            edit = pattern(key, code)
            if not edit:
                continue
            kind = edit.split(":")[0]
            prior = COST[kind] + patterns.get(edit, 0.)
            if kind == "extra":
                if code == key[:-1] and key[-1] != key[-2] and key[-1] not in "aeiouv":
                    # A final initial is usually the start of the next syllable.
                    prior -= 2.1
                elif any(a == b and key[:i]+key[i+1:] == code
                         for i, (a, b) in enumerate(zip(key, key[1:]))):
                    prior += .65
            for word, freq in items:
                habit = exact.get((code, word), 0.)
                if habit < -.15 or (common and habit < .4) or not self.matches(word, code):
                    continue
                meaning = getattr(exact, "meaning", exact).get((code, word), 0.)
                score = math.log(freq / 10000.) + prior + min(5., meaning * 3.)
                if score < -.4 and len(prefix) < 2:
                    continue
                if word not in pool or score > pool[word][1]:
                    pool[word] = code, score, habit
        if not pool:
            return []
        phrases, _ = lexical_evidence(self.db, prefix, list(pool))
        results = []
        for word, (code, score, habit) in pool.items():
            length = phrases.get(word, 0)
            # A valid word or abbreviation needs explicit personal evidence
            # or an established multi-character collocation. Keep it on space.
            if protected and habit < .4 and length < 2:
                continue
            if length >= 2:
                score = max(4.5, score + 5.0) + .25*length
            elif length:
                score += 1.8
            if score < .9 and not length:
                continue
            # A phonetic but unknown combination (e.g. 中狗) may yield
            # space after an explicit confirmation. Established words and
            # valid compound parses retain space even after confirmation.
            front = habit >= .4 or (score >= 2.25 and not (valid and (known or len(native) <= len(word))))
            if protected or (code.startswith(key) and habit < .4 and length < 2):
                front = False
            if valid and habit < .4 and length < 2 and len(code) < len(key):
                # Do not silently drop an entire valid syllable in a sentence.
                front = False
            if len(key) < 5 and habit < .4 and length < 2:
                front = False
            if evidence and length < max(evidence.values()) and habit < .4:
                front = False
            if not front and score < 1.65:
                continue
            results.append(Repair(word, code, score, front))
        results.sort(key=lambda r: (-r.score, r.word))
        return results[:3]
