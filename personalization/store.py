"""Bounded online personalization. Only short confirmed words and aggregate features persist."""
from contextlib import contextmanager
import math
from pathlib import Path
import re
import sqlite3
import time

from personalization.edits import pattern
from personalization import style
from personalization.vocabulary import DOMAINS, SCOPES, domain

VERSION = 1
WORD = re.compile("[一-鿿]{1,12}")
KEY = re.compile("[a-z]{1,64}")
EXTRA_TABLES = {
    "contexts": style.SCHEMA,
    "terms": """word TEXT, reading TEXT, scene TEXT, full TEXT, initials TEXT,
                strength REAL, changed INTEGER, PRIMARY KEY(word,reading,scene)""",
    "repair_scene": """typed TEXT, code TEXT, word TEXT, scene TEXT,
                       strength REAL, changed INTEGER, PRIMARY KEY(typed,code,word,scene)""",
}


def matches_reading(key, sounds):
    """A mixed spelling consumes one contiguous prefix of each syllable."""
    if not KEY.fullmatch(key) or not sounds or not len(sounds) <= len(key) <= 64:
        return False
    if key == "".join(sounds) or key == "".join(s[0] for s in sounds):
        return True
    spans = {0}
    for sound in sounds:
        ends = set()
        for i in spans:
            for j, ch in enumerate(sound, i):
                if j >= len(key) or key[j] != ch:
                    break
                ends.add(j+1)
        if not ends:
            return False
        spans = ends
    return len(key) in spans


def decayed(value, age):
    return value * 0.5 ** (max(age, 0) / (30 * 86400))


class RepairHints(dict):
    """Authorization to offer a repair is separate from its word preference."""
    def __init__(self, pairs):
        super().__init__(pairs)
        self.meaning = dict(pairs)


