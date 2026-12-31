"""Exercise the development benchmark on tiny, independent CSVs only."""
import csv
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from fleet import bench, bench_dev as dev, bench_worker, download, scheduler
from fleet.ingest import HEADER, SENSORS, connection

HIGH = 100 * 1024**3
TRAIN = "train_operational_readouts.csv"
VALID = "validation_operational_readouts.csv"


def read(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    raw = tmp_path / "fixture"
    raw.mkdir()
    specs = {}
    for i, name in enumerate((TRAIN, VALID)):
        path = raw / name
        with path.open("w", encoding="utf8", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(HEADER)
            for j, t in enumerate(["40", "28", "27.9999999999", "50"][:4-i]):
                writer.writerow([100+i, t, ("NA", "NaN", "null", "")[j], "0.25",
                                 *([j+1]*(len(SENSORS)-2))])
        specs[name] = (path.stat().st_size, download.digest(path), 4-i)
    (raw / "validation_labels.csv").write_text("never open", encoding="utf8")
    pins = {name: spec[1] for name, spec in specs.items()}
    monkeypatch.setattr(dev, "SPECS", specs)
    monkeypatch.setattr(dev, "RAW", raw)
    monkeypatch.setattr(dev, "OUTPUT", tmp_path / "measurements")
    monkeypatch.setattr(dev, "read_pins", lambda: dict(pins, validation_labels="unused"))
    monkeypatch.setattr(dev, "available", lambda folder: (HIGH, HIGH, HIGH))
    return raw, pins


def trial(folder, index, pins, *, timeout):
    assert timeout is None, "Synthetic 180 s timeout would censor slow trials"
    row = bench_worker.measure(folder, index, pins, lambda: (7 if index == 0 else 4)*1024**3,
                               raw=dev.RAW)
    row["wall_ns"] = (1 if index == 0 else 300) * 10**9
    return row


def test_checked_in_development_whitelist():
    assert set(dev.pinned()) == {TRAIN, VALID}
    assert sum(s[0] for s in dev.SPECS.values()) == 1434803037
    assert sum(s[2] for s in dev.SPECS.values()) == 1318679
    assert dev.pinned() == {n: download.read_pins()[n] for n in (TRAIN, VALID)}


def test_only_two_inputs_locked_and_no_run_on_check(inputs, monkeypatch):
    raw, pins = inputs
    original = Path.open
    seen = set()

    def guard(path, *args, **kwargs):
        if path.parent == raw:
            assert path.name in pins
            seen.add(path.name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    monkeypatch.setattr(bench, "launch", lambda *a, **kw: pytest.fail("precheck launched worker"))
    with dev.sources() as selected:
        assert set(selected) == set(pins)
        for name in pins:
            with pytest.raises(PermissionError):
                (raw / name).write_bytes(b"changed")
    folder, result = dev.run()
    assert result["status"] == "ready" and result["completed"] == 0
    assert seen == set(pins) and read(folder / "status.json") == result
    assert not list(folder.glob("trial-*")) and not (folder / "summary.json").exists()
    assert read(folder / "inputs.json")[TRAIN]["rows"] == 4


@pytest.mark.parametrize("problem", ["missing", "size", "digest", "source_rows", "header",
                                     "redirect", "modified_manifest"])
def test_bad_sources_never_start(inputs, monkeypatch, problem):
    raw, pins = inputs
    path = raw / TRAIN
    if problem == "missing":
        path.unlink()
    elif problem == "size":
        path.write_bytes(b"short")
    elif problem == "digest":
        path.write_bytes(path.read_bytes().replace(b"0.25", b"0.35"))
    elif problem == "source_rows":
        dev.SPECS[TRAIN] = (*dev.SPECS[TRAIN][:2], 9)
    elif problem == "header":
        path.write_bytes(path.read_bytes().replace(b"vehicle_id", b"vehicle_no"))
        pins[TRAIN] = download.digest(path)
        dev.SPECS[TRAIN] = (path.stat().st_size, pins[TRAIN], 4)
    elif problem == "redirect":
        resolve = Path.resolve
        monkeypatch.setattr(Path, "resolve", lambda p: raw / VALID if p == path else resolve(p))
    else:
        pins[TRAIN] = "0"*64
    monkeypatch.setattr(bench, "launch", lambda *a, **kw: pytest.fail("launched"))
    folder, status = dev.run(execute=True)
    assert status["status"] == "failed" and status["stage"] == "inputs" and status["completed"] == 0
    assert read(folder / "status.json") == status and not (folder / "summary.json").exists()
    assert str(raw) not in str(status)


@pytest.mark.parametrize("issue", ["extra", "wrong", "missing", "same", "location"])
def test_worker_rejects_untrusted_pins_or_location(inputs, issue):
    raw, good = inputs
    folder = dev.OUTPUT / "development-unit"
    folder.mkdir(parents=True)
    pins = good.copy()
    if issue == "extra":
        pins["validation_labels.csv"] = "0"*64
    elif issue == "wrong":
        pins[TRAIN] = "f"*64
    elif issue == "missing":
        del pins[VALID]
    elif issue == "same":
        pins[VALID] = pins[TRAIN]
    else:
        folder = raw
    with pytest.raises(ValueError):
        dev.worker_source(folder, pins)
    assert dev.worker_source(dev.OUTPUT / "development-unit", good) == raw


@pytest.mark.parametrize("available", [(0, HIGH, HIGH), (HIGH, 1, HIGH), (HIGH, HIGH, 1)])
def test_insufficient_resources_skip_entire_group(inputs, monkeypatch, available):
    monkeypatch.setattr(dev, "available", lambda folder: available)
    monkeypatch.setattr(bench, "launch", lambda *a, **kw: pytest.fail("launched"))
    folder, status = dev.run(execute=True)
    assert status["status"] == "blocked" and status["completed"] == 0
    assert read(folder / "resources-0.json")["shortages"]
    assert not list(folder.glob("trial-*")) and not (folder / "summary.json").exists()


def test_resources_unknown_cannot_report_ready(inputs, monkeypatch):
    def missing(_):
        raise OSError("private device details")
    monkeypatch.setattr(dev, "available", missing)
    folder, status = dev.run()
    assert status["stage"] == "resources" and status["status"] == "failed"
    assert "private" not in str(status) and not (folder / "summary.json").exists()


@pytest.mark.parametrize("reason", ["pressure", "worker", "receipt", "pointer"])
def test_failures_do_not_retry_or_publish_partial_group(inputs, monkeypatch, reason):
    attempts = []

    def launch(folder, index, pins, *, timeout):
        attempts.append(index)
        if index == 2:
            if reason == "worker":
                raise RuntimeError("sensitive")
            if reason == "receipt":
                (folder / "measure-0.json").write_text("{}", encoding="utf8")
            if reason == "pointer":
                with closing(sqlite3.connect(folder / "trial-0" / "runs.db")) as db:
                    db.execute("DELETE FROM published")
                    db.commit()
        return trial(folder, index, pins, timeout=timeout)

    if reason == "pressure":
        monkeypatch.setattr(dev, "available", lambda folder: (HIGH if len(attempts) < 2 else 0, HIGH, HIGH))
    monkeypatch.setattr(bench, "launch", launch)
    folder, status = dev.run(execute=True)
    assert read(folder / "status.json") == status
    assert status["status"] == ("blocked" if reason == "pressure" else "failed")
    assert status["completed"] == (2 if reason in ("worker", "pressure") else 6)
    assert attempts == list(range(2 if reason == "pressure" else 3 if reason == "worker" else 6))
    assert (folder / "measure-1.json").exists() and not (folder / "summary.json").exists()
    assert "sensitive" not in str(status)


def test_real_scheduler_fixture_slow_trials_and_high_peak_reported(inputs, monkeypatch):
    monkeypatch.setattr(bench, "launch", trial)
    folder, status = dev.run(execute=True)
    assert status["status"] == "complete" and status["completed"] == 6
    report = read(folder / "summary.json")
    assert report["stats"] == dict(first_rows_s=7, median_rows_s=7/300,
                                   slowest_rows_s=7/300, max_peak_rss_bytes=7*1024**3)
    assert len(report["samples"]) == 6
    assert not report["targets"]["rss_ok"] and not report["targets"]["throughput_ok"]
    assert report["samples"][0]["counts"] == dict(input=7, accepted=7, duplicate=0,
                                                   isolated=0, out_of_order=4, late=2)
    assert (folder / "resources-5.json").is_file()


@pytest.mark.parametrize("column", ['"666_0"', "source_row", "late", "out_of_order", "time_step"])
def test_content_tamper_rejected_with_updated_manifest_and_log(inputs, column):
    raw, pins = inputs
    folder = dev.OUTPUT / "development-unit"
    folder.mkdir(parents=True)
    row = trial(folder, 0, pins, timeout=None)
    part = row["parts"]["train"]
    output = folder / "trial-0" / scheduler.RELEASE / pins[TRAIN]
    path = output / "readouts.parquet"
    with connection(folder / "scratch") as db:
        db.execute("CREATE TABLE t AS FROM read_parquet(?)", [str(path)])
        value = f"NOT {column}" if column in ("late", "out_of_order") else f"{column}+1"
        db.execute(f"UPDATE t SET {column}={value} WHERE source_row=4")
        db.execute("COPY t TO ? (FORMAT PARQUET)", [str(path)])
    part["outputs"][path.name] = download.digest(path)
    (output / "batch.json").write_text(json.dumps(part), encoding="utf8")
    with closing(sqlite3.connect(folder / "trial-0" / "runs.db")) as db:
        db.execute("UPDATE runs SET details=? WHERE split='train'", [json.dumps(part)])
        db.commit()
    with pytest.raises(ValueError, match="row"):
        dev.verify(folder, 0, pins, row, {})


def test_locked_fixture_in_fresh_windows_worker(inputs):
    raw, pins = inputs
    folder = dev.OUTPUT / "development-unit"
    folder.mkdir(parents=True)
    # Patch only this disposable child's constants. Keep actual dispatch, job object and storage.
    script = """
import json, sys
from pathlib import Path
from fleet import bench_worker, bench_dev as dev
raw, output, specs = json.loads(sys.argv[1])
dev.RAW, dev.OUTPUT, dev.SPECS = Path(raw), Path(output), specs
dev.read_pins = lambda: {n: v[1] for n, v in specs.items()}
bench_worker.main()
"""
    args = json.dumps([str(raw), str(dev.OUTPUT), dev.SPECS])
    with dev.sources():
        child = subprocess.run([sys.executable, "-B", "-c", script, args], cwd=download.ROOT,
                               text=True, input=json.dumps([str(folder), 0, pins]),
                               stdout=subprocess.PIPE, check=True, timeout=90)
        sample = dev.verify(folder, 0, pins, json.loads(child.stdout), {})
    assert sample["peak_rss_bytes"] > 0 and sample["wall_ns"] > 0
    assert sample["counts"]["input"] == 7


def test_concurrent_group_cannot_launch(inputs, monkeypatch):
    dev.OUTPUT.mkdir(parents=True)
    monkeypatch.setattr(bench, "launch", lambda *a, **kw: pytest.fail("overlapping measurements"))
    with scheduler.exclusive(dev.OUTPUT / "group.lock"):
        folder, status = dev.run(execute=True)
    assert status["status"] == "failed" and status["stage"] == "lock"
    assert status["completed"] == 0 and not (folder / "summary.json").exists()


def test_interrupted_trial_leaves_diagnostic_without_summary(inputs, monkeypatch):
    def stop(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(bench, "launch", stop)
    folder, status = dev.run(execute=True)
    assert status == dict(stage="worker", status="failed", error="KeyboardInterrupt", completed=0)
    assert read(folder / "status.json") == status and not (folder / "summary.json").exists()


def test_failed_status_write_cannot_publish_summary(inputs, monkeypatch):
    save = bench.save

    def fail_last(path, value):
        if path.name == "status.json":
            raise OSError("disk full")
        return save(path, value)

    monkeypatch.setattr(bench, "launch", trial)
    monkeypatch.setattr(bench, "save", fail_last)
    with pytest.raises(OSError):
        dev.run(execute=True)
    assert not list(dev.OUTPUT.rglob("summary.json"))


def test_changed_report_is_not_authoritative(inputs, monkeypatch):
    monkeypatch.setattr(bench, "launch", trial)
    folder, result = dev.run(execute=True)
    summary = folder / "summary.json"
    assert result["status"] == "complete"
    assert dev.published(folder) == read(summary)
    summary.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        dev.published(folder)


def test_row_failure_records_round_and_partition(inputs, monkeypatch):
    monkeypatch.setattr(bench, "launch", trial)
    original = dev.check_rows

    def reject(db, source, snapshot):
        if source.name == VALID:
            raise ValueError("raw row data")
        return original(db, source, snapshot)

    monkeypatch.setattr(dev, "check_rows", reject)
    folder, status = dev.run(execute=True)
    assert status["status"] == "failed" and status["stage"] == "audit"
    assert status["index"] == 0 and status["split"] == "validation"
    assert "raw row data" not in str(status) and not (folder / "summary.json").exists()
