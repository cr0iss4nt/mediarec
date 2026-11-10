import math
from collections.abc import Iterable


def hit_at_k(ranked: list[int], expected: Iterable[int], k: int) -> bool:
    exp = set(expected)
    return any(i in exp for i in ranked[:k])


def recall_at_k(ranked: list[int], expected: Iterable[int], k: int) -> float:
    exp = set(expected)
    return len(exp & set(ranked[:k])) / len(exp) if exp else 0.0


def reciprocal_rank(ranked: list[int], expected: Iterable[int]) -> float:
    exp = set(expected)
    for n, i in enumerate(ranked, start=1):
        if i in exp:
            return 1.0 / n
    return 0.0


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * p / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def mean(values: Iterable[float]) -> float | None:
    vals = list(values)
    return sum(vals) / len(vals) if vals else None


def set_f1(pred: set[str], gold: set[str]) -> float:
    if not pred and not gold:
        return 1.0
    if not pred or not gold:
        return 0.0
    tp = len(pred & gold)
    if tp == 0:
        return 0.0
    precision, recall = tp / len(pred), tp / len(gold)
    return 2 * precision * recall / (precision + recall)
