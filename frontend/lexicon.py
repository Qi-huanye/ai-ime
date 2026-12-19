"""Index public phrases once, independent of the user's Rime database."""
from array import array
import math
import os
from pathlib import Path
import re
import sqlite3
from zlib import crc32
from tempfile import TemporaryDirectory

from eval.models import DEFAULT, ROOT, check
from service.initials import pack_chunks
from service.sentence import deletions

SOURCE = Path("/usr/share/rime-data/cn_dicts")
HAN = re.compile("[一-鿿]{2,9}")


def phrases():
    for name in ("base", "ext", "tencent"):
        path = SOURCE / (name + ".dict.yaml")
        if not path.is_file():
            continue
        with path.open() as stream:
            for line in stream:
                word, sep, rest = line.partition("\t")
                if not sep or not HAN.fullmatch(word):
                    continue
                # A single Han pair is weak evidence. Skip rare names and noise.
                strong = True
                if len(word) == 2:
                    weight = rest.rstrip().rpartition("\t")[-1]
                    strong = name == "base" and weight.isdigit() and int(weight) >= 1000
                yield (word, int(strong))


def chunk_index(db):
    """Add multiword entries whose parts are also common dictionary words.

    The extended and Tencent dictionaries usually lack meaningful counts.
    Use the frequencies of their components to break ties, but keep these
    estimates below the counted vocabulary. Never index private Rime data.
    """
    from collections import defaultdict
    from itertools import chain, groupby, pairwise
    from personalization.vocabulary import GROUPS, TERMS
    db.execute("CREATE TABLE initials(code BLOB PRIMARY KEY, choices BLOB) WITHOUT ROWID")
    db.execute("CREATE TABLE associations(word TEXT PRIMARY KEY, counts BLOB) WITHOUT ROWID")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='phrases'").fetchone():
        common = dict(db.execute("SELECT word, max(freq) FROM src GROUP BY word"))
        primary = {c: s[0] for c, s in db.execute("SELECT han,sound FROM primary_sound")}
        singles = dict(db.execute("SELECT han,freq FROM primary_sound WHERE freq>=50000"))
        tags = {word: list(GROUPS).index(tag) for word, tag in TERMS.items() if len(word) == 2}
        affinity = defaultdict(lambda: bytearray(len(GROUPS)))

        def chunks():
            words = (w for w, in db.execute("SELECT word FROM phrases ORDER BY word"))
            for word, following in pairwise(chain(words, ("",))):
                if len(word) == 4 and word[:2] in tags and word[2:] in common:
                    affinity[word[2:]][tags[word[:2]]] += 1
                if len(word) not in (3, 4) or common.get(word, 0) >= 2500:
                    continue
                extends = len(word) == 4 and following.startswith(word)
                if len(word) == 3:
                    weight = max(singles.get(word[0], 0)*common.get(word[1:], 0),
                                 common.get(word[:2], 0)*singles.get(word[-1], 0)//3)
                else:
                    weight = common.get(word[:2], 0)*common.get(word[2:], 0)
                if weight < (1000 if extends else 200000)**2:
                    continue
                code = "".join(primary.get(c, "") for c in word)
                if len(code) == len(word):
                    yield word, min(2499, int(math.log(weight) * 70)+500*extends), code.encode()

        db.executemany("INSERT INTO src(word,freq,short) VALUES (?,?,?)", chunks())
        db.executemany("INSERT INTO associations VALUES (?,?)",
                       ((word, counts) for word, counts in affinity.items() if sum(counts) >= 2))
    groups = db.execute("SELECT short,word,freq FROM src WHERE code IS NULL OR freq>=2500 "
                        "ORDER BY short,freq DESC,word")
    for code, group in groupby(groups, key=lambda r: r[0]):
        choices = {}
        for _, word, freq in group:
            choices.setdefault(word, freq)
            if len(choices) >= (40 if len(code) == 2 else 16):
                break
        db.execute("INSERT INTO initials VALUES (?,?)", (code, pack_chunks(len(code), choices)))


def spelling_index(db):
    # Keep only fairly common terms in the fast path. The full phrase index
    # still covers combinations, including terms without explicit pinyin.
    db.execute("CREATE TABLE readings(han TEXT, sound TEXT, PRIMARY KEY(han, sound)) WITHOUT ROWID")
    db.execute("CREATE TABLE primary_sound(han TEXT PRIMARY KEY, sound TEXT, freq INTEGER) WITHOUT ROWID")
    db.execute("CREATE TABLE spell(code BLOB PRIMARY KEY, choices BLOB) WITHOUT ROWID")
    db.execute("CREATE TABLE spell_filter(bits BLOB)")
    with (SOURCE/"8105.dict.yaml").open() as f:
        for line in f:
            fields = line.strip().split("\t")
            if (len(fields) == 3 and re.fullmatch("[一-鿿]", fields[0])
                    and re.fullmatch("[a-z]{1,6}", fields[1])):
                db.execute("INSERT OR IGNORE INTO readings VALUES (?,?)", fields[:2])
                weight = int(fields[2]) if fields[2].isdigit() else 1
                db.execute("INSERT INTO primary_sound VALUES (?,?,?) ON CONFLICT(han) DO UPDATE SET "
                           "sound=excluded.sound,freq=excluded.freq WHERE freq<excluded.freq",
                           (*fields[:2], weight))
    # Sorting in SQLite also works for unsorted local releases of Rime Ice.
    db.execute("CREATE TEMP TABLE src(code BLOB,word TEXT,freq INTEGER,short BLOB)")
    with (SOURCE/"base.dict.yaml").open() as f:
        for line in f:
            fields = line.rstrip().split("\t")
            if (len(fields) != 3 or not fields[2].isdigit() or int(fields[2]) < 1000
                    or not re.fullmatch("[一-鿿]{2,6}", fields[0])):
                continue
            code = fields[1].replace(" ", "")
            if re.fullmatch("[a-z]{3,24}", code):
                short = "".join(s[0] for s in fields[1].split())
                db.execute("INSERT INTO src VALUES (?,?,?,?)",
                           (code.encode(), fields[0], int(fields[2]), short.encode()))
    # A small negative filter skips random B-tree reads for implausible edits.
    # A hit always requires an exact key comparison in SQLite.
    from itertools import groupby
    bits = bytearray(1 << 19)
    dropped = []
    rows = db.execute("SELECT code,word,freq FROM src ORDER BY code,freq DESC,word")
    for code, group in groupby(rows, key=lambda r: r[0]):
        words = {}
        for _, word, freq in group:
            words.setdefault(word, freq)
            if len(words) == 5:
                break
        choices = " ".join(f"{w}:{v}" for w, v in words.items()).encode()
        db.execute("INSERT INTO spell VALUES (?,?)", (code, choices))
        # A compact deletion index bounds the cost of locating a slip in a
        # longer sentence. Hashes are only hints. Readers verify the edit,
        # the exact public dictionary key and every syllable independently.
        if 4 <= len(code) <= 16 and max(words.values()) >= 15000:
            dropped.extend(deletions(code))
        h = crc32(code)
        bits[(h >> 3) % len(bits)] |= 1 << (h & 7)
    db.execute("INSERT INTO spell_filter VALUES (?)", (bits,))
    db.execute("CREATE TABLE deletions(entries BLOB)")
    dropped.sort()
    db.execute("INSERT INTO deletions VALUES (?)", (array("I", dropped),))
    del dropped
    chunk_index(db)
    db.execute("DROP TABLE src")
    print(db.execute("SELECT count(*) FROM spell").fetchone()[0], "spellings")


def build(db):
    # A single row per phrase supports any split between prefix and candidate.
    # CJK phrases use two bytes per character in this local index.
    db.execute("PRAGMA encoding='UTF-16le'")
    db.execute("PRAGMA cache_size=-49152")
    db.execute("CREATE TABLE phrases(word TEXT PRIMARY KEY, strong INTEGER NOT NULL) WITHOUT ROWID")
    db.executemany("INSERT OR IGNORE INTO phrases VALUES (?,?)", phrases())
    print(db.execute("SELECT count(*) FROM phrases").fetchone()[0], "phrases")
    db.execute("CREATE TABLE next(head TEXT PRIMARY KEY, tail TEXT, weight INTEGER) WITHOUT ROWID")
    with (SOURCE/"base.dict.yaml").open() as f:
        for line in f:
            fields = line.rstrip().split("\t")
            if len(fields) != 3 or not fields[2].isdigit() or int(fields[2]) < 1000:
                continue
            word = fields[0]
            if re.fullmatch("[一-鿿]{3,7}", word):
                for size in range(2, min(6, len(word))):
                    db.execute("INSERT INTO next VALUES (?,?,?) ON CONFLICT(head) DO UPDATE SET "
                               "tail=excluded.tail, weight=excluded.weight WHERE weight<excluded.weight",
                               (word[:size], word[size:], int(fields[2])))
    print(db.execute("SELECT count(*) FROM next").fetchone()[0], "continuation stems")
    spelling_index(db)


if __name__ == "__main__":
    check(DEFAULT, "4M")
    target = ROOT/"build/context/completion.db"
    with TemporaryDirectory(dir=target.parent) as work:
        path = Path(work)/target.name
        db = sqlite3.connect(path)
        try:
            with db:
                build(db)
            db.execute("VACUUM")
        finally:
            db.close()
        os.replace(path, target)
        print(target.stat().st_size, "bytes")
