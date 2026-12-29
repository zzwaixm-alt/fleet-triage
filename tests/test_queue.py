"""End-to-end review queue contracts. Generated readings and test-only fitted weights."""
import csv
import hashlib
import json
from decimal import Decimal

import numpy as np
import pytest

from fleet import freeze, frozen, queue
from fleet.audit import SPECS
from fleet.download import digest
from fleet.ingest import HEADER, SENSORS, normalize


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    # Independent synthetic training cohort. No real package or external files in CI.
    n = 60
    ids = np.arange(n)
    x = np.random.default_rng(42).normal(size=(n, len(SENSORS)))
    batch = {"latest": x, "mean5": x * 2, "delta": x - 1, "rate": x / 2,
             "missing": np.zeros_like(x), "cutoff": (ids + 1).astype(str),
             "clock": np.column_stack((ids + 1, np.ones(n), np.full(n, np.nan))),
             "specs": np.full((n, 8), "TRAIN")}
    arrays = dict(batch, vehicle=ids, last=np.ones(n, dtype=bool),
                  weight=np.ones(n), target=(x[:, 1] > 0).astype(int))
    path = tmp_path_factory.mktemp("queue_model") / "test.json"
    path.write_bytes(frozen.encode(freeze.fit(arrays, batch, {"max_leaf_nodes": 15})))
    return path, digest(path)