class Personal:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root/"preferences.sqlite3"
        self._signature = None
        self._patterns = {}
        self.recent_terms = {}

    def repeated(self, word, reading, scene, now=None):
        """Two independent plain Rime commits, no stored first occurrence."""
        now = now or time.monotonic()
        fingerprint = hash((word, tuple(reading), scene))
        first = self.recent_terms.pop(fingerprint, None)
        if first is not None and 0 < now-first < 1800:
            return True
        if len(self.recent_terms) >= 256:
            self.recent_terms.pop(next(iter(self.recent_terms)))
        self.recent_terms[fingerprint] = now
        return False

    @contextmanager
    def db(self):
        self.root.mkdir(mode=0o700, exist_ok=True, parents=True)
        conn = sqlite3.connect(self.path, timeout=.25)
        try:
            self.path.chmod(0o600)
            conn.execute("PRAGMA secure_delete=ON")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, VERSION):
                raise ValueError("个人库版本不兼容")
            if not version:
                with conn:
                    for table in ("prefs", "previous", "backup"):
                        conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                            code TEXT, word TEXT, scene TEXT, confirmations REAL,
                            weight REAL, changed INTEGER, PRIMARY KEY(code,word,scene))""")
                    conn.execute("CREATE TABLE IF NOT EXISTS snapshots (name TEXT PRIMARY KEY)")
                    conn.execute(f"PRAGMA user_version={VERSION}")
            # Additive migration. Older builds can still open the word tables.
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='repairs'").fetchone():
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    for table in ("repairs", "repairs_previous", "repairs_backup"):
                        conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                            typed TEXT, code TEXT, word TEXT, pattern TEXT,
                            positive REAL, negative REAL, changed INTEGER,
                            PRIMARY KEY(typed,code,word))""")
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='terms'").fetchone():
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    for name, schema in EXTRA_TABLES.items():
                        for suffix in ("", "_previous", "_backup"):
                            conn.execute(f"CREATE TABLE IF NOT EXISTS {name}{suffix} ({schema})")
                    conn.execute("CREATE INDEX IF NOT EXISTS term_key ON terms(substr(initials,1,2))")
                    conn.execute("CREATE INDEX IF NOT EXISTS term_full ON terms(full)")
                    conn.execute("CREATE INDEX IF NOT EXISTS term_short ON terms(initials)")
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='style_key'").fetchone():
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("CREATE TABLE IF NOT EXISTS style_key (id INTEGER PRIMARY KEY, salt BLOB)")
                    conn.execute("INSERT OR IGNORE INTO style_key VALUES (1,randomblob(32))")
                    for suffix in ("", "_previous", "_backup"):
                        conn.execute(f"CREATE TABLE IF NOT EXISTS contexts{suffix} ({style.SCHEMA})")
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def snapshot(db, table):
        db.execute(f"DELETE FROM {table}")
        db.execute(f"INSERT INTO {table} SELECT * FROM prefs")
        for name in ("repairs", *EXTRA_TABLES):
            db.execute(f"DELETE FROM {name}_{table}")
            db.execute(f"INSERT INTO {name}_{table} SELECT * FROM {name}")
        db.execute("INSERT OR IGNORE INTO snapshots VALUES (?)", (table,))

    def learn(self, key, word, rival, scene, now=None, *, reselected=False, reading=(),
              phrase_only=False, dismiss=False, joined=(), only_joined=False, prefix="", same_reading=False):
        """One online pairwise logistic step, with a bounded, decaying frequency feature."""
        if not (KEY.fullmatch(key) and scene in SCOPES and WORD.fullmatch(word)):
            return False
        if reading and (len(reading) != len(word) or
                        not all(re.fullmatch("[a-z]{1,6}", s) for s in reading) or
                        not matches_reading(key, reading)):
            return False
        # Unverified input must not silently enable storage of long text.
        if not reading and (len(word) > (6 if reselected else 3) or phrase_only or dismiss):
            return False
        if not phrase_only and (not WORD.fullmatch(rival) or word == rival):
            return False
        if (only_joined and (not joined or not phrase_only)) or len(joined) > 5:
            return False
        for other, sounds, scope in joined:
            if (not re.fullmatch("[一-鿿]{4,12}", other) or len(other) != len(sounds)
                    or not other.endswith(word) or len(other) <= len(word) or scope not in SCOPES
                    or len("".join(sounds)) > 64 or not reading or sounds[-len(word):] != reading
                    or not all(re.fullmatch("[a-z]{1,6}", s) for s in sounds)):
                return False
        now = int(now or time.time())
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.snapshot(db, "previous")
            for other, sounds, scope in joined:
                self._remember(db, other, sounds, scope, now, 1.)
            if only_joined:
                return True
            if reading and len(word) >= 2:
                self._remember(db, word, reading, scene, now, -2. if dismiss else 1.)
                if reselected and rival != word:
                    db.execute("UPDATE terms SET strength=min(0,strength-2),changed=? "
                               "WHERE word=? AND scene=?", (now, rival, scene))
            if phrase_only:
                return True
            if same_reading and reading and prefix:
                style.remember(db, key, scene, prefix, "".join(reading), word, rival, reselected, now)
            existing = {w: (decayed(n, now-t), decayed(v, now-t))
                        for w, n, v, t in db.execute(
                            "SELECT word, confirmations, weight, changed FROM prefs WHERE code=? AND scene=?",
                            (key, scene))}
            good = existing.get(word, (0, 0))
            bad = existing.get(rival, (0, 0))
            # Removing the previous choice and typing a verified homophone
            # is stronger evidence than an ordinary numbered selection.
            step = (.63 if reselected else .42) / (1 + math.exp(good[1]-bad[1]))
            if len(word) == 1 and not reselected:
                step *= .35
            for w, n, v in ((word, good[0]+1, good[1]+step), (rival, bad[0], bad[1]-step)):
                db.execute("INSERT OR REPLACE INTO prefs VALUES (?,?,?,?,?,?)",
                           (key, w, scene, min(n, 30), min(1., max(-1., v)), now))
            db.execute("DELETE FROM prefs WHERE rowid IN (SELECT rowid FROM prefs ORDER BY changed DESC LIMIT -1 OFFSET 2048)")
        return True

    @staticmethod
    def _remember(db, word, reading, scene, now, step):
        sounds = " ".join(reading)
        row = db.execute("SELECT strength,changed FROM terms WHERE word=? AND reading=? AND scene=?",
                         (word, sounds, scene)).fetchone()
        old = decayed(row[0], now-row[1]) if row else 0.
        db.execute("INSERT OR REPLACE INTO terms VALUES (?,?,?,?,?,?,?)",
                   (word, sounds, scene, "".join(reading), "".join(s[0] for s in reading),
                    min(12., max(-2., old + step)), now))
        db.execute("DELETE FROM terms WHERE rowid IN (SELECT rowid FROM terms "
                   "ORDER BY changed DESC,rowid DESC LIMIT -1 OFFSET 2048)")

    @staticmethod
    def _recall(db, key, scene, now):
        if len(key) < 2 or not KEY.fullmatch(key):
            return {}
        # Only the first syllable needs to be split to find an indexed bucket.
        starts = {key[0]+c for c in key[1:7]}
        query = ("SELECT word,reading,scene,strength,changed FROM terms WHERE "
                 "substr(initials,1,2) IN (" + ",".join("?"*len(starts)) + ") "
                 "AND length(initials)<=? AND length(full)>=?")
        choices = {}
        for word, reading, scope, n, changed in db.execute(query, (*starts, len(key), len(key))):
            sounds = reading.split()
            if (not WORD.fullmatch(word) or len(sounds) != len(word) or
                    not matches_reading(key, sounds)):
                continue
            weight = decayed(n, now-changed)
            same = scope == scene
            if not same:
                if weight <= 0 or len(word) <= 2:
                    continue
                weight = min(.95 if scene == "通用" and len(word) >= 4 else .75, weight * .55)
            if word not in choices or same or choices[word][0] < weight and not choices[word][1]:
                choices[word] = (weight, same)
        return {w: n for w, (n, _) in choices.items() if abs(n) >= .1}

    def recall(self, key, scene="通用", now=None):
        if not self.path.is_file():
            return {}
        with self.db() as db:
            return self._recall(db, key, scene, now or time.time())

    def term_count(self):
        if not self.path.is_file():
            return 0
        with self.db() as db:
            return db.execute("SELECT count(DISTINCT word) FROM terms WHERE strength>0").fetchone()[0]

    def learn_repair(self, typed, code, word, accepted=True, now=None, passive=False,
                     *, replaced=None, scene="通用"):
        """Caller validates the chosen word against the local reading dictionary."""
        edit = pattern(typed, code)
        if not edit or not re.fullmatch("[一-鿿]{2,6}", word) or scene not in SCOPES:
            return False
        now = int(now or time.time())
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT positive,negative,changed FROM repairs "
                             "WHERE typed=? AND code=? AND word=?", (typed, code, word)).fetchone()
            if row and passive:
                return False
            self.snapshot(db, "previous")
            good, bad, t = row or (0., 0., now)
            good = decayed(good, now-t)
            # A default space commit is weak evidence. Repeated predictions
            # must not train themselves into a permanent personal preference.
            good = max(good, .25) if passive else min(12., good + int(accepted))
            bad = min(12., decayed(bad, now-t) + int(not accepted))
            db.execute("INSERT OR REPLACE INTO repairs VALUES (?,?,?,?,?,?,?)",
                       (typed, code, word, edit, good, bad, now))
            if not passive:
                row = db.execute("SELECT strength,changed FROM repair_scene WHERE "
                                 "typed=? AND code=? AND word=? AND scene=?",
                                 (typed, code, word, scene)).fetchone()
                weight = decayed(row[0], now-row[1]) if row else 0.
                db.execute("INSERT OR REPLACE INTO repair_scene VALUES (?,?,?,?,?,?)",
                           (typed, code, word, scene,
                            min(12., max(-2., weight + (1 if accepted else -1.5))), now))
            if replaced and accepted and not passive and replaced != (code, word):
                # A slow correction may arrive after the first choice was
                # recorded. Discount only that pair, in the same undo step.
                # Never create a spelling entry for a deleted word here.
                previous = db.execute("SELECT positive,negative,changed FROM repairs "
                                      "WHERE typed=? AND code=? AND word=?", (typed, *replaced)).fetchone()
                if previous:
                    db.execute("DELETE FROM repair_scene WHERE typed=? AND code=? AND word=? AND scene=?",
                               (typed, *replaced, scene))
                    n, m, t = previous
                    db.execute("UPDATE repairs SET positive=?,negative=?,changed=? "
                               "WHERE typed=? AND code=? AND word=?",
                               (decayed(n, now-t), min(12., decayed(m, now-t)+1),
                                now, typed, *replaced))
            db.execute("DELETE FROM repairs WHERE rowid IN (SELECT rowid FROM repairs "
                       "ORDER BY changed DESC, rowid DESC LIMIT -1 OFFSET 1024)")
            db.execute("DELETE FROM repair_scene WHERE rowid IN (SELECT rowid FROM repair_scene "
                       "ORDER BY changed DESC,rowid DESC LIMIT -1 OFFSET 2048)")
        self._signature = None
        return True

    def repair_count(self):
        if not self.path.is_file():
            return 0
        with self.db() as db:
            return db.execute("SELECT count(*) FROM repairs WHERE positive>0").fetchone()[0]

    def preferred_words(self, typed):
        """List only affirmative choices for the spelling explicitly requested."""
        if not KEY.fullmatch(typed):
            raise ValueError("请指定 1～64 个小写拼音字母")
        if not self.path.is_file():
            return []
        with self.db() as db:
            rows = db.execute("SELECT word FROM prefs WHERE code=? AND confirmations>0 AND weight>0 "
                              "GROUP BY word ORDER BY max(changed) DESC,word", (typed,))
            return [w for (w,) in rows if WORD.fullmatch(w)]

    def term_details(self, typed):
        if not KEY.fullmatch(typed):
            raise ValueError("请指定 1～64 个小写拼音字母")
        if not self.path.is_file():
            return []
        with self.db() as db:
            result = set()
            for scope in SCOPES:
                result.update(w for w, n in self._recall(db, typed, scope, time.time()).items() if n > 0)
            return sorted(result)

    def repair_details(self, typed):
        """User-requested inspection of one spelling only, without context."""
        if not re.fullmatch("[a-z]{4,24}", typed):
            raise ValueError("请指定 4～24 个小写拼音字母")
        if not self.path.is_file():
            return []
        with self.db() as db:
            rows = db.execute("SELECT code,word,positive,negative FROM repairs WHERE typed=? "
                              "ORDER BY changed DESC,rowid DESC", (typed,))
            result = []
            for code, word, positive, negative in rows:
                if pattern(typed, code) and re.fullmatch("[一-鿿]{2,6}", word):
                    state = "已降权" if negative*1.5 >= positive else (
                        "空格弱反馈" if positive <= .25 else "已确认")
                    result.append((code, word, state))
            return result

    def repair_totals(self):
        if not self.path.is_file():
            return {}
        with self.db() as db:
            return dict(db.execute("SELECT substr(pattern,1,instr(pattern,':')-1) kind, count(*) "
                                   "FROM repairs WHERE positive>0 GROUP BY kind"))

    def fragments(self, keys):
        """Look up only the short edits that can match this sentence."""
        if not keys or not self.path.is_file():
            return {}
        keys = list(dict.fromkeys(keys))[:3]
        with self.db() as db:
            sql = ("SELECT typed,code,word,positive,negative,changed FROM repairs "
                   "WHERE typed IN (" + ",".join("?"*len(keys)) + ")")
            now = time.time()
            return {(k,c,w): decayed(n - 1.5*m, now-t) for k,c,w,n,m,t in db.execute(sql, keys)}

    def _repair_bias(self, db, key, now):
        info = self.path.stat()
        stamp = info.st_ino, info.st_mtime_ns, int(now // 3600)
        if stamp != self._signature:
            # Only keyboard edit patterns survive between requests, never words.
            weights = {}
            for edit, n, m, t in db.execute("SELECT pattern,positive,negative,changed FROM repairs"):
                weights[edit] = weights.get(edit, 0.) + decayed(n - m, now-t)
            self._patterns = {edit: min(1.35, .62 * math.log1p(n))
                              for edit, n in weights.items() if n > 0}
            self._signature = stamp
        rows = db.execute("SELECT code,word,positive,negative,changed FROM repairs WHERE typed=?", (key,))
        exact = {(code, word): decayed(n - 1.5*m, now-t) for code, word, n, m, t in rows}
        return exact, self._patterns

    def hints(self, key, scene, repair=False, now=None, *, include_terms=False, contextual=False, prefix=""):
        if not self.path.is_file():
            return ({}, {}, {}, {}) if include_terms else ({}, {}, {})
        now = now or time.time()
        with self.db() as db:
            rows = db.execute("SELECT word, confirmations, weight, changed FROM prefs WHERE code=? AND scene=?",
                              (key, scene))
            bias = {w: decayed(min(1.2, v+.12*math.log1p(n)), now-t) for w,n,v,t in rows}
            if include_terms:
                # A single selection of 在/再 is too little evidence to
                # change the space key everywhere in the same broad topic.
                bias = {w: (n*.45 if len(w) == 1 and abs(n)<.22 else n) for w,n in bias.items()}
            if prefix:
                style.adjust(db, key, scene, prefix, bias, now)
            exact, patterns = self._repair_bias(db, key, now) if repair else ({}, {})
            if contextual and exact:
                # A keyboard slip is portable. Its preferred homophone is not.
                exact = RepairHints(exact)
                scope = {(c,w): decayed(n, now-t) for c,w,n,t in db.execute(
                    "SELECT code,word,strength,changed FROM repair_scene WHERE typed=? AND scene=?",
                    (key, scene))}
                for pair, n in exact.items():
                    if n > 0:
                        local = scope.get(pair, 0.)
                        if scene == "通用":
                            local = max(0., local-1.) * .3
                        exact.meaning[pair] = min(n, max(0., local))
            if include_terms:
                return bias, exact, patterns, self._recall(db, key, scene, now)
            return bias, exact, patterns

    def biases(self, key, scene, now=None):
        return self.hints(key, scene, now=now)[0]

    def manage(self, action, word=""):
        if action == "reset" and not self.path.exists():
            return 0
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if action == "backup":
                self.snapshot(db, "backup")
            elif action in ("restore", "rollback"):
                table = "backup" if action == "restore" else "previous"
                if not db.execute("SELECT 1 FROM snapshots WHERE name=?", (table,)).fetchone():
                    raise ValueError("没有可用快照")
                if action == "restore":
                    self.snapshot(db, "previous")
                db.execute("DELETE FROM prefs")
                db.execute(f"INSERT INTO prefs SELECT * FROM {table}")
                for name in ("repairs", *EXTRA_TABLES):
                    db.execute(f"DELETE FROM {name}")
                    db.execute(f"INSERT INTO {name} SELECT * FROM {name}_{table}")
                    if action == "rollback":
                        db.execute(f"DELETE FROM {name}_previous")
                if action == "rollback":
                    db.execute("DELETE FROM previous")
                    db.execute("DELETE FROM snapshots WHERE name='previous'")
            elif action in ("reset", "forget"):
                if action == "forget":
                    if not word:
                        raise ValueError("请指定要删除的词")
                    # Delete the matching group and the corresponding negative gradients too.
                    keys = {row[0] for table in ("prefs","previous","backup")
                            for row in db.execute(f"SELECT code FROM {table} WHERE word=?", (word,))}
                else:
                    db.execute("DELETE FROM snapshots")
                for table in ("prefs","previous","backup"):
                    if action == "reset":
                        db.execute(f"DELETE FROM {table}")
                    else:
                        db.executemany(f"DELETE FROM {table} WHERE code=?", [(k,) for k in keys])
                for name in ("repairs", *EXTRA_TABLES):
                    for suffix in ("", "_previous", "_backup"):
                        if action == "reset":
                            db.execute(f"DELETE FROM {name}{suffix}")
                        else:
                            if name == "contexts":
                                db.execute(f"DELETE FROM contexts{suffix} WHERE word=? OR rival=?", (word,word))
                            else:
                                db.execute(f"DELETE FROM {name}{suffix} WHERE word=?", (word,))
            elif action != "stats":
                raise ValueError("无此操作")
            return db.execute("SELECT count(*) FROM prefs WHERE confirmations>0").fetchone()[0]
