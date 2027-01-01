"""Verify a complete label-free partition before scoring. CLI uses synthetic inputs only."""
from __future__ import annotations

import csv
import hashlib
import heapq
import io
import math
import json
import random
import re
import uuid
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import bench, frozen, queue
from .audit import SPECS
from .download import ROOT, digest
from .ingest import HEADER, ID_PATTERN, SENSORS, connection
from .win_resources import readonly

OUTPUT = ROOT / "artifacts" / "alignment"
NULLS = {"", "NA", "NaN", "null"}


def _rows(path, header):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if tuple(next(reader, [])) != header:
            raise ValueError("Unexpected CSV header")
        for number, row in enumerate(reader, 2):
            if len(row) != len(header) or not re.fullmatch(ID_PATTERN, row[0]):
                raise ValueError("Invalid CSV row")
            yield number, int(row[0]), row[1:]


def _specs(folder, vehicles):
    specs = {}
    for number, vid, fields in _rows(folder / "specs.csv", SPECS):
        if vid in specs or any(not v.strip() for v in fields):
            raise ValueError("Duplicate or empty specification")
        specs[vid] = (number, fields)
    if sorted(specs) != vehicles:
        raise ValueError("Specs do not match independent roster")
    return specs


def _reference(db, folder, vehicles, manifest):
    """Compare all source rows. Keep only the five newest sensor vectors per vehicle."""
    recent = {v: [] for v in vehicles}
    times = {v: set() for v in vehicles}
    high = {}
    count = unordered = late = 0
    parquet = bench.ordered_rows(db, folder)
    for number, vid, fields in _rows(folder / "readouts.csv", HEADER):
        if vid not in recent or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", fields[0]):
            raise ValueError("Unknown vehicle or invalid time in row")
        t = Decimal(fields[0])
        if t in times[vid]:
            raise ValueError("Repeated business key in clean partition")
        times[vid].add(t)
        previous = high.get(vid, t)
        flags = (t < previous, previous - t > 12)
        high[vid] = max(t, previous)
        values = [None if s in NULLS else float(s) for s in fields[1:]]
        if parquet.fetchone() != (vid, t, number, *flags, *values):
            raise ValueError(f"Inconsistent Parquet row {number}")
        if any(v is not None and not math.isfinite(v) for v in values):
            raise ValueError("Non-finite observation")
        vector = np.asarray(values, dtype=float)
        heap = recent[vid]
        heapq.heappush(heap, (t, number, vector))
        if len(heap) > 5:
            heapq.heappop(heap)
        count += 1
        unordered += flags[0]
        late += flags[1]
    if parquet.fetchone() is not None or sorted(high) != vehicles:
        raise ValueError("Missing vehicles or unexpected rows")
    errors = db.execute("SELECT * FROM read_parquet(?)", [str(folder / "exceptions.parquet")])
    bench.schema(errors, ("source_row", "vehicle_id", "time_step", "reason"),
                 ("BIGINT", "BIGINT", "DECIMAL(24,10)", "VARCHAR"))
    if errors.fetchone() is not None:
        raise ValueError("Unexpected rejected row in clean partition")
    expected = dict(input=count, accepted=count, inserted=count, duplicate=0, isolated=0,
                    out_of_order=unordered, late=late)
    if any(type(manifest.get(k)) is not int or manifest[k] != n for k, n in expected.items()):
        raise ValueError("Batch totals do not match source")
    return {v: (len(times[v]), sorted(recent[v], reverse=True)) for v in vehicles}


def _check_vehicle(i, vid, spec, history, batch, evidence):
    spec_row, fields = spec
    count, window = history
    cutoff, _, latest = window[0]
    missing = np.isnan(latest)
    expected = dict(vehicle_id=vid, cutoff=format(cutoff, ".10f"), history_size=count,
                    readout_rows=[item[1] for item in window], spec_row=spec_row,
                    missing_sensors=[SENSORS[j] for j in np.flatnonzero(missing)])
    if (frozen.encode(evidence) != frozen.encode(expected)
            or batch["cutoff"][i] != expected["cutoff"] or batch["specs"][i].tolist() != fields
            or not np.array_equal(batch["latest"][i], latest, equal_nan=True)
            or not np.array_equal(batch["missing"][i], missing)):
        raise ValueError(f"Wrong source mapping at feature row {i}")
    gap = float(cutoff - window[1][0]) if count > 1 else np.nan
    _, actual_count, actual_gap = batch["clock"][i]  # frozen.validate checks age against cutoff
    if actual_count != count or not np.isclose(actual_gap, gap, rtol=1e-15, atol=0, equal_nan=True):
        raise ValueError("Incorrect history length or exact interval")
    delta = latest - window[1][2] if count > 1 else np.full_like(latest, np.nan)
    last_five = np.stack([row[2] for row in window])
    valid = np.sum(~np.isnan(last_five), axis=0)
    mean = np.nansum(last_five, axis=0) / np.where(valid, valid, np.nan)
    for key, values in (("delta", delta), ("rate", delta/gap), ("mean5", mean)):
        if not np.allclose(batch[key][i], values, rtol=1e-8, atol=1e-10, equal_nan=True):
            raise ValueError(f"Incorrect {key} at feature row {i}")


