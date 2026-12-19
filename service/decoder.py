"""Bounded additional hypotheses for one native Fcitx page.

Never start a second Rime instance on the key path. Deep candidates still refer
to their original Rime objects. Synthesized words must cover the whole code.
"""
from collections import defaultdict
from dataclasses import dataclass
import math
import re

from personalization.store import matches_reading
from service.initials import compose
from service.sentence import Fragment, SentenceRepair
from service.features import lexical_evidence
from personalization.vocabulary import TERMS, GENERAL, domain


def affinity(prefix, word, scene):
    """Topic evidence is weaker than a known phrase crossing the caret."""
    tag = TERMS.get(word)
    if not tag or not prefix or scene == "通用":
        return 0.
    return .83 if tag == scene else -.24


@dataclass(frozen=True)
class Option:
    word: str
    source: int        # index in Rime's bulk list, or -1 for a new whole word
    prior: float
    kind: str          # remembered, public, deep, sentence, joined, typo
    lead: bool
    fix: Fragment | None = None


@dataclass
class Contest:
    context: str
    words: list
    options: list

    def request(self, tag):
        return "\t".join((tag, self.context, *self.words))

    def choose(self, native, order, scores, preferences=None):
        """Compare the divergent part and keep the original leader recoverable."""
        if not self.options:
            return []
        base = scores[0] if scores else None
        preferences = preferences or {}
        leader = native[order[0]]
        ranked = []
        # Equally supported full expansions share the same lexical evidence.
        # Prefer the more plausible reading here, without rewarding rarity.
        tied = all(o.kind == "joined" and o.prior == self.options[0].prior for o in self.options)
        neutral = 0. if tied else .30
        for i, item in enumerate(self.options):
            if item.word == leader:
                continue
            value = item.prior
            if base and item.fix:
                # The incorrect Rime phrase may be short or unfinished.
                # Compare homophones with one another using the intact context.
                a, b = scores[i+1]
                if item.fix.aligned and (a < base[0]-.15 or
                        item.fix.protected and a-base[0]-.6*(b-base[1]) < .3):
                    continue
                peers = [scores[j+1] for j, o in enumerate(self.options)
                         if o.fix and o.fix.code == item.fix.code and o.fix.offset == item.fix.offset]
                value -= .52*(max(x-.62*y for x,y in peers) - (a-.62*b))
            elif base and item.kind == "joined":
                # A partial Rime spelling can be shorter. Compare the full
                # hypotheses with one another even in that case.
                a, b = scores[i+1]
                value += .31*(a - neutral*b - max(x - neutral*y for x,y in scores[1:]))
            elif base and len(self.words[i+1]) == len(self.words[0]):
                a, b = scores[i+1]
                gain = (a-base[0]) - (.56*(b-base[1]) if self.context else 0.)
                if item.kind == "sentence":
                    if item.prior > .38 and a > base[0]:
                        gain = max(gain, .45*(a-base[0]))
                    # A slight improvement over neutral can still be an implausible sentence.
                    gain = min(gain, a-base[0]+(1.5 if item.prior > .7 else .63))
                value += max(-1.6, min(1.8, gain)) * (.88 if item.kind == "sentence" else .42)
            threshold = {"remembered": .8, "public": 1., "deep": 1.3,
                         "sentence": .62, "joined": 1.45, "typo": 1.5}[item.kind]
            trusted = item.kind == "remembered" or (
                item.kind in ("joined", "public", "deep") and item.prior >= 1.7)
            front = item.lead and value >= threshold and (base is not None or trusted)
            if item.fix and base and not item.fix.protected and value >= threshold:
                # Do not let an ambiguous edit take space on frequency
                # alone. A large contextual improvement over a garbled
                # native parse is independent support for the repair.
                if base[0] < -5.5 and scores[i+1][0] > max(-6., base[0]+1.7):
                    front = True
            if item.fix and not base:
                front = item.lead and len(self.options) == 1 and value >= 1.75
            if item.kind == "sentence" and base and scores[i+1][0] <= base[0]+.1 and item.prior < .6:
                front = False
            if (item.kind == "sentence" and base and item.prior < .38 and scores[i+1][1]-base[1] > 1. and
                    scores[i+1][0]-base[0] < scores[i+1][1]-base[1]+.5):
                front = False
            if item.kind == "sentence" and (not base or value < .42):
                continue
            if item.kind == "deep" and value < .45:
                continue
            if item.kind == "joined" and value < .66:
                continue
            ranked.append((value, bool(front), item))
        if not ranked:
            return []
        ranked.sort(key=lambda v: (v[1], v[0]), reverse=True)
        _, front, best = ranked[0]
        # A user may have deliberately restored Rime's original sentence.
        # Apply this decision after choosing the best alternative, so a third
        # unchosen homophone cannot take the space key in its place.
        if (preferences.get(leader, 0.) > .1 and
                preferences.get(best.word, 0.) <= preferences[leader] and
                any(preferences.get(o.word, 0.) < -.1 for o in self.options)):
            front = False
        if best.fix:
            if any(o.fix and o.fix.code != best.fix.code and v > ranked[0][0]-.25
                   for v, _, o in ranked[1:]):
                front = False
            fields = [best.fix.field(int(not front), best.word)]
            for score, _, other in ranked[1:]:
                if (other.fix and len(native) >= 4 and not best.fix.protected and
                        other.fix.offset == best.fix.offset and other.fix.typed == best.fix.typed and
                        other.fix.code == best.fix.code and score >= ranked[0][0]-.68):
                    fields.append(other.fix.field(2, other.word))
                    break
            return fields
        # A transfer references a native slot. The frontend revalidates it.
        fields = [f"+{0 if front else 1}:{best.word}:{best.source}"]
        # A close pair of expansions can share a well-supported head or
        # ending. Keep space on the original and both choices reachable
        # even when the model misses the page deadline.
        if (not front and len(native) >= 5 and best.kind == "joined"
                and best.source == -1 and best.prior >= 1.7):
            for value, _, other in ranked[1:]:
                if (other.kind == "joined" and other.source == -1 and other.prior >= 1.7
                        and abs(other.prior-best.prior) <= .1 and value >= ranked[0][0]-.32
                        and len(other.word) == len(best.word)
                        and (best.word[:-2] == other.word[:-2] or best.word[2:] == other.word[2:])):
                    fields.append(f"+2:{other.word}:-1")
                    break
        return fields


