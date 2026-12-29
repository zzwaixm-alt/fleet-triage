"""One traceable top-5% queue from a synthetic fleet and a sealed, label-free scorer."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import random
import re
from pathlib import Path

import numpy as np

from . import frozen, snapshots
from .audit import SPECS
from .download import ROOT, digest
from .ingest import HEADER, SENSORS, connection, normalize
from .metrics import rank
from .scheduler import exclusive, verify_cutoffs

OUTPUT = ROOT / "artifacts" / "queue"
RECORD = ROOT / "reports" / "model_freeze.json"
RECORD_SHA = "372f080960fd47cfded77f57059a551bbf123cff95bd196c7b526b5b47a8222d"
INPUTS = ("readouts.csv", "specs.csv")
FILES = (*INPUTS, "batch.json", "readouts.parquet", "exceptions.parquet")
COUNTS = ("input", "accepted", "duplicate", "isolated", "out_of_order", "late")


def csv_bytes(header, rows):
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode()


def fixture():
    """Unknown static categories, 1–8 observations per vehicle, no outcomes."""
    rng = random.Random(42)
    readings, specs = [], []
    for i in range(200):
        vid = 900001 + i
        specs.append([vid, *(f"SIM{j}-{i % 4}" for j in range(8))])
        t = rng.randint(1, 220)
        rates = [rng.uniform(0, 12) for _ in SENSORS]
        for _ in range(1 + i % 8):
            t += rng.choice((1, 2, 7, 23))
            values = ["" if rng.random() < 0.01 else round(t * r + rng.random(), 4) for r in rates]
            readings.append([vid, t, *values])
    # Bad and conflicting records precede a valid cutoff for the same vehicles.
    readings.extend([readings[0].copy(), [900002, 0, *([0] * len(SENSORS))],
                     [900002, 0, *([1] * len(SENSORS))], [900003, 0, "bad", *([0] * (len(SENSORS) - 1))]])
    rng.shuffle(readings)
    rng.shuffle(specs)
    return {"readouts.csv": csv_bytes(HEADER, readings), "specs.csv": csv_bytes(SPECS, specs)}


def prepare(folder):
    """Join by ID after choosing the last row in event time, preserving null sensors."""
    parquet = folder / "readouts.parquet"
    verify_cutoffs(folder / "readouts.csv", folder)
    specs = snapshots._records(folder / "specs.csv", SPECS)
    spec_rows = {v: index for index, v in enumerate(specs, start=2)}
    with connection(folder / "scratch") as db:
        columns = db.execute("SELECT * FROM read_parquet(?) LIMIT 0", [str(parquet)]).description
        layout = {"sensors": [c[0] for c in columns[5:]], "clock": list(snapshots.CLOCK),
                  "specs": list(SPECS[1:])}  # _records checks the exact CSV header
        if layout != frozen.schema():
            raise ValueError("Unexpected telemetry layout")
        snapshots.index_readings(db, parquet)
        selected = db.sql("""
            SELECT vehicle_id, t::DOUBLE AS t, t::VARCHAR AS cutoff, n, gap::DOUBLE AS gap, pos
            FROM timeline QUALIFY row_number() OVER (PARTITION BY vehicle_id ORDER BY timeline.t DESC)=1
            ORDER BY vehicle_id
        """).fetchnumpy()
        vehicles = selected["vehicle_id"].tolist()
        if not vehicles or vehicles != sorted(specs):
            raise ValueError("Mismatched or empty vehicle roster")
        batch = snapshots.features(db, parquet, selected)
        rows = db.execute("""
            SELECT source_row FROM read_parquet(?) ORDER BY vehicle_id,time_step
        """, [str(parquet)]).fetchnumpy()["source_row"]
    batch.update(cutoff=selected["cutoff"].astype(str), specs=np.array([specs[v] for v in vehicles]))
    evidence = []
    for i, v in enumerate(vehicles):
        end, n = int(selected["pos"][i]) + 1, int(selected["n"][i])
        evidence.append({"vehicle_id": v, "cutoff": str(batch["cutoff"][i]), "history_size": n,
                         "readout_rows": rows[end - min(n, 5):end][::-1].tolist(),
                         "spec_row": spec_rows[v],
                         "missing_sensors": [SENSORS[j] for j in np.flatnonzero(batch["missing"][i])]})
    return batch, evidence, layout


def order(evidence, scores):
    if not evidence or scores.shape != (len(evidence),) or scores.dtype.kind not in "iuf":
        raise ValueError("Expected one score per vehicle")
    pairs = [(row["vehicle_id"], float(s)) for row, s in zip(evidence, scores, strict=True)]
    ids = rank(pairs)
    lookup = {v: dict(row, score=s) for (v, s), row in zip(pairs, evidence, strict=True)}
    k = len(ids) // 20
    return {"vehicles": len(ids), "k": k, "review_queue": ids[:k],
            "ranking": [dict(lookup[v], rank=i) for i, v in enumerate(ids, start=1)]}


def key(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Invalid content identifier")
    return value


def pinned_model():
    raw = RECORD.read_bytes()
    if hashlib.sha256(raw).hexdigest() != RECORD_SHA:
        raise ValueError("Model release record changed")
    record = json.loads(raw)
    source = record["source"]
    pins = {**source["code"], **source["cv"]["code"], "docs/EVAL.md": source["cv"]["protocol"]}
    if any(digest(ROOT / name) != expected for name, expected in pins.items()):
        raise ValueError("Inference sources changed since training")
    sha = key(record["bundle_sha256"])
    path = ROOT / "artifacts" / "models" / key(record["source_sha256"]) / (sha + ".json")
    if not path.is_file():
        raise FileNotFoundError("Missing pinned training package. See README and run freeze first.")
    return path, sha


def write(path, raw, *, replace=False):
    if path.exists():
        if path.read_bytes() == raw:
            return
        if not replace:
            raise ValueError(f"Existing artifact changed: {path.name}")
    pending = path.with_suffix(path.suffix + ".part")
    pending.write_bytes(raw)
    pending.replace(path)


def fingerprints(folder):
    try:
        return {name: digest(folder / name) for name in FILES}
    except FileNotFoundError as exc:
        raise ValueError("Incomplete queue evidence") from exc


def pipeline():
    names = ("queue", "scheduler", "ingest", "audit", "snapshots", "models", "frozen", "metrics")
    paths = [f"fleet/{name}.py" for name in names] + ["docs/EVAL.md", "requirements.lock"]
    return frozen.fingerprint({name: digest(ROOT / name) for name in paths})


def release_id(doc):
    fields = ("scope", "batch_id", "model_sha256", "method", "pipeline_sha256")
    return frozen.fingerprint({k: doc[k] for k in fields})


def current(root):
    """Read one pointer once. Never mix a ranking with another batch's evidence."""
    pointer = json.loads((root / "current.json").read_bytes())
    path = root / "releases" / (key(pointer["release"]) + ".json")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pointer["sha256"]:
        raise ValueError("Ranking changed")
    doc = json.loads(raw)
    batch = frozen.fingerprint({name: doc["files"][name] for name in INPUTS})
    if batch != doc["batch_id"] or release_id(doc) != pointer["release"]:
        raise ValueError("Queue identity mismatch")
    if fingerprints(root / "batches" / batch) != doc["files"]:
        raise ValueError("Queue evidence changed")
    return doc


