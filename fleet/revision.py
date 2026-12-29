"""Apply one synthetic follow-up file to a fixed queue and check a full rebuild."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import frozen, queue
from .audit import SPECS
from .download import ROOT, digest
from .ingest import HEADER, ID_PATTERN, connection
from .scheduler import exclusive

OUTPUT = ROOT / "artifacts" / "revisions" / "v1"


def parse(raw, header):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    if tuple(next(reader, [])) != header:
        raise ValueError("Unexpected CSV header")
    rows = list(reader)
    if not rows or any(len(row) != len(header) for row in rows):
        raise ValueError("Empty or truncated batch")
    return rows


def fixture(rows):
    """Two boundary delays, a repeat, an old-key conflict, a reject and two insertions."""
    def copy_at(v, original, new, first):
        row = next(r for r in rows if r[:2] == [str(v), str(original)])
        return [row[0], new, first, *row[3:]]

    first = next(r for r in rows if r[0] == "900186")
    t = max(Decimal(r[1]) for r in rows if r[0] == first[0])
    return queue.csv_bytes(HEADER, [
        copy_at(900001, 171, 159, 42),
        copy_at(900001, 171, "158.9999999999", 41),
        next(r for r in rows if r[:2] == ["900002", "65"]),
        copy_at(900003, 161, 161, -1),
        copy_at(900004, 152, 2, "bad"),
        copy_at(900005, 143, 140, 20),
        copy_at(900186, first[1], t - Decimal("12.5"), 78),
    ])


def touched(rows, prior):
    cutoffs = {str(r["vehicle_id"]): Decimal(r["cutoff"]) for r in prior["ranking"]}
    affected = set()
    for vid, when, *_ in rows:
        if (not re.fullmatch(ID_PATTERN, vid) or vid not in cutoffs
                or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", when)
                or Decimal(when) > cutoffs[vid]):
            raise ValueError("Unknown vehicle, invalid key or event beyond original cutoff")
        affected.add(int(vid))
    return sorted(affected)


def decisions(folder, mapping=None):
    """Recover the decision for each original CSV row, including quarantined copies."""
    with connection(folder / "scratch") as db:
        rows = db.execute("""
            SELECT source_row, vehicle_id, time_step, NULL AS reason, out_of_order, late
            FROM read_parquet(?)
            UNION ALL
            SELECT source_row, vehicle_id, time_step, reason, false, false FROM read_parquet(?)
        """, [str(folder / "readouts.parquet"), str(folder / "exceptions.parquet")]).fetchall()
    result = {(mapping[i] if mapping else i): (v, t, reason, unordered, late)
              for i, v, t, reason, unordered, late in rows}
    if len(rows) != len(result):
        raise ValueError("Duplicate source row")
    return result


def counts(records):
    reasons = [r[2] for r in records]
    accepted, duplicate = reasons.count(None), reasons.count("duplicate")
    return dict(input=len(reasons), accepted=accepted, duplicate=duplicate,
                isolated=len(reasons) - accepted - duplicate,
                out_of_order=sum(r[3] for r in records), late=sum(r[4] for r in records))


def subset(folder, rows, specs, affected, bundle):
    """Reprocess all arrivals of touched vehicles. Local offsets never escape the subset."""
    def project(name, header, data):
        selected = [(i, r) for i, r in enumerate(data, 2) if int(r[0]) in affected]
        inputs[name] = queue.csv_bytes(header, (r for _, r in selected))
        return {local: i for local, (i, _) in enumerate(selected, 2)}

    inputs = {}
    offsets = project("readouts.csv", HEADER, rows)
    spec_offsets = project("specs.csv", SPECS, specs)
    queue.stage(folder, inputs)
    batch, evidence, layout = queue.prepare(folder)
    frozen.validate(batch, layout)
    if [row["vehicle_id"] for row in evidence] != affected:
        raise ValueError("Missing affected vehicles")
    for row in evidence:
        row["readout_rows"] = [offsets[i] for i in row["readout_rows"]]
        row["spec_row"] = spec_offsets[row["spec_row"]]
    scores = frozen.predict("M", bundle["models"]["M"], batch)
    return batch, queue.order(evidence, scores)["ranking"], decisions(folder, offsets)


def full_check(folder, bundle, ledger, result, part, affected):
    """No borrowed scores, rows or transforms from the incremental branch."""
    full = decisions(folder)
    if (ledger != full or set(full) != set(range(2, len(full) + 2))
            or result["quality"] != counts(full.values())):
        raise ValueError("Row decision or quality parity failed")
    batch, evidence, layout = queue.prepare(folder)
    ids = {row["vehicle_id"]: i for i, row in enumerate(evidence)}
    ix = [ids[v] for v in affected]
    for name in frozen.FIELDS:
        x, y = part[name], batch[name][ix]
        if name in ("cutoff", "specs"):
            same = np.array_equal(x, y)
        else:
            same = np.allclose(x, y, rtol=1e-8, atol=1e-10, equal_nan=True)
        if not same:
            raise ValueError(f"Feature parity failed for {name}")
    reference = queue.order(evidence, frozen.score(bundle, batch, layout)["M"])
    error = 0.0
    for current, expected in zip(result["ranking"], reference["ranking"], strict=True):
        a, b = current.copy(), expected.copy()
        x, y = a.pop("score"), b.pop("score")
        if a != b or not np.isclose(x, y, rtol=1e-8, atol=1e-10):
            raise ValueError("Score, rank or evidence parity failed")
        error = max(error, abs(x - y))
    if result["review_queue"] != reference["review_queue"]:
        raise ValueError("Review queue parity failed")
    return error


def version():
    return frozen.fingerprint([queue.pipeline(), digest(Path(__file__))])


def committed(root, release, expected):
    """Validate a previous publication, never a stray file from an interrupted write."""
    raw = (root / "releases" / (queue.key(release) + ".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Changed revision document")
    doc = json.loads(raw)
    change = doc["revision"]
    fields = ("parent", "parent_sha256", "delta_sha256", "code")
    if (queue.release_id(doc) != release or
            frozen.fingerprint({k: change[k] for k in fields}) != doc["pipeline_sha256"]):
        raise ValueError("Changed revision identity")
    archived = root / "arrivals" / (queue.key(change["delta_sha256"]) + ".csv")
    batch = root / "batches" / queue.key(doc["batch_id"])
    if (not archived.is_file() or digest(archived) != change["delta_sha256"]
            or queue.fingerprints(batch) != doc["files"]):
        raise ValueError("Changed revision evidence")
    return doc


def current(root):
    pointer = json.loads((root / "current.json").read_bytes())
    release = pointer["release"]
    if pointer["history"].get(release) != pointer["sha256"]:
        raise ValueError("Revision history mismatch")
    return committed(root, release, pointer["sha256"])


def run(base, root, model_path, model_sha, delta=None):
    """One independent correction of the given baseline, not a cumulative append log."""
    if root.resolve() == base.resolve():
        raise ValueError("Revision output must preserve the base")
    root.mkdir(parents=True, exist_ok=True)
    with exclusive(base / "writer.lock"), exclusive(root / "writer.lock"):
        prior = queue.current(base)
        if (prior["model_sha256"] != model_sha or prior["method"] != "M-15"
                or prior["pipeline_sha256"] != queue.pipeline() or prior["scope"] != "synthetic-only"):
            raise ValueError("Base model or feature pipeline mismatch")
        bundle = frozen.load(model_path, model_sha)
        source = base / "batches" / prior["batch_id"]
        historical = parse((source / "readouts.csv").read_bytes(), HEADER)
        spec_raw = (source / "specs.csv").read_bytes()
        specs = parse(spec_raw, SPECS)
        if delta is None:
            delta = fixture(historical)
        additions = parse(delta, HEADER)
        affected = touched(additions, prior)
        rows = historical + additions
        inputs = {"readouts.csv": queue.csv_bytes(HEADER, rows), "specs.csv": spec_raw}
        hashes = {k: hashlib.sha256(v).hexdigest() for k, v in inputs.items()}
        batch_id = frozen.fingerprint(hashes)
        code = version()
        change = {"parent": queue.release_id(prior), "parent_sha256": frozen.fingerprint(prior),
                  "delta_sha256": hashlib.sha256(delta).hexdigest(), "code": code}
        identity = {"scope": "synthetic-only", "batch_id": batch_id, "method": "M-15",
                    "model_sha256": model_sha, "pipeline_sha256": frozen.fingerprint(change)}
        release = queue.release_id(identity)
        pointer = root / "current.json"
        history = {}
        if pointer.exists():
            state = json.loads(pointer.read_bytes())
            history = state["history"]
            active = state["release"]
            current(root)
            if release in history:
                if active != release:
                    committed(root, release, history[release])
                return dict(release=release, active_release=active, inserted=0, withdrawn=0, replay=True)

        arrivals_dir = root / "arrivals"
        arrivals_dir.mkdir(exist_ok=True)
        archived = arrivals_dir / (change["delta_sha256"] + ".csv")
        queue.write(archived, delta)
        original = decisions(source)
        with TemporaryDirectory(dir=root, prefix="subset-") as scratch:
            part, updated, patch = subset(Path(scratch) / "rows", rows, specs, affected, bundle)
        ledger = {i: r for i, r in original.items() if r[0] not in affected}
        ledger.update(patch)
        previous = {r["vehicle_id"]: r for r in prior["ranking"]}
        merged = {**previous, **{r["vehicle_id"]: r for r in updated}}
        ranked = queue.order(list(merged.values()), np.array([r["score"] for r in merged.values()]))
        result = {**identity, **ranked, "quality": counts(ledger.values())}

        # Persist the complete batch for traceability and as a separate full-rebuild oracle.
        folder = root / "batches" / batch_id
        stats = queue.stage(folder, inputs)
        files = queue.fingerprints(folder)
        if (any(files[k] != v for k, v in hashes.items()) or
                any(stats[k] != result["quality"][k] for k in queue.COUNTS)):
            raise ValueError("Source or batch totals mismatch")
        error = full_check(folder, bundle, ledger, result, part, affected)
        arrivals = counts([ledger[i] for i in range(len(historical) + 2, len(rows) + 2)])
        withdrawn = sum(row[2] is None and ledger[i][2] is not None for i, row in original.items())
        if prior["quality"]["accepted"] + arrivals["accepted"] - withdrawn != stats["accepted"]:
            raise ValueError("Revision did not reconcile")
        review = result["review_queue"]
        change_summary = {
            **change, "arrival_offset": len(historical),
            "affected": affected, "reused": len(previous) - len(affected),
            "arrivals": arrivals, "withdrawn": withdrawn, "max_score_error": error,
            "score_changes": sum(r["score"] != previous[r["vehicle_id"]]["score"] for r in updated),
            "rank_changes": sum(r["rank"] != previous[r["vehicle_id"]]["rank"]
                                for r in result["ranking"]),
            "entered": [v for v in review if v not in prior["review_queue"]],
            "exited": [v for v in prior["review_queue"] if v not in review],
        }
        result.update(revision=change_summary, files=files)
        if (queue.current(base) != prior or version() != code or digest(model_path) != model_sha
                or digest(archived) != change["delta_sha256"] or queue.fingerprints(folder) != files):
            raise ValueError("Inputs changed during revision")
        raw = frozen.encode(result)
        releases = root / "releases"
        releases.mkdir(exist_ok=True)
        queue.write(releases / (release + ".json"), raw)
        history[release] = hashlib.sha256(raw).hexdigest()
        # Commit the active release and deduplication record in the same atomic switch.
        queue.write(pointer, frozen.encode({"release": release, "sha256": history[release],
                                            "history": history}), replace=True)
        return dict(release=release, active_release=release, inserted=arrivals["accepted"],
                    withdrawn=withdrawn, replay=False)


if __name__ == "__main__":
    package = queue.pinned_model()
    if not (queue.OUTPUT / "current.json").exists():
        queue.run(queue.OUTPUT, *package)
    run_info = run(queue.OUTPUT, OUTPUT, *package)
    doc = current(OUTPUT)
    print(json.dumps({**run_info, "quality": doc["quality"], "revision": doc["revision"],
                      "review_queue": doc["review_queue"]}, indent=2))
