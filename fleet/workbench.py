"""Build one offline review page from a verified pair of synthetic releases."""
from __future__ import annotations

import base64
import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import numpy as np

from . import frozen, queue, revision
from .download import ROOT, digest
from .ingest import HEADER, SENSORS
from .scheduler import exclusive

OUTPUT = ROOT / "artifacts" / "workbench" / "index.html"


def checked_view(folder, doc, model):
    """Repeat the score and provenance checks before exporting any evidence."""
    batch, evidence, layout = queue.prepare(folder)
    frozen.validate(batch, layout)
    predicted = frozen.predict("M", model, batch)
    expected = queue.order(evidence, predicted)
    error = 0.0
    if any(frozen.encode(doc[k]) != frozen.encode(expected[k]) for k in ("vehicles", "k", "review_queue")):
        raise ValueError("Roster or review queue mismatch")
    for row, ref in zip(doc["ranking"], expected["ranking"], strict=True):
        score = row["score"]
        if (type(score) is not float or not np.isclose(score, ref["score"], rtol=1e-8, atol=1e-10)
                or frozen.encode(row) != frozen.encode(dict(ref, score=score))):
            raise ValueError("Invalid score, rank or vehicle evidence")
        error = max(error, abs(score - ref["score"]))
    # A tiny score difference must not change tie-breaking in the published numbers.
    if queue.order(doc["ranking"], np.array([r["score"] for r in doc["ranking"]])) != {
            k: doc[k] for k in expected}:
        raise ValueError("Invalid ordering")

    ledger = revision.decisions(folder)
    if (set(ledger) != set(range(2, len(ledger) + 2))
            or frozen.encode(revision.counts(ledger.values())) != frozen.encode(doc["quality"])):
        raise ValueError("Quality counts do not match the row decisions")
    by_vehicle = defaultdict(list)
    for i, (vid, t, reason, unordered, late) in ledger.items():
        if reason is None:
            by_vehicle[vid].append(dict(row=i, time=format(t.normalize(), "f"), late=late,
                                        out_of_order=unordered))
    ranking = []
    for row in doc["ranking"]:
        history = sorted(by_vehicle[row["vehicle_id"]], key=lambda p: Decimal(p["time"]), reverse=True)
        if (len(history) != row["history_size"] or
                [p["row"] for p in history[:5]] != row["readout_rows"]):
            raise ValueError("Invalid history references")
        ranking.append(dict(row, history=history))
    view = {k: doc[k] for k in ("quality", "batch_id", "k", "review_queue")}
    return dict(view, release=queue.release_id(doc), ranking=ranking), ledger, error


def status(record):
    if record is None:
        return None
    _, _, reason, unordered, late = record
    return reason or ("late" if late else "out_of_order" if unordered else "accepted")


def reconcile(old, new, prior, current, extra, error):
    offset = len(prior)
    arrivals = [current[i] for i in range(offset + 2, len(current) + 2)]
    changes = []
    for i, record in sorted(current.items()):
        if prior.get(i) != record:
            changes.append(dict(row=i, vehicle_id=record[0], time=format(record[1].normalize(), "f"),
                                before=status(prior.get(i)), after=status(record)))
    before = {r["vehicle_id"]: r for r in old["ranking"]}
    after = {r["vehicle_id"]: r for r in new["ranking"]}
    affected = revision.touched(extra, old)
    if (before.keys() != after.keys() or any(
            a["cutoff"] != after[v]["cutoff"] or
            (v not in affected and a["score"] != after[v]["score"]) for v, a in before.items())):
        raise ValueError("Roster, cutoff or reused score mismatch")
    expected = dict(
        max_score_error=error, affected=affected, arrival_offset=offset,
        arrivals=revision.counts(arrivals),
        withdrawn=sum(x[2] is None and current[i][2] is not None for i, x in prior.items()),
        reused=len(before) - len(affected),
        entered=[v for v in new["review_queue"] if v not in old["review_queue"]],
        exited=[v for v in old["review_queue"] if v not in new["review_queue"]],
        score_changes=sum(row["score"] != after[v]["score"] for v, row in before.items()),
        rank_changes=sum(row["rank"] != after[v]["rank"] for v, row in before.items()),
    )
    if any(frozen.encode(new["revision"][key]) != frozen.encode(v) for key, v in expected.items()):
        raise ValueError("Revision summary mismatch")
    return changes


