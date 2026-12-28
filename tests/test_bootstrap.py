from fleet.metrics import paired_interval


def test_paired_stratified_bootstrap_preserves_multiplicity_and_order():
    roster = list(range(40))
    good = [(i, -i) for i in roster]
    bad = [(i, i) for i in roster]
    truth = [(i, int(i < 5)) for i in roster]
    assert paired_interval(roster, good, bad, truth) == [0.4, 0.4]
    assert paired_interval(reversed(roster), reversed(bad), good, reversed(truth)) == [-0.4, -0.4]
    mixed = [(i, int(i % 3 == 0)) for i in roster]
    forward = paired_interval(roster, good, bad, mixed)
    assert forward == paired_interval(reversed(roster), good, reversed(bad), reversed(mixed))
    assert forward[0] < forward[1]


def test_zero_or_all_positive():
    ids = [0, 1]
    scores = [(0, 0), (1, 1)]
    assert paired_interval(ids, scores, scores, [(0, 0), (1, 0)]) is None
    assert paired_interval(ids, scores, scores, [(0, 1), (1, 1)]) == [0, 0]
