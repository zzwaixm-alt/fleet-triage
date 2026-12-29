"""Synthetic cross-batch replay at fixed per-vehicle event-time cutoffs."""
import csv
import json
from decimal import Decimal

import pytest

from fleet import frozen, queue, revision
from fleet.ingest import HEADER, SENSORS


@pytest.fixture(scope="module")
def base(tmp_path_factory, model):
    parent = tmp_path_factory.mktemp("prior")
    queue.run(parent, *model)
    return parent


def readings(parent):
    path = parent / "batches" / queue.current(parent)["batch_id"] / "readouts.csv"
    with path.open(encoding="utf8", newline="") as stream:
        return list(csv.reader(stream))[1:]


def line(vid, t, value=1):
    return [vid, t, value] + [0] * (len(SENSORS) - 1)


def test_revision_matches_full_rebuild_and_preserves_evidence(base, tmp_path, model, monkeypatch):
    old = queue.current(base)
    change = queue.csv_bytes(HEADER, [
        line(900001, 159), line(900001, "158.9999999999"),
        line(900002, 65, 99), line(900003, 5, "bad"),
        line(900001, "159.00"), line(900003, 177)])
    calls = []
    predict = frozen.predict

    def trace(kind, estimator, batch):
        if kind == "M":
            calls.append(len(batch["cutoff"]))
        return predict(kind, estimator, batch)

    monkeypatch.setattr(frozen, "predict", trace)
    result = revision.run(base, tmp_path, *model, change)
    assert calls == [3, 200]
    assert result["inserted"] == 3 and result["withdrawn"] == 1
    doc = queue.current(tmp_path)
    info = doc["revision"]
    assert info["affected"] == [900001, 900002, 900003]
    assert info["reused"] == 197
    assert info["arrivals"] == dict(input=6, accepted=3, duplicate=1, isolated=2,
                                      out_of_order=3, late=1)
    assert doc["quality"]["accepted"] == 902
    assert doc["quality"]["isolated"] == 6 and doc["quality"]["duplicate"] == 2
    assert info["parent"] == queue.release_id(old)
    assert len(doc["review_queue"]) == 10
    assert info["max_score_error"] <= 1e-10
    before = {row["vehicle_id"]: row for row in old["ranking"]}
    after = {row["vehicle_id"]: row for row in doc["ranking"]}
    assert set(before) == set(after)
    assert after[900001]["readout_rows"] == [before[900001]["readout_rows"][0], 906, 907]
    assert after[900002]["history_size"] == 1
    assert after[900003]["readout_rows"][2] == 911
    for v, row in after.items():
        assert row["spec_row"] == before[v]["spec_row"]
        assert row["cutoff"] == before[v]["cutoff"]
        if v not in info["affected"]:
            assert row["score"] == before[v]["score"]
    assert queue.current(base) == old
    pointer = (tmp_path / "current.json").read_bytes()
    replay = revision.run(base, tmp_path, *model, change)
    assert replay["inserted"] == replay["withdrawn"] == 0
    assert replay["release"] == result["release"]
    assert calls == [3, 200]  # no refit or rescore on identical replay
    assert (tmp_path / "current.json").read_bytes() == pointer


def test_duplicated_cutoff_cannot_be_erased_by_conflict(base, tmp_path, model):
    # The prior key 171 appears twice. A contradiction at the cutoff cannot erase it silently.
    with pytest.raises(ValueError, match="cutoff"):
        revision.run(base, tmp_path, *model, queue.csv_bytes(HEADER, [line(900001, 171, -1)]))
    assert not (tmp_path / "current.json").exists()


def test_exact_retransmission_preserves_the_entire_queue(base, tmp_path, model):
    row = next(r for r in readings(base) if r[0] == "900001")
    before = queue.current(base)
    result = revision.run(base, tmp_path, *model, queue.csv_bytes(HEADER, [row]))
    after = queue.current(tmp_path)
    assert result["inserted"] == result["withdrawn"] == 0
    assert after["quality"]["duplicate"] == before["quality"]["duplicate"] + 1
    assert after["ranking"] == before["ranking"]
    assert after["revision"]["rank_changes"] == 0


@pytest.mark.parametrize("csv_data", [
    queue.csv_bytes(HEADER, []), queue.csv_bytes(HEADER[:-1], []),
    queue.csv_bytes(HEADER, [line(900001, "171.0000000001")]),
    queue.csv_bytes(HEADER, [line(9999999, 20)]),
    queue.csv_bytes(HEADER, [line("0900001", 20)]),
    queue.csv_bytes(HEADER, [line(900001, "0.00000000001")]),
    queue.csv_bytes(HEADER, [[900001, 20]]),
], ids=["empty", "header", "future", "unknown", "bad-id", "precision", "truncated"])
def test_reject_bad_boundaries_before_publication(base, tmp_path, model, csv_data):
    with pytest.raises(ValueError):
        revision.run(base, tmp_path, *model, csv_data)
    assert not (tmp_path / "current.json").exists()


