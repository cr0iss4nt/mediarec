import numpy as np


def mmr_select(vectors: np.ndarray, relevance: np.ndarray, k: int, lam: float) -> list[int]:
    n = len(relevance)
    if n == 0 or k <= 0:
        return []
    v = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
    span = relevance.max() - relevance.min()
    rel = (relevance - relevance.min()) / span if span > 0 else np.ones(n)
    sim = v @ v.T
    selected = [int(np.argmax(relevance))]
    while len(selected) < min(k, n):
        rest = [i for i in range(n) if i not in selected]
        penalty = sim[np.ix_(rest, selected)].max(axis=1)
        scores = lam * rel[rest] - (1 - lam) * penalty
        selected.append(rest[int(np.argmax(scores))])
    return selected