class Decoder:
    def __init__(self, spelling):
        self.sp = spelling
        self.sentence = SentenceRepair(spelling)
        self.db = spelling.db
        self.by_key = defaultdict(list)
        self.mixed = defaultdict(list)
        self.has_short = bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='initials'").fetchone())
        self.associations = bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='associations'").fetchone())
        # Only public words live in this lookup. No learnt words cached across pages.
        for word in dict.fromkeys([*TERMS, *GENERAL]):
            if len(word) < 2 or not all(self.sp.sounds.get(c) for c in word):
                continue
            sounds = tuple(self.sp.sounds[c][0] for c in word)
            for key in {"".join(sounds), "".join(s[0] for s in sounds)}:
                self.by_key[key].append(word)
            self.mixed[sounds[0][0]+sounds[1][0]].append((word, sounds))

    def terms(self, key):
        found = list(self.by_key.get(key, ()))
        # A user's mixed spelling can end at any syllable prefix.
        for second in dict.fromkeys(key[1:7]):
            for w, sounds in self.mixed.get(key[0]+second, ()):
                if len(w) >= 3 and len(w) < len(key) and w not in found and matches_reading(key, sounds):
                    found.append(w)
        return found

    def variants(self, key, native, prefix, scene):
        """Substitute full-syllable spans inside a Rime sentence, not just its
        final word. Keep a small beam of compatible non-overlapping changes."""
        if not (4 <= len(native) <= 24 and len(key) >= len(native)*2) or native in TERMS:
            return []
        sounds = self.sp.reading(native, key, mixed=False)
        if not sounds:
            return []
        spans = [(i, j, "".join(sounds[i:j])) for j in range(len(native), max(1, len(native)-12), -1)
                 for i in range(max(0, j-5), j-1)]
        chunks = self.sp._lookup(code for _,_,code in spans)
        # Segment the original text first. Do not cut a dictionary word
        # in the middle to create a high-frequency but spurious homophone.
        pieces = {native[i:j] for i,j,_ in spans}
        known = {row[0] for row in self.db.execute(
            "SELECT word FROM phrases WHERE strong=1 AND word IN ("+",".join("?"*len(pieces))+")",
            tuple(pieces))}
        if native in known:
            return []
        boundaries = set(range(len(native)+1))
        for i,j,_ in sorted(spans, key=lambda span: span[0]-span[1]):
            w = native[i:j]
            if (w in TERMS or w in known) and i in boundaries and j in boundaries:
                boundaries.difference_update(range(i+1, j))
        candidates = defaultdict(list)
        for start,end,code in spans:
            fragment = native[start:end]
            if (start not in boundaries or end not in boundaries) and not (
                    end == len(native) and fragment not in known and
                    any(freq >= 300000 for _,freq in chunks.get(code, ()))):
                continue
            replacements = dict(chunks.get(code, ()))
            for w in self.by_key.get(code, ()):
                replacements.setdefault(w, 12000)
            if not replacements or len(replacements) == 1 and fragment in replacements:
                continue
            left = prefix + native[:start]
            topic = domain(left) if start else scene
            if topic == "通用":
                topic = scene
            before = replacements.get(fragment, 22000)
            # A phrase may begin before the current preedit, for example a
            # time expression followed by the rest of a full sentence.
            links = {}
            if not start and len(prefix) >= 2:
                links, _ = lexical_evidence(self.db, prefix, [fragment, *replacements])
            for w, freq in replacements.items():
                if w == fragment:
                    continue
                # A genuine resegmentation (e.g. yue vs yu'e) needs a
                # longer supported compound, not a dangling syllable.
                if len(w) != len(fragment) and (len(w) < 3 or fragment in known or w not in TERMS):
                    continue
                support = affinity(left, w, topic)-affinity(left, fragment, topic)
                if links.get(w, 0) > max(1, links.get(fragment, 0)):
                    support += 1.4
                elif links.get(fragment, 0) > max(1, links.get(w, 0)):
                    continue
                # A short suffix can be misleading to the language model.
                # Keep a well-attested, much more frequent original unless
                # the surrounding topic independently supports its rival.
                if fragment in known and before > 4*freq and support <= 0:
                    continue
                gain = min(.45, .11*math.log(freq/before)) + support
                if w in TERMS and len(w) > len(fragment):
                    gain += 1.05
                elif w in GENERAL and len(w) > 2 and fragment not in known:
                    gain += .24
                gain += .06*(end-start-2) + (.13 if end == len(native) else -.18)
                if end < len(native) and gain < .34:
                    continue
                if gain > -.45:
                    candidates[start].append((end, w, gain))
        if not candidates:
            return []
        beam = defaultdict(list)
        beam[0].append((0., "", 0))
        for start, char in enumerate(native):
            best = sorted(beam[start], reverse=True)[:5]
            for score, text, changes in best:
                beam[start+1].append((score, text+char, changes))
                if changes < 2:
                    for end, w, gain in candidates.get(start, ()):
                        if not changes or min(gain, score) > .4:
                            beam[end].append((score+gain-(.28 if changes else 0.), text+w, changes+1))
        variants = {}
        for score, text, n in sorted(beam[len(native)], reverse=True):
            if n and text != native:
                variants.setdefault(text, score)
            if len(variants) >= 5:
                break
        return list(variants.items())

    def search(self, key, words, deep, prefix, scene, learned, *, correct=False, personal=None,
               prefixes=None):
        if not (2 <= len(key) <= 64 and words[0] != "-" and re.fullmatch("[a-z]+", key)):
            return None
        native = words[0]
        sources = {word: i for i, word in reversed(list(enumerate(words+deep)))}
        options = {}
        banned = {w for w, n in learned.items() if n < 0}
        keep_native = len(native) >= 4 and learned.get(native, 0.) >= .9

        def offer(w, value, kind, lead):
            if w == native or w in banned or len(w) > 24 or value < -.7:
                return
            # A deliberate choice protects space, but the rejected
            # alternative should still be reachable by number on page 1.
            if keep_native and learned.get(w, 0.) <= learned[native]:
                lead = False
            source = sources.get(w, -1)
            if 0 <= source < len(words) and not (
                    kind == "remembered" and (lead or len(w) != len(native)) or kind == "public" and lead):
                return
            if w in options and (options[w].kind in ("public", "remembered") or options[w].prior >= value):
                return
            if not self.sp.reading(w, key):
                return
            options[w] = Option(w, source, value, kind, lead)

        for w, n in learned.items():
            if n > 0:
                # Repeated terms can win the space key. A single preference
                # never supplants an unrelated short, valid native leader.
                lead = n >= 1.45 or n >= .9 and len(w) >= 4
                # A complete confirmed phrase must survive a neutral score
                # favouring an unrelated but more frequent abbreviation.
                strength = .68 + min(2., n*.65) + (.9 if lead and len(w) >= 4 else 0.)
                offer(w, strength, "remembered", lead)
        direct = self.terms(key)
        for w in direct:
            if len(w) < 3:
                continue
            full = key == "".join(self.sp.reading(w, key, mixed=False))
            # The unchanged beginning of an otherwise uncommon compound
            # can identify its subject even if the user typed it in one go.
            # Only a fully spelled, shared word can supply that evidence.
            has_scene = TERMS.get(w) == scene
            if full and scene == "通用" and w in TERMS and native not in TERMS:
                has_scene = any(native.startswith(w[:n]) and TERMS.get(w[:n]) == TERMS[w]
                                for n in range(2, len(w)))
            weight = 1.22 if full else .44
            if has_scene:
                weight += 1.35
            conflict = scene != "通用" and TERMS.get(w) and scene != TERMS.get(w) and domain(native) == scene
            offer(w, weight, "public", has_scene or full and not conflict)
        if prefix and deep:
            for i, w in enumerate(deep):
                if w == "-" or len(w) < 2 or w in options:
                    continue
                weight = affinity(prefix, w, scene)
                if weight > 0:
                    offer(w, weight-.01*i, "deep", True)
            # Test only the few actual words beyond page 1, never pull an
            # unbounded number of expansions for the same stem.
            valid = [w for w in deep if w != "-" and 1 <= len(w) <= 6]
            evidence, _ = lexical_evidence(self.db, prefix, valid)
            for w,n in evidence.items():
                if n >= 2 and w not in words:
                    offer(w, 1.2+.3*n, "deep", True)
        if self.has_short and len(key) >= 4 and not any(len(w) >= 3 for w in direct):
            for w, score, connected in compose(self.db, self.by_key, key, scene, prefix, words, self.associations):
                if w in TERMS:
                    offer(w, max(.65, score), "public", connected)
                elif score >= .5:
                    offer(w, score+.32, "joined", connected)
        if len(native) >= 4:
            for w, weight in self.variants(key, native, prefix, scene):
                offer(w, weight, "sentence", True)
        confirmed = [o for o in options.values() if o.kind == "remembered" and o.lead]
        if correct and not direct and not keep_native and not confirmed:
            proposals = self.sentence.suggest(key, native, prefixes)
            habits = personal.fragments([p[3].typed for p in proposals]) if proposals and personal else {}
            for w, value, lead, fix in proposals:
                habit = habits.get((fix.typed, fix.code, fix.word), 0.)
                if habit >= -.15 and w not in words and w not in banned and w not in options:
                    options[w] = Option(w, -1, value+min(.3, habit*.12), "typo", lead, fix)
        if not options:
            return None
        # A strongly linked public compound can have a higher lexical
        # score than a learned phrase. Do not prune the user's choice.
        personal_phrases = [o for o in confirmed if len(o.word) >= 4]
        best = sorted(personal_phrases or options.values(), key=lambda item: item.prior, reverse=True)[:5]
        if best[0].kind in ("joined", "remembered", "public") and best[0].prior >= 1.7:
            best = [o for o in best if o.prior >= best[0].prior-1.2]
        # Never truncate all alternatives before the position that differs.
        # The scorer budget is 28 Han per group.
        while len(best) > 1:
            lengths = [len(native), *(len(o.word) for o in best)]
            start = 0
            while start+1 < min(lengths) and all(o.word[start] == native[start] for o in best):
                start += 1
            if sum(lengths) - len(lengths)*start <= 28:
                break
            best.pop()
        choices = [native, *(o.word for o in best)]
        # Move an identical sentence beginning into model context so a long
        # prefix does not consume the inference budget before the divergent word.
        start = 0
        while start+1 < min(map(len, choices)) and all(w[start] == native[start] for w in choices[1:]):
            start += 1
        return Contest((prefix+native[:start])[-16:], [w[start:] for w in choices], best)