def test_disagreement_with_full_scores_blocks_switch(base, tmp_path, model, monkeypatch):
    original = frozen.score

    def different(*args):
        scores = original(*args)
        scores["M"][0] += 0.001
        return scores

    monkeypatch.setattr(frozen, "score", different)
    with pytest.raises(ValueError, match="parity"):
        revision.run(base, tmp_path, *model)
    assert not (tmp_path / "current.json").exists()


def test_pointer_crash_and_recovery(base, tmp_path, model, monkeypatch):
    first = revision.run(base, tmp_path, *model)
    prior = queue.current(tmp_path)
    change = queue.csv_bytes(HEADER, [line(900004, 165)])
    replace = type(tmp_path).replace

    def crash(source, target):
        if target.name == "current.json":
            raise OSError("interrupted")
        return replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), "replace", crash)
        with pytest.raises(OSError, match="interrupted"):
            revision.run(base, tmp_path, *model, change)
    assert queue.current(tmp_path) == prior
    second = revision.run(base, tmp_path, *model, change)
    assert second["release"] != first["release"]
    assert queue.current(tmp_path)["revision"]["affected"] == [900004]
    assert json.loads((tmp_path / "releases" / (first["release"] + ".json")).read_bytes()) == prior


def test_mismatched_model_refused(base, tmp_path, model):
    with pytest.raises(ValueError, match="model"):
        revision.run(base, tmp_path, model[0], "0" * 64)
    assert not (tmp_path / "current.json").exists()


def test_old_replay_never_rolls_back_new_pointer(base, tmp_path, model, monkeypatch):
    a = revision.run(base, tmp_path, *model)
    b = revision.run(base, tmp_path, *model, queue.csv_bytes(HEADER, [line(900004, 165)]))
    assert a["release"] != b["release"]
    pointer = (tmp_path / "current.json").read_bytes()
    monkeypatch.setattr(frozen, "predict", lambda *_: pytest.fail("historical replay scored twice"))
    replay = revision.run(base, tmp_path, *model)
    assert replay["replay"] and replay["inserted"] == replay["withdrawn"] == 0
    assert replay["release"] == a["release"] and replay["active_release"] == b["release"]
    assert pointer == (tmp_path / "current.json").read_bytes()


def test_original_arrival_bytes_are_auditable_and_guarded(base, tmp_path, model):
    raw = b"\xef\xbb\xbf" + queue.csv_bytes(HEADER, [line(900001, 3)]).replace(b"\n", b"\r\n")
    revision.run(base, tmp_path, *model, raw)
    doc = queue.current(tmp_path)
    saved = tmp_path / "arrivals" / (doc["revision"]["delta_sha256"] + ".csv")
    assert saved.read_bytes() == raw
    row = next(r for r in doc["ranking"] if r["vehicle_id"] == 900001)
    assert row["readout_rows"][1] - doc["revision"]["arrival_offset"] == 2
    saved.write_bytes(b"altered")
    with pytest.raises(ValueError):
        revision.run(base, tmp_path, *model, raw)
    assert saved.read_bytes() == b"altered"


def test_old_conflict_retracts_prior_lateness_and_rejects_all_variants(base, tmp_path, model):
    copy = next(r for r in readings(base) if r[:2] == ["900022", "163"])
    raw = queue.csv_bytes(HEADER, [copy, line(900022, 163, -1)])
    out = revision.run(base, tmp_path, *model, raw)
    assert (out["inserted"], out["withdrawn"]) == (0, 1)
    doc = queue.current(tmp_path)
    assert doc["quality"] == dict(input=906, accepted=899, duplicate=1, isolated=6,
                                  out_of_order=480, late=287)
    assert doc["revision"]["arrivals"]["isolated"] == 2
    folder = tmp_path / "batches" / doc["batch_id"]
    records = revision.decisions(folder)
    assert [r[2] for r in records.values() if r[:2] == (900022, Decimal("163"))] == ["conflict"] * 3
    assert not any(r[4] for r in records.values() if r[0] == 900022)


def test_changed_delta_during_scoring_never_published(base, tmp_path, model, monkeypatch):
    original = frozen.score

    def mutate(*args):
        scores = original(*args)
        next((tmp_path / "arrivals").glob("*.csv")).write_bytes(b"edited")
        return scores

    monkeypatch.setattr(frozen, "score", mutate)
    with pytest.raises(ValueError, match="changed"):
        revision.run(base, tmp_path, *model)
    assert not (tmp_path / "current.json").exists()


def test_orphan_not_published_if_score_control_fails(base, tmp_path, model, monkeypatch):
    original = revision.full_check

    def fail(*args):
        original(*args)
        raise ValueError("parity guard")

    with monkeypatch.context() as patch:
        patch.setattr(revision, "full_check", fail)
        with pytest.raises(ValueError, match="parity"):
            revision.run(base, tmp_path, *model)
    assert not (tmp_path / "current.json").exists()
    assert not revision.run(base, tmp_path, *model)["replay"]
    assert revision.current(tmp_path) == queue.current(tmp_path)
    state = json.loads((tmp_path / "current.json").read_bytes())
    state["history"].clear()
    (tmp_path / "current.json").write_bytes(frozen.encode(state))
    with pytest.raises(ValueError, match="history"):
        revision.current(tmp_path)