def stage(folder, inputs):
    """Only unpublished directories are writable, including during crash recovery."""
    if folder.exists():
        fingerprints(folder)  # missing receipts must never trigger a fresh normalization
        return normalize(folder / "readouts.csv", folder)
    pending = folder.with_suffix(".part")
    pending.mkdir(parents=True, exist_ok=True)
    for name in INPUTS:
        write(pending / name, inputs[name])
    stats = normalize(pending / "readouts.csv", pending)
    pending.rename(folder)
    return stats


def run(root: Path, model_path: Path, model_sha: str):
    root.mkdir(parents=True, exist_ok=True)
    with exclusive(root / "writer.lock"):
        version = pipeline()
        if (root / "current.json").exists():
            current(root)
        bundle = frozen.load(model_path, model_sha)
        if bundle["source"]["max_leaf_nodes"] != 15:
            raise ValueError("Unexpected tree configuration")
        inputs = fixture()
        raw_hashes = {name: hashlib.sha256(inputs[name]).hexdigest() for name in INPUTS}
        batch_id = frozen.fingerprint(raw_hashes)
        folder = root / "batches" / batch_id
        stats = stage(folder, inputs)
        files = fingerprints(folder)
        if (any(files[k] != v for k, v in {**raw_hashes, **stats["outputs"]}.items())
                or stats["input"] != stats["accepted"] + stats["duplicate"] + stats["isolated"]):
            raise ValueError("Input or batch counts changed")
        batch, evidence, layout = prepare(folder)
        scores = frozen.score(bundle, batch, layout)
        identity = {"scope": "synthetic-only", "batch_id": batch_id,
                    "model_sha256": model_sha, "method": "M-15",
                    "pipeline_sha256": version}
        doc = {**identity, "files": files, "quality": {k: stats[k] for k in COUNTS},
               **order(evidence, scores["M"])}
        release = release_id(identity)
        raw = frozen.encode(doc)
        releases = root / "releases"
        releases.mkdir(exist_ok=True)
        if version != pipeline() or fingerprints(folder) != files or digest(model_path) != model_sha:
            raise ValueError("Source changed while scoring")
        write(releases / (release + ".json"), raw)
        pointer = {"release": release, "sha256": hashlib.sha256(raw).hexdigest()}
        write(root / "current.json", frozen.encode(pointer), replace=True)
        return {**pointer, "inserted": stats["inserted"], "vehicles": doc["vehicles"],
                "k": doc["k"], "review_queue": doc["review_queue"], "quality": doc["quality"]}


if __name__ == "__main__":
    print(json.dumps(run(OUTPUT, *pinned_model()), indent=2))
