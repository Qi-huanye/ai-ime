"""Score the actual native page. Keep spelling proposals separate from native indices."""
from dataclasses import dataclass
import math
import re

from service.features import lexical_evidence
from service.correction import choose

WORD = re.compile("[一-鿿]{1,24}")


@dataclass
class Page:
    tag: str
    words: list
    slots: list
    contextual: bool
    phrases: dict
    bias: dict
    known: set | None = None
    repairs: tuple = ()
    retyped: bool = False
    contest: object = None
    topical: dict | None = None
    nearby: tuple | None = None

    @classmethod
    def create(cls, tag, words, prefix, db=None, bias=None):
        if not tag.isdecimal() or not 2 <= len(words) <= 10:
            raise ValueError("invalid page")
        slots = [i for i, w in enumerate(words) if WORD.fullmatch(w)]
        if len(slots) < 2:
            raise ValueError("not enough words")
        page = cls(tag, words, slots, bool(prefix), {}, bias or {})
        if db is not None:
            page.lookup(db, prefix)
        return page

    def lookup(self, db, prefix):
        self.phrases, self.known = lexical_evidence(db, prefix, [self.words[i] for i in self.slots])
        head = prefix.rsplit("，", 1)[-1][-8:]
        if db is not None and len(head) >= 3 and len(self.words[0]) == 2:
            self.nearby = db, head

    def supports_native(self, other, rarity):
        """Look for independent collocations in this clause only when
        normalization, rather than contextual likelihood, drives a switch."""
        if not self.nearby:
            return False
        db, head = self.nearby
        parts = {head[i:i+n] for i in range(len(head)) for n in (1,2)}
        # Very common function characters alone carry little topic information.
        parts.difference_update("的了是一我你他她它们有在大人和")
        pairs = [(text, w, part) for w in (self.words[0], other) for part in parts
                 for text in (w+part, part+w)]
        query = "SELECT word FROM phrases WHERE strong=1 AND word IN (" + ",".join("?"*len(pairs)) + ")"
        matches = {row[0] for row in db.execute(query, [p[0] for p in pairs])}
        def evidence(w):
            return sum(len(p) for p in {part for text,word,part in pairs if w == word and text in matches})
        n = evidence(self.words[0])
        return n > evidence(other) and (n >= 2 or rarity >= math.log(20))

    def model_words(self):
        words = [self.words[i] for i in self.slots]
        # Preserve every original model slot. Fill spare capacity with vetted
        # dictionary words. Neither the typo nor its corrected code is sent.
        words.extend(r.word for r in self.repairs if r.word not in words)
        return words[:10]

    def request(self, prefix):
        request = "\t".join([self.tag, prefix, *self.model_words()])
        if self.contest:
            request += "\x1e" + self.contest.request(self.tag)
        return request

    def order(self, scores=None):
        """Compare like-length choices. Keep partial conversions, emoji, and labels intact."""
        if scores is not None and (len(scores) != len(self.slots) or
                any(len(pair) != 2 or not all(math.isfinite(x) for x in pair) for pair in scores)):
            raise ValueError("bad scores")
        result = list(range(len(self.words)))
        groups, values, likelihood = {}, {}, {}
        for j, index in enumerate(self.slots):
            w = self.words[index]
            groups.setdefault(len(w), []).append(index)
            a, b = scores[j] if scores is not None else (0.0, 0.0)
            likelihood[index] = a
            # A common but unrelated word often wins on raw likelihood alone.
            # Subtract part of its neutral score to measure what this context adds.
            values[index] = a - .8 * b if self.contextual else .22 * b

        for length, slots in groups.items():
            if len(slots) < 2:
                continue
            leader = slots[0]
            evidence = {i: self.phrases.get(self.words[i], 0) for i in slots}
            longest = max(evidence.values())
            exact = [i for i in slots if evidence[i] == longest]
            prior = .16 if self.contextual else .28
            # Preserve unusually decisive model evidence against a habit.
            top = sorted((values[i] for i in slots), reverse=True)
            use_habit = not self.contextual or top[0] - top[1] < 1.5

            def value(i):
                hint = self.bias.get(self.words[i], 0.) if use_habit else 0.
                if self.topical and self.contextual:
                    hint += self.topical.get(self.words[i], 0.)
                if not self.contextual:
                    # No preceding text: personal choices outrank raw frequency.
                    hint *= 2.0
                collocation = (.4 if length == 1 else 1.) if evidence[i] else 0.
                # Two individually plausible characters do not necessarily form a
                # word. Protect Rime's original leader and manually learned words.
                unsupported = (self.known is not None and 2 <= length <= 4 and i != leader
                               and self.words[i] not in self.known and not evidence[i] and hint <= 0)
                return values[i] + hint + collocation - prior * (i - leader) - .85 * unsupported

            ordered = sorted(slots, key=value, reverse=True)
            # Empty context and weak evidence must not make space unpredictable.
            # Exact multi-character phrases outweigh an unrelated frequent word.
            best = ordered[0]
            if longest >= 2 and len(exact) == 1:
                best = exact[0]
            elif leader == 0:
                if not self.contextual:
                    learned = [i for i in slots if self.bias.get(self.words[i], 0.) > .1]
                    best = max(learned, key=lambda i: self.bias[self.words[i]]) if learned else leader
                else:
                    # A large improvement over a very low neutral probability
                    # can still leave a rare word unlikely in this sentence.
                    # Don't let that alone take the space key away from a
                    # plausible native leader. It may still move up in the tail.
                    threshold = .85 if length == 1 else .32
                    if evidence[leader] > evidence[best]:
                        threshold += .35
                    # After a deliberate spelling change, apply the same
                    # likelihood check even to the second homophone unless
                    # supported by a real collocation or a user's preference.
                    support = (self.topical or {}).get(self.words[best], 0.) > .6
                    # Context-gain normalization can make a rare homophone
                    # look decisive when its actual score barely ties a
                    # topic-specific leader. Require independent evidence.
                    on_topic = ((self.topical or {}).get(self.words[leader], 0.) > .6 and
                                not support and evidence[best] <= evidence[leader] and
                                self.bias.get(self.words[best], 0.) <= 0. and
                                likelihood[best] < likelihood[leader] + math.log(1.6))
                    weak = (not support and (slots.index(best) >= 2 or (self.retyped and not evidence[best])) and
                            likelihood[best] < likelihood[leader] - math.log(2) and
                            self.bias.get(self.words[best], 0.) <= 0.)
                    # A large gain over a rare word's neutral baseline can
                    # hide an almost tied contextual likelihood. If the user
                    # already chose the original over this particular rival,
                    # require independent context evidence to reverse it.
                    overruled = (self.bias.get(self.words[leader], 0.) > .1 and
                                 self.bias.get(self.words[best], 0.) < -.1 and
                                 evidence[best] <= evidence[leader] and
                                 likelihood[best] < likelihood[leader] + math.log(2))
                    if (scores and best != leader and length == 2 and not support and
                            not evidence[best] and self.bias.get(self.words[best], 0.) <= 0. and
                            abs(likelihood[best]-likelihood[leader]) < math.log(3)):
                        rarity = scores[0][1]-scores[self.slots.index(best)][1]
                        if rarity > math.log(3) and self.supports_native(self.words[best], rarity):
                            best = leader
                    if scores is None or weak or overruled or on_topic or value(best) - value(leader) < threshold:
                        best = leader
            # Users can recover the former first choice immediately. All other
            # positions use their scores, including when the first did not move.
            front = [best]
            if leader == 0 and best != leader:
                front.append(leader)
            ordered = front + [i for i in ordered if i not in front]
            for dest, source in zip(slots, ordered):
                result[dest] = source
        return result

    def response(self, raw=None):
        scores = other = None
        if raw is not None:
            raw, sep, extra = raw.partition("\x1e")
            if sep:
                group, *values = extra.split("\t")
                other = [tuple(map(float, p.split(":"))) for p in values]
                if (not self.contest or group != self.tag or len(other) != len(self.contest.words)
                        or any(len(p) != 2 or not all(math.isfinite(x) for x in p) for p in other)):
                    raise ValueError("bad sentence scores")
            tag, *pairs = raw.split("\t")
            if tag != self.tag:
                raise ValueError("stale scores")
            scores = [tuple(map(float, p.split(":"))) for p in pairs]
            if (len(scores) != len(self.model_words()) or
                    any(len(p) != 2 or not all(math.isfinite(x) for x in p) for p in scores)):
                raise ValueError("bad score vector")
        order = self.order(scores[:len(self.slots)] if scores is not None else None)
        values = dict(zip(self.model_words(), scores)) if scores and self.contextual else {}
        fields = choose(self.repairs, self.words, order, values, self.topical)
        if self.contest:
            extra = self.contest.choose(self.words, order, other, self.bias)
            if extra:
                candidate = extra[0].split(":")[1]
                item = next(o for o in self.contest.options if o.word == candidate)
                # A real Rime item can also be reached by inserting a letter.
                # Preserve its original selection path and contextual ranking.
                same = item.source >= 0 and any(r.word == candidate for r in self.repairs)
                exact = (item.kind == "public" and len(candidate) >= 3 and fields
                         and fields[0].startswith("@1:") and len(candidate) > len(fields[0].split(":")[1]))
                if (not fields or same or exact or item.kind == "remembered" and item.lead
                        or item.kind == "deep" and item.prior >= 1.7 and extra[0].startswith("+0:")):
                    fields = extra
        return "\t".join([("" if scores is not None else "~") + self.tag, *map(str, order), *fields])
