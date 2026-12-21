"""Lexical retrieval over approved versions, with statistics local to each filter."""

import re
import unicodedata
from collections import Counter
from functools import lru_cache
from itertools import chain
from math import fsum, log, sqrt

_CJK = r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U000323af"
_PARTS = re.compile(f"[{_CJK}]+|[^\\W_{_CJK}]+|[^\\w\\s]|_")
_ASIAN = re.compile(f"[{_CJK}]")


# Keep grammatical words searchable, but prevent incidental overlap in
# questions from outranking the subject. No language-specific stemmer.
_FUNCTION = frozenset("""
a an the my our his her their your its i we me you he she it they them this that those these
am is are was were be been being do does did had have has can could will would shall should
what when who where why which how about for with by as from of on in to at into and or if
""".split())


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def features(text):
    for match in _PARTS.finditer(text):
        part = match.group()
        if _ASIAN.match(part):
            for i, char in enumerate(part):
                yield char, match.start() + i
                if i:
                    yield part[i-1:i+1], match.start() + i - 1
        else:
            yield part, match.start()


def triples(text):
    return {text[i:i+3] for i in range(len(text)-2)} or {text}


def offset(text, index):
    """Map a search position back to the unmodified text for display."""
    if text == normalize(text):
        return index
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if len(normalize(text[:mid+1])) > index:
            hi = mid
        else:
            lo = mid + 1
    return lo


