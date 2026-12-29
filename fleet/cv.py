"""Run EVAL v1 inside training only. No validation or test loader is called."""
from __future__ import annotations

import hashlib
import json
import time

import numpy as np
import sklearn
from threadpoolctl import threadpool_limits

from .download import ROOT, digest, read_pins
from .metrics import evaluate
from .models import FleetModel, LEAVES
from .scheduler import exclusive
from .snapshots import TARGET, TRAIN, age_scores, load_snapshots

FOLDS = (0, 1, 2)
PROTOCOL = "47d4d31fb230c23b0586ed2d9eaaad668f67238a2b7e031e131a9cb97948bc18"
CANDIDATES = {f"M-{n}": n for n in LEAVES}
BASELINES = ("B0", "B1", "B2")
ABLATIONS = ("M1", "M2")


def splits(data):
    """Fail closed on inconsistent memberships, weights or last-readout markers."""
    ids, roster = data["vehicle"], data["roster"]
    folds, roster_fold = data["fold"], data["roster_fold"]
    row_fields = ("target", "last", "weight", "cutoff", "fold")
    n = len(ids)
    if (ids.ndim != 1 or roster.ndim != 1 or roster_fold.shape != roster.shape
            or any(data[k].shape != (n,) for k in row_fields)
            or data["clock"].shape != (n, 3) or data["specs"].shape != (n, 8)
            or data["latest"].ndim != 2 or data["latest"].shape[0] != n
            or any(data[k].shape != data["latest"].shape
                   for k in ("delta", "mean5", "rate", "missing"))):
        raise ValueError("Snapshot shape mismatch")
    if (not len(ids) or (np.diff(roster) <= 0).any() or (np.diff(ids) < 0).any()
            or set(roster_fold) != set(FOLDS) or len(roster_fold) != len(roster)):
        raise ValueError("Invalid ordered roster")
    lookup = np.searchsorted(roster, ids)
    if ((lookup >= len(roster)).any() or not np.array_equal(ids, roster[lookup])
            or not np.array_equal(folds, roster_fold[lookup])):
        raise ValueError("Vehicle missing or crossing folds")
    last = np.r_[ids[1:] != ids[:-1], True]
    ages = age_scores(data["cutoff"])
    if (data["last"].dtype != np.bool_ or not np.array_equal(data["last"], last)
            or np.any((np.diff(ages) <= 0) & ~last[:-1])):
        raise ValueError("Invalid cutoff order or last marker")
    copies = np.bincount(lookup, minlength=len(roster))[lookup]
    if (copies.max() > 3 or data["weight"].shape != ids.shape
            or not np.allclose(data["weight"], 1 / copies, rtol=0, atol=1e-12)):
        raise ValueError("Invalid vehicle weights")
    if not np.isin(data["target"], [0, 1]).all():
        raise ValueError("Invalid binary target")
    parts = {}
    for fold in FOLDS:
        train = np.flatnonzero(folds != fold)
        hold = np.flatnonzero((folds == fold) & last)
        if not len(hold) or len(np.unique(data["target"][train])) != 2:
            raise ValueError("Empty holdout or single-class training fold")
        parts[fold] = (train, hold)
    return parts


def summarize(data, hold, scores):
    ids = data["vehicle"][hold]
    truth = data["target"][hold]
    stats = evaluate(ids, zip(ids, scores, strict=True), zip(ids, truth, strict=True))
    # Training TTE yields binary outcomes, not the five official classes.
    return {k: v for k, v in stats.items() if k not in ("recall_1_3", "recall_4")}


def average(rows, key):
    values = [row[key] for row in rows]
    if len(values) != len(FOLDS) or any(value is None for value in values):
        raise ValueError(f"Undefined three-fold metric: {key}")
    return sum(values) / len(values)


def choose(results):
    """Only compare full M variants. No rounding, pooling, or ablation feedback."""
    def priority(name):
        return (results[name]["mean_recall"], results[name]["mean_ap"], -CANDIDATES[name])
    return max(CANDIDATES, key=priority)


