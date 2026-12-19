"""Keyword search (Okapi BM25) over the knowledge cards, in memory.

Embeddings find text that means the same; they are poor at exact things -- a rule
number, "gondola end", "side-hung". BM25 scores exactly those. The two lists are
merged in `multimodal.py`.

It runs here rather than in the database because the client's Supabase offers no
BM25 extension, and about six thousand short cards score in a few milliseconds.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence

import numpy as np

K1 = 1.3
B = 0.75

# A rule number stays one token: split on its punctuation, "VM-003.04" would match
# every card carrying a 3 or a 4. Covers VM-001-01, VM-002-S03, VM-003.F01,
# PCE-014 and ids with a longer prefix.
_RULE_ID = re.compile(r"\b[a-z]{2,5}-\d{2,3}(?:[-.][a-z]?\d{1,3})?\b")
_WORD = re.compile(r"[a-z0-9]+")

_STOP = frozenset(
    """a an and any are as at be been but by can do does each for from has have how if in into is
    it its may more most no not of on one only or other our out over own per same should so some
    such than that the their them then there these they this those to too under up use used uses
    using very was were what when where which while who will with within without you your""".split()
)

# His documents are in British English; a vision model mixes both spellings.
_SPELLING = {
    "colour": "color", "grey": "gray", "centre": "center", "jewellery": "jewelry",
    "organise": "organize", "metre": "meter", "catalogue": "catalog", "aluminium": "aluminum",
}


def _stem(word: str) -> str:
    """A light stemmer: plurals and the commonest endings, nothing clever.

    Enough to make "shelves", "shelf" and "shelving" meet, without the surprises
    of a full stemmer on product words.
    """
    word = _SPELLING.get(word, word)
    if len(word) <= 3 or word.isdigit():
        return word
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("ves") and len(word) > 4:
        word = word[:-3] + "f"
    elif word.endswith(("sses", "shes", "ches", "xes")):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[: -len(ending)]
            if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "ls":
                word = word[:-1]
            break
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]
    if word.endswith("v"):
        word = word[:-1] + "f"
    return _SPELLING.get(word, word)


def tokenise(text: str) -> list[str]:
    text = text.lower()
    tokens = _RULE_ID.findall(text)
    rest = _RULE_ID.sub(" ", text)
    for word in _WORD.findall(rest):
        if word in _STOP or (len(word) < 2 and not word.isdigit()):
            continue
        tokens.append(_stem(word))
    return tokens


class BM25:
    """An inverted index: for each token, which documents hold it and how often."""

    def __init__(self, documents: Sequence[Sequence[str]]):
        self.size = len(documents)
        lengths = np.array([len(tokens) for tokens in documents], dtype=np.float32)
        average = float(lengths.mean()) if self.size else 0.0
        # The length part of the BM25 formula, worked out once per document.
        self._norm = K1 * (1 - B + B * lengths / max(average, 1e-9))

        postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for row, tokens in enumerate(documents):
            for token, count in Counter(tokens).items():
                postings[token].append((row, count))
        self._postings = {
            token: (
                np.array([row for row, _ in pairs], dtype=np.int32),
                np.array([count for _, count in pairs], dtype=np.float32),
            )
            for token, pairs in postings.items()
        }

    def scores(self, query: Iterable[str]) -> np.ndarray:
        """One score per document; 0 where no query word appears."""
        total = np.zeros(self.size, dtype=np.float32)
        for token, weight in Counter(query).items():
            found = self._postings.get(token)
            if found is None:
                continue
            rows, counts = found
            holding = len(rows)
            rarity = math.log(1 + (self.size - holding + 0.5) / (holding + 0.5))
            total[rows] += weight * rarity * counts * (K1 + 1) / (counts + self._norm[rows])
        return total
