"""Label-free partition rehearsal using synthetic CSV bytes and no model files."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from fleet import alignment as align, frozen, queue
from fleet.audit import SPECS
from fleet.download import digest
from fleet.ingest import HEADER, SENSORS, connection

IDS = [22, 11, 33]
EARLY = "99999999999999.0000000001"
LAST = "99999999999999.0000000002"


def row(v, t, x):
    return [v, t, x, *([v] * (len(SENSORS)-1))]


def fixture():
    data = [row(v, t, x) for v in (11, 22) for t, x in
            ((1, 999), (4, "NA"), (3, v), (5, ""), (2, v+1), (6, v+5))]
    data += [row(33, LAST, 9), row(33, EARLY, 5)]
    specs = [[v, *(f"{v}-{j}" for j in range(8))] for v in (33, 22, 11)]
    return data, specs


def stage(folder, data, specs):
    inputs = {"readouts.csv": queue.csv_bytes(HEADER, data),
              "specs.csv": queue.csv_bytes(SPECS, specs)}
    pins = {k: hashlib.sha256(v).hexdigest() for k, v in inputs.items()}
    queue.stage(folder, inputs)
    return folder, IDS, pins


@pytest.fixture
def source(tmp_path):
    return stage(tmp_path / "batch", *fixture())


def test_exact_mapping_decimal_and_missing_window(source, monkeypatch):
    folder, ids, pins = source
    original = Path.open
    (folder / "validation_labels.csv").write_text("trap", encoding="utf8")

    def guard(p, *a, **kw):
        assert p.name != "validation_labels.csv"
        return original(p, *a, **kw)

    monkeypatch.setattr(Path, "open", guard)
    monkeypatch.setattr(frozen, "score", lambda *a: pytest.fail("premature scoring"))
    batch, trace, layout = align.prepare(folder, reversed(ids), pins)
    assert set(batch) == set(frozen.FIELDS) and layout == frozen.schema()
    assert [r["vehicle_id"] for r in trace] == [11, 22, 33]
    assert [r["spec_row"] for r in trace] == [4, 3, 2]
    assert [r["readout_rows"] for r in trace] == [[7, 5, 3, 4, 6], [13, 11, 9, 10, 12], [14, 15]]
    assert batch["specs"][:, 0].tolist() == ["11-0", "22-0", "33-0"]
    assert batch["mean5"][0, 0] == (12 + 11 + 16) / 3
    assert np.isnan(batch["delta"][0, 0]) and np.isnan(batch["rate"][0, 0])
    assert batch["cutoff"][2] == LAST and batch["clock"][2, 2] == 1e-10
    assert batch["rate"][2, 0] == 4e10


def test_singletons_and_fully_missing_windows(tmp_path):
    args = stage(tmp_path / "batch", [row(11, 1, "NaN"), row(22, 8, "null"),
                                    row(33, 10, ""), row(22, 12, "NA")], fixture()[1])
    batch, trace, _ = align.prepare(*args)
    assert np.isnan(batch["clock"][[0, 2], 2]).all()
    assert np.isnan(batch["mean5"][:, 0]).all()
    assert np.isnan(batch["rate"][:, 0]).all()
    assert all(t["missing_sensors"] == [SENSORS[0]] for t in trace)


@pytest.mark.parametrize("roster", [[], IDS[:-1], IDS+[44], [11, 22, 44], [22, 11, 11],
                                     [22.0, 11, 33], [True, 11, 33], [22, 11, -1]])
def test_independent_roster_is_required(source, roster):
    folder, _, pins = source
    with pytest.raises(ValueError):
        align.prepare(folder, roster, pins)


@pytest.mark.parametrize("case", ["both_wrong", "duplicate_spec", "extra", "alias", "repeat",
                                  "bad_last", "conflict", "bad_old", "unknown"])
def test_no_dropped_repeated_or_substituted_vehicles(tmp_path, case):
    data, specs = fixture()
    if case == "both_wrong":
        specs[0][0] = 44
        data[-1][0] = data[-2][0] = 44
    elif case == "duplicate_spec":
        specs.append(specs[1])
    elif case == "extra":
        specs.append([44, *(["X"] * 8)])
    elif case == "alias":
        specs[0][0] = "033"
    elif case == "repeat":
        data.append(data[0])
    elif case == "bad_last":
        data[-2][2] = "bad"
    elif case == "conflict":
        data.append(row(33, LAST, 99))
    elif case == "bad_old":
        data[0][2] = "bad"
    elif case == "unknown":
        data.append(row(44, 12, 3))
    args = stage(tmp_path / "batch", data, specs)
    with pytest.raises(ValueError):
        align.prepare(*args)


@pytest.mark.parametrize("kind", ["missing", "unexpected", "stale", "input", "manifest", "counts"])
def test_untrusted_files_and_pins(source, kind):
    folder, ids, pins = source
    if kind == "missing":
        pins.pop("specs.csv")
    elif kind == "unexpected":
        pins["labels.csv"] = "d"*64
    elif kind == "stale":
        pins["readouts.csv"] = "d"*64
    elif kind == "input":
        path = folder / "specs.csv"
        path.write_bytes(path.read_bytes().replace(b"11-0", b"12-0"))
    else:
        path = folder / "batch.json"
        record = json.loads(path.read_bytes())
        record["input_sha256" if kind == "manifest" else "late"] = "0"*64 if kind == "manifest" else False
        path.write_text(json.dumps(record), encoding="utf8")
    with pytest.raises(ValueError):
        align.prepare(folder, ids, pins)


@pytest.mark.parametrize("column", ['"171_0"', "time_step", "source_row", "late", "out_of_order"])
def test_older_row_corruption_with_rewritten_hash(source, column):
    folder, _, _ = source
    path = folder / "readouts.parquet"
    with connection(folder / "scratch") as db:
        db.execute("CREATE TABLE t AS FROM read_parquet(?)", [str(path)])
        value = f"NOT {column}" if column in ("late", "out_of_order") else f"{column}+1"
        db.execute(f"UPDATE t SET {column}={value} WHERE source_row=2")
        db.execute("COPY t TO ? (FORMAT PARQUET)", [str(path)])
    manifest = folder / "batch.json"
    record = json.loads(manifest.read_bytes())
    record["outputs"][path.name] = digest(path)
    manifest.write_text(json.dumps(record), encoding="utf8")
    with pytest.raises(ValueError, match="row"):
        align.prepare(*source)


@pytest.mark.parametrize("field", ["trace", "source", "spec_row", "specs", "latest", "mean5",
                                   "delta", "rate", "missing", "gap", "cutoff", "size", "dtype"])
def test_wrong_car_or_shifted_feature_fails_before_return(source, monkeypatch, field):
    original = queue.prepare

    def changed(folder):
        batch, trace, layout = original(folder)
        if field == "trace":
            trace[0], trace[1] = trace[1], trace[0]
        elif field == "source":
            trace[0]["readout_rows"][1] = 11
        elif field == "spec_row":
            trace[0]["spec_row"] = 3
        elif field in ("specs", "latest", "mean5"):
            batch[field][[0, 1]] = batch[field][[1, 0]]
        elif field == "missing":
            batch["latest"][0, 2] = np.nan
            batch["missing"][0, 2] = 1
            trace[0]["missing_sensors"] = [SENSORS[2]]
        elif field == "gap":
            batch["clock"][2, 2] = 2e-10
        elif field == "cutoff":
            batch["cutoff"][2] = trace[2]["cutoff"] = EARLY
        elif field == "size":
            batch["clock"][0, 1] = 7
        elif field == "dtype":
            trace[0]["history_size"] = 6.0
        else:
            batch[field][0, 0] = 0
        return batch, trace, layout

    monkeypatch.setattr(queue, "prepare", changed)
    with pytest.raises(ValueError):
        align.prepare(*source)


def test_all_evidence_locked_for_feature_read(source, monkeypatch):
    original = queue.prepare

    def probe(folder):
        for name in queue.FILES:
            with pytest.raises(PermissionError):
                (folder / name).write_bytes(b"x")
        return original(folder)

    monkeypatch.setattr(queue, "prepare", probe)
    align.prepare(*source)


def test_shuffle_invariance_and_no_model_access(tmp_path, monkeypatch):
    monkeypatch.setattr(frozen, "load", lambda *a: pytest.fail("model opened"))
    monkeypatch.setattr(frozen, "score", lambda *a: pytest.fail("scored"))
    folder = tmp_path / "demo"
    summary = align.run(folder, size=25)
    assert summary["scope"] == "synthetic-alignment" and summary["vehicles"] == 25
    assert summary["rows"] == 94
    a, b = summary["orders"]
    assert a["features_sha256"] == b["features_sha256"]
    assert a["evidence_sha256"] != b["evidence_sha256"]
    assert all(a["inputs"][k] != b["inputs"][k] for k in queue.INPUTS)
    assert json.loads((folder / "summary.json").read_bytes()) == summary
    with pytest.raises(FileExistsError):
        align.run(folder, size=25)


def test_order_change_cannot_mask_different_early_observation(tmp_path, monkeypatch):
    original = align.fixture

    def alter(vehicles, seed):
        inputs = original(vehicles, seed)
        if seed == 43:
            # The earliest of six observations changes neither cutoff nor the last five.
            key = b"820006,6,18,"
            assert inputs["readouts.csv"].count(key) == 1
            inputs["readouts.csv"] = inputs["readouts.csv"].replace(key, b"820006,6,99,")
        return inputs

    monkeypatch.setattr(align, "fixture", alter)
    folder = tmp_path / "demo"
    with pytest.raises(ValueError, match="logical"):
        align.run(folder, size=25)
    assert not (folder / "summary.json").exists()


@pytest.mark.parametrize("name", [*queue.FILES, "evidence.json"])
def test_first_order_cannot_change_during_second(tmp_path, monkeypatch, name):
    original = align.fixture
    folder = tmp_path / "demo"

    def alter(vehicles, seed):
        if seed == 43:
            (folder / "order-42" / name).write_bytes(b"[]")
        return original(vehicles, seed)

    monkeypatch.setattr(align, "fixture", alter)
    with pytest.raises((ValueError, PermissionError)):
        align.run(folder, size=25)
    assert not (folder / "summary.json").exists()


def test_summary_cannot_rely_on_wrong_returned_counts(tmp_path, monkeypatch):
    original = queue.stage

    def wrong(folder, inputs):
        stats = original(folder, inputs)
        return dict(stats, accepted=1, late=0)

    monkeypatch.setattr(queue, "stage", wrong)
    folder = tmp_path / "demo"
    with pytest.raises(ValueError, match="manifest"):
        align.run(folder, size=25)
    assert not (folder / "summary.json").exists()