def atomic_json(path, record):
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def fold_scores(folder, name, fold, model, data, train, hold):
    """Resume only verified predictions from the same input and code fingerprint."""
    stem = folder / f"{name}-fold{fold}"
    path, meta = stem.with_suffix(".npz"), stem.with_suffix(".json")
    ids = data["vehicle"][hold]
    identity = {"run": folder.name, "name": name, "fold": fold, "kind": model.kind,
                "leaves": model.estimator.max_leaf_nodes if model.kind.startswith("M") else None}
    if meta.exists():
        saved = json.loads(meta.read_text(encoding="utf-8"))
        if saved.get("identity") != identity:
            raise ValueError("Checkpoint identity mismatch")
        if digest(path) != saved["sha256"]:
            raise ValueError(f"Prediction digest mismatch: {name} fold {fold}")
        with np.load(path, allow_pickle=False) as cache:
            if (not np.array_equal(cache["vehicle"], ids) or
                    not np.array_equal(cache["target"], data["target"][hold])):
                raise ValueError("Prediction cohort mismatch")
            return cache["score"]
    start = time.perf_counter()
    scores = model.fit(data, train).score(data, hold)
    if scores.shape != ids.shape or not np.isfinite(scores).all():
        raise ValueError("Incomplete or non-finite score")
    pending = stem.with_suffix(".part.npz")
    np.savez(pending, vehicle=ids, target=data["target"][hold], score=scores)
    pending.replace(path)
    atomic_json(meta, {"identity": identity, "sha256": digest(path),
                       "fit_and_score_s": time.perf_counter() - start})
    return scores


def run(data, folder):
    partitions = splits(data)
    folder.mkdir(parents=True, exist_ok=True)
    results = {}

    def measure(name, kind, leaves=None):
        rows = []
        for fold, (train, hold) in partitions.items():
            scores = fold_scores(folder, name, fold, FleetModel(kind, leaves),
                                  data, train, hold)
            stats = summarize(data, hold, scores)
            rows.append({"fold": fold, **stats})
            print(f"{name} fold={fold} tp={stats['tp']} k={stats['k']} "
                  f"recall={stats['recall_at_5pct']} AP={stats['ap']}", flush=True)
        results[name] = {"folds": rows, "mean_recall": average(rows, "recall_at_5pct"),
                         "mean_ap": average(rows, "ap")}

    with threadpool_limits(limits=4, user_api="openmp"), threadpool_limits(limits=1, user_api="blas"):
        for baseline in BASELINES:
            measure(baseline, baseline)
        for name, leaves in CANDIDATES.items():
            measure(name, "M", leaves)
        winner = choose(results)
        for kind in ABLATIONS:
            measure(kind, kind, CANDIDATES[winner])
    return {"selected": winner, "max_leaf_nodes": CANDIDATES[winner], "models": results}


def provenance(profile):
    if digest(ROOT / "docs/EVAL.md") != PROTOCOL:
        raise ValueError("Frozen protocol changed")
    pins = read_pins()
    if profile["inputs"] != {name: pins[name] for name in TRAIN}:
        raise ValueError("Snapshot lineage mismatch")
    files = ("fleet/cv.py", "fleet/models.py", "fleet/metrics.py", "fleet/snapshots.py",
             "requirements.lock")
    return {"snapshot": profile["sha256"], "protocol": PROTOCOL, "numpy": np.__version__,
            "sklearn": sklearn.__version__, "code": {f: digest(ROOT / f) for f in files}}


def main():
    output = ROOT / "artifacts" / "cv"
    output.mkdir(parents=True, exist_ok=True)
    with exclusive(output / "cv.lock"):
        data, profile = load_snapshots(TARGET)
        source = provenance(profile)
        fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
        folder = output / fingerprint
        results = run(data, folder)
        if provenance(profile) != source:
            raise ValueError("Evaluation files changed during processing")
        atomic_json(folder / "summary.json", {"source": source, **results})
        print(f"Selected {results['selected']}. Report: {folder / 'summary.json'}")


if __name__ == "__main__":
    main()
