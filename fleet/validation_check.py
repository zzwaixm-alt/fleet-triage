"""Read-only, label-free check of the pinned v3 validation keys and their v2 publication."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import tempfile
from contextlib import ExitStack, closing
from decimal import Decimal
from pathlib import Path

import duckdb

from . import audit, bench, ingest, scheduler
from .download import RAW, ROOT, digest, read_pins
from .win_resources import readonly

LEDGER = ROOT / "artifacts" / "ingest"
OUTPUT = ROOT / "artifacts" / "validation-check"
SPEC = "validation_specifications.csv"
READ = "validation_operational_readouts.csv"
V3 = {
    SPEC: (231765, "a31e832846538dd7a1829108b69420d9377dcd05d6446d8ac1270a974fc58ae2"),
    READ: (215593159, "1e1597eec866588c2ad95eb923555ad719c64b3697d9140f9cec6809349809af"),
}
EXPECTED = audit.EXPECTED["validation"]


def local(path):
    if not bench.local(path).is_relative_to(ROOT):
        raise ValueError("Expected a project-local path")
    return path


def locked(stack, path):
    return stack.enter_context(readonly(local(path)))


def inputs(stack):
    local(ROOT / "docs" / "scania-v3.json")
    pins = read_pins()
    if set(V3) != {SPEC, READ} or any(pins.get(k) != v[1] for k, v in V3.items()):
        raise ValueError("Unexpected v3 source manifest")
    for name in (SPEC, READ):
        size, sha = V3[name]
        path = locked(stack, RAW / name)
        if path.stat().st_size != size or digest(path) != sha:
            raise ValueError("Invalid source size or digest")


def records(path, header):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if tuple(next(reader, [])) != header:
            raise ValueError("Unexpected CSV schema")
        for number, row in enumerate(reader, 2):
            if (len(row) != len(header) or not re.fullmatch(ingest.ID_PATTERN, row[0])
                    or int(row[0]) >= 2**63):
                raise ValueError("Invalid key or row width")
            yield number, int(row[0]), row


def roster():
    rows = {}
    for number, vid, row in records(RAW / SPEC, audit.SPECS):
        if vid in rows or not all(v.strip() for v in row[1:]):
            raise ValueError("Invalid specification")
        rows[vid] = number
    if len(rows) != EXPECTED[0]:
        raise ValueError("Incorrect roster size")
    return rows


def unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Ambiguous receipt")
    return values


def publication(stack):
    """Hold the scheduler's existing writer gate without creating files or recovering SQLite."""
    locked(stack, LEDGER / "writer.lock")
    ledger = locked(stack, LEDGER / "runs.db")
    if any(local(LEDGER / f"runs.db-{suffix}").exists() for suffix in ("wal", "shm", "journal")):
        raise ValueError("Unsettled ledger")
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        found = db.execute("""
            SELECT p.run_id, p.version, p.sha, r.split, r.version, r.sha, r.state, r.ended, r.details
            FROM published p LEFT JOIN runs r ON r.id=p.run_id WHERE p.split='validation'
        """).fetchall()
    sha = V3[READ][1]
    if len(found) != 1 or scheduler.RELEASE != "v2":
        raise ValueError("Missing or ambiguous validation publication")
    run_id, version, source, split, release, batch, state, ended, raw = found[0]
    if (type(run_id) is not int or run_id < 1 or not ended
            or (version, source, split, release, batch, state) != ("v2", sha, "validation", "v2", sha, "ok")):
        raise ValueError("Inconsistent published validation run")
    snapshot = LEDGER / version / sha
    path = locked(stack, snapshot / "batch.json")
    manifest = json.loads(path.read_bytes(), object_pairs_hook=unique)
    details = json.loads(raw, object_pairs_hook=unique)
    outputs = {name: digest(locked(stack, snapshot / name))
               for name in ("readouts.parquet", "exceptions.parquet")}
    inserted = details.get("inserted")
    # A replay may publish a successful run with zero new rows. The original manifest stays intact.
    if (manifest.get("input_sha256") != sha or manifest.get("outputs") != outputs
            or type(inserted) is not int or inserted not in (0, EXPECTED[1])
            or bench.canonical(details) != bench.canonical(dict(manifest, inserted=inserted))):
        raise ValueError("Batch receipt does not match the publication")
    identity = dict(version=version, run_id=run_id, inserted=inserted,
                    batch_sha256=digest(path), outputs=outputs)
    return snapshot, manifest, identity


