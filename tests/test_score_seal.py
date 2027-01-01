"""Synthetic predictions only. No official split, training package or sealed questions."""
import hashlib
import json

import pytest

from fleet import frozen, metrics, score_seal as seal, seal_demo as demo
from fleet.scheduler import exclusive

IDS = tuple(range(101, 141))
SHA = "1" * 64


def payload():
    # Distinct cutoffs which alias if converted to binary64 before building B0.
    cutoffs = [[v, "99999999999999.000000000" + str((v-101) % 4)] for v in IDS]
    scores = {"B0": [[v, (v-101) % 4] for v in reversed(IDS)]}
    for method in ("B1", "B2", "M", "M1", "M2"):
        scores[method] = [[v, 1/(v-100)] for v in IDS]
    return dict(model_sha256=SHA, cutoffs=cutoffs, scores=scores)


def labels():
    return [(v, {101: 1, 102: 4, 137: 2}.get(v, 0)) for v in reversed(IDS)]


def test_seal_first_resume_from_external_digest_and_never_rescore(tmp_path):
    root = tmp_path / "run"
    calls = []

    def produce():
        assert (root / "started.json").is_file()
        calls.append("score")
        return payload()

    def read_labels():
        raw = (root / "scores.json").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == pin
        data = json.loads(raw)
        assert set(data["scores"]) == set(frozen.KINDS)
        assert set(data) == {"scope", "protocol_sha256", "roster_sha256", "model_sha256",
                             "cutoffs", "scores"}
        calls.append("labels")
        return labels()

    pin = seal.seal(root, reversed(IDS), produce)
    assert calls == ["score"] and not (root / "summary.json").exists()
    result = seal.assess(root, pin, IDS, read_labels)
    assert calls == ["score", "labels"]
    assert result["scores_sha256"] == pin
    assert result["baseline"] == "B1"
    assert result["methods"]["M"]["k"] == 2
    assert result["methods"]["M"]["recall_at_5pct"] == 2/3
    assert result["methods"]["M"]["recall_4"] == 1
    assert result["methods"]["M"]["recall_1_3"] == 0.5
    saved = (root / "summary.json").read_bytes()
    assert json.loads(saved) == result
    assert seal.assess(root, pin, reversed(IDS), lambda: reversed(labels())) == result
    assert (root / "summary.json").read_bytes() == saved
    with pytest.raises(FileExistsError):
        seal.seal(root, IDS, produce)
    assert calls.count("score") == 1


@pytest.mark.parametrize("problem", ["missing", "duplicate", "foreign", "bool_id", "fraction_id",
                                     "bool_value", "nan", "infinite", "missing_method", "extra_method",
                                     "bad_time", "b0_float_alias", "bad_band", "extra_field", "model"])
def test_invalid_predictions_never_sealed(tmp_path, problem):
    root = tmp_path / "group"
    p = payload()
    rows = p["scores"]["M2"]
    if problem == "missing":
        rows.pop()
    elif problem == "duplicate":
        rows[0][0] = rows[1][0]
    elif problem == "foreign":
        rows[0][0] = 42
    elif problem == "missing_method":
        del p["scores"]["M2"]
    elif problem == "extra_method":
        p["scores"]["M-31"] = rows
    elif problem == "extra_field":
        p["labels"] = labels()
    elif problem == "bad_time":
        p["cutoffs"][0][1] = "1.00000000001"
    elif problem == "b0_float_alias":
        p["scores"]["B0"] = [[v, 0] for v in IDS]
    elif problem == "model":
        p["model_sha256"] = "x"
    elif problem in ("bool_id", "fraction_id"):
        rows[0][0] = True if problem == "bool_id" else 101.0
    else:
        rows[0][1] = {"nan": float("nan"), "infinite": float("inf"),
                      "bool_value": True, "bad_band": 1.1}[problem]
    with pytest.raises(ValueError):
        seal.seal(root, IDS, lambda: p)
    assert not (root / "scores.json").exists() and not (root / "summary.json").exists()
    assert (root / "failure.json").is_file()
    with pytest.raises(FileExistsError):
        seal.seal(root, IDS, payload)


@pytest.mark.parametrize("roster", [[], IDS + (101,), [True], [101.0], [1, -1]])
def test_reject_invalid_expected_roster_before_calling_scorer(tmp_path, roster):
    with pytest.raises(ValueError):
        seal.seal(tmp_path / "group", roster, lambda: pytest.fail("scored"))


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_interruption_consumes_attempt_before_inference(tmp_path, failure):
    root = tmp_path / "run"

    def interrupted():
        assert (root / "started.json").exists()
        raise failure("private")

    with pytest.raises(failure):
        seal.seal(root, IDS, interrupted)
    with pytest.raises(FileExistsError):
        seal.seal(root, IDS, lambda: pytest.fail("repeat"))
    assert "private" not in (root / "failure.json").read_text()
    assert not (root / "scores.json").exists()


