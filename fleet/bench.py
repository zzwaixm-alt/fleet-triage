"""Shared CSV measurement checks and the synthetic-only rehearsal command."""
from __future__ import annotations

import csv
import json
import os
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from time import perf_counter_ns

import duckdb

from . import scheduler
from .download import ROOT, digest
from .ingest import HEADER, SENSORS, connection

FLEET = {"train": (610000, 800), "validation": (620000, 200)}
TIMES = ("1", "32", "20", "19.9999999999", "47", "7", "53", "60")
COUNTS = ("input", "accepted", "duplicate", "isolated", "out_of_order", "late")
OUTPUT = ROOT / "artifacts" / "bench-synthetic"


def generate(raw):
    """Keep setup outside the measured region. Last four rows never change the cutoff."""
    raw.mkdir()
    rng = random.Random(42)
    pins = {}
    for part, (start, size) in FLEET.items():
        source = raw / f"{part}_operational_readouts.csv"
        with source.open("x", newline="", encoding="utf8") as out:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(HEADER)
            for vehicle in range(start, start + size):
                for step in TIMES:
                    values = [rng.randrange(10000) for _ in SENSORS]
                    if vehicle == start and step == "1":
                        first = values.copy()
                    if step == "60":
                        values[vehicle % len(SENSORS)] = ""
                    writer.writerow([vehicle, step, *values])
            writer.writerow([start, 1, *first])
            for value in (1, 2):
                writer.writerow([start, 12, value, *first[1:]])
            writer.writerow([start, 13, "invalid", *first[1:]])
        pins[source.name] = digest(source)
    return pins


def launch(folder, index, pins, *, timeout=180):
    child = subprocess.run([sys.executable, "-B", "-m", "fleet.bench_worker"], cwd=ROOT,
                           input=json.dumps([str(folder), index, pins]), text=True,
                           stdout=subprocess.PIPE, check=True, timeout=timeout)
    return json.loads(child.stdout)


def local(path):
    if path.resolve() != path:
        raise ValueError("Unexpected redirected benchmark path")
    return path


def canonical(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False)


def schema(rows, columns, types):
    actual = [(c[0], str(c[1])) for c in rows.description]
    if actual != list(zip(columns, types, strict=True)):
        raise ValueError("Wrong Parquet schema")


def ordered_rows(db, snapshot):
    rows = db.execute("SELECT * FROM read_parquet(?) ORDER BY source_row",
                      [str(snapshot / "readouts.parquet")])
    columns = ("vehicle_id", "time_step", "source_row", "out_of_order", "late", *SENSORS)
    types = ("BIGINT", "DECIMAL(24,10)", "BIGINT", "BOOLEAN", "BOOLEAN") + ("DOUBLE",)*len(SENSORS)
    schema(rows, columns, types)
    return rows


def check_rows(db, source, snapshot, start, size):
    """Read every published field back against the fixed synthetic input order."""
    rows = ordered_rows(db, snapshot)
    with source.open(newline="", encoding="utf8") as stream:
        original = csv.reader(stream)
        if tuple(next(original)) != HEADER:
            raise ValueError("Wrong CSV header")
        for i in range(size * len(TIMES)):
            vehicle, step, *values = next(original)
            # At t=20 the gap is exactly 12. The next row is just beyond the boundary.
            number = i + 2
            expected = (start + i // 8, Decimal(TIMES[i % 8]), number,
                        i % 8 in (2, 3, 5), i % 8 in (3, 5))
            if ((int(vehicle), Decimal(step)) != expected[:2]
                    or rows.fetchone() != (*expected, *(int(v) if v else None for v in values))):
                raise ValueError(f"Unexpected clean row {number}")
        if rows.fetchone() is not None or sum(1 for _ in original) != 4:
            raise ValueError("Unexpected row count")
    first = 2 + size * len(TIMES)
    errors = db.execute("SELECT * FROM read_parquet(?) ORDER BY source_row",
                        [str(snapshot / "exceptions.parquet")])
    schema(errors, ("source_row", "vehicle_id", "time_step", "reason"),
           ("BIGINT", "BIGINT", "DECIMAL(24,10)", "VARCHAR"))
    if errors.fetchall() != [(first, start, 1, "duplicate"), (first+1, start, 12, "conflict"),
                  (first+2, start, 12, "conflict"), (first+3, start, 13, "bad_value")]:
        raise ValueError("Unexpected exception rows")