def excerpt_start(text, center, width=240):
    return max(0, min(len(text)-width, center-width//2))


def expand(query, aliases):
    """Apply explicit pairs in both directions, without chaining."""
    folded = normalize(query)
    terms = [query]
    for a, b in aliases:
        for source, target in ((a, b), (b, a)):
            word = normalize(source)
            if word.isascii() and re.fullmatch(r"\w+", word):
                match = re.search(r"(?<![a-z0-9_])" + word + r"(?![a-z0-9_])", folded)
            else:
                match = word in folded
            if match:
                terms.append(target)
    return " ".join(terms)


def context_weight(novelty):
    """Discount repetitive boilerplate without excluding matching templates."""
    return 0.04 + 0.96 * novelty ** 1.5


def proximity(body, words):
    """Return the midpoint of the tightest complete keyword span."""
    starts = [body.find(w) for w in words]
    if -1 in starts:
        return None
    best, center = 241, None
    while True:
        first = min(starts)
        last = max(pos + len(w) for pos, w in zip(starts, words))
        if last - first < best:
            best, center = last - first, (first + last) // 2
        i = starts.index(first)
        starts[i] = body.find(words[i], first + 1)
        if starts[i] < 0:
            return center


def cluster(part, weights):
    """Find the strongest 240-character cluster, breaking ties by first hit."""
    hits = []
    seen = Counter()
    left = 0
    value, center = 0, 0
    for t, right in features(part):
        if t not in weights:
            continue
        hits.append((t, right))
        seen[t] += 1
        while right - hits[left][1] >= 240:
            old = hits[left][0]
            seen[old] -= 1
            if not seen[old]:
                del seen[old]
            left += 1
        if seen[t] > 1:
            continue
        score = fsum(weights[w] for w in seen)
        if score > value:
            value = score
            best = left, len(hits)
            if len(seen) == len(weights):
                break
    if value:
        left, end = best
        window = hits[left:end]
        last, right = window[-1]
        center = (window[0][1] + right + len(last)) // 2
        if len(part) > 240:
            mass = fsum(weights[u] for u, _ in window)
            center = round(fsum(weights[u] * (p + len(u) / 2) for u, p in window) / mass)
    return value, center


class Lexical:
    """Share postings across filters. Only equal normalized bodies share statistics."""

    def __init__(self, texts):
        self.texts = texts
        self.bodies = {}
        self.postings = {}
        self.grams = {}
        pool = {}
        for key, raw in texts.items():
            body = normalize(raw)
            if body not in self.grams:
                self.grams[body] = tuple(pool.setdefault(g, g) for g in triples(body))
                for term in set(t for t, _ in features(body)):
                    self.postings.setdefault(term, []).append(body)
            self.bodies[key] = body

    def scope(self, keys):
        return Scope(self, keys)


class Scope:
    def __init__(self, index, keys):
        self.index = index
        self.keys = keys
        self.documents = {index.bodies[k] for k in keys}
        self.rarity = None
        self.factors = {}

    def literal(self, query):
        needle = normalize(query)
        results = []
        for key in self.keys:
            pos = self.index.bodies[key].find(needle)
            if pos >= 0:
                results.append((key, 1.0, offset(self.index.texts[key], pos)))
                if len(results) == 50:
                    break
        return results

    def search(self, query, aliases=()):
        folded = normalize(expand(query, aliases) if aliases else query)
        terms = {t for t, _ in features(folded)}
        phrases = tuple(dict.fromkeys(normalize(query).split()))
        compact = 2 <= len(phrases) <= 8 and all(w.isalnum() for w in phrases)
        words = {t for t in terms if t.isalnum()}
        weights = {}
        matches = {}
        for t in words or terms:
            docs = [b for b in self.index.postings.get(t, ()) if b in self.documents]
            if docs:
                idf = log((len(self.documents) + 1) / (len(docs) + 0.5))
                weight = 0.35 if _ASIAN.fullmatch(t) else 1.0
                if t.isascii() and t.isalpha() and len(t) <= 2:
                    weight = 0.2
                if t in _FUNCTION:
                    weight *= 0.02
                elif all(0x3040 <= ord(c) <= 0x309f for c in t):
                    weight *= 0.1
                weights[t] = min(3.0, idf) * weight
                for b in docs:
                    matches.setdefault(b, []).append(weights[t])
        if not weights and not compact:
            return []
        if self.rarity is None:
            counts = Counter(chain.from_iterable(self.index.grams[b] for b in self.documents))
            self.rarity = {g: 1 / sqrt(n) for g, n in counts.items()}
        @lru_cache(maxsize=1024)
        def passage(part):
            if not any(t in part for t in weights):
                return 0, 0
            # A complete phrase in one short span covers the query features.
            pos = part.find(folded) if len(folded) <= 240 and _ASIAN.match(folded) else -1
            if pos >= 0 and all(_ASIAN.fullmatch(t[0]) for t in weights):
                value, center = fsum(weights.values()), pos + len(folded) // 2
            else:
                value, center = cluster(part, weights)
            if value:
                i = excerpt_start(part, center)
                grams = triples(part[i:i+240])
                value *= context_weight(fsum(self.rarity.get(g, 1.0) for g in grams) / len(grams))
            return value, center

        ranked = []
        complete = {}
        for key in self.keys:
            raw = self.index.texts[key]
            body = self.index.bodies[key]
            if compact:
                midpoint = proximity(body, phrases)
                if midpoint is not None:
                    complete[key] = midpoint
            if len(raw) <= 512 and len(body) <= 240:
                # All features fit. Defer locating the center until after ranking.
                if body in matches:
                    if body not in self.factors:
                        grams = self.index.grams[body]
                        self.factors[body] = context_weight(fsum(map(self.rarity.get, grams)) / len(grams))
                    ranked.append((key, fsum(matches[body]) * self.factors[body], None))
                continue
            if len(raw) <= 512 and body not in matches:
                continue
            # A window edge can split a token. Weight by whole-document
            # frequency but always tokenize long windows independently.
            best = 0
            for start in range(0, len(raw), 448):
                chunk = raw[start:start+512]
                part = normalize(chunk)
                value, center = passage(part)
                if value > best:
                    best, position = value, start + offset(chunk, center)
                if start + 512 >= len(raw):
                    break
            if best:
                ranked.append((key, best, position))
        if complete:
            # Preserve other evidence above the display threshold. A complete
            # span must also be retrievable when it crosses a window boundary.
            scores = {k: s for k, s, _ in ranked}
            top = max(scores.values(), default=1.0)
            ranked = [(k, top + 0.1 * scores.get(k, 0), None) for k in complete] + [
                row for row in ranked if row[0] not in complete
            ]
        # keys are in stable identifier order; Python's sort preserves ties.
        ranked.sort(key=lambda row: -row[1])
        result = []
        for key, score, position in ranked[:50]:
            if key in complete:
                position = offset(self.index.texts[key], complete[key])
            elif position is None:
                _, center = cluster(self.index.bodies[key], weights)
                position = offset(self.index.texts[key], center)
            result.append((key, score, position))
        return result


def shortlist(ranked):
    """Keep supporting evidence alongside the strongest match."""
    if len(ranked) < 2:
        return ranked
    cutoff = 0.35 * ranked[0][1]
    return [row for row in ranked if row[1] >= cutoff]