@pytest.mark.parametrize("problem", ["changed", "bad_pin", "different_roster", "missing", "lock"])
def test_no_label_access_before_complete_verification(tmp_path, problem):
    root = tmp_path / "run"
    pin = seal.seal(root, IDS, payload)
    path = root / "scores.json"
    ids = IDS
    if problem == "changed":
        data = json.loads(path.read_bytes())
        data["scores"]["M"][0][1] = 0.4
        path.write_bytes(frozen.encode(data))
    elif problem == "bad_pin":
        pin = "0"*64
    elif problem == "different_roster":
        ids = [100, *IDS[1:]]
    elif problem == "missing":
        path.unlink()
    elif problem == "lock":
        with exclusive(root / "join.lock"), pytest.raises(RuntimeError):
            seal.assess(root, pin, ids, lambda: pytest.fail("early labels"))
        return
    with pytest.raises((ValueError, FileNotFoundError)):
        seal.assess(root, pin, ids, lambda: pytest.fail("early labels"))
    assert not (root / "summary.json").exists()


@pytest.mark.parametrize("problem", ["missing", "duplicate", "foreign", "bool", "class", "fraction"])
def test_malformed_labels_preserve_original_scores(tmp_path, problem):
    root = tmp_path / "run"
    pin = seal.seal(root, IDS, payload)
    rows = labels()
    if problem == "missing":
        rows.pop()
    else:
        rows[0] = {"duplicate": rows[1], "foreign": (42, 4), "bool": (140, True),
                   "class": (140, 5), "fraction": (140, 1.0)}[problem]
    with pytest.raises(ValueError):
        seal.assess(root, pin, IDS, lambda: rows)
    assert not (root / "summary.json").exists()
    assert hashlib.sha256((root / "scores.json").read_bytes()).hexdigest() == pin
    assert seal.assess(root, pin, IDS, labels)["baseline"] == "B1"


def test_lock_score_during_label_join_and_refuse_changed_labels(tmp_path):
    root = tmp_path / "run"
    pin = seal.seal(root, IDS, payload)

    def load():
        with pytest.raises(PermissionError):
            (root / "scores.json").write_bytes(b"changed")
        return labels()

    seal.assess(root, pin, IDS, load)
    original = (root / "summary.json").read_bytes()
    with pytest.raises(ValueError):
        seal.assess(root, pin, IDS, lambda: [(v, 0) for v in IDS])
    assert (root / "summary.json").read_bytes() == original


def test_undefined_denominators_and_no_baseline_when_no_positive(tmp_path):
    root = tmp_path / "run"
    pin = seal.seal(root, IDS, payload)
    result = seal.assess(root, pin, IDS, lambda: [(v, 0) for v in IDS])
    assert result["baseline"] is None
    assert all(m["recall_at_5pct"] is m["ap"] is None for m in result["methods"].values())


@pytest.mark.parametrize("b0,b1,b2,winner", [
    ((0.9, 0.1), (0.7, 0.99), (0.8, 1.0), "B0"),
    ((0.5, 0.6), (0.6, 0.2), (0.6, 0.3), "B2"),
    ((0.5, 0.5), (0.5, 0.5), (0.5, 0.5), "B0"),
    ((0.1, 0.9), (0.2, 0.2), (0.2, 0.2), "B1"),
    ((0.5, 0.5), (0.5, 0.5000000001), (0.5, 0.5), "B1"),
])
def test_baselines_only_no_rounding(b0, b1, b2, winner):
    data = {k: dict(recall_at_5pct=a, ap=b)
            for k, (a, b) in dict(M=(1, 1), M1=(1, 1), M2=(1, 1), B2=b2, B1=b1, B0=b0).items()}
    assert seal.choose(data) == winner