def write(folder, rows, ids):
    folder.mkdir(exist_ok=True)
    with (folder / "readouts.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HEADER)
        writer.writerows([v, t, x] + [0] * (len(SENSORS) - 1) for v, t, x in rows)
    with (folder / "specs.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(SPECS)
        writer.writerows([v] + [f"S{v}"] * 8 for v in ids)
    normalize(folder / "readouts.csv", folder)


def test_exact_last_observation_uses_own_prefix_and_keyed_specs(tmp_path):
    rows = [(2, 9, ""), (1, 9, 20), (2, 8, 14), (1, 5, 10), (1, 3, 6),
            (1, 4, 8), (1, 1, 5000), (1, 2, 4), (3, 1, 33),
            (4, "99999999999999.0000000002", 44), (4, "99999999999999.0000000001", 40)]
    write(tmp_path, rows, [3, 4, 2, 1])
    batch, evidence, layout = queue.prepare(tmp_path)
    assert layout == frozen.schema()
    assert set(batch) == set(frozen.FIELDS)
    assert batch["specs"][:, 0].tolist() == ["S1", "S2", "S3", "S4"]
    assert batch["clock"][:, 1].tolist() == [6, 2, 1, 2]
    assert batch["clock"][0, 2] == 4 and batch["rate"][0, 0] == 2.5
    assert batch["mean5"][0, 0] == (4 + 6 + 8 + 10 + 20) / 5
    assert np.isnan(batch["latest"][1, 0]) and np.isnan(batch["rate"][1, 0])
    assert batch["mean5"][1, 0] == 14 and evidence[1]["missing_sensors"] == [SENSORS[0]]
    assert np.isnan(batch["clock"][2, 2]) and np.isnan(batch["delta"][2, 0])
    assert batch["mean5"][2, 0] == 33
    assert batch["cutoff"][-1] == "99999999999999.0000000002"
    assert batch["latest"][-1, 0] == 44 and batch["clock"][-1, 2] == 1e-10
    assert evidence[0]["readout_rows"] == [3, 5, 7, 6, 9]
    assert evidence[0]["spec_row"] == 5
    assert evidence[1]["readout_rows"] == [2, 4]
    frozen.validate(batch, layout)


@pytest.mark.parametrize("ids", [[1], [1, 2, 3], [2, 1, 1]])
def test_no_dropped_extra_or_duplicate_vehicles(tmp_path, ids):
    write(tmp_path, [(1, 1, 2), (2, 3, 3)], ids)
    with pytest.raises(ValueError, match="roster"):
        queue.prepare(tmp_path)


@pytest.mark.parametrize("last", [[(1, 9, "oops")], [(1, 9, 3), (1, 9, 4)]])
def test_quarantined_latest_must_not_fall_back(tmp_path, last):
    write(tmp_path, [(1, 1, 7), *last], [1])
    with pytest.raises(ValueError, match="cutoff"):
        queue.prepare(tmp_path)


@pytest.mark.parametrize("n", [1, 19, 20, 39, 40, 201])
def test_tie_at_quota_and_small_batches(n):
    ids = list(reversed(range(n)))
    evidence = [{"vehicle_id": v} for v in ids]
    result = queue.order(evidence, np.full(n, 0.5))
    expected = sorted(ids, key=lambda v: (hashlib.sha256(f"42:{v}".encode()).digest(), v))
    assert [r["vehicle_id"] for r in result["ranking"]] == expected
    assert result["review_queue"] == expected[:n // 20]
    assert result["k"] == n // 20
    assert [r["rank"] for r in result["ranking"]] == list(range(1, n + 1))


@pytest.mark.parametrize("ids,values", [([1, 1], [0, 1]), ([1], []), ([1], [1, 0]),
                                        ([1], [np.nan]), ([1], [np.inf]), ([], [])])
def test_incomplete_rankings_fail(ids, values):
    with pytest.raises(ValueError):
        queue.order([{"vehicle_id": v} for v in ids], np.array(values))


def test_queue_end_to_end_and_replay(tmp_path, model, monkeypatch):
    score = frozen.score
    calls = []

    def check(bundle, batch, layout):
        assert set(batch) == set(frozen.FIELDS)
        assert len(batch["clock"]) == 200
        assert "TRAIN" not in batch["specs"]
        calls.append(1)
        return score(bundle, batch, layout)

    monkeypatch.setattr(frozen, "score", check)
    first = queue.run(tmp_path, *model)
    doc = queue.current(tmp_path)
    assert calls == [1]
    assert doc["scope"] == "synthetic-only" and doc["method"] == "M-15"
    assert doc["vehicles"] == 200 and len(set(doc["review_queue"])) == doc["k"] == 10
    assert doc["quality"]["input"] == 904 and doc["quality"]["accepted"] == 900
    assert doc["quality"]["duplicate"] == 1 and doc["quality"]["isolated"] == 3
    assert doc["quality"]["out_of_order"] >= doc["quality"]["late"] > 0
    assert first["inserted"] == 900
    assert doc["review_queue"] == [row["vehicle_id"] for row in doc["ranking"][:10]]
    assert doc["model_sha256"] == model[1]
    folder = tmp_path / "batches" / doc["batch_id"]
    with (folder / "readouts.csv").open(newline="") as f:
        rows = list(csv.reader(f))
    with (folder / "specs.csv").open(newline="") as f:
        specs = list(csv.reader(f))
    for item in doc["ranking"]:
        trace = [rows[i - 1] for i in item["readout_rows"]]
        assert all(int(r[0]) == item["vehicle_id"] for r in trace)
        assert len(trace) == min(5, item["history_size"])
        assert int(specs[item["spec_row"] - 1][0]) == item["vehicle_id"]
        assert Decimal(item["cutoff"]) == Decimal(trace[0][1])
        assert item["missing_sensors"] == [key for key, x in zip(SENSORS, trace[0][2:]) if not x]
    before = (tmp_path / "current.json").read_bytes()
    second = queue.run(tmp_path, *model)
    assert second["inserted"] == 0 and second["release"] == first["release"]
    assert queue.current(tmp_path) == doc and (tmp_path / "current.json").read_bytes() == before
    assert len(list((tmp_path / "releases").glob("*.json"))) == 1


def test_refuse_unpinned_model_before_publication(tmp_path, model):
    with pytest.raises(ValueError, match="digest"):
        queue.run(tmp_path, model[0], "f" * 64)
    assert not (tmp_path / "current.json").exists()


@pytest.mark.parametrize("name", ["specs.csv", "readouts.csv", "readouts.parquet", "batch.json"])
def test_changed_source_breaks_reuse_and_lookup(tmp_path, model, name):
    queue.run(tmp_path, *model)
    doc = queue.current(tmp_path)
    path = tmp_path / "batches" / doc["batch_id"] / name
    before = (tmp_path / "current.json").read_bytes()
    path.write_bytes(b"altered")
    with pytest.raises(ValueError):
        queue.current(tmp_path)
    with pytest.raises(ValueError):
        queue.run(tmp_path, *model)
    assert path.read_bytes() == b"altered"
    assert (tmp_path / "current.json").read_bytes() == before


def test_changed_inputs_during_scoring_abort(tmp_path, model, monkeypatch):
    real = frozen.score

    def mutate(*args):
        scores = real(*args)
        next(tmp_path.glob("batches/*/specs.csv")).write_bytes(b"changed")
        return scores

    monkeypatch.setattr(frozen, "score", mutate)
    with pytest.raises(ValueError, match="changed"):
        queue.run(tmp_path, *model)
    assert not (tmp_path / "current.json").exists()


def test_output_corruption_never_overwritten(tmp_path, model):
    result = queue.run(tmp_path, *model)
    target = tmp_path / "releases" / (result["release"] + ".json")
    target.write_bytes(b"{}")
    with pytest.raises(ValueError):
        queue.current(tmp_path)
    with pytest.raises(ValueError):
        queue.run(tmp_path, *model)
    assert target.read_bytes() == b"{}"


@pytest.mark.parametrize("name", ["readouts.csv", "specs.csv", "batch.json"])
def test_missing_published_file_is_never_recreated(tmp_path, model, name):
    queue.run(tmp_path, *model)
    doc = queue.current(tmp_path)
    path = tmp_path / "batches" / doc["batch_id"] / name
    path.unlink()
    with pytest.raises(ValueError, match="evidence"):
        queue.run(tmp_path, *model)
    assert not path.exists()


@pytest.mark.parametrize("rename", [True, False])
def test_recompute_identifiers_before_serving(tmp_path, model, rename):
    result = queue.run(tmp_path, *model)
    doc = queue.current(tmp_path)
    release = result["release"]
    if rename:
        release = "f" * 64
    else:
        path = tmp_path / "batches" / doc["batch_id"] / "specs.csv"
        path.write_bytes(b"changed")
        doc["files"]["specs.csv"] = digest(path)
    output = tmp_path / "releases" / (release + ".json")
    output.write_bytes(frozen.encode(doc))
    (tmp_path / "current.json").write_bytes(frozen.encode(
        {"release": release, "sha256": digest(output)}))
    with pytest.raises(ValueError, match="identity"):
        queue.current(tmp_path)


@pytest.mark.parametrize("value", [False, "0.9", complex(1, 3)])
def test_no_score_coercion(value):
    with pytest.raises(ValueError):
        queue.order([{"vehicle_id": 1}], np.asarray([value]))


def test_dependency_changes_between_load_and_publish(tmp_path, monkeypatch, model):
    real = frozen.score
    changed = False

    def alter(*args):
        nonlocal changed
        values = real(*args)
        changed = True
        return values

    def simulated_digest(path):
        return "a" * 64 if path.name == "snapshots.py" and changed else digest(path)

    monkeypatch.setattr(frozen, "score", alter)
    monkeypatch.setattr(queue, "digest", simulated_digest)
    with pytest.raises(ValueError, match="changed"):
        queue.run(tmp_path, *model)
    assert not (tmp_path / "current.json").exists()


def test_pointer_switch_failure_preserves_previous_release(tmp_path, model, monkeypatch):
    first = queue.run(tmp_path, *model)
    before = queue.current(tmp_path)
    real = queue.fixture
    replace = type(tmp_path).replace

    def change_fixture():
        data = real()
        data["specs.csv"] = data["specs.csv"].replace(b"SIM0", b"ALT0")
        return data

    def interrupt(source, target):
        if target.name == "current.json":
            raise OSError("swap interrupted")
        return replace(source, target)

    monkeypatch.setattr(queue, "fixture", change_fixture)
    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), "replace", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            queue.run(tmp_path, *model)
    assert queue.current(tmp_path) == before
    second = queue.run(tmp_path, *model)
    assert second["release"] != first["release"]
    assert second["inserted"] == 0
    assert queue.current(tmp_path)["batch_id"] != before["batch_id"]
    assert (tmp_path / "releases" / (first["release"] + ".json")).exists()


def test_pinned_model_rejects_record_drift(tmp_path, monkeypatch):
    record = tmp_path / "record.json"
    record.write_bytes(b"{}")
    monkeypatch.setattr(queue, "RECORD", record)
    with pytest.raises(ValueError, match="record changed"):
        queue.pinned_model()
    with pytest.raises(ValueError):
        queue.key("../outside")


def test_reader_rejects_path_outside_release_tree(tmp_path):
    (tmp_path / "current.json").write_bytes(frozen.encode({"release": "../outside"}))
    with pytest.raises(ValueError, match="identifier"):
        queue.current(tmp_path)