def snapshot(base, edits, old, new, package, sha):
    change = new["revision"]
    if (change["parent"] != queue.release_id(old)
            or change["parent_sha256"] != frozen.fingerprint(old)
            or old["pipeline_sha256"] != queue.pipeline() or change["code"] != revision.version()
            or any(d["scope"] != "synthetic-only" or d["model_sha256"] != sha
                   or d["method"] != "M-15" for d in (old, new))):
        raise ValueError("Mismatched model, scope, pipeline or parent release")
    original = base / "batches" / old["batch_id"]
    revised = edits / "batches" / new["batch_id"]
    delta = edits / "arrivals" / (change["delta_sha256"] + ".csv")
    extra = revision.parse(delta.read_bytes(), HEADER)
    rows = revision.parse((original / "readouts.csv").read_bytes(), HEADER) + extra
    if (old["files"]["specs.csv"] != new["files"]["specs.csv"]
            or frozen.fingerprint({k: new["files"][k] for k in queue.INPUTS}) != new["batch_id"]
            or rows != revision.parse((revised / "readouts.csv").read_bytes(), HEADER)):
        raise ValueError("Revision does not extend this input")
    model = frozen.load(package, sha)["models"]["M"]
    before, prior, _ = checked_view(original, old, model)
    after, current, error = checked_view(revised, new, model)
    if len(current) != len(rows) or len(prior) != len(rows) - len(extra):
        raise ValueError("Incomplete ledger")
    changes = reconcile(old, new, prior, current, extra, error)
    # The same CSV record number identifies the same raw values in both releases.
    # Keep readings withdrawn in the revision for the original view only.
    values = {}
    for i, (vid, t, *cells) in enumerate(rows, 2):
        if any(i in log and log[i][2] is None for log in (prior, current)):
            if current[i][:2] != (int(vid), Decimal(t)):
                raise ValueError("Wrong evidence key")
            # DuckDB accepts numeric separators that JavaScript Number() rejects.
            values[str(i)] = [None if x in ("", "NA", "NaN", "null") else x.replace("_", "")
                              for x in cells]
    return dict(before=before, after=after, sensors=SENSORS, values=values, changes=changes,
                revision=change, model=sha)


def render(data):
    """Embed inert JSON last. Only the exact bundled script and style can run."""
    def asset(suffix):
        return Path(__file__).with_suffix(suffix).read_text(encoding="utf-8")

    html = asset(".html")
    for name in ("css", "js"):
        source = asset("." + name)
        signature = base64.b64encode(hashlib.sha256(source.encode()).digest()).decode()
        html = html.replace("@" + name + "-hash@", signature).replace("@" + name + "@", source)
    return html.replace("@snapshot@", frozen.encode(data).decode().replace("<", r"\u003c")).encode()


def build(base, edits, package, sha, output):
    for root in (base, edits):
        if not (root / "current.json").is_file():
            raise FileNotFoundError("Missing release. Run revise before workbench.")
    with exclusive(base / "writer.lock"), exclusive(edits / "writer.lock"):
        old, new = queue.current(base), revision.current(edits)
        data = snapshot(base, edits, old, new, package, sha)
        html = render(data)
        if (old != queue.current(base) or new != revision.current(edits)
                or digest(package) != sha or revision.version() != new["revision"]["code"]):
            raise ValueError("Evidence changed during export")
        output.parent.mkdir(parents=True, exist_ok=True)
        queue.write(output, html, replace=True)
        return dict(release=data["after"]["release"], vehicles=new["vehicles"], k=new["k"],
                    readings=len(data["values"]), changes=len(data["changes"]),
                    size=len(html), sha256=digest(output))


if __name__ == "__main__":
    print(json.dumps(build(queue.OUTPUT, revision.OUTPUT, *queue.pinned_model(), OUTPUT), indent=2))
    print(OUTPUT)
