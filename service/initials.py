"""Compose full initial sequences from public, independently verified chunks."""
from collections import defaultdict
import math
from struct import Struct

from personalization.vocabulary import TERMS, GENERAL, GROUPS, domain


def pack_chunks(size, choices):
    """All covered characters are BMP Han. Store exact counts and omit separators."""
    item = Struct(f"<{size*2}sI")
    return b"\0" + b"".join(item.pack(word.encode("utf-16le"), min(n, 0xffffffff))
                            for word,n in choices.items() if len(word) == size)


def unpack_chunks(size, blob):
    if not blob.startswith(b"\0"):  # a previous installation's public index
        for item in blob.decode().split():
            w, freq = item.split(":")
            yield w, int(freq)
        return
    item = Struct(f"<{size*2}sI")
    if (len(blob)-1) % item.size:
        raise ValueError("invalid chunk list")
    for word, n in item.iter_unpack(blob[1:]):
        yield word.decode("utf-16le"), n


# Parts of longer topical terms can support an otherwise unseen combination.
PARTS = defaultdict(set)
for term, tag in TERMS.items():
    for n in range(2, len(term)-1):
        PARTS[term[:n]].add(tag)
        PARTS[term[-n:]].add(tag)


def known(db, words):
    if not words:
        return set()
    query = "SELECT word FROM phrases WHERE strong=1 AND word IN (" + ",".join("?"*len(words)) + ")"
    return {w for w, in db.execute(query, tuple(words))}


def strength(n):
    # Extended entries are ranked by their constituents and independent
    # longer attestations. They do not carry corpus frequency counts.
    if n < 2500:
        return min(.65, (n-1600)*.001)
    return .45 + .11*math.log(n/2500)


