"""Frozen evaluation contracts. No file access and no model fitting."""
from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable
from decimal import Decimal, localcontext
from numbers import Integral, Real

from sklearn.metrics import average_precision_score


def label(t, end, repaired):
    """Return (target, reason). Relative times are compared as decimals."""
    t, end = Decimal(str(t)), Decimal(str(end))
    if not (t.is_finite() and end.is_finite()) or min(t, end) < 0 or repaired not in (0, 1):
        raise ValueError("Invalid follow-up")
    with localcontext() as ctx:
        ctx.prec = max(28, max(t.adjusted(), end.adjusted()) -
                       min(t.as_tuple().exponent, end.as_tuple().exponent) + 2)
        d = end - t
    if d <= 0:
        return None, "at_or_after_end"
    if repaired and d <= 48:
        return 1, "repair"
    if d >= 48:
        return 0, "observed_negative"
    return None, "censored"


def _key(text):
    return hashlib.sha256(f"42:{text}".encode()).digest()


def _vehicle(vid):
    if isinstance(vid, bool) or not isinstance(vid, Integral) or vid < 0:
        raise ValueError("Expected a non-negative integer vehicle ID")
    return int(vid)


def sample_times(vid, times):
    """Deterministic per-vehicle sample from eligible (already labelled) times."""
    vid = _vehicle(vid)
    unique = {Decimal(str(t)) for t in times}
    if any(not t.is_finite() or t < 0 for t in unique):
        raise ValueError("Invalid time")

    def order(t):
        fixed = format(t, "f") if t else "0"
        if "." in fixed:
            fixed = fixed.rstrip("0").rstrip(".")
        return _key(f"{vid}:{fixed}"), t

    return sorted(sorted(unique, key=order)[:3])


def _map(rows, kind):
    values = {}
    for vehicle, value in rows:
        vid = _vehicle(vehicle)
        if vid in values:
            raise ValueError(f"Duplicate {kind} for vehicle {vid}")
        if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
            raise ValueError(f"Invalid {kind}")
        if kind == "label" and (not isinstance(value, Integral) or not 0 <= value <= 4):
            raise ValueError("Class must be 0..4")
        values[vid] = float(value) if kind == "score" else int(value)
    return values


def rank(scores: Iterable[tuple[int, float]]):
    by_id = _map(scores, "score")
    return sorted(by_id, key=lambda v: (-by_id[v], _key(v), v))


def evaluate(roster, scores, labels):
    """Exactly one ranking per complete partition. Never drop unmatched vehicles."""
    vehicles = [_vehicle(v) for v in roster]
    expected = set(vehicles)
    predictions, truths = _map(scores, "score"), _map(labels, "label")
    if (not expected or len(expected) != len(vehicles) or predictions.keys() != expected
            or truths.keys() != expected):
        raise ValueError("Incomplete or duplicated vehicle roster")
    order = rank(predictions.items())
    n = len(order)
    k = n // 20
    selected = set(order[:k])
    positives = {v for v in vehicles if truths[v] != 0}
    tp = len(selected & positives)

    def recall(ids):
        return len(selected & ids) / len(ids) if ids else None

    ap = average_precision_score(
        [int(v in positives) for v in order], [predictions[v] for v in order]
    ) if positives else None
    return {
        "vehicles": n, "k": k, "tp": tp, "fp": k - tp, "fn": len(positives) - tp,
        "recall_at_5pct": recall(positives), "precision_at_5pct": tp / k if k else None,
        "ap": float(ap) if ap is not None else None,
        "recall_1_3": recall({v for v in positives if truths[v] < 4}),
        "recall_4": recall({v for v in positives if truths[v] == 4}),
    }


def paired_interval(roster, candidate, baseline, labels):
    """Vehicle-level stratified bootstrap of the recall difference (candidate - baseline)."""
    import numpy as np

    roster, candidate, baseline, labels = map(list, (roster, candidate, baseline, labels))
    evaluate(roster, candidate, labels)
    evaluate(roster, baseline, labels)
    truth = _map(labels, "label")
    ids = sorted(truth)
    index = {vid: i for i, vid in enumerate(ids)}
    positive = np.array([truth[v] > 0 for v in ids])
    m, k = int(positive.sum()), len(ids) // 20
    if not m:
        return None
    negative_ids = np.flatnonzero(~positive)
    positive_ids = np.flatnonzero(positive)
    orders = [np.array([index[v] for v in rank(rows)]) for rows in (candidate, baseline)]
    rng = np.random.default_rng(42)
    delta = np.empty(2000)
    for trial in range(len(delta)):
        draw = np.concatenate([rng.choice(pool, size=len(pool), replace=True)
                               for pool in (negative_ids, positive_ids)])
        copies = np.bincount(draw, minlength=len(ids))
        hits = []
        for order in orders:
            # Copies of a sampled vehicle share score and tie-break key.
            weights = copies[order]
            remaining = k - (weights.cumsum() - weights)
            chosen = np.maximum(0, np.minimum(weights, remaining))
            hits.append(int(chosen[positive[order]].sum()))
        delta[trial] = (hits[0] - hits[1]) / m
    return np.quantile(delta, [0.025, 0.975], method="linear").tolist()
