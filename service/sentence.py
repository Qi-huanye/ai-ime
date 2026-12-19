"""Find one local keyboard slip between complete, ordered syllables."""
from bisect import bisect_left
from dataclasses import dataclass
import math
from zlib import crc32

from personalization.edits import pattern
from service.initials import known


def deletion_key(text):
    # 23 hint bits, four for the removed position, five for its letter.
    # Collisions add lookups only. The exact key is always checked below.
    return (crc32(text) & 0x7fffff) << 9


def deletions(code):
    for i, letter in enumerate(code):
        if not i or letter != code[i-1]:
            yield deletion_key(code[:i]+code[i+1:]) | (i << 5) | (letter-97)


class Prefixes:
    """Validated menu heads in one uninterrupted composition, never saved."""
    def __init__(self):
        self.heads = {}
        self.clear()

    def clear(self):
        self.last = self.field = None
        self.until = 0.
        self.heads.clear()

    def observe(self, spelling, key, native, field, now):
        if now >= self.until or self.field != field or (
                self.last != hash(key) and self.last != hash(key[:-1])):
            self.clear()
        self.last = hash(key)
        self.field = field
        self.until = now+4.
        self.heads.pop(len(key)-17, None)
        if 2 <= len(native) <= 22 and spelling.reading(native, key, mixed=False):
            self.heads[len(key)] = native
        return self.heads


@dataclass(frozen=True)
class Fragment:
    offset: int
    typed: str
    code: str
    word: str
    protected: bool = False
    aligned: bool = False

    def field(self, position, sentence):
        return f"%{position}:{sentence}:{self.offset}:{self.typed}:{self.code}:{self.word}"


