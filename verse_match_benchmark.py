"""Offline benchmark for explicit reference parsing vs local verse-text matching.

This is a research mock, not a change to the live detector. The prompts are
hand-authored English examples and the small KJV passage set is only a fixture;
results do not estimate performance on real Malayalam/Manglish sermons.

Run with: python verse_match_benchmark.py
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from parse_reference_eng import parse_reference, set_spoken_numeral_mode


@dataclass(frozen=True)
class Passage:
    reference: str
    text: str


@dataclass(frozen=True)
class Example:
    text: str
    expected: str | None
    kind: str


# Small, local, hand-selected reference corpus. Replace with a licensed corpus
# and verified sermon transcripts before drawing product-level conclusions.
PASSAGES = [
    Passage("John 3:16", "For God so loved the world, that he gave his only begotten Son, that whosoever believeth in him should not perish, but have everlasting life."),
    Passage("Psalm 23:1", "The LORD is my shepherd; I shall not want."),
    Passage("Philippians 4:13", "I can do all things through Christ which strengtheneth me."),
    Passage("Matthew 6:34", "Take therefore no thought for the morrow: for the morrow shall take thought for the things of itself."),
    Passage("Romans 8:28", "And we know that all things work together for good to them that love God."),
    Passage("Isaiah 40:31", "They that wait upon the LORD shall renew their strength; they shall mount up with wings as eagles."),
    Passage("Proverbs 3:5", "Trust in the LORD with all thine heart; and lean not unto thine own understanding."),
    Passage("Matthew 7:16", "Ye shall know them by their fruits. Do men gather grapes of thorns, or figs of thistles?"),
    Passage("1 Corinthians 13:4", "Charity suffereth long, and is kind; charity envieth not; charity vaunteth not itself, is not puffed up."),
    Passage("John 14:6", "I am the way, the truth, and the life: no man cometh unto the Father, but by me."),
]


# Explicit-reference examples exercise the existing parser. Paraphrases are
# intentionally distinct from the verse wording. Negative examples are ordinary
# sermon statements with no intended passage.
EXAMPLES = [
    Example("God loved the world so deeply that he gave his only Son; whoever trusts him receives life that never ends.", "John 3:16", "paraphrase"),
    Example("The Lord takes care of me like a shepherd, so I have everything I need.", "Psalm 23:1", "paraphrase"),
    Example("With Christ giving me strength, I can face whatever comes.", "Philippians 4:13", "paraphrase"),
    Example("Don't be consumed by tomorrow; deal with today's concerns today.", "Matthew 6:34", "paraphrase"),
    Example("God can bring good out of every circumstance for those who love him.", "Romans 8:28", "paraphrase"),
    Example("People who keep hoping in the Lord will have their strength restored and rise like eagles.", "Isaiah 40:31", "paraphrase"),
    Example("Rely on God completely instead of trusting only your own judgment.", "Proverbs 3:5", "paraphrase"),
    Example("A person's character becomes visible by the results and fruit of their life.", "Matthew 7:16", "paraphrase"),
    Example("Real love is patient and kind; it does not envy or boast.", "1 Corinthians 13:4", "paraphrase"),
    Example("Jesus is the only path to the Father, and he is truth and life.", "John 14:6", "paraphrase"),
    Example("Turn to John chapter three verse sixteen.", "John 3:16", "explicit"),
    Example("Remember Romans chapter eight verse twenty eight: God works all things for good.", "Romans 8:28", "explicit"),
    Example("The church needs to care for families who are struggling this week.", None, "negative"),
    Example("We should serve our neighbors with patience and humility.", None, "negative"),
    Example("Please remember the volunteers and musicians who helped today.", None, "negative"),
    Example("Our community can become stronger when people listen to one another.", None, "negative"),
    Example("Let us pray for wisdom as we make decisions together.", None, "negative"),
    Example("The children will meet downstairs after the service is over.", None, "negative"),
]


STOP_WORDS = set("a an and are as at be been but by for from had has have he her him his i in is it its me my no not of on or our she so that the their them they this through to unto was we were what when who with you your".split())
TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    return [token for token in TOKEN_RE.findall(text.lower()) if token not in STOP_WORDS]


class BM25:
    """Minimal BM25 ranker, implemented with the Python standard library."""

    def __init__(self, passages: list[Passage], k1: float = 1.5, b: float = 0.75):
        self.passages = passages
        self.k1 = k1
        self.b = b
        self.docs = [tokens(p.text) for p in passages]
        self.lengths = [len(doc) for doc in self.docs]
        self.avg_len = sum(self.lengths) / max(1, len(self.lengths))
        self.doc_freq = Counter(token for doc in self.docs for token in set(doc))

    def rank(self, query: str) -> list[tuple[Passage, float]]:
        query_terms = tokens(query)
        scored: list[tuple[Passage, float]] = []
        n_docs = len(self.docs)
        for passage, doc, doc_len in zip(self.passages, self.docs, self.lengths):
            tf = Counter(doc)
            score = 0.0
            for term in set(query_terms):
                freq = tf[term]
                if not freq:
                    continue
                df = self.doc_freq[term]
                idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1 - self.b + self.b * doc_len / max(self.avg_len, 1))
                score += idf * (freq * (self.k1 + 1)) / denom
            scored.append((passage, score))
        return sorted(scored, key=lambda item: item[1], reverse=True)


def metrics(predictions: list[str | None]) -> dict[str, float | int]:
    tp = sum(p == e.expected for p, e in zip(predictions, EXAMPLES) if e.expected)
    fn = sum(p != e.expected for p, e in zip(predictions, EXAMPLES) if e.expected)
    fp = sum(p is not None for p, e in zip(predictions, EXAMPLES) if e.expected is None)
    tn = sum(p is None for p, e in zip(predictions, EXAMPLES) if e.expected is None)
    exact = sum(p == e.expected for p, e in zip(predictions, EXAMPLES))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {"correct": exact, "total": len(EXAMPLES), "tp": tp, "fp": fp,
            "fn": fn, "tn": tn, "precision": precision, "recall": recall}


def evaluate(thresholds: tuple[float, ...] = (0.8, 2.3)) -> None:
    # The app enables spoken-number parsing for live speech; mirror that mode.
    set_spoken_numeral_mode(True)
    ranker = BM25(PASSAGES)
    parser_predictions: list[str | None] = []
    rows: list[tuple[Example, str | None, float, str | None]] = []

    for example in EXAMPLES:
        parsed = parse_reference(example.text)
        ranking = ranker.rank(example.text)
        best, score = ranking[0]
        parser_predictions.append(parsed)
        rows.append((example, parsed, score, best.reference))

    print(f"Fixture: {len(PASSAGES)} KJV verse texts; {len(EXAMPLES)} hand-authored English prompts")
    m = metrics(parser_predictions)
    print(f"Explicit parser (spoken-number mode): exact {m['correct']}/{m['total']}; TP={m['tp']} FP={m['fp']} FN={m['fn']} TN={m['tn']}; precision={m['precision']:.2f}; recall={m['recall']:.2f}")
    for threshold in thresholds:
        predictions = [candidate if score >= threshold else None for _, _, score, candidate in rows]
        m = metrics(predictions)
        print(f"BM25 threshold {threshold:.2f}: exact {m['correct']}/{m['total']}; TP={m['tp']} FP={m['fp']} FN={m['fn']} TN={m['tn']}; precision={m['precision']:.2f}; recall={m['recall']:.2f}")

    print("\nPer-example comparison:")
    for example, parsed, score, candidate in rows:
        expected = example.expected or "—"
        matched = candidate if score >= thresholds[0] else None
        print(f"[{example.kind:9}] expected={expected:20} parser={parsed or '—':20} BM25={matched or '—':20} score={score:.3f} | {example.text}")


if __name__ == "__main__":
    evaluate()
