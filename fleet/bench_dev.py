"""Preflight the two development readouts. Only --run starts the six measured trials."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from time import perf_counter_ns

import duckdb

from . import bench, ingest, scheduler
from .download import RAW, ROOT, read_pins
from .win_resources import memory, readonly

OUTPUT = ROOT / "artifacts" / "bench-development"
SPECS = {
    "train_operational_readouts.csv": (
        1219209878, "e01cb0bd87dfab4c9dbad215d51d81282fc0d413be96d6f819ea872fb7a3c715", 1122452),
    "validation_operational_readouts.csv": (
        215593159, "1e1597eec866588c2ad95eb923555ad719c64b3697d9140f9cec6809349809af", 196227),
}
MIN_MEMORY = 3_000_000_000 + 512 * 1024**2  # DuckDB buffer limit plus launch margin.
NULLS = frozenset(("", "NA", "NaN", "null"))


def pinned():
    pins = {name: spec[1] for name, spec in SPECS.items()}
    manifest = read_pins()
    if any(manifest.get(name) != sha for name, sha in pins.items()):
        raise ValueError("Unexpected development manifest")
    return pins


@contextmanager
def sources():
    """Lock both inputs through publication. Count physical records in these flat numeric CSVs."""
    selected = {}
    with ExitStack() as locks:
        for name, sha in pinned().items():
            path = bench.local(RAW / name)
            locks.enter_context(readonly(path))
            size, _, count = SPECS[name]
            if path.stat().st_size != size:
                raise ValueError("Unexpected input length")
            ingest.schema(path, ingest.HEADER)
            h = hashlib.sha256()
            lines = 0
            final_lf = False
            with path.open("rb") as stream:
                while block := stream.read(1024**2):
                    h.update(block)
                    lines += block.count(b"\n")
                    final_lf = block.endswith(b"\n")
            if h.hexdigest() != sha or lines - int(final_lf) != count:
                raise ValueError("Unexpected input digest or row count")
            selected[name] = dict(sha256=sha, rows=count, bytes=size)
        yield selected


def worker_source(folder, pins):
    if (bench.local(folder).parent != OUTPUT or not folder.name.startswith("development-")
            or pins != pinned()):
        raise ValueError("Invalid development trial")
    return bench.local(RAW)


def available(folder):
    return (*memory(), shutil.disk_usage(folder).free)


def resources(folder, index):
    # Allow one input volume per remaining trial, two extra for spill and 1 GiB for metadata.
    disk = sum(s[0] for s in SPECS.values()) * (6 - index + 2) + 1024**3
    required = dict(ram=MIN_MEMORY, commit=MIN_MEMORY, disk=disk)
    free = dict(zip(required, available(folder), strict=True))
    return dict(free_bytes=free, required_bytes=required,
                shortages=[k for k in required if free[k] < required[k]])


def check_rows(db, source, snapshot):
    """Frozen v3 readouts are all accepted. Verify values and flags from CSV independently."""
    rows = bench.ordered_rows(db, snapshot)
    high = {}
    count = unordered = late = 0
    with source.open(newline="", encoding="utf-8-sig") as stream:
        original = csv.reader(stream, strict=True)
        if tuple(next(original)) != ingest.HEADER:
            raise ValueError("Unexpected CSV header")
        for number, record in enumerate(original, 2):
            vid, time = int(record[0]), Decimal(record[1])
            previous = high.get(vid, time)
            high[vid] = max(previous, time)
            flags = (time < previous, previous - time > 12)
            values = (None if v in NULLS else float(v) for v in record[2:])
            if rows.fetchone() != (vid, time, number, *flags, *values):
                raise ValueError(f"Unexpected clean row {number}")
            count += 1
            unordered += flags[0]
            late += flags[1]
    if rows.fetchone() is not None or count != SPECS[source.name][2]:
        raise ValueError("Unexpected clean row count")
    errors = db.execute("SELECT * FROM read_parquet(?)", [str(snapshot / "exceptions.parquet")])
    bench.schema(errors, ("source_row", "vehicle_id", "time_step", "reason"),
                 ("BIGINT", "BIGINT", "DECIMAL(24,10)", "VARCHAR"))
    if errors.fetchone() is not None:
        raise ValueError("Unexpected exception row")
    return count, count, 0, 0, unordered, late, count


def verify(folder, index, pins, row, cache, *, location=None):
    def inspect(db, source, snapshot, outputs):
        if location is not None:
            location["split"] = source.name.split("_", 1)[0]
        # Only reuse a full comparison within this group for byte-identical files.
        key = (source.name, pins[source.name], tuple(sorted(outputs.items())))
        if key not in cache:
            cache[key] = check_rows(db, source, snapshot)
        if location is not None:
            location.pop("split")
        return cache[key]

    return bench.verify(folder, index, pins, row, raw=RAW, inspect=inspect)


def published(folder):
    """A status or summary alone is never sufficient after an interrupted write."""
    status = json.loads(bench.local(folder / "status.json").read_bytes())
    if status["status"] != "complete" or status["completed"] != 6:
        raise ValueError("No completed group")
    data = bench.local(folder / "summary.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != status["summary_sha256"]:
        raise ValueError("Development summary changed")
    report = json.loads(data)
    if report["stats"] != bench.summarize(report["samples"]):
        raise ValueError("Inconsistent development statistics")
    return report


def run(*, execute=False):
    if not bench.local(OUTPUT).is_relative_to(ROOT):
        raise ValueError("Expected a project-local destination")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="development-", dir=OUTPUT))
    start = perf_counter_ns()
    context = dict(scope="scania-v3-readouts", execute=execute, threads=4,
                   started_utc=datetime.now(timezone.utc).isoformat(),
                   python=sys.version.split()[0], duckdb=duckdb.__version__,
                   cpu=os.environ["PROCESSOR_IDENTIFIER"])
    receipts = {}

    def record(name, value):
        path = folder / name
        receipts[path] = bench.save(path, value)

    record("run.json", context)
    rows = []
    location = {}
    stage = "lock"
    try:
        with ExitStack() as stack:
            stack.enter_context(scheduler.exclusive(bench.local(OUTPUT / "group.lock")))
            stage = "inputs"
            selected = stack.enter_context(sources())
            record("inputs.json", selected)
            pins = {name: item["sha256"] for name, item in selected.items()}
            for i in range(6):
                stage = "resources"
                probe = resources(folder, i)
                record(f"resources-{i}.json", probe)
                if probe["shortages"]:
                    result = dict(status="blocked", shortages=probe["shortages"])
                    break
                if not execute:
                    result = dict(status="ready")
                    break
                stage = "worker"
                # Never censor a slow sample with the synthetic rehearsal timeout.
                row = bench.launch(folder, i, pins, timeout=None)
                record(f"measure-{i}.json", row)
                rows.append(row)
            else:
                stage = "audit"
                cache = {}
                samples = []
                for index, row in enumerate(rows):
                    location["index"] = index
                    samples.append(verify(folder, index, pins, row, cache, location=location))
                location.clear()
                if any(bench.local(p).read_bytes() != data for p, data in receipts.items()):
                    raise ValueError("Changed benchmark receipt")
                stats = bench.summarize(samples)
                targets = dict(throughput_ok=stats["median_rows_s"] >= 5000,
                               rss_ok=stats["max_peak_rss_bytes"] <= 6 * 1024**3)
                stage = "publish"
                report = dict(**context, inputs=selected, samples=samples, stats=stats,
                              targets=targets, orchestration_ns=perf_counter_ns() - start)
                data = bench.save(folder / "summary.pending", report)
                result = dict(status="complete", summary_sha256=hashlib.sha256(data).hexdigest())
    except (Exception, KeyboardInterrupt) as error:
        result = dict(status="failed", error=type(error).__name__, **location)
    result.update(stage=stage, completed=len(rows))
    bench.save(folder / "status.json", result)
    if result["status"] == "complete":
        (folder / "summary.pending").rename(folder / "summary.json")
    return folder, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    folder, status = run(execute=parser.parse_args().run)
    print(folder.relative_to(ROOT))
    print(json.dumps(status))
    if status["status"] == "complete":
        print(json.dumps(published(folder)["stats"]))
    return 0 if status["status"] in ("complete", "ready") else 1


if __name__ == "__main__":
    sys.exit(main())
