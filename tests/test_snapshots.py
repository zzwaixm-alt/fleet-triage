"""Training-only tests. All input data is generated in pytest's temporary directory."""
import csv
import json
from decimal import Decimal

import numpy as np
import pytest
from sklearn.model_selection import StratifiedKFold

from fleet import snapshots as ss
from fleet.audit import SPECS, TTE
from fleet.download import digest
from fleet.ingest import HEADER, SENSORS, connection, normalize
from fleet.metrics import label, sample_times


def write(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def dataset(folder, last=15, event=1, end=60):
    folder.mkdir(parents=True, exist_ok=True)
    spec, tte = folder / "spec.csv", folder / "tte.csv"
    write(spec, SPECS, [[vid] + [f"Cat{vid}"] * 8 for vid in reversed(range(8))])
    write(tte, TTE, [[0, "10.0", 0], [1, end, event]] +
          [[vid, 60, vid % 2] for vid in range(2, 8)])
    rows = [(0, 1, 1), (1, 1, 1), (1, 2, 2), (1, 4, 4), (1, 10, 10),
            (1, 11, 11), (1, 15, 15), (1, 20, last),
            (2, 1, 1), (2, 3, ""), (2, 5, 5)]
    rows.extend((v, 1, v) for v in range(3, 8))
    src = folder / "source.csv"
    write(src, HEADER, [[v, t, x] + [0] * (len(SENSORS) - 1) for v, t, x in reversed(rows)])
    normalize(src, folder / "clean")
    return folder / "clean" / "readouts.parquet", spec, tte


def test_folds_censoring_and_sampling(tmp_path):
    data, stats = ss.build(*dataset(tmp_path), tmp_path / "scratch")
    assert stats["vehicles_without_samples"] == 1
    assert stats["vehicles_with_samples"] == 7
    assert sum(stats["readouts_by_outcome"].values()) == 16
    assert not set(data["vehicle"]) & {0}
    splitter = StratifiedKFold(n_splits=3, shuffle=True, random_state=42)
    for fold, (_, idx) in enumerate(splitter.split(range(8), [i % 2 for i in range(8)])):
        assert list(data["roster"][data["roster_fold"] == fold]) == idx.tolist()
    for v in range(1, 8):
        mask = data["vehicle"] == v
        assert set(data["fold"][mask]) == {data["roster_fold"][v]}
        assert data["weight"][mask].sum() == pytest.approx(1)
        assert 1 <= mask.sum() <= 3
        assert data["last"][mask].sum() == 1 and data["last"][mask][-1]
        assert set(data["specs"][mask].flat) == {f"Cat{v}"}
    assert [Decimal(x) for x in data["cutoff"][data["vehicle"] == 1]] == sample_times(
        1, [1, 2, 4, 10, 11, 15, 20]
    )
    assert not set(data) & {"in_study_repair", "length_of_study_time_step", "source_row", "late"}


def window(folder, **changes):
    parquet, _, _ = dataset(folder, **changes)
    with connection(folder / "scratch") as db:
        ss.index_readings(db, parquet)
        fixed = db.sql("""
            SELECT pos,n,t::DOUBLE AS t,gap::DOUBLE AS gap
            FROM timeline WHERE vehicle_id=1 AND t=15 OR vehicle_id=2 ORDER BY vehicle_id,t
        """).fetchnumpy()
        return ss.features(db, parquet, fixed)


def test_prefix_is_independent_of_future_and_neighbouring_car(tmp_path):
    first = window(tmp_path / "a")
    changed = window(tmp_path / "b", last=1e12, end=210, event=0)
    for block in first:
        np.testing.assert_array_equal(first[block], changed[block])
    np.testing.assert_array_equal(first["clock"][0], [15, 6, 4])
    assert first["mean5"][0, 0] == 8.4
    assert first["delta"][0, 0] == 4 and first["rate"][0, 0] == 1
    assert first["mean5"][1, 0] == 1 and np.isnan(first["delta"][1, 0])
    assert first["missing"][2, 0] == 1 and np.isnan(first["latest"][2, 0])
    assert np.isnan(first["delta"][3, 0]) and first["mean5"][3, 0] == 3


def test_decimal_boundaries_and_hash_match_reference(tmp_path):
    ends = ["10", "10.1", "10.1000000001", "58.0999999999", "58.1", "58.1000000001"]
    times = ["0.0", "1.000", "10", "10.0100", "10.0000000001", "10.1", "100.0"]
    tte = tmp_path / "tte.csv"
    rows = [(i * 2 + e, t, e) for i, t in enumerate(ends) for e in (0, 1)]
    write(tte, TTE, rows)
    with connection(tmp_path / "scratch") as db:
        db.execute("CREATE TABLE timeline(vehicle_id BIGINT, t DECIMAL(24,10),n INT,gap DOUBLE,pos INT)")
        db.executemany("INSERT INTO timeline VALUES (?,?,1,NULL,0)",
                       [(v, t) for v, _, _ in rows for t in reversed(times)])
        ss.select_times(db, tte)
        for vid, end, repaired in rows:
            result = db.execute("SELECT t,reason FROM candidates WHERE vehicle_id=?", [vid]).fetchall()
            assert {t: reason for t, reason in result} == {
                Decimal(t): label(t, end, repaired)[1] for t in times}
            selected = db.execute("SELECT t FROM picked WHERE vehicle_id=? ORDER BY t", [vid]).fetchall()
            eligible = [t for t in times if label(t, end, repaired)[0] is not None]
            assert [row[0] for row in selected] == sample_times(vid, eligible)


@pytest.mark.parametrize("bad", ["48.00000000001", "-1", "nan", "inf", ""])
def test_roster_rejects_invalid_followup(tmp_path, bad):
    _, spec, tte = dataset(tmp_path, end=bad)
    with pytest.raises(ValueError):
        ss.roster(spec, tte)


def prepare_run(tmp_path, monkeypatch):
    inputs = dataset(tmp_path / "inputs")
    dest = tmp_path / "destination"
    monkeypatch.setattr(ss, "TARGET", dest)
    monkeypatch.setattr(ss, "read_pins", lambda: dict(zip(ss.TRAIN, map(digest, inputs))))
    monkeypatch.setattr(ss, "train_inputs", lambda *_: inputs)
    return dest, inputs


def test_old_generation_survives_interrupted_manifest_switch(tmp_path, monkeypatch):
    dest, inputs = prepare_run(tmp_path, monkeypatch)
    ss.main()
    old = json.loads((dest / "profile.json").read_text())
    previous = dest / old.get("file", "snapshots.npz")
    inputs[1].write_text(inputs[1].read_text().replace("Cat2", "CatZ"))
    original = type(dest).replace
    def crash(path, target):
        if target.name == "profile.json":
            raise OSError("simulated interruption")
        return original(path, target)
    monkeypatch.setattr(type(dest), "replace", crash)
    with pytest.raises(OSError, match="interruption"):
        ss.main()
    assert digest(previous) == old["sha256"]


def test_input_changed_mid_build_cannot_publish(tmp_path, monkeypatch):
    dest, inputs = prepare_run(tmp_path, monkeypatch)
    original = ss.roster
    def mutate(*args):
        values = original(*args)
        source = inputs[2]
        source.write_bytes(source.read_bytes().replace(b"1,60,1", b"1,60,0"))
        return values
    monkeypatch.setattr(ss, "roster", mutate)
    with pytest.raises(ValueError, match="changed"):
        ss.main()
    assert not (dest / "profile.json").exists()


def test_time_only_baseline_preserves_precision_and_real_ties():
    scores = ss.age_scores(["10000000.0000000001", "10000000.0000000002", "10.0", "10"])
    assert scores.tolist() == [1, 2, 0, 0]


def test_reload_refuses_corrupt_snapshot(tmp_path, monkeypatch):
    dest, _ = prepare_run(tmp_path, monkeypatch)
    ss.main()
    data, meta = ss.load_snapshots(dest)
    assert data["vehicle"].size == meta["snapshots"]
    (dest / meta["file"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Corrupt"):
        ss.load_snapshots(dest)