def test_full_size_synthetic_demo_one_global_score_call(tmp_path, monkeypatch):
    calls = []
    score = frozen.score

    def track(bundle, batch, layout):
        n = len(batch["cutoff"])
        if n == 5046:
            calls.append(n)
            assert set(batch) == set(frozen.FIELDS)
        return score(bundle, batch, layout)

    monkeypatch.setattr(frozen, "score", track)
    root = tmp_path / "demo"
    result = demo.run(root)
    pin = result["scores_sha256"]
    assert result["scope"] == "synthetic-validation"
    assert len(result["methods"]) == 6
    assert all(s["vehicles"] == 5046 and s["k"] == 252 for s in result["methods"].values())
    assert result == demo.run(root, replay=pin)
    with pytest.raises(FileExistsError):
        demo.run(root)
    assert calls == [5046]
    data = json.loads((root / "scores.json").read_bytes())
    assert sum(len(s) for s in data["scores"].values()) == 30276
    for method, pairs in data["scores"].items():
        assert metrics.evaluate(demo.roster(), pairs, demo.labels()) == result["methods"][method]


@pytest.mark.parametrize("case", ["interrupt", "missing", "changed", "failed"])
def test_uncommitted_or_failed_scores_never_reach_labels(tmp_path, monkeypatch, case):
    root = tmp_path / "group"
    pin = frozen.fingerprint(seal._document(list(IDS), payload()))
    if case == "interrupt":
        save = seal._save

        def stop(path, value):
            save(path, value)
            if path.name == "scores.json":
                raise KeyboardInterrupt

        monkeypatch.setattr(seal, "_save", stop)
        with pytest.raises(KeyboardInterrupt):
            seal.seal(root, IDS, payload)
    else:
        assert seal.seal(root, IDS, payload) == pin
        if case == "missing":
            (root / "sealed.json").unlink(missing_ok=True)
        elif case == "changed":
            (root / "sealed.json").write_text("{}", encoding="utf8")
        else:
            (root / "failure.json").write_text("{}", encoding="utf8")
    assert hashlib.sha256((root / "scores.json").read_bytes()).hexdigest() == pin
    with pytest.raises((ValueError, FileNotFoundError)):
        seal.assess(root, pin, IDS, lambda: pytest.fail("uncommitted score reached labels"))
    assert not (root / "summary.json").exists()


def test_cannot_open_labels_while_publishing(tmp_path, monkeypatch):
    root = tmp_path / "group"
    save = seal._save

    def race(path, data):
        save(path, data)
        if path.name == "scores.json":
            with pytest.raises(RuntimeError):
                seal.assess(root, frozen.fingerprint(data), IDS, lambda: pytest.fail("raced writer"))

    monkeypatch.setattr(seal, "_save", race)
    pin = seal.seal(root, IDS, payload)
    assert seal.assess(root, pin, IDS, labels)["scores_sha256"] == pin


@pytest.mark.parametrize("case", ["missing_summary", "interrupted_summary", "missing_binding"])
def test_first_valid_label_binding_survives_interrupted_report(tmp_path, monkeypatch, case):
    root = tmp_path / "group"
    pin = seal.seal(root, IDS, payload)
    if case == "interrupted_summary":
        save = seal._save

        def stop(path, value):
            if path.name == "summary.json":
                raise OSError("out of space")
            save(path, value)

        with monkeypatch.context() as m:
            m.setattr(seal, "_save", stop)
            with pytest.raises(OSError):
                seal.assess(root, pin, IDS, labels)
    else:
        seal.assess(root, pin, IDS, labels)
        if case == "missing_summary":
            (root / "summary.json").unlink()
        else:
            (root / "join.json").unlink(missing_ok=True)
            with pytest.raises(ValueError):
                seal.assess(root, pin, IDS, labels)
            return
    with pytest.raises(ValueError):
        seal.assess(root, pin, IDS, lambda: [(v, 0) for v in IDS])
    assert not (root / "summary.json").exists()
    assert seal.assess(root, pin, IDS, labels)["baseline"] == "B1"


def test_distinct_ablations_and_probability_ties_keep_their_method_and_vehicle(tmp_path):
    # The small training run can learn identical trees. Exercise separated scores explicitly.
    root = tmp_path / "group"
    p = payload()
    for i, name in enumerate(("M", "M1", "M2")):
        p["scores"][name] = [[vid, 0.9 if 101+i <= vid <= 102+i else 0.1]
                             for vid in reversed(IDS)]
    pin = seal.seal(root, IDS, lambda: p)
    report = seal.assess(root, pin, IDS, labels)
    stored = json.loads((root / "scores.json").read_bytes())["scores"]
    for i, name in enumerate(("M", "M1", "M2")):
        result = report["methods"][name]
        assert stored[name] == sorted(p["scores"][name])
        assert result["tp"] == 2-i
        # AP groups equal scores at their original threshold, without breaking ties.
        assert result["ap"] == pytest.approx((2-i)/3 * (2-i)/2 + (1+i)/3 * 3/40, abs=1e-14)
