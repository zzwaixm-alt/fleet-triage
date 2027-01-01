"""Seeded cumulative telemetry replay. Only synthetic arrivals, only the pinned M-15 scorer."""
from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from time import perf_counter_ns as clock

import duckdb

from . import bench, frozen, queue, revision
from .audit import SPECS
from .bench_worker import solo_job
from .download import ROOT, digest
from .ingest import HEADER, SENSORS
from .scheduler import exclusive
from .win_resources import memory

OUTPUT = ROOT / "artifacts" / "latency"
FIRST = 710001


def stream(size):
    """Five initial observations, then one shuffled observation per vehicle per arrival."""
    rng = random.Random(42)
    rates = [[rng.randint(1, 12) for _ in SENSORS] for _ in range(size)]

    def layer(step):
        order = list(range(size))
        rng.shuffle(order)
        for i in order:
            t = 1 + i % 200 + 5 * step + rng.randrange(4)
            yield [FIRST + i, t, *("" if rng.randrange(100) == 0 else t*r + rng.randrange(5)
                                    for r in rates[i])]

    yield queue.csv_bytes(HEADER, (row for step in range(5) for row in layer(step)))
    step = 5
    while True:
        yield queue.csv_bytes(HEADER, layer(step))
        step += 1


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def version():
    return frozen.fingerprint([revision.version(), digest(Path(__file__))])


def summarize(samples):
    """Never estimate the protocol P95 from a rehearsal or a partial sequence."""
    if len(samples) != 32:
        raise ValueError("Need a base, one warm-up and thirty arrivals")
    releases, arrivals = set(), set()
    parent = None
    for index, row in enumerate(samples, -1):
        expected = dict(index=index, vehicles=1000, k=50, received=5000 if index == -1 else 1000,
                        history_rows=(index+6)*1000)
        if (any(type(row[k]) is not int or row[k] != v for k, v in expected.items())
                or type(row["wall_ns"]) is not int or row["wall_ns"] <= 0
                or row["parent"] != parent or queue.key(row["release"]) in releases
                or queue.key(row["arrival_sha256"]) in arrivals):
            raise ValueError("Incomplete or inconsistent replay")
        parent = row["release"]
        releases.add(parent)
        arrivals.add(row["arrival_sha256"])
    ordered = sorted(r["wall_ns"] for r in samples[2:])
    return dict(p95_ns=ordered[28], max_ns=ordered[29], target_met=ordered[28] <= 10_000_000_000)


def publish(root, raw, context, bundle, specs, size, prior):
    """Receive one CSV, rebuild the full prefix, score and atomically replace the pointer."""
    incoming = revision.parse(raw, HEADER)
    index = context["index"]
    if len(incoming) != size * (5 if index == -1 else 1):
        raise ValueError("Unexpected arrival size")
    prefix = raw
    if prior is not None:
        previous = queue.current(root)
        if frozen.fingerprint(previous) != prior["sha256"]:
            raise ValueError("Previous queue changed")
        cutoffs = {str(r["vehicle_id"]): Decimal(r["cutoff"]) for r in previous["ranking"]}
        for vehicle, step, *_ in incoming:
            if vehicle not in cutoffs or Decimal(step) <= cutoffs.pop(vehicle):
                raise ValueError("Need a new reading for each distinct vehicle")
        if cutoffs:
            raise ValueError("Missing vehicles")
        history = root / "batches" / previous["batch_id"] / "readouts.csv"
        prior_bytes = history.read_bytes()
        if sha(prior_bytes) != previous["files"]["readouts.csv"]:
            raise ValueError("Changed history")
        prefix = prior_bytes + raw.partition(b"\n")[2]

    inputs = {"readouts.csv": prefix, "specs.csv": specs}
    hashes = {k: sha(v) for k, v in inputs.items()}
    batch_id = frozen.fingerprint(hashes)
    folder = root / "batches" / batch_id
    stats = queue.stage(folder, inputs)
    files = queue.fingerprints(folder)
    total = (index+6) * size
    quality = {k: stats[k] for k in queue.COUNTS}
    if (quality != dict(input=total, accepted=total, duplicate=0, isolated=0, out_of_order=0, late=0)
            or stats["inserted"] != total or stats["input_sha256"] != hashes["readouts.csv"]
            or any(files[k] != v for k, v in {**hashes, **stats["outputs"]}.items())):
        raise ValueError("Expected a complete new prefix of valid readings")
    batch, evidence, layout = queue.prepare(folder)
    frozen.validate(batch, layout)
    scores = frozen.predict("M", bundle["models"]["M"], batch)
    link = dict(**context, arrival_sha256=sha(raw))
    doc = dict(scope="synthetic-latency", method="M-15", model_sha256=context["model_sha256"],
               pipeline_sha256=frozen.fingerprint(link), replay=link, batch_id=batch_id,
               files=files, quality=quality, **queue.order(evidence, scores))
    release = queue.release_id(doc)
    encoded = frozen.encode(doc)
    pointer = dict(release=release, sha256=sha(encoded))
    queue.write(root / "releases" / (release + ".json"), encoded)
    queue.write(root / "current.json", frozen.encode(pointer), replace=True)
    return pointer


