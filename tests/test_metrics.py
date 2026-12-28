import hashlib
from decimal import Decimal
from pathlib import Path

import pytest

from fleet.metrics import evaluate, label, rank, sample_times


def test_protocol_frozen():
    root = Path(__file__).resolve().parents[1]
    data = (root / "docs/EVAL.md").read_bytes().replace(b"\r\n", b"\n")
    sha = hashlib.sha256(data).hexdigest()
    assert sha == "47d4d31fb230c23b0586ed2d9eaaad668f67238a2b7e031e131a9cb97948bc18"
    assert sha == (root / "docs/EVAL.sha256").read_text().split()[0]


@pytest.mark.parametrize("end,unrepaired,repaired", [
    ("9", None, None), ("10.1", None, None), ("10.2", None, 1),
    ("58.099", None, 1), ("58.1", 0, 1), ("58.101", 0, 0),
])
def test_followup(end, unrepaired, repaired):
    assert label("10.1", end, 0)[0] == unrepaired
    assert label("10.1", end, 1)[0] == repaired


def test_reason_and_invalid_inputs():
    assert label(0, 1, 0)[1] == "censored"
    assert label(1, 1, 1)[1] == "at_or_after_end"
    for args in ((0, 1, 3), (-1, 1, 0), (0, "NaN", 1)):
        with pytest.raises(ValueError):
            label(*args)


def test_deterministic_sampling():
    times = [1, 2, 3, 4, 5, 6, 7, 8]
    selected = sample_times(100, times)
    assert selected == sample_times(100, reversed(times + ["1.0"]))
    assert len(selected) == 3
    assert sample_times(9, ["1.00", "1.0"]) == [Decimal("1")]


def test_plan_example_global_top_k():
    ids = list(range(5046))
    truth = [(i, 4 if i < 41 else int(252 <= i < 347)) for i in ids]
    stats = evaluate(ids, [(i, -i) for i in ids], reversed(truth))
    assert (stats["k"], stats["tp"], stats["fp"], stats["fn"]) == (252, 41, 211, 95)
    assert stats["recall_at_5pct"] == 41 / 136
    assert stats["precision_at_5pct"] == 41 / 252
    assert stats["recall_1_3"] == 0 and stats["recall_4"] == 1


def test_ties_are_stable():
    scores = [(i, 0.4) for i in range(40)]
    assert rank(scores) == rank(reversed(scores))
    assert rank(scores)[0] == min(range(40), key=lambda i: hashlib.sha256(f"42:{i}".encode()).digest())


def test_zero_denominators():
    result = evaluate([0], [(0, 1)], [(0, 0)])
    assert result["recall_at_5pct"] is result["precision_at_5pct"] is result["ap"] is None
    assert evaluate([0], [(0, 0)], [(0, 1)])["recall_at_5pct"] == 0


@pytest.mark.parametrize("scores,truth", [
    ([], [(0, 0)]), ([(0, 1)], []), ([(0, 1), (0, 2)], [(0, 1)]),
    ([(0, 1)], [(0, 1), (0, 0)]), ([(0, float("inf"))], [(0, 1)]),
    ([(0, float("nan"))], [(0, 1)]), ([(0, 1)], [(0, 5)]),
    ([(0, 1)], [(1, 1)]), ([(0, 1), (1, 1)], [(0, 0)]),
])
def test_refuse_bad_partitions(scores, truth):
    with pytest.raises(ValueError):
        evaluate([0], scores, truth)