def compose(db, by_key, key, scene, prefix, native, associations):
    size = len(key)
    if not (4 <= size <= 12 and sum(c in "aeiouv" for c in key) <= 1):
        return []
    spans = {key[i:j] for i in range(size-1) for j in range(i+2, min(size, i+6)+1)
             if i != 1 and j != size-1}
    marks = ",".join("?"*len(spans))
    chunks = defaultdict(dict)
    for code, blob in db.execute(f"SELECT code,choices FROM initials WHERE code IN ({marks})",
                                 tuple(s.encode() for s in spans)):
        chunks[code.decode()].update(unpack_chunks(len(code), blob))
    for code in spans:
        for w in by_key.get(code, ()):
            if len(w) == len(code):
                chunks[code].setdefault(w, 10000)

    original = native[0]
    heads = [w for w in native[:5] if 3 <= len(w) <= 6 and len(w) == size-2]
    recognized = known(db, [original, *heads])
    protected = original in recognized and len(original) == size
    results = {}
    weights = {}
    if associations:
        ends = list(chunks[key[-2:]])
        if ends:
            query = "SELECT word,counts FROM associations WHERE word IN (" + ",".join("?"*len(ends)) + ")"
            weights = dict(db.execute(query, ends))

    def fit(a, b):
        # Infer noun endings from counts of independent topic words that
        # precede them. Common across many topics means weaker evidence.
        counts = weights.get(b)
        tag = domain(a)
        if tag == "通用":
            tag = scene
        if not counts or tag == "通用":
            return 0.
        n = counts[list(GROUPS).index(tag)]
        return 1.5*n / (6 + sum(counts))

    def add(w, score, lead=False):
        if w != original and score > results.get(w, (0.,))[0]:
            results[w] = (score, lead and not protected)

    # A two-character (or longer) overlap establishes a dictionary link.
    # Merge it exactly once. The final full reading is checked by Decoder.
    for end in range(3, min(size, 7)):
        for start in range(max(1, size-6), end-1):
            shared = end-start
            right = defaultdict(list)
            for b, v in chunks[key[start:]].items():
                right[b[:shared]].append((b, v))
            for a, u in chunks[key[:end]].items():
                for b, v in right.get(a[-shared:], ()):
                    anchor = original.startswith(a)
                    if protected:
                        rival = a[-shared:] + original[end:]
                        if not (anchor and v >= 2500 and v >= 4*chunks[key[start:]].get(rival, 2500)):
                            continue
                    score = 1.10 + strength(u)+strength(v) + .58*anchor + fit(a, b[shared:])
                    score += .48*(v >= 2500) + .35*(u >= 2500)
                    add(a+b[shared:], score, anchor and v >= 2500 and u >= 2500)
    if protected:
        return [(w, *results[w]) for w in results]

    # Two unconnected words need additional evidence. A shared collocation
    # with the preceding word can disambiguate even very crowded initials.
    sides = [(chunks[key[:i]], chunks[key[i:]]) for i in range(max(2, size-6), min(7, size-1))]
    subject = max((original[:i] for i in range(2, size-1) if original[:i] in TERMS),
                  key=len, default="")
    head = prefix[-2:]
    links = known(db, {head+w for pair in sides for group in pair for w in group}) if len(head) == 2 else set()
    # Rime may supply an uncommon reading or a compound outside the
    # compressed initials index. Only combine attested whole prefixes
    # with independently supported suffixes. Verify all syllables later.
    for a in heads:
        if a not in recognized:
            continue
        tag = domain(a)
        anchor = original.startswith(a)
        if tag == "通用" or anchor and a not in TERMS:
            continue
        for b in list(chunks[key[-2:]])[:16]:
            related = fit(a, b)
            if head+b in links and a in TERMS:
                add(a+b, 3.1 + .4*related)
            elif anchor and tag in PARTS.get(b, ()) and related > .2:
                add(a+b, 3. + related)
            elif not anchor and related > .35:
                add(a+b, 2.1 + related)
    pairs = {}
    for left, right in sides:
        if not left or not right:
            continue
        l = [a for a in left if head+a in links]
        r = [b for b in right if head+b in links]
        for a in l[:4]:
            for b in r[:4]:
                if a != b:
                    add(a+b, 1.72)
        for a in list(left)[:8]:
            for b in list(right)[:8]:
                if size <= 9:
                    pairs[a+b] = strength(left[a])+strength(right[b])
        if size < 5:
            continue
        for a, u in list(left.items())[:8]:
            anchor = original.startswith(a)
            start = any(w.startswith(a[:2]) for w in native[:4])
            if not anchor and not (start and len(a) >= 3):
                continue
            for b, v in list(right.items())[:8]:
                if a == b or max(len(a),len(b)) < 3:
                    continue
                if not prefix and not (anchor and a in TERMS):
                    continue
                topic = scene != "通用" and (TERMS.get(b) == scene or scene in PARTS.get(b, ()))
                related = fit(a, b)
                weight = .25 + .48*anchor + .35*strength(u) + .85*strength(v) + .9*topic + related
                if anchor and len(a) >= 4 and u >= 2500:
                    weight += .24
                if len(a) == 2 and a not in TERMS and a not in l:
                    continue
                if len(b) == 2 and not (topic or anchor and related > .24):
                    continue
                if len(b) > 2 and v < 2500:
                    weight += .55 + .45*(a in TERMS)
                # After a recognizable subject, a complete long dictionary
                # suffix is stronger than combining two ambiguous initials
                # with a longer but unrelated version of the subject.
                if a == subject and len(b) >= 4:
                    weight += .45
                if anchor or topic:
                    add(a+b, weight)
    top = sorted(pairs, key=pairs.get, reverse=True)[:64]
    for word in sorted(known(db, top)):
        add(word, 1.34+min(.6, pairs[word]*.28))

    # Topic-backed chains can cover more than two chunks, including common
    # grammatical endings. Don't accumulate a bonus per arbitrary split.
    beam = defaultdict(list)
    beam[0] = [(0., "", "", 0)]
    for start in range(size-1):
        if not beam[start]:
            continue
        for end in range(start+2, min(start+6, size)+1):
            code = key[start:end]
            for w in by_key.get(code, ()):
                if len(w) != len(code):
                    continue
                topic = TERMS.get(w, "")
                for cost, text, label, n in beam[start][:5]:
                    if n and (not label or (not topic and w not in GENERAL)):
                        continue
                    value = cost + .24 + (.8 if topic == scene else 0.)
                    if topic and label:
                        value += .38 if topic == label else -.6
                    beam[end].append((value, text+w, topic or label, n+1))
            beam[end].sort(reverse=True)
            del beam[end][7:]
    for value, word, label, n in beam[size]:
        if n > 1 and label:
            if any(word.endswith(b) and word[:-len(b)] in TERMS for b in GENERAL):
                value = max(value, 2.1)
            add(word, min(2.15, value), label == scene)
    return [(word, *results[word]) for word in sorted(results, key=results.get, reverse=True)[:8]]
