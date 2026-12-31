"""Synthetic rehearsal only. No access to any real partitions or evaluation assets."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from fleet import bench, bench_worker, scheduler
from fleet.download import digest
from fleet.ingest import connection


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "FLEET", {"train": (610000, 2), "validation": (620000, 1)})
    return tmp_path, bench.generate(tmp_path / "raw")


def samples():
    return [dict(index=i, wall_ns=ns * 10**9, peak_rss_bytes=1000 if i == 0 else i,
                 counts={"input": 120, "accepted": 100, "duplicate": 10, "isolated": 10,
                         "out_of_order": 1, "late": 1})
            for i, ns in enumerate([100, 2, 1, 3, 6, 5])]


def test_first_is_separate_raw_input_is_the_numerator_and_peak_includes_all():
    stats = bench.summarize(samples())
    assert stats["first_rows_s"] == 1.2
    assert stats["median_rows_s"] == 40 and stats["slowest_rows_s"] == 20
    assert stats["max_peak_rss_bytes"] == 1000


@pytest.mark.parametrize("bad", ["missing", "duplicate", "reorder", "extra", "clock", "rss",
                                  "fraction", "bool", "counts", "changed"])
def test_incomplete_measurements_have_no_summary(bad):
    data = samples()
    if bad == "missing":
        data.pop()
    elif bad == "duplicate":
        data[3] = data[4]
    elif bad == "reorder":
        data.reverse()
    elif bad == "extra":
        data.append(data[-1])
    elif bad == "changed":
        data[-1]["counts"]["late"] = 0
    elif bad == "counts":
        for row in data:
            row["counts"]["input"] = 99
    elif bad == "bool":
        data[1]["peak_rss_bytes"] = True
    elif bad == "fraction":
        data[1]["wall_ns"] = 1.1
    else:
        data[2]["wall_ns" if bad == "clock" else "peak_rss_bytes"] = 0
    with pytest.raises(ValueError):
        bench.summarize(data)


def test_fresh_worker_clock_surrounds_scheduler_only(inputs, monkeypatch):
    root, pins = inputs
    run_once = scheduler.run_once
    order = []

    def process(raw, target, actual):
        assert actual == pins and raw == root / "raw"
        assert target.is_dir() and not list(target.iterdir())
        order.append("run")
        return run_once(raw, target, actual)

    def tick():
        order.append("tick")
        return len(order) * 17

    monkeypatch.setattr(scheduler, "run_once", process)
    monkeypatch.setattr(bench_worker, "clock", tick)
    row = bench_worker.measure(root, 0, pins, lambda: order.append("peak") or 500)
    assert order == ["tick", "run", "tick", "peak"]
    assert row["wall_ns"] == 34 and row["peak_rss_bytes"] == 500
    assert row["parts"]["train"]["inserted"] == 16
    assert row["parts"]["validation"]["inserted"] == 8
    assert bench.verify(root, 0, pins, row)["counts"] == dict(
        input=32, accepted=24, duplicate=2, isolated=6, out_of_order=9, late=6)


@pytest.mark.parametrize("bad", ["old", "partial", "same_sha", "out_of_range", "stale_pin"])
def test_no_reuse_or_bad_sources(inputs, bad):
    root, pins = inputs
    index = 0
    train, validation = pins
    if bad in ("old", "partial"):
        (root / "trial-0").mkdir()
        if bad == "partial":
            (root / "trial-0" / "dangling.part").write_bytes(b"")
    elif bad == "same_sha":
        pins[validation] = pins[train]
    elif bad == "out_of_range":
        index = 6
    else:
        pins[train] = "0" * 64
    with pytest.raises((FileExistsError, ValueError)):
        bench_worker.measure(root, index, pins, lambda: 100)


@pytest.mark.parametrize("bad", ["inserted", "dropped_pointer", "log", "manifest", "source", "parquet"])
def test_corrupt_publication_is_never_timed_as_a_success(inputs, bad):
    root, pins = inputs
    trial = root / "trial-0"
    row = bench_worker.measure(root, 0, pins, lambda: 500)
    name = next(iter(pins))
    split = trial / scheduler.RELEASE / pins[name]
    if bad == "inserted":
        row["parts"]["train"]["inserted"] = 0
    if bad in ("dropped_pointer", "log"):
        with closing(sqlite3.connect(trial / "runs.db")) as db:
            db.execute("DELETE FROM published WHERE split='validation'" if bad == "dropped_pointer"
                       else "UPDATE runs SET details='{}' WHERE split='train'")
            db.commit()
    if bad == "manifest":
        (split / "batch.json").write_text("{}", encoding="utf8")
    if bad == "source":
        with (root / "raw" / name).open("ab") as out:
            out.write(b"\n")
    if bad == "parquet":
        with (split / "exceptions.parquet").open("ab") as out:
            out.write(b"test")
    with pytest.raises(ValueError):
        bench.verify(root, 0, pins, row)


@pytest.mark.parametrize("column", ["late", "sensor", "reason"])
def test_valid_hashes_and_counts_do_not_hide_wrong_source_rows(inputs, column):
    root, pins = inputs
    trial = root / "trial-0"
    row = bench_worker.measure(root, 0, pins, lambda: 500)
    part = row["parts"]["train"]
    split = trial / scheduler.RELEASE / part["input_sha256"]
    file = split / ("exceptions.parquet" if column == "reason" else "readouts.parquet")
    # Swap two values without changing the number of rows or reported decisions.
    field, pair = {"late": ("late", (4, 5)), "sensor": ('"171_0"', (2, 3)),
                   "reason": ("reason", (18, 21))}[column]
    with connection(root / "temp") as db:
        db.execute("CREATE TABLE t AS FROM read_parquet(?)", [str(file)])
        db.execute(f"""UPDATE t SET {field}=src.{field} FROM (SELECT * FROM t) src
                      WHERE (t.source_row,src.source_row) IN ({pair}, {pair[::-1]})""")
        db.execute("COPY t TO ? (FORMAT PARQUET)", [str(file)])
    part["outputs"][file.name] = digest(file)
    (split / "batch.json").write_text(json.dumps(part), encoding="utf8")
    with closing(sqlite3.connect(trial / "runs.db")) as db:
        db.execute("UPDATE runs SET details=? WHERE split='train'", [json.dumps(part)])
        db.commit()
    with pytest.raises(ValueError, match="row"):
        bench.verify(root, 0, pins, row)


def test_detect_even_an_already_exited_descendant():
    script = """