class SentenceRepair:
    def __init__(self, spelling):
        self.sp = spelling
        self.index = ()
        self.leading = {}
        db = self.sp.db
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='deletions'").fetchone():
            self.index = memoryview(db.execute("SELECT entries FROM deletions").fetchone()[0]).cast("I")
            for ch, sound, freq in db.execute("SELECT han,sound,freq FROM primary_sound ORDER BY freq DESC,han"):
                self.leading.setdefault(sound, (ch, freq))

    def insertions(self, text):
        needle = deletion_key(text)
        i = bisect_left(self.index, needle)
        while i < len(self.index) and self.index[i] >> 9 == needle >> 9:
            entry = self.index[i]
            pos = (entry >> 5) & 15
            if pos <= len(text):
                yield text[:pos] + bytes([97+(entry & 31)]) + text[pos:]
            i += 1

    def nearby(self, gap, aligned):
        # Missing letter, extra letter, transposition or a neighbouring key.
        # Only exact keys in the public dictionary are scored. A matching
        # deletion hash can never itself establish a valid correction.
        data = gap.encode()
        yield from self.insertions(data)
        for i in range(len(data)):
            if aligned and i+1 < len(data) and data[i] != data[i+1]:
                swap = data[:i]+data[i:i+2][::-1]+data[i+2:]
                if self.sp._maybe(swap):
                    yield swap
            cut = data[:i] + data[i+1:]
            if i and data[i-1] == data[i]:
                continue
            if not aligned or data[i:i+1] == data[i+1:i+2]:
                if self.sp._maybe(cut):
                    yield cut
            if not aligned:
                yield from self.insertions(cut)

    def anchors(self, native, key, reverse=False):
        start = len(key) if reverse else 0
        found = {start: 0}
        ends = {start}
        for j, ch in enumerate(reversed(native) if reverse else native):
            sounds = self.sp.sounds.get(ch, ())
            if reverse:
                ends = {i-len(t) for t in sounds for i in ends if key.endswith(t, 0, i)}
            else:
                ends = {i+len(t) for t in sounds for i in ends if key.startswith(t, i)}
            if not ends:
                break
            for i in ends:
                found[i] = j+1
        return found

    def spans(self, native, key, prefixes):
        """Leave both sides intact. If Rime stopped early, a *complete*
        dictionary tail can also supply a right anchor."""
        left = self.anchors(native, key)
        right = self.anchors(native, key, True)
        size = len(key)
        aligned = left.get(size) == len(native)
        start, end = max(left), min(right)
        starts = {i: native[:n] for i,n in left.items()}
        ends = {j: native[len(native)-n:] for j,n in right.items()}
        if not aligned:
            for i, text in prefixes.items():
                if 4 <= size-i <= 16:
                    starts.setdefault(i, text)
        if not aligned and end-start >= 5:
            tails = self.sp._lookup(key[i:] for i in range(max(4, size-16, start-2), end))
            for code, items in tails.items():
                j = size-len(code)
                if items[0][1] >= 5000:
                    ends.setdefault(j, items[0][0])
        if not aligned and end-start >= 8:
            # An earlier homophone may have changed the syllable boundary.
            # Bridge at most one common word and one following syllable.
            spans = [(i,j) for i in left if i >= start-6
                     for j in range(start+1, min(end-3, i+11))]
            pieces = self.sp._lookup(key[i:j] for i,j in spans)
            for i,j in spans:
                chunk = pieces.get(key[i:j])
                if not chunk or chunk[0][1] < 100000:
                    continue
                anchor = starts[i]+chunk[0][0]
                starts.setdefault(j, anchor)
                for k in range(j+2, min(end-3, j+7)):
                    unit = self.leading.get(key[j:k])
                    if unit and unit[1] >= 500000:
                        starts.setdefault(k, anchor+unit[0])
        windows = []
        for i, head in reversed(list(starts.items())):
            if not aligned and i < start-14:
                continue
            for j, tail in ends.items():
                if not 4 <= j-i <= 16 or not 2 <= len(head)+len(tail) <= 22:
                    continue
                if aligned:
                    gap = len(native)-len(head)-len(tail)
                    if not 2 <= gap <= 5:
                        continue
                elif not (i < end and j >= start and j <= end+12):
                    continue
                windows.append((i, j, head, tail))
        return aligned, windows[:48]

    def join(self, key, head, word, code, tail):
        """Restore a broken boundary only with matching public readings."""
        if not head:
            return head, False
        positions = self.anchors(head, key)
        codes = [key[i:] for i,n in positions.items() if 0 < len(head)-n <= 2]
        if not codes:
            return head, False
        pronunciations = self.sp._lookup([*codes, codes[-1]+code])
        stable = False
        if len(head) >= 2 and len(codes) == 2:
            exact = pronunciations.get(codes[0], ())
            stable = dict(exact).get(head[-2:], 0) >= 50000
            if (exact and exact[0][1] >= 100000 and head[-2:] not in dict(exact)
                    and len(exact[0][0]) == 2 and (len(head) == 2 or
                    not known(self.sp.db, [head[-3:-1], head[-2:]]))):
                head = head[:-2]+exact[0][0]
        sound = codes[-1]
        alternatives = []
        usual = self.leading.get(sound)
        if usual and not stable:
            alternatives.append(usual[0])
        alternatives.extend(w[0] for w,_ in pronunciations.get(sound+code, ()) if w[1:] == word)
        options = [*dict.fromkeys([head[-1], *alternatives])]
        links = known(self.sp.db, [a+word+t for a in options for t in ("", tail)] +
                      ([word+tail] if tail else []))
        if links:
            best = max(options, key=lambda a: (2*(a+word+tail in links)+(a+word in links)))
            return head[:-1]+best, True
        return head, False

    def suggest(self, key, native, prefixes=None):
        if (not self.index or not 10 <= len(key) <= 64 or len(native) < 3
                or len(key) < 2*len(native) or sum(c in "aeiouv" for c in key) < 3):
            return []
        prefixes = prefixes or {}
        aligned, windows = self.spans(native, key, prefixes)
        if not windows:
            return []
        if aligned:
            parts = {native[i:j] for i in range(len(native)) for j in range(i+2,min(i+5,len(native))+1)}
            words = known(self.sp.db, parts | {native})
            if native in words:
                return []
            inside = {k for i in range(len(native)) for j in range(i+2,min(i+5,len(native))+1)
                      if native[i:j] in words for k in range(i+1,j)}
        candidates = {}
        for i, j, head, tail in windows:
            typed = key[i:j]
            for candidate in dict.fromkeys(self.nearby(typed, aligned and bool(tail))):
                if not candidate.isalpha():
                    continue
                corrected = candidate.decode()
                if corrected == typed:
                    continue
                edit = pattern(typed, corrected)
                if edit:
                    candidates.setdefault(corrected, []).append((i, j, head, tail, edit.split(":")[0]))
        if not candidates:
            return []
        public = self.sp._lookup([*candidates, *(key[i:j] for i,j,_,_ in windows)])
        proposals, tests = [], set()
        for code, matches in candidates.items():
            for i,j,head,tail,kind in matches:
                typed = key[i:j]
                if j == len(key) and code.startswith(typed):
                    continue  # an unfinished last syllable
                old = native[len(head):len(native)-len(tail)]
                if aligned and len(old) < 3 and (
                        head and head[-1:]+old in words or tail and old+tail[:1] in words):
                    continue
                repeat = kind == "extra" and any(
                    typed[m] == typed[m+1] and typed[:m]+typed[m+1:] == code
                    for m in range(len(typed)-1))
                if kind == "extra" and not repeat and j == len(key) and code == typed[:-1]:
                    continue
                previous = dict(public.get(typed, ())).get(old, 0)
                if aligned and previous and kind not in ("missing", "transpose"):
                    continue
                earlier = prefixes.get(i) if not aligned and not tail else None
                for word, freq in public.get(code, ()):
                    if freq < 5000:
                        continue
                    if head+word+tail == native:
                        # An incidental partial syllable cannot veto the
                        # entire search, but respect a clear native repair.
                        if kind == "transpose" and freq >= 50000:
                            return []
                        continue
                    left = earlier or head
                    phrases = [left[-n:]+word for n in range(2,min(4,len(left))+1)]
                    phrases += [word+tail[:n] for n in range(2,min(4,len(tail))+1)]
                    tests.update(phrases)
                    protected = aligned and old in words
                    fix = Fragment(i, typed, code, word, protected, aligned)
                    proposals.append((fix, left, tail, old, earlier, previous, kind, repeat, freq, phrases))
        # A single lookup covers every boundary, including less frequent
        # meanings of a repaired reading. Keep work bounded on ambiguous keys.
        hits = known(self.sp.db, sorted(tests)[:512])
        pool = {}
        endings = {}
        for fix, head, tail, old, earlier, previous, kind, repeat, freq, phrases in proposals:
            i, typed, word, code = fix.offset, fix.typed, fix.word, fix.code
            j = i+len(typed)
            support = not hits.isdisjoint(phrases)
            if not support and freq < 15000:
                continue
            if aligned and not support:
                if typed in public and not fix.protected:
                    continue
                if previous and not (kind == "transpose" and freq > 4*previous):
                    continue
                if fix.protected and not previous and not (
                        kind in ("missing","transpose") and freq >= 200000):
                    continue
                if freq < 75000 or not repeat and kind not in ("transpose", "missing"):
                    continue
            if len(tail) >= 2:
                if j not in endings:
                    endings[j] = self.sp._lookup([key[j:]]).get(key[j:], ())
                ending = endings[j]
                if ending and ending[0][1] >= 200000 and tail not in dict(ending):
                    tail = ending[0][0]
            joined, linked = self.join(key[:i], head, word, code, tail)
            if not support and (not earlier or linked):
                head = joined
            if aligned and not fix.protected:
                if (len(head) in inside or len(native)-len(tail) in inside) and not (
                        linked and tail and known(self.sp.db, [head[-1:]+word+tail])):
                    continue
                if not repeat and len(old) <= len(word) and not (linked or support):
                    continue
            value = math.log(freq/15000.)*.36 + {"transpose":.85, "missing":.42,
                                                 "neighbor":.27, "extra":.78 if repeat else .12}[kind]
            value += .17*(len(word)-2) + .35*linked + 1.3*support - .4*fix.protected
            text = head+word+tail
            if not aligned and len(head) < len(native) and text.startswith(native):
                value += .55
            if not aligned and native.startswith(text):
                value += .6
            if earlier:
                value += .3
            if code.endswith(typed):
                value -= .42
            if not 4 <= len(text) <= 24 or len(key)-len(typed)+len(code) > 64:
                continue
            if text not in pool or pool[text][0] < value:
                pool[text] = value, fix
        out = []
        for text, (value, fix) in sorted(pool.items(), key=lambda row: (-row[1][0], row[0]))[:8]:
            whole = key[:fix.offset]+fix.code+key[fix.offset+len(fix.typed):]
            if not self.sp.reading(text, whole, mixed=False):
                continue
            if text == native:
                if not out:
                    return []
                continue
            if value < 1.15 or out and value < out[0][1]-.95:
                break
            front = not aligned and value >= 1.55 and (
                pattern(fix.typed, fix.code).startswith("transpose") or not self.sp.reading(native, key))
            out.append((text, value, front, fix))
            if len(out) == 3:
                break
        return out