def audit(root, raw, context, size, prefix, positions, pointer):
    """Check the visible publication against a separate incremental digest and row offsets."""
    index = context["index"]
    doc = queue.current(root)
    if pointer != dict(release=queue.release_id(doc), sha256=frozen.fingerprint(doc)):
        raise ValueError("Published queue differs from the publisher's original result")
    expected = dict(**context, arrival_sha256=sha(raw))
    prefix.update(raw if index == -1 else raw.partition(b"\n")[2])
    if (doc["replay"] != expected or doc["pipeline_sha256"] != frozen.fingerprint(expected)
            or doc["files"]["readouts.csv"] != prefix.hexdigest()
            or doc["model_sha256"] != context["model_sha256"] or doc["method"] != "M-15"
            or doc["vehicles"] != size or doc["k"] != size // 20):
        raise ValueError("Wrong published prefix or model")
    offset = 0 if index == -1 else (index+5) * size
    for number, row in enumerate(revision.parse(raw, HEADER), offset+2):
        vid = int(row[0])
        history = positions[vid]
        history.append((number, Decimal(row[1])))
    ranked = doc["ranking"]
    ids = [r["vehicle_id"] for r in ranked]
    if (sorted(ids) != sorted(positions) or ids[:size//20] != doc["review_queue"]
            or ids != queue.rank((r["vehicle_id"], r["score"]) for r in ranked)):
        raise ValueError("Published ranking does not match the cohort")
    for rank, record in enumerate(ranked, 1):
        history = positions[record["vehicle_id"]]
        if (record["rank"] != rank or record["history_size"] != len(history)
                or len(history) != index + 6 or Decimal(record["cutoff"]) != history[-1][1]
                or record["readout_rows"] != [r[0] for r in history[:-6:-1]]):
            raise ValueError("Wrong published history or evidence")
    return dict(**expected, **pointer,
                vehicles=size, k=size//20, history_rows=doc["quality"]["accepted"],
                received=doc["quality"]["input"]-offset)


def measure(root, model_path, model_sha, *, size=1000, rounds=30, guard=None):
    """One process and one model. The caller alone can publish an audited full-size summary."""
    if not bench.local(root).is_relative_to(ROOT):
        raise ValueError("Expected a project-local replay")
    root.mkdir()
    index = -1
    rows = []
    try:
        (root / "releases").mkdir()
        code = version()
        load_start = time.perf_counter_ns()
        bundle = frozen.load(model_path, model_sha)
        load_ns = time.perf_counter_ns() - load_start
        if bundle["source"]["max_leaf_nodes"] != 15:
            raise ValueError("Expected M-15")
        positions = {v: [] for v in range(FIRST, FIRST + size)}
        specs = queue.csv_bytes(SPECS, ([v, *(f"SIM{j}-{v%4}" for j in range(8))] for v in positions))
        source = stream(size)
        prefix = hashlib.sha256()
        receipts = {}
        for index in range(-1, rounds+1):
            if guard is not None:
                guard(root)
            raw = next(source)
            prior = rows[-1] if rows else None
            context = dict(index=index, parent=prior["release"] if prior else None,
                           code=code, model_sha256=model_sha)
            start = clock()
            pointer = publish(root, raw, context, bundle, specs, size, prior)
            elapsed = clock() - start
            row = audit(root, raw, context, size, prefix, positions, pointer)
            if index == -1:
                row["model_load_ns"] = load_ns
            row["wall_ns"] = elapsed
            path = root / f"measure-{index}.json"
            receipts[path] = bench.save(path, row)
            rows.append(row)
        for row in rows:
            path = root / "releases" / (row["release"] + ".json")
            if digest(bench.local(path)) != row["sha256"]:
                raise ValueError("Changed published release")
            doc = json.loads(path.read_bytes())
            if queue.fingerprints(bench.local(root / "batches" / doc["batch_id"])) != doc["files"]:
                raise ValueError("Changed evidence")
        if (any(bench.local(p).read_bytes() != data for p, data in receipts.items())
                or frozen.fingerprint(queue.current(root)) != rows[-1]["sha256"]
                or version() != code or digest(model_path) != model_sha):
            raise ValueError("Changed measurement, final publication, pipeline or model")
        return rows
    except (Exception, KeyboardInterrupt) as exc:
        bench.save(root / "failure.json", dict(index=index, error=type(exc).__name__,
                                               completed=max(0, len(rows)-2)))
        raise


def guard(root):
    ram, commit = memory()
    disk = shutil.disk_usage(root).free
    if min(ram, commit) < 512 * 1024**2 or disk < 2 * 1024**3:
        bench.save(root / "shortage.json", dict(ram=ram, commit=commit, disk=disk))
        raise RuntimeError("Insufficient free RAM, commit or disk for the synthetic replay")


def main():
    bench.local(OUTPUT).mkdir(parents=True, exist_ok=True)
    root = OUTPUT / ("replay-" + uuid.uuid4().hex)
    print(root.relative_to(ROOT), flush=True)
    with exclusive(bench.local(OUTPUT / "writer.lock")), solo_job() as peak:
        started = datetime.now(timezone.utc).isoformat()
        start = time.perf_counter_ns()
        samples = measure(root, *queue.pinned_model(), guard=guard)
        stats = summarize(samples)
        report = dict(scope="synthetic-latency", seed=42, threads=4, started_utc=started,
                      python=sys.version.split()[0], duckdb=duckdb.__version__,
                      cpu=os.environ["PROCESSOR_IDENTIFIER"], peak_rss_bytes=peak(),
                      orchestration_ns=time.perf_counter_ns()-start, samples=samples, stats=stats)
        bench.save(root / "summary.json", report)
        print(json.dumps(stats))


if __name__ == "__main__":
    main()
