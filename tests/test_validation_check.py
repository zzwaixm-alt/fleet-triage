"""Exercise a tiny isolated publication, never the installed development inputs."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from fleet import ingest, queue, scheduler, validation_check as check
from fleet.audit import SPECS
from fleet.download import digest
from fleet.frozen import fingerprint

LAST = "99999999999999.0000000002"
EARLY = "99999999999999.0000000001"
KEYS = [(22, LAST), (11, "21"), (22, EARLY), (11, "9"), (33, "1"), (11, "8.9999999999")]


def specs(ids):
    return queue.csv_bytes(SPECS, [[i, *[f"s-{i}-{n}" for n in range(8)]] for i in ids])


def readings(keys):
    return queue.csv_bytes(ingest.HEADER, [[v, t, *(["1"] * len(ingest.SENSORS))] for v, t in keys])


def pin(name, data):
    path = check.RAW / name
    path.write_bytes(data)
    check.V3[name] = (len(data), digest(path))


@pytest.fixture
def published(tmp_path, monkeypatch):
    for attr in ("RAW", "LEDGER", "OUTPUT"):
        monkeypatch.setattr(check, attr, tmp_path / attr)
    monkeypatch.setattr(check, "V3", {})
    monkeypatch.setattr(check, "EXPECTED", (3, len(KEYS)))
    monkeypatch.setattr(check, "read_pins", lambda: {k: v[1] for k, v in check.V3.items()})
    check.RAW.mkdir()
    pin(check.SPEC, specs([33, 11, 22]))
    pin(check.READ, readings(KEYS))
    sha = check.V3[check.READ][1]
    snapshot = check.LEDGER / "v2" / sha
    result = ingest.normalize(check.RAW / check.READ, snapshot)
    (check.LEDGER / "writer.lock").write_bytes(b"0")
    with closing(sqlite3.connect(check.LEDGER / "runs.db")) as db, db:
        scheduler.initialize(db)
        db.execute("INSERT INTO runs VALUES (4,'validation','v2',?,'ok','start','end',?)",
                   (sha, json.dumps(result)))
        db.execute("INSERT INTO published VALUES ('validation','v2',?,4)", (sha,))
    return snapshot


def change(sql, *args):
    with closing(sqlite3.connect(check.LEDGER / "runs.db")) as db, db:
        db.execute(sql, args)


def test_exact_cutoffs_no_labels_no_other_raw_files(published, monkeypatch):
    assert set(check.V3) == {"validation_specifications.csv", "validation_operational_readouts.csv"}
    (check.RAW / "validation_labels.csv").write_bytes(b"forbidden")
    before = {p: (digest(p), p.stat().st_mtime_ns) for p in check.LEDGER.rglob("*") if p.is_file()}
    original = Path.open

    def guard(path, *args, **kwargs):
        if check.RAW in path.parents:
            assert path.name in check.V3
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    folder, result = check.run()
    assert json.loads((folder / "summary.json").read_bytes()) == result
    assert result["roster_sha256"] == fingerprint([11, 22, 33])
    assert result["cutoffs_sha256"] == fingerprint([
        [11, "21.0000000000", 3, 3, 3], [22, LAST, 2, 2, 4], [33, "1.0000000000", 6, 1, 2]])
    assert result["publication"]["run_id"] == 4
    assert result["counts"] == dict(vehicles=3, rows=6, singletons=1, min_history=1,
                                    max_history=3, history_references=6, out_of_order=3, late=1)
    assert before == {p: (digest(p), p.stat().st_mtime_ns)
                      for p in check.LEDGER.rglob("*") if p.is_file()}
    details = json.loads((published / "batch.json").read_bytes())
    change("UPDATE runs SET details=?", json.dumps(dict(details, inserted=0)))
    second, replay = check.run()
    assert folder != second and replay["cutoffs_sha256"] == result["cutoffs_sha256"]
    assert replay["publication"]["inserted"] == 0


def reject(stage):
    with pytest.raises((ValueError, OSError)):
        check.run()
    folder, = check.OUTPUT.iterdir()
    fail = json.loads((folder / "failure.json").read_bytes())
    assert set(fail) == {"stage", "error"} and fail["stage"] == stage
    assert not (folder / "summary.json").exists()


@pytest.mark.parametrize("case", ["extra", "missing", "hash", "size", "manifest", "unsafe"])
def test_inputs_closed(published, case, monkeypatch):
    if case == "extra":
        check.V3["validation_labels.csv"] = check.V3[check.SPEC]
    elif case == "missing":
        del check.V3[check.SPEC]
    elif case == "hash":
        p = check.RAW / check.READ
        p.write_bytes(p.read_bytes().replace(b"22,", b"33,"))
    elif case == "size":
        (check.RAW / check.SPEC).write_bytes(b"")
    elif case == "manifest":
        monkeypatch.setattr(check, "read_pins", lambda: {})
    else:
        monkeypatch.setattr(check, "RAW", check.RAW / ".." / "RAW")
    reject("inputs")


@pytest.mark.parametrize("rows", [specs([11, 11, 33]), specs([11, 22]), specs([11, 22, "033"]),
                                  specs([11, 22, 33]).replace(b"s-33-0", b" "),
                                  specs([11, 22, 33]).replace(b"Spec_0", b"other")])
def test_bad_roster(published, rows):
    pin(check.SPEC, rows)
    reject("roster")


@pytest.mark.parametrize("sql", [
    "DELETE FROM published", "UPDATE published SET version='v1'", "UPDATE runs SET ended=NULL",
    "UPDATE published SET run_id=10", "UPDATE runs SET split='train'", "UPDATE runs SET state='failed'",
    "UPDATE published SET sha='wrong'", "UPDATE runs SET sha='wrong'", "UPDATE runs SET version='v1'",
    "UPDATE runs SET details=json_set(details, '$.inserted', 1)",
    "UPDATE runs SET details=json_set(details, '$.accepted', 5)",
])
def test_pointer_and_receipt(published, sql):
    change(sql)
    reject("publication")


@pytest.mark.parametrize("name", ["runs.db-wal", "runs.db-journal", "runs.db-shm"])
def test_dirty_ledger(published, name):
    (check.LEDGER / name).write_bytes(b"pending")
    reject("publication")


def test_active_writer(published):
    with scheduler.exclusive(check.LEDGER / "writer.lock"):
        reject("publication")


@pytest.mark.parametrize("name", ["readouts.parquet", "exceptions.parquet", "batch.json"])
def test_output_changed(published, name):
    (published / name).write_bytes(b"{}")
    reject("publication")


@pytest.mark.parametrize("patch", [{"late": False}, {"inserted": 0}, {"out_of_order": 2},
                                    {"extra": 1}, {"isolated": False}])
def test_mirrored_inconsistent_counts(published, patch):
    manifest = published / "batch.json"
    raw = json.dumps(json.loads(manifest.read_bytes()) | patch)
    manifest.write_text(raw, encoding="utf8")
    change("UPDATE runs SET details=?", raw)
    reject("keys")


@pytest.mark.parametrize("expr", [
    "* REPLACE (false AS late)", "* REPLACE (false AS out_of_order)",
    "* REPLACE (source_row+1 AS source_row)", "* REPLACE (vehicle_id+1 AS vehicle_id)",
    "* REPLACE (cast(time_step-0.0000000001 AS DECIMAL(24,10)) AS time_step)",
    "* EXCLUDE (\"171_0\")",
])
def test_rehashed_parquet_mismatch(published, tmp_path, expr):
    output = published / "readouts.parquet"
    modified = tmp_path / "changed.parquet"
    with ingest.connection(tmp_path / "scratch") as db:
        db.execute(f"CREATE TEMP TABLE changed AS SELECT {expr} FROM read_parquet(?)", [str(output)])
        db.execute("COPY changed TO ? (FORMAT PARQUET)", [str(modified)])
    modified.replace(output)
    manifest = published / "batch.json"
    stats = json.loads(manifest.read_bytes())
    stats["outputs"][output.name] = digest(output)
    raw = json.dumps(stats)
    manifest.write_text(raw, encoding="utf8")
    change("UPDATE runs SET details=?", raw)
    reject("keys")


def test_different_roster_same_size(published):
    pin(check.SPEC, specs([11, 33, 44]))
    reject("keys")


@pytest.mark.parametrize("key", [(11, "21.0"), (11, "3.00000000001"), ("011", "2"), (11, "NaN")])
def test_invalid_or_repeated_key(published, key):
    pin(check.READ, readings(KEYS[:-1] + [key]))
    with pytest.raises(ValueError, match="key"):
        list(check.events(check.RAW / check.READ, {11, 22, 33}))


def test_unwritable_summary(published, monkeypatch):
    original = check.bench.save

    def fail(path, value):
        if path.name == "summary.json":
            raise OSError("sensitive detail")
        return original(path, value)

    monkeypatch.setattr(check.bench, "save", fail)
    reject("save")
    assert "sensitive" not in next(check.OUTPUT.glob("*/failure.json")).read_text()


@pytest.mark.parametrize("query", [
    "SELECT * EXCLUDE (reason) FROM read_parquet(?)",
    "SELECT 2::BIGINT source_row, 11::BIGINT vehicle_id, 21::DECIMAL(24,10) time_step, "
    "'bad_time' reason FROM read_parquet(?) RIGHT JOIN (SELECT 1) x ON false",
])
def test_rehashed_exceptions_not_empty_or_wrong_schema(published, tmp_path, query):
    output = published / "exceptions.parquet"
    modified = tmp_path / "errors.parquet"
    with ingest.connection(tmp_path / "scratch") as db:
        db.execute("CREATE TEMP TABLE altered AS " + query, [str(output)])
        db.execute("COPY altered TO ? (FORMAT PARQUET)", [str(modified)])
    modified.replace(output)
    manifest = published / "batch.json"
    stats = json.loads(manifest.read_bytes())
    stats["outputs"][output.name] = digest(output)
    raw = json.dumps(stats)
    manifest.write_text(raw, encoding="utf8")
    change("UPDATE runs SET details=?", raw)
    reject("keys")


@pytest.mark.parametrize("target", ["details", "batch"])
def test_ambiguous_receipts(published, target):
    manifest = published / "batch.json"
    raw = '{"accepted":999,' + manifest.read_text(encoding="utf8")[1:]
    if target == "details":
        change("UPDATE runs SET details=?", raw)
    else:
        manifest.write_text(raw, encoding="utf8")
    reject("publication")


def test_empty_history_and_short_readout_fail(published):
    with ingest.connection(published / "scratch") as db:
        with pytest.raises(ValueError, match="Incomplete roster"):
            check.verify(db, published, json.loads((published / "batch.json").read_bytes()),
                         {11: 2, 22: 3, 33: 4, 44: 5})
        (check.RAW / check.READ).write_bytes(readings(KEYS[:-1]))
        with pytest.raises(ValueError, match="Incomplete roster"):
            check.verify(db, published, json.loads((published / "batch.json").read_bytes()),
                         {11: 2, 22: 3, 33: 4})
