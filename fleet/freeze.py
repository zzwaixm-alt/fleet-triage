"""Fit the single selected configuration on training snapshots and seal its scores."""
from __future__ import annotations

import hashlib
import json
import platform
import time

import numpy as np
import scipy
from threadpoolctl import threadpool_limits

from . import cv, frozen
from .download import ROOT, digest
from .metrics import rank
from .models import FleetModel, NUMERIC
from .scheduler import exclusive
from .snapshots import TARGET, load_snapshots

OUTPUT = ROOT / "artifacts" / "models"
REPORT = ROOT / "reports" / "training_cv.json"
CV_HASH = "0d111da2a423d2a6a5f41d37c5a9d70a8be1eba82dc25fb9c9d384881f58b062"
LEAVES = 15


def validate_selection(report, source):
    if report["source"] != source:
        raise ValueError("Cross-validation source mismatch")
    if (cv.choose(report["models"]) != "M-15" or report["selected"] != "M-15"
            or report["max_leaf_nodes"] != LEAVES):
        raise ValueError("Unexpected model selection")


def provenance(profile):
    raw = REPORT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != CV_HASH:
        raise ValueError("Training report changed")
    source = cv.provenance(profile)
    validate_selection(json.loads(raw), source)
    if (json.loads((TARGET / "profile.json").read_text(encoding="utf-8")) != profile
            or digest(TARGET / profile["file"]) != source["snapshot"]):
        raise ValueError("Training snapshot changed")
    files = ("fleet/freeze.py", "fleet/frozen.py", "fleet/ingest.py", "fleet/audit.py")
    return {"cv": source, "cv_report": CV_HASH, "inputs": profile["inputs"],
            "code": {f: digest(ROOT / f) for f in files},
            "python": platform.python_version(), "scipy": scipy.__version__,
            "max_leaf_nodes": LEAVES, "format": frozen.FORMAT}


def export_tree(predictor):
    # Pinned sklearn 1.7.2. Each value already incorporates the learning rate.
    nodes = predictor.nodes
    if nodes["is_categorical"].any():
        raise ValueError("Only numeric splits supported")
    tree = []
    for i, node in enumerate(nodes):
        if node["is_leaf"]:
            tree.append([0, 0.0, i, i, float(node["value"])])
        else:
            tree.append([int(node["feature_idx"]), float(node["num_threshold"]),
                         int(node["left"]), int(node["right"]), 0.0])
    return tree


def export(model):
    estimator = model.estimator
    median, scaler = model.preprocessing
    categories = [] if model.encoder is None else [c.tolist() for c in model.encoder.categories_]
    prep = {"median": median.statistics_.tolist(), "mean": scaler.mean_.tolist(),
            "scale": scaler.scale_.tolist(), "categories": categories}
    names = frozen.columns(model.kind, categories)
    if len(names) != estimator.n_features_in_ or estimator.classes_.tolist() != [0, 1]:
        raise ValueError("Unexpected feature or class layout")
    if model.kind.startswith("M"):
        params = {"intercept": float(estimator._baseline_prediction.item()),
                  "trees": [export_tree(tree) for (tree,) in estimator._predictors]}
    else:
        params = {"intercept": float(estimator.intercept_.item()), "coef": estimator.coef_[0].tolist()}
    return {"kind": model.kind, "columns": names, "preprocessing": prep,
            "preprocessing_sha256": frozen.fingerprint(prep), "parameters": params,
            "parameters_sha256": frozen.fingerprint(params)}


def compare(data, scores, reference):
    """Check all raw scores and the entire last-selected snapshot order, not labels."""
    last = data["last"]
    cars = data["vehicle"][last]
    checks = {}
    for kind in frozen.KINDS:
        values, baseline = scores[kind], reference[kind]
        order = rank(zip(cars, values[last], strict=True))
        if (not np.allclose(values, baseline, rtol=1e-12, atol=1e-14)
                or order != rank(zip(cars, baseline[last], strict=True))):
            raise ValueError(f"Offline parity failed: {kind}")
        checks[kind] = {"max_abs_error": float(np.abs(values - baseline).max()),
                        "score_sha256": frozen.array_hash(values),
                        "order_sha256": frozen.fingerprint(order)}
    return checks


def fit(data, batch, source):
    ix = np.arange(len(data["vehicle"]))
    models = {}
    reference = {"B0": FleetModel("B0").score(batch, ix)}
    for kind in NUMERIC:
        model = FleetModel(kind, LEAVES if kind.startswith("M") else None).fit(data, ix)
        models[kind] = export(model)
        reference[kind] = model.score(batch, ix)
        print(f"Fitted {kind} on {len(ix)} snapshots", flush=True)
    training = {"rows": len(ix), "vehicles": int(data["last"].sum()),
                "weight_sha256": frozen.array_hash(data["weight"])}
    bundle = {"format": frozen.FORMAT, "source": source, "schema": frozen.schema(),
              "models": models, "training": training}
    bundle["checks"] = compare(data, frozen.score(bundle, batch, frozen.schema()), reference)
    return bundle


def verify(path, expected, data, batch, source):
    # Exercise the same loader and entry point as a separate offline consumer.
    bundle = frozen.load(path, expected)
    if (bundle["source"] != source
            or bundle["training"]["weight_sha256"] != frozen.array_hash(data["weight"])
            or bundle["training"]["rows"] != len(data["vehicle"])
            or bundle["training"]["vehicles"] != int(data["last"].sum())):
        raise ValueError("Training bundle identity mismatch")
    scores = frozen.score(bundle, batch, frozen.schema())
    last = data["last"]
    for kind, values in scores.items():
        check = bundle["checks"][kind]
        order = rank(zip(data["vehicle"][last], values[last], strict=True))
        if (frozen.array_hash(values) != check["score_sha256"]
                or frozen.fingerprint(order) != check["order_sha256"]):
            raise ValueError(f"Reloaded score or ranking changed: {kind}")
    print(f"Verified {len(batch['cutoff']) * len(scores)} scores, "
          f"{int(last.sum())} ranked vehicles per method", flush=True)


def publish(data, output, read_source):
    source = read_source()
    cv.splits(data)  # reuse the weight, cohort, ordering and shape checks
    batch = {key: data[key] for key in frozen.FIELDS}
    frozen.validate(batch, frozen.schema())
    folder = output / frozen.fingerprint(source)
    folder.mkdir(parents=True, exist_ok=True)
    existing = list(folder.glob("*.json"))
    with threadpool_limits(limits=4, user_api="openmp"), threadpool_limits(limits=1, user_api="blas"):
        if existing:
            if len(existing) != 1:
                raise ValueError("Ambiguous model directory")
            path = existing[0]
            verify(path, path.stem, data, batch, source)
            if read_source() != source:
                raise ValueError("Inputs changed during verification")
            print("Verified existing model without refitting")
            return path

        pending = folder / "bundle.part"
        raw = frozen.encode(fit(data, batch, source))
        expected = hashlib.sha256(raw).hexdigest()
        pending.write_bytes(raw)
        verify(pending, expected, data, batch, source)
        if read_source() != source:
            raise ValueError("Inputs changed before publication")
        path = folder / f"{expected}.json"
        pending.rename(path)
        return path


def main():
    start = time.perf_counter()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with exclusive(OUTPUT / "models.lock"), exclusive(TARGET / "write.lock"):
        data, profile = load_snapshots(TARGET)
        path = publish(data, OUTPUT, lambda: provenance(profile))
        print(f"Bundle: {path}\nBytes: {path.stat().st_size}, elapsed: {time.perf_counter()-start:.2f}s")


if __name__ == "__main__":
    main()