import subprocess,sys
from fleet import bench_worker
with bench_worker.solo_job() as rss:
    assert rss() > 0
    subprocess.run([sys.executable, "-I", "-B", "-c", "pass"], check=True)
    try:
        rss()
    except RuntimeError as e:
        assert 'descendant' in str(e)
    else:
        raise AssertionError("partial peak reported")
"""
    subprocess.run([sys.executable, "-B", "-c", script], cwd=bench.ROOT, check=True, timeout=30)


def test_six_fresh_workers_and_one_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "FLEET", {"train": (610000, 2), "validation": (620000, 1)})
    folder, report = bench.run(tmp_path)
    assert report == json.loads((folder / "summary.json").read_bytes())
    assert report["scope"] == "synthetic-only" and report["threads"] == 4
    assert [x["index"] for x in report["samples"]] == list(range(6))
    assert all(x["counts"]["input"] == 32 and x["peak_rss_bytes"] > 0 for x in report["samples"])
    for i in range(6):
        assert (folder / f"trial-{i}" / "runs.db").is_file()
        assert (folder / f"measure-{i}.json").is_file()


def test_no_summary_or_substitution_after_partial_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "FLEET", {"train": (610000, 2), "validation": (620000, 1)})
    attempts = []

    def fail(folder, index, pins):
        attempts.append(index)
        if index == 2:
            raise RuntimeError("interrupted")
        return bench_worker.measure(folder, index, pins, lambda: 1000)

    monkeypatch.setattr(bench, "launch", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        bench.run(tmp_path)
    assert attempts == [0, 1, 2]
    assert not list(tmp_path.rglob("summary.json"))
    assert len(list(tmp_path.rglob("measure-*.json"))) == 2


@pytest.mark.parametrize("file", ["measure-0.json", "inputs.json"])
def test_changed_receipts_cannot_replace_measurement(tmp_path, monkeypatch, file):
    monkeypatch.setattr(bench, "FLEET", {"train": (610000, 2), "validation": (620000, 1)})

    def interfere(folder, index, pins):
        if index == 1:
            receipt = folder / file
            obj = json.loads(receipt.read_bytes())
            if file == "inputs.json":
                obj.clear()
            else:
                obj.update(wall_ns=1, peak_rss_bytes=1)
            receipt.write_text(json.dumps(obj), encoding="utf8")
        return bench_worker.measure(folder, index, pins, lambda: 4000)

    monkeypatch.setattr(bench, "launch", interfere)
    with pytest.raises(ValueError, match="receipt"):
        bench.run(tmp_path)
    assert not list(tmp_path.rglob("summary.json"))


def test_orphan_publication_cannot_disappear_in_join(inputs):
    root, pins = inputs
    row = bench_worker.measure(root, 0, pins, lambda: 4000)
    with closing(sqlite3.connect(root / "trial-0" / "runs.db")) as db:
        db.execute("INSERT INTO published VALUES ('unknown','v2','bad',999)")
        db.commit()
    with pytest.raises(ValueError, match="publication"):
        bench.verify(root, 0, pins, row)


@pytest.mark.parametrize("file,select", [
    ("readouts.parquet", "SELECT * REPLACE (late::INTEGER AS late) FROM t"),
    ("readouts.parquet", "SELECT * REPLACE (time_step::DECIMAL(25,10) AS time_step) FROM t"),
    ("exceptions.parquet", "SELECT source_row, vehicle_id, time_step, reason AS label FROM t"),
])
def test_equal_values_but_wrong_schema_fail(inputs, file, select):
    root, pins = inputs
    trial = root / "trial-0"
    row = bench_worker.measure(root, 0, pins, lambda: 4000)
    part = row["parts"]["train"]
    snapshot = trial / scheduler.RELEASE / part["input_sha256"]
    path = snapshot / file
    with connection(root / "temp") as db:
        db.execute("CREATE TABLE t AS FROM read_parquet(?)", [str(path)])
        db.execute(f"COPY ({select}) TO ? (FORMAT PARQUET)", [str(path)])
    part["outputs"][file] = digest(path)
    (snapshot / "batch.json").write_text(json.dumps(part), encoding="utf8")
    with closing(sqlite3.connect(trial / "runs.db")) as db:
        db.execute("UPDATE runs SET details=? WHERE split='train'", [json.dumps(part)])
        db.commit()
    with pytest.raises(ValueError, match="schema"):
        bench.verify(root, 0, pins, row)


@pytest.mark.parametrize("component", ["trial-0", "readouts.parquet", "runs.db"])
def test_redirected_trial_or_artifact_is_rejected(inputs, monkeypatch, component):
    # Simulate a Windows junction without requiring permission to create links.
    root, pins = inputs
    row = bench_worker.measure(root, 0, pins, lambda: 4000)
    resolve = Path.resolve

    def alias(path, *args, **kwargs):
        if path.name == component:
            return root / "other"
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", alias)
    with pytest.raises(ValueError, match="redirect"):
        bench.verify(root, 0, pins, row)


def test_receipt_numeric_types_cannot_alias_booleans(inputs):
    root, pins = inputs
    row = bench_worker.measure(root, 0, pins, lambda: 4000)
    part = row["parts"]["train"]
    snapshot = root / "trial-0" / scheduler.RELEASE / part["input_sha256"]
    (snapshot / "batch.json").write_text(json.dumps(dict(part, duplicate=True)), encoding="utf8")
    with pytest.raises(ValueError, match="manifest"):
        bench.verify(root, 0, pins, row)
