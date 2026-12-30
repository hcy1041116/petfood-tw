"""Keyword (BM25) retrieval for the retrieval eval: systems B and B2.

These are comparison baselines, not a search feature (ADR 0004). The product text is
the same one that is embedded (`embeddings.text_for`), so A, B and B2 see the same words.

B, bigrams: every two neighbouring Chinese characters form a token, overlapping, with
no dictionary; Latin letters and numbers stay whole. This is Lucene's CJKAnalyzer and
what Anserini uses for Chinese (retrieval-eval survey §1.1). A lone character is kept,
so a one-character query ("魚") still has a token.

B2, a dictionary: jieba with the Taiwan Traditional dictionary (jieba-zh_TW), plus words
mined from the products themselves:
- ingredient lists are separated by 、，; each common item is a word (64,137 distinct
  items, 16,567 seen 5+ times);
- product names have no separators, so words in them (無穀 is in 6,944 names but 8
  ingredient lists) are found by new-word discovery: frequent, cohesive (PMI) and with
  varied neighbours on both sides (boundary entropy).
General dictionaries miss these: jieba-zh_TW has 鮪魚 but not 無穀, 凍乾, 主食罐, 化毛;
converting jieba's Simplified dictionary with OpenCC gives 冻干 -> 凍幹 (measured
2026-12-24). Search mode (`cut_for_search`) also emits the short words inside a long
one, so a query for 鮭魚 still meets 去骨鮭魚肉: words that are too whole hurt
retrieval (Peng et al., COLING 2002).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path

import bm25s
import jieba

Tokenizer = Callable[[str], list[str]]

CJK = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_RUN = re.compile(rf"[{CJK}]+|[a-z0-9][a-z0-9.%]*")
_IS_CJK = re.compile(rf"[{CJK}]")
_WORDISH = re.compile(rf"[{CJK}a-z0-9]")

# jieba-zh_TW (MIT), pinned to its last commit; checked by sha256 after download
ZH_TW_DICT_URL = (
    "https://raw.githubusercontent.com/ldkrsi/jieba-zh_TW/"
    "38694b9d6d306f1338351a97f2ef942ba6759e75/jieba/dict.txt"
)
ZH_TW_DICT_SHA256 = "72250ef62afd80f56044befbcaaa39a8450c4efbf61ca1f70f45cc92fb654ac5"
INGREDIENT_SPLIT = re.compile(r"[、，,;；/／（）()\[\]【】\s]+")


def fold(text: str | None) -> str:
    """Full-width to half-width, lowercase."""
    return unicodedata.normalize("NFKC", text or "").lower()


# ── B: bigrams ───────────────────────────────────────────────────────────


def bigram_tokens(text: str | None) -> list[str]:
    out: list[str] = []
    for m in _RUN.finditer(fold(text)):
        s = m.group(0)
        if _IS_CJK.match(s):
            out += [s] if len(s) == 1 else [s[i : i + 2] for i in range(len(s) - 1)]
        else:
            out.append(s)
    return out


# ── vocabulary from the products ─────────────────────────────────────────


def ingredient_vocabulary(
    texts: Iterable[str | None], min_count: int = 5, max_len: int = 10
) -> dict[str, int]:
    """Ingredient items seen at least `min_count` times. Items need 2+ characters and
    one Chinese character: 水 and 100mg are not words to add."""
    counts: Counter[str] = Counter()
    for text in texts:
        for item in INGREDIENT_SPLIT.split(fold(text)):
            item = item.strip()
            if 2 <= len(item) <= max_len and _IS_CJK.search(item):
                counts[item] += 1
    return {w: n for w, n in counts.items() if n >= min_count}


def _entropy(neighbours: Counter) -> float:
    total = sum(neighbours.values())
    return -sum(n / total * math.log(n / total) for n in neighbours.values())


def discover_words(
    texts: Iterable[str | None],
    min_count: int = 50,
    max_len: int = 4,
    min_pmi: float = 3.0,
    min_entropy: float = 1.5,
) -> dict[str, int]:
    """New-word discovery over runs of Chinese characters.

    A candidate of 2..max_len characters is a word when it is seen at least `min_count`
    times, its weakest split is still far more likely together than apart (min PMI over
    split points, natural log), and both its left and right neighbours vary (entropy in
    nats; each start or end of a run counts as a different neighbour)."""
    runs = [m.group(0) for t in texts for m in re.finditer(rf"[{CJK}]+", fold(t))]
    counts: Counter[str] = Counter()
    for r in runs:
        for n in range(1, max_len + 1):
            for i in range(len(r) - n + 1):
                counts[r[i : i + n]] += 1
    total = sum(counts[c] for c in counts if len(c) == 1)
    candidates = {w for w, c in counts.items() if 2 <= len(w) and c >= min_count}

    left: dict[str, Counter] = defaultdict(Counter)
    right: dict[str, Counter] = defaultdict(Counter)
    edge = 0
    for r in runs:
        for n in range(2, max_len + 1):
            for i in range(len(r) - n + 1):
                w = r[i : i + n]
                if w not in candidates:
                    continue
                edge += 1
                left[w][r[i - 1] if i > 0 else f"^{edge}"] += 1
                right[w][r[i + n] if i + n < len(r) else f"${edge}"] += 1

    def pmi(w: str) -> float:
        p = counts[w] / total
        return min(
            math.log(p / ((counts[w[:i]] / total) * (counts[w[i:]] / total)))
            for i in range(1, len(w))
        )

    return {
        w: counts[w]
        for w in candidates
        if pmi(w) >= min_pmi and min(_entropy(left[w]), _entropy(right[w])) >= min_entropy
    }


# ── B2: dictionary tokenizer ─────────────────────────────────────────────


def zh_tw_dictionary(folder: Path) -> Path:
    """The jieba-zh_TW dictionary, downloaded once and checked by sha256."""
    path = folder / "jieba-zh_TW-dict.txt"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(ZH_TW_DICT_URL, timeout=60) as resp:
            data = resp.read()
        got = hashlib.sha256(data).hexdigest()
        if got != ZH_TW_DICT_SHA256:
            raise RuntimeError(f"jieba-zh_TW 詞典的 sha256 不符：{got}，預期 {ZH_TW_DICT_SHA256}")
        path.write_bytes(data)
    return path


class DictionaryTokenizer:
    """jieba search mode over a base dictionary plus added words. HMM off: words the
    dictionary does not know split into characters instead of guessed new words, so the
    same text always gives the same tokens."""

    def __init__(self, dictionary: Path, words: dict[str, int]):
        jieba.setLogLevel(60)  # jieba prints "Building prefix dict" to stderr otherwise
        self._tok = jieba.Tokenizer(dictionary=str(dictionary))
        self._tok.initialize()
        for w, n in sorted(words.items()):
            # at least the frequency jieba needs to keep the word whole
            self._tok.add_word(w, freq=max(n, self._tok.suggest_freq(w, tune=False)))

    def __call__(self, text: str | None) -> list[str]:
        return [t for t in self._tok.cut_for_search(fold(text), HMM=False) if _WORDISH.search(t)]


# ── BM25 ─────────────────────────────────────────────────────────────────


class Bm25Index:
    """bm25s (Lucene's BM25 variant, its default) over pre-tokenized products."""

    def __init__(self, ids: list[str], model: bm25s.BM25, tokenize: Tokenizer):
        self.ids, self.model, self.tokenize = ids, model, tokenize

    @classmethod
    def build(cls, ids: list[str], texts: list[str], tokenize: Tokenizer) -> Bm25Index:
        model = bm25s.BM25()
        model.index([tokenize(t) for t in texts], show_progress=False)
        return cls(list(ids), model, tokenize)

    def search(self, query: str, k: int = 20) -> list[tuple[str, float]]:
        """(food_id, score) best first; a product sharing no query token is left out
        (bm25s would return it with score 0)."""
        tokens = self.tokenize(query)
        if not tokens:
            return []
        docs, scores = self.model.retrieve([tokens], k=min(k, len(self.ids)), show_progress=False)
        return [
            (self.ids[int(d)], float(s)) for d, s in zip(docs[0], scores[0], strict=True) if s > 0
        ]

    def save(self, folder: Path) -> None:
        self.model.save(str(folder), show_progress=False)
        (folder / "ids.json").write_text(json.dumps(self.ids), encoding="utf-8")

    @classmethod
    def load(cls, folder: Path, tokenize: Tokenizer) -> Bm25Index:
        model = bm25s.BM25.load(str(folder), show_progress=False)
        ids = json.loads((folder / "ids.json").read_text(encoding="utf-8"))
        return cls(ids, model, tokenize)


def corpus_key(ids: list[str], texts: list[str], tokenizer_name: str) -> str:
    """A short hash of what an index was built from: rebuild only when it changes."""
    h = hashlib.sha256(tokenizer_name.encode())
    for i, t in zip(ids, texts, strict=True):
        h.update(f"{i}\t{t}\n".encode())
    return h.hexdigest()[:16]


def words_key(words: dict[str, int]) -> str:
    return hashlib.sha256(
        json.dumps(sorted(words.items()), ensure_ascii=False).encode()
    ).hexdigest()[:12]
