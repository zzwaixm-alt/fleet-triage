"""Compare every validation sensor cell and last-five source reference without model or labels."""
from __future__ import annotations

import heapq
import json
import math
import re
import sqlite3
import struct
import tempfile
from contextlib import ExitStack, closing
from decimal import Decimal
from pathlib import Path

import duckdb

from . import bench, validation_check as keys
from .download import ROOT, digest
from .ingest import HEADER, SENSORS

OUTPUT = ROOT / "artifacts" / "validation-sensors"
REFERENCE = ROOT / "reports" / "validation_check.json"
REFERENCE_SHA = "376a271cbed530cf6c5a1a443fcea24f21995ace906c25a2992da3b86447be3c"
NULLS = frozenset(("", "NA", "NaN", "null"))
NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
VECTOR = struct.Struct(f"<{len(SENSORS)}d")
WIDTH = 7


def number(text):
    """Only declared null strings can become the internal missing sentinel."""
    if text in NULLS:
        return math.nan
    if not NUMERIC.fullmatch(text) or not math.isfinite(value := float(text)):
        raise ValueError("Invalid numeric sensor")
    return value


def reference(stack):
    path = keys.locked(stack, REFERENCE)
    if digest(path) != REFERENCE_SHA:
        raise ValueError("Unrecognized key audit")
    result = json.loads(path.read_bytes(), object_pairs_hook=keys.unique)
    if (result["scope"] != "scania-v3-validation-keys"
            or result["inputs"] != {k: v[1] for k, v in keys.V3.items()}):
        raise ValueError("Different validation inputs")
    return result


def stage(raw, specs):
    """Disk index by original row and unique fixed-width event key. Never round through float."""
    raw.execute("PRAGMA cache_size=-1024")
    raw.execute("PRAGMA temp_store=MEMORY")
    raw.execute("""CREATE TABLE samples (
        source INTEGER PRIMARY KEY, vehicle INTEGER, stamp TEXT, unordered INTEGER, late INTEGER,
        missing INTEGER, sensors BLOB, UNIQUE(vehicle, stamp)
    )""")
    high = {}
    sizes = dict.fromkeys(specs, 0)
    unordered = late = missing = 0
    with raw:
        for n, vid, row in keys.records(keys.RAW / keys.READ, HEADER):
            if vid not in sizes or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", row[1]):
                raise ValueError("Invalid vehicle or timestamp")
            time = Decimal(row[1])
            previous = high.get(vid, time)
            out, delayed = time < previous, previous - time > 12
            high[vid] = max(previous, time)
            vector = [number(s) for s in row[2:]]
            gaps = sum(map(math.isnan, vector))
            try:
                raw.execute("INSERT INTO samples VALUES (?,?,?,?,?,?,?)",
                            (n, vid, format(time, "025.10f"), out, delayed, gaps, VECTOR.pack(*vector)))
            except sqlite3.IntegrityError as err:
                raise ValueError("Repeated observation key") from err
            missing += gaps
            unordered += out
            late += delayed
            sizes[vid] += 1
    if not all(sizes.values()) or sum(sizes.values()) != keys.EXPECTED[1]:
        raise ValueError("Missing vehicle or wrong row count")
    counts = dict(vehicles=len(specs), rows=sum(sizes.values()), min_history=min(sizes.values()),
                  max_history=max(sizes.values()), singletons=sum(n == 1 for n in sizes.values()),
                  history_references=sum(min(n, 5) for n in sizes.values()), out_of_order=unordered, late=late)
    return sizes, counts, missing


def complete(rows, count):
    """Every projection must cover the original record numbers exactly once, in any order."""
    seen = bytearray(count)
    for row in rows:
        n = row[0]
        if type(n) is not int or not 2 <= n < count + 2 or seen[n - 2]:
            raise ValueError("Invalid or repeated source row")
        seen[n - 2] = 1
        yield row
    if 0 in seen:
        raise ValueError("Incomplete Parquet projection")