def verify(folder, index, pins, row, *, raw=None, inspect=None):
    """Reconcile both published partitions after all timings, without replaying ingestion."""
    trial = local(folder / f"trial-{index}")
    raw = folder / "raw" if raw is None else raw
    if type(row["index"]) is not int or row["index"] != index or row["parts"].keys() != set(scheduler.PARTS):
        raise ValueError("Wrong trial or split")
    with closing(sqlite3.connect(local(trial / "runs.db").as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT count(*) FROM runs").fetchone()[0] != 2:
            raise ValueError("Expected two new runs")
        if db.execute("SELECT count(*) FROM published").fetchone()[0] != 2:
            raise ValueError("Incomplete or extra publication")
        published = db.execute("""
            SELECT p.split,p.version,p.sha,r.details
            FROM published p JOIN runs r ON p.run_id=r.id
            WHERE p.split=r.split AND p.sha=r.sha AND p.version=r.version
              AND r.state='ok' AND r.ended IS NOT NULL ORDER BY p.split
        """).fetchall()
    if [r[0] for r in published] != sorted(scheduler.PARTS):
        raise ValueError("Incomplete publication")
    totals = dict.fromkeys(COUNTS, 0)
    with connection(local(folder / "audit")) as db:
        for split, release, sha, details in published:
            source = local(raw / f"{split}_operational_readouts.csv")
            stats = row["parts"][split]
            if (release != scheduler.RELEASE or sha != pins[source.name] or digest(source) != sha
                    or stats["input_sha256"] != sha or canonical(json.loads(details)) != canonical(stats)):
                raise ValueError("Inconsistent input or run receipt")
            snapshot = local(trial / release / sha)
            outputs = {name: digest(local(snapshot / name))
                       for name in ("readouts.parquet", "exceptions.parquet")}
            manifest = json.loads(local(snapshot / "batch.json").read_bytes())
            if canonical(manifest) != canonical(stats) or stats["outputs"] != outputs:
                raise ValueError("Inconsistent Parquet manifest")
            if inspect is None:
                start, size = FLEET[split]
                expected = (8*size+4, 8*size, 1, 3, 3*size, 2*size, 8*size)
                check_rows(db, source, snapshot, start, size)
            else:
                expected = inspect(db, source, snapshot, outputs)
            for key, value in zip((*COUNTS, "inserted"), expected, strict=True):
                if type(stats[key]) is not int or stats[key] != value:
                    raise ValueError(f"Unexpected count for {key}")
                if key != "inserted":
                    totals[key] += value
    return dict(index=index, wall_ns=row["wall_ns"], peak_rss_bytes=row["peak_rss_bytes"],
                counts=totals)


def summarize(samples):
    if len(samples) != 6:
        raise ValueError("Need one first run and five subsequent trials")
    rates = []
    for i, sample in enumerate(samples):
        counts = sample["counts"]
        if (type(sample["index"]) is not int or sample["index"] != i
                or any(type(sample[k]) is not int or sample[k] <= 0 for k in ("wall_ns", "peak_rss_bytes"))
                or counts != samples[0]["counts"] or set(counts) != set(COUNTS)
                or any(type(v) is not int or v < 0 for v in counts.values())
                or not 0 <= counts["late"] <= counts["out_of_order"] <= counts["accepted"]
                or not counts["accepted"]
                or counts["input"] != counts["accepted"] + counts["duplicate"] + counts["isolated"]):
            raise ValueError("Incomplete or inconsistent measurement")
        rates.append(counts["input"] * 1_000_000_000 / sample["wall_ns"])
    return dict(first_rows_s=rates[0], median_rows_s=statistics.median(rates[1:]),
                slowest_rows_s=min(rates[1:]), max_peak_rss_bytes=max(s["peak_rss_bytes"] for s in samples))


def save(path, value):
    pending = path.with_suffix(".part")
    raw = (json.dumps(value, indent=2, allow_nan=False) + "\n").encode("utf8")
    with pending.open("xb") as stream:
        stream.write(raw)
    pending.rename(path)
    return raw


def run(base=OUTPUT):
    if base.resolve() != base or not base.is_relative_to(ROOT):
        raise ValueError("Expected a fresh project-local destination")
    base.mkdir(exist_ok=True, parents=True)
    folder = Path(tempfile.mkdtemp(prefix="synthetic-", dir=base))
    pins = generate(folder / "raw")
    inputs = folder / "inputs.json"
    receipts = {inputs: save(inputs, pins)}
    start = perf_counter_ns()
    rows = []
    for index in range(6):
        row = launch(folder, index, pins)
        path = folder / f"measure-{index}.json"
        receipts[path] = save(path, row)
        rows.append(row)
    # Use the original worker results, not editable records on disk.
    samples = [verify(folder, i, pins, row) for i, row in enumerate(rows)]
    if any(local(path).read_bytes() != raw for path, raw in receipts.items()):
        raise ValueError("Benchmark receipt changed before publication")
    report = dict(scope="synthetic-only", seed=42, threads=4, pins=pins, samples=samples,
                  stats=summarize(samples), python=sys.version.split()[0], duckdb=duckdb.__version__,
                  cpu=os.environ["PROCESSOR_IDENTIFIER"], orchestration_ns=perf_counter_ns()-start)
    save(folder / "summary.json", report)
    return folder, report


if __name__ == "__main__":
    folder, report = run()
    print(folder.relative_to(ROOT))
    print(json.dumps(report["samples"][0]["counts"]))
    print(json.dumps(report["stats"]))
