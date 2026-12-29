"""Label-free inference for our numeric JSON format. Never unpickle artifacts."""
from __future__ import annotations

import hashlib
import json
import re

import numpy as np
from scipy.special import expit

from .audit import SPECS
from .ingest import SENSORS
from .models import NUMERIC, numeric
from .snapshots import BLOCKS, CLOCK, age_scores

KINDS = ("B0", *NUMERIC)
FIELDS = ("clock", "cutoff", "specs", *BLOCKS)
FORMAT = "fleet-numeric-v1"


def schema():
    layout = {"clock": list(CLOCK), "sensors": list(SENSORS), "specs": list(SPECS[1:])}
    # Column order used by the published three-fold selection (214d0a8).
    if fingerprint(layout) != "7082fa96425bff1fd989ac239f33818f7480b06f4deba649304331c8fc146838":
        raise ValueError("Feature layout changed since model selection")
    return layout


def encode(record):
    return json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def fingerprint(record):
    return hashlib.sha256(encode(record)).hexdigest()


def array_hash(values):
    return hashlib.sha256(np.asarray(values, dtype="<f8").tobytes()).hexdigest()


def columns(kind, categories):
    names = []
    for block in NUMERIC[kind]:
        if block == "age":
            names.append("age")
        elif block == "clock":
            names.extend(CLOCK)
        else:
            names.extend(f"{block}.{sensor}" for sensor in SENSORS)
    if kind != "B1":
        for name, levels in zip(SPECS[1:], categories, strict=True):
            names.extend(f"{name}={value}" for value in levels)
    return names


def validate(batch, layout):
    if layout != schema() or set(batch) != set(FIELDS):
        raise ValueError("Incorrect feature layout")
    n = len(batch["cutoff"])
    if (not n or batch["cutoff"].shape != (n,) or batch["clock"].shape != (n, len(CLOCK))
            or batch["specs"].shape != (n, len(SPECS) - 1)
            or any(batch[k].shape != (n, len(SENSORS)) for k in BLOCKS)):
        raise ValueError("Invalid feature shape")
    for name in ("clock", *BLOCKS):
        if batch[name].dtype.kind not in "iuf" or np.isinf(batch[name]).any():
            raise ValueError("Non-numeric or infinite measurement")
    if (batch["cutoff"].dtype.kind != "U" or batch["specs"].dtype.kind != "U"
            or (np.char.strip(batch["specs"]) == "").any()
            or any(not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", t)
                   for t in batch["cutoff"])):
        raise ValueError("Invalid vehicle specifications or cutoff")
    age, count, gap = batch["clock"].T
    exact = batch["cutoff"].astype(np.float64)
    if (not np.all(np.abs(exact - age) <= np.spacing(exact))
            or not np.all((count >= 1) & (np.floor(count) == count))
            or np.any(gap <= 0)):
        raise ValueError("Invalid age, history size or interval")
    if not np.array_equal(batch["missing"], np.isnan(batch["latest"])):
        raise ValueError("Missing flags do not match readings")


def load(path, expected_sha256):
    """Load by a previously recorded digest, without executing artifact code."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Model digest mismatch")
    bundle = json.loads(raw)
    if (bundle["format"] != FORMAT or bundle["schema"] != schema()
            or set(bundle["models"]) != set(NUMERIC) or set(bundle["checks"]) != set(KINDS)):
        raise ValueError("Incorrect bundle schema")
    for kind, model in bundle["models"].items():
        prep = model["preprocessing"]
        if (model["kind"] != kind or model["columns"] != columns(kind, prep["categories"])
                or model["preprocessing_sha256"] != fingerprint(prep)
                or model["parameters_sha256"] != fingerprint(model["parameters"])):
            raise ValueError("Incorrect fitted model identity or content")
    return bundle


def transform(kind, prep, data):
    x = numeric(data, slice(None), kind).astype(np.float64, copy=False)
    x = np.where(np.isnan(x), prep["median"], x)
    x -= prep["mean"]
    x /= prep["scale"]
    if kind != "B1":
        # As in OneHotEncoder(handle_unknown="ignore"), unseen values produce zeroes.
        codes = [data["specs"][:, i, None] == np.asarray(levels)
                 for i, levels in enumerate(prep["categories"])]
        x = np.column_stack([x, *codes])
    if not np.isfinite(x).all():
        raise ValueError("Invalid transformed values")
    return x


def tree_values(nodes, x):
    """Child indices point forward. A terminal node points back to itself twice."""
    a = np.asarray(nodes, dtype=np.float64)
    n = len(nodes)
    if (not 1 <= n <= 29 or a.shape != (n, 5) or not np.isfinite(a).all()
            or not np.equal(a[:, [0, 2, 3]], np.trunc(a[:, [0, 2, 3]])).all()):
        raise ValueError("Invalid tree shape or indices")
    feature, threshold, left, right, value = a.T
    ix = np.arange(n)
    split = (left != ix) | (right != ix)
    children = np.concatenate((left[split], right[split]))
    if ((feature < 0).any() or (feature >= x.shape[1]).any()
            or not ((left[split] > ix[split]) & (right[split] > ix[split])).all()
            or not np.array_equal(np.sort(children), ix[1:])):
        raise ValueError("Invalid tree topology")
    f, lo, hi = (v.astype(np.intp) for v in (feature, left, right))
    # Keep only rows still travelling down the tree.
    active = np.arange(len(x))
    current = np.zeros(len(x), dtype=np.intp)
    while len(active):
        pos = current[active]
        child = np.where(x[active, f[pos]] <= threshold[pos], lo[pos], hi[pos])
        current[active] = child
        active = active[child != pos]
    return value[current]


def predict(kind, model, batch):
    x = transform(kind, model["preprocessing"], batch)
    params = model["parameters"]
    if kind.startswith("M"):
        if len(params["trees"]) != 150:
            raise ValueError("Missing boosting rounds")
        logits = np.full(len(x), params["intercept"], dtype=np.float64)
        for tree in params["trees"]:
            logits += tree_values(tree, x)
    else:
        logits = x @ np.asarray(params["coef"]) + params["intercept"]
    return expit(logits)


def score(bundle, batch, layout):
    """Pass a complete cohort, never concatenate ranks from different B0 batches."""
    validate(batch, layout)
    result = {"B0": age_scores(batch["cutoff"])}
    for kind in NUMERIC:
        values = predict(kind, bundle["models"][kind], batch)
        if values.shape != result["B0"].shape or not np.isfinite(values).all():
            raise ValueError("Invalid predictions")
        result[kind] = values
    return result