def windows(db, raw, snapshot, specs, sizes, counts, ref, manifest):
    """Compare a Parquet heap with the independent time index built from CSV."""
    expected = dict(input=counts["rows"], accepted=counts["rows"], inserted=counts["rows"],
                    duplicate=0, isolated=0, late=counts["late"], out_of_order=counts["out_of_order"],
                    input_sha256=keys.V3[keys.READ][1], outputs=manifest["outputs"])
    if (bench.canonical(counts) != bench.canonical(ref["counts"])
            or bench.canonical(manifest) != bench.canonical(expected)
            or keys.fingerprint(sorted(specs)) != ref["roster_sha256"]):
        raise ValueError("Source totals or roster differ")
    errors = db.execute("SELECT * FROM read_parquet(?)", [str(snapshot / "exceptions.parquet")])
    bench.schema(errors, ("source_row", "vehicle_id", "time_step", "reason"),
                 ("BIGINT", "BIGINT", "DECIMAL(24,10)", "VARCHAR"))
    if errors.fetchone() is not None:
        raise ValueError("Unexpected rejected rows")
    parquet = [str(snapshot / "readouts.parquet")]
    schema = db.execute("SELECT * FROM read_parquet(?) LIMIT 0", parquet)
    bench.schema(schema, ("vehicle_id", "time_step", "source_row", "out_of_order", "late", *SENSORS),
                 ("BIGINT", "DECIMAL(24,10)", "BIGINT", "BOOLEAN", "BOOLEAN") + ("DOUBLE",)*len(SENSORS))
    rows = db.execute("""
        SELECT source_row, vehicle_id, time_step, out_of_order, late FROM read_parquet(?)
    """, parquet)
    heaps = {v: [] for v in specs}
    lookup = raw.cursor()
    for n, vid, t, out, late in complete(iter(rows.fetchone, None), counts["rows"]):
        key = lookup.execute("SELECT vehicle, stamp, unordered, late FROM samples WHERE source=?", (n,))
        if t is None or key.fetchone() != (vid, format(t, "025.10f"), out, late):
            raise ValueError("Source mapping differs")
        heap = heaps[vid]
        heapq.heappush(heap, (t, n))
        if len(heap) > 5:
            heapq.heappop(heap)
    cutoffs, references = [], []
    window_missing = latest_missing = 0
    for v in sorted(specs):
        original = raw.execute("""
            SELECT source, missing FROM samples WHERE vehicle=? ORDER BY stamp DESC LIMIT 5
        """, (v,)).fetchall()
        ranked = sorted(heaps[v], reverse=True)
        numbers = [n for _, n in ranked]
        if numbers != [n for n, _ in original]:
            raise ValueError("Recent source references differ")
        references.append([v, numbers])
        cutoffs.append([v, format(ranked[0][0], ".10f"), numbers[0], sizes[v], specs[v]])
        window_missing += sum(gaps for _, gaps in original)
        latest_missing += original[0][1]
    if keys.fingerprint(cutoffs) != ref["cutoffs_sha256"]:
        raise ValueError("Cutoffs differ from verified input")
    return keys.fingerprint(references), window_missing, latest_missing


def compare(db, raw, snapshot, count):
    lookup = raw.cursor()
    for start in range(0, len(SENSORS), WIDTH):
        names = SENSORS[start:start + WIDTH]
        columns = ", ".join(f'"{s}"' for s in names)
        block = struct.Struct(f"<{len(names)}d")
        rows = db.execute(f"SELECT source_row, {columns} FROM read_parquet(?)",
                          [str(snapshot / "readouts.parquet")])
        for row in complete(iter(rows.fetchone, None), count):
            blob, = lookup.execute("SELECT sensors FROM samples WHERE source=?", (row[0],)).fetchone()
            expected = block.unpack_from(blob, start * 8)
            for a, b in zip(expected, row[1:], strict=True):
                if (b is None and not math.isnan(a)) or (b is not None and a != b):
                    raise ValueError("Source sensor or missing value differs")


def run():
    keys.local(OUTPUT).mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="check-", dir=OUTPUT))
    step = "inputs"
    try:
        with ExitStack() as stack:
            keys.inputs(stack)
            specs = keys.roster()
            step = "reference"
            ref = reference(stack)
            step = "publication"
            snapshot, manifest, identity = keys.publication(stack)
            step = "csv"
            with tempfile.TemporaryDirectory(dir=folder) as temp, closing(
                sqlite3.connect(keys.local(Path(temp) / "source.db"))
            ) as raw:
                sizes, counts, missing = stage(raw, specs)
                # Keep a single snapshot instead of reacquiring a file lock for each source row.
                raw.execute("PRAGMA query_only=ON")
                raw.execute("BEGIN")
                step = "keys"
                with duckdb.connect(config={
                    "threads": 1, "memory_limit": "12MB", "temp_directory": str(Path(temp) / "scratch"),
                    "autoinstall_known_extensions": False, "autoload_known_extensions": False,
                }) as db:
                    windows_sha, gaps, latest = windows(db, raw, snapshot, specs, sizes, counts, ref, manifest)
                    step = "values"
                    compare(db, raw, snapshot, counts["rows"])
            total = counts["rows"] * len(SENSORS)
            cells = dict(columns=len(SENSORS), total=total, finite=total - missing, missing=missing,
                         window=counts["history_references"] * len(SENSORS),
                         window_missing=gaps, latest_missing=latest)
            result = dict(scope="scania-v3-validation-sensors", key_audit_sha256=REFERENCE_SHA,
                          publication=identity, counts=counts, cells=cells, windows_sha256=windows_sha)
            step = "save"
            bench.save(folder / "summary.json", result)
    except Exception as err:
        bench.save(folder / "failure.json", dict(stage=step, error=type(err).__name__))
        raise
    return folder, result


def main():
    try:
        folder, result = run()
    except Exception as err:
        raise SystemExit(f"Validation sensor check failed ({type(err).__name__})") from None
    print(folder.relative_to(ROOT))
    print(json.dumps(result["cells"]))


if __name__ == "__main__":
    main()