def prepare(folder, roster, pins):
    """Require independently known input digests and roster. No rejected or duplicate keys."""
    ids = list(roster)
    if (not ids or any(type(v) is not int or v < 0 for v in ids) or len(ids) != len(set(ids))
            or set(pins) != set(queue.INPUTS) or not bench.local(folder).is_relative_to(ROOT)):
        raise ValueError("Invalid roster, pinned inputs or destination")
    vehicles = sorted(ids)
    with ExitStack() as stack:
        for name in queue.FILES:
            stack.enter_context(readonly(bench.local(folder / name)))
        files = queue.fingerprints(folder)
        manifest = json.loads((folder / "batch.json").read_bytes())
        if (any(files[k] != pins[k] for k in queue.INPUTS)
                or manifest.get("input_sha256") != pins["readouts.csv"]
                or manifest.get("outputs") != {k: files[k] for k in queue.FILES if k.endswith(".parquet")}):
            raise ValueError("Unexpected input or publication digest")
        specs = _specs(folder, vehicles)
        with connection(bench.local(folder / "scratch")) as db:
            reference = _reference(db, folder, vehicles, manifest)
        batch, trace, layout = queue.prepare(folder)
        frozen.validate(batch, layout)
        if len(trace) != len(vehicles) or len(batch["clock"]) != len(vehicles):
            raise ValueError("Incomplete feature rows")
        for i, vid in enumerate(vehicles):
            _check_vehicle(i, vid, specs[vid], reference[vid], batch, trace[i])
        return batch, trace, layout


def fixture(vehicles, seed):
    """The same logical observations in different orders, with occasional sensor gaps."""
    rng = random.Random(seed)
    events = [(i, j) for i in range(len(vehicles)) for j in range(1 + i % 7)]
    specs = [[v, *(f"SIM-{v}-{j}" for j in range(8))] for v in vehicles]
    rng.shuffle(events)
    rng.shuffle(specs)

    def rows():
        for i, j in events:
            t = str(1 + i % 200 + j*7)
            if i == 1:
                t = f"99999999999999.000000000{j+1}"
            yield [vehicles[i], t, *("" if (i+j+k) % 71 == 0 else (i+1)*3 + j*(k+1)
                                     for k in range(len(SENSORS)))]

    return {"readouts.csv": queue.csv_bytes(HEADER, rows()), "specs.csv": queue.csv_bytes(SPECS, specs)}


def feature_digest(vehicles, batch):
    """Bind ordered vehicle IDs, strings, numeric values and missing masks, not file offsets."""
    hashes = {"vehicles": frozen.fingerprint(vehicles)}
    for key, values in batch.items():
        if key in ("cutoff", "specs"):
            hashes[key] = frozen.fingerprint(values.tolist())
        else:
            hashes[key] = [frozen.array_hash(np.nan_to_num(values)), frozen.array_hash(np.isnan(values))]
    return frozen.fingerprint(hashes)


def _records_hash(raw):
    """Hash every parsed row, retaining multiplicity but ignoring arrival order."""
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    return frozen.fingerprint([next(reader), sorted(frozen.fingerprint(row) for row in reader)])


def _order(dest, vehicles, seed, locks):
    inputs = fixture(vehicles, seed)
    pins = {k: hashlib.sha256(v).hexdigest() for k, v in inputs.items()}
    records = {k: _records_hash(v) for k, v in inputs.items()}
    stats = queue.stage(dest, inputs)
    for name in queue.FILES:
        locks.enter_context(readonly(bench.local(dest / name)))
    if frozen.encode(json.loads((dest / "batch.json").read_bytes())) != frozen.encode(stats):
        raise ValueError("Stage result differs from manifest")
    batch, trace, _ = prepare(dest, vehicles, pins)
    evidence = dest / "evidence.json"
    raw = frozen.encode(trace)
    with evidence.open("xb") as output:
        output.write(raw)
    locks.enter_context(readonly(bench.local(evidence)))
    if digest(evidence) != hashlib.sha256(raw).hexdigest():
        raise ValueError("Evidence changed on publication")
    return dict(seed=seed, inputs=pins, records_sha256=records, features_sha256=feature_digest(vehicles, batch),
                evidence_sha256=hashlib.sha256(raw).hexdigest(), out_of_order=stats["out_of_order"],
                late=stats["late"], rows=stats["accepted"],
                singletons=sum(r["history_size"] == 1 for r in trace),
                history_references=sum(len(r["readout_rows"]) for r in trace))


def run(folder: Path, size=5046):
    if not bench.local(folder).is_relative_to(ROOT):
        raise ValueError("Expected project-local output")
    folder.mkdir(parents=True)
    vehicles = list(range(820001, 820001 + size))
    with ExitStack() as locks:
        orders = [_order(folder / f"order-{seed}", vehicles, seed, locks) for seed in (42, 43)]
        a, b = orders
        if a["records_sha256"] != b["records_sha256"]:
            raise ValueError("Different logical records across input orders")
        if (a["features_sha256"] != b["features_sha256"] or a["evidence_sha256"] == b["evidence_sha256"]
                or any(a["inputs"][k] == b["inputs"][k] for k in queue.INPUTS)):
            raise ValueError("Order dependence or unchanged source order")
        counts = {k: a[k] for k in ("rows", "singletons", "history_references")}
        summary = dict(scope="synthetic-alignment", vehicles=size, **counts,
                       roster_sha256=frozen.fingerprint(vehicles), orders=orders)
        bench.save(folder / "summary.json", summary)
        return summary


if __name__ == "__main__":
    folder = OUTPUT / ("alignment-" + uuid.uuid4().hex)
    print(folder.relative_to(ROOT), flush=True)
    print(json.dumps(run(folder), indent=2))