def events(path, vehicles):
    """Use event time for the cutoff and arrival order for the two watermark flags."""
    seen = {vid: set() for vid in vehicles}
    highest = {}
    for number, vid, row in records(path, ingest.HEADER):
        if vid not in seen or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", row[1]):
            raise ValueError("Unknown vehicle or invalid time key")
        t = Decimal(row[1])
        if t in seen[vid]:
            raise ValueError("Repeated business key")
        seen[vid].add(t)
        previous = highest.get(vid, t)
        highest[vid] = max(previous, t)
        yield vid, t, number, t < previous, previous - t > 12


def fingerprint(values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def verify(db, snapshot, manifest, specs):
    errors = db.execute("SELECT * FROM read_parquet(?)", [str(snapshot / "exceptions.parquet")])
    bench.schema(errors, ("source_row", "vehicle_id", "time_step", "reason"),
                 ("BIGINT", "BIGINT", "DECIMAL(24,10)", "VARCHAR"))
    if errors.fetchone() is not None:
        raise ValueError("Unexpected rejected rows")
    parquet = [str(snapshot / "readouts.parquet")]
    schema = db.execute("SELECT * FROM read_parquet(?) LIMIT 0", parquet)
    bench.schema(schema, ("vehicle_id", "time_step", "source_row", "out_of_order", "late", *ingest.SENSORS),
                 ("BIGINT", "DECIMAL(24,10)", "BIGINT", "BOOLEAN", "BOOLEAN") + ("DOUBLE",)*len(ingest.SENSORS))
    rows = db.execute("""
        SELECT vehicle_id, time_step, source_row, out_of_order, late
        FROM read_parquet(?) ORDER BY source_row
    """, parquet)
    latest = {}
    sizes = dict.fromkeys(specs, 0)
    total = unordered = late = 0
    for event in events(RAW / READ, specs):
        if rows.fetchone() != event:
            raise ValueError("Published key or watermark flag differs from CSV")
        vid, time, number, out, delayed = event
        if vid not in latest or time > latest[vid][0]:
            latest[vid] = (time, number)
        sizes[vid] += 1
        total += 1
        unordered += out
        late += delayed
    if rows.fetchone() is not None or latest.keys() != specs.keys() or total != EXPECTED[1]:
        raise ValueError("Incomplete roster or row count")
    expected = dict(input=total, accepted=total, inserted=total, out_of_order=unordered, late=late,
                    duplicate=0, isolated=0, input_sha256=V3[READ][1], outputs=manifest["outputs"])
    if bench.canonical(expected) != bench.canonical(manifest):
        raise ValueError("Batch totals do not match source")
    counts = dict(vehicles=len(specs), rows=total, singletons=sum(n == 1 for n in sizes.values()),
                  min_history=min(sizes.values()), max_history=max(sizes.values()),
                  history_references=sum(min(5, n) for n in sizes.values()), out_of_order=unordered, late=late)
    ids = sorted(specs)
    cutoffs = [[v, format(latest[v][0], ".10f"), latest[v][1], sizes[v], specs[v]] for v in ids]
    return dict(counts=counts, roster_sha256=fingerprint(ids), cutoffs_sha256=fingerprint(cutoffs))


def run():
    local(OUTPUT).mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="check-", dir=OUTPUT))
    stage = "inputs"
    try:
        with ExitStack() as stack:
            inputs(stack)
            stage = "roster"
            specs = roster()
            stage = "publication"
            snapshot, manifest, identity = publication(stack)
            stage = "keys"
            with duckdb.connect(config={
                "threads": 1, "memory_limit": "64MB", "temp_directory": str(local(folder / "scratch")),
                "autoinstall_known_extensions": False, "autoload_known_extensions": False,
            }) as db:
                metrics = verify(db, snapshot, manifest, specs)
            result = dict(scope="scania-v3-validation-keys", inputs={k: v[1] for k, v in V3.items()},
                          publication=identity, **metrics)
            stage = "save"
            bench.save(folder / "summary.json", result)
    except Exception as err:
        bench.save(folder / "failure.json", dict(stage=stage, error=type(err).__name__))
        raise
    return folder, result


def main():
    try:
        folder, result = run()
    except Exception as err:
        raise SystemExit(f"Validation preflight failed ({type(err).__name__})") from None
    print(folder.relative_to(ROOT))
    print(json.dumps(result["counts"]))


if __name__ == "__main__":
    main()
