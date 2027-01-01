"""Run a synthetic validation rehearsal without reading any official or production artifacts."""
from __future__ import annotations

import argparse
import json

import numpy as np

from . import freeze, frozen, score_seal
from .download import ROOT
from .ingest import SENSORS

OUTPUT = ROOT / "artifacts" / "seal-demo" / "v1"
N = 5046


def rng(stream):
    return np.random.default_rng(np.random.SeedSequence(42, spawn_key=(stream,)))


def roster():
    return list(range(810001, 810001 + N))


def labels():
    """Independent random classes for exercising the evaluator, unrelated to model inputs."""
    ids = rng(3).permutation(roster()).tolist()
    return [(vid, (i % 4) + 1 if i < 136 else 0) for i, vid in enumerate(ids)]


def batch(n, stream):
    generator = rng(stream)
    earlier = generator.normal(size=(n, len(SENSORS)))
    gaps = generator.integers(1, 9, size=n)
    age = gaps + generator.integers(1, 200, size=n)
    delta = generator.normal(size=earlier.shape)
    latest = earlier + delta
    return dict(clock=np.column_stack((age, np.full(n, 2), gaps)).astype(float),
                cutoff=age.astype(str), specs=np.full((n, 8), "SIM"),
                latest=latest, delta=delta, rate=delta / gaps[:, None],
                mean5=(earlier + latest)/2, missing=np.zeros_like(latest))


def predict(root):
    training = batch(80, 0)
    arrays = dict(training, vehicle=np.arange(1, 81), last=np.ones(80, dtype=bool),
                  weight=np.ones(80), target=(training["latest"][:, 0] > 0).astype(int))
    bundle = freeze.fit(arrays, training, dict(scope=score_seal.SCOPE, max_leaf_nodes=15))
    expected = frozen.fingerprint(bundle)
    model = root / "synthetic-model.json"
    with model.open("xb") as stream:
        stream.write(frozen.encode(bundle))
    loaded = frozen.load(model, expected)
    ids = rng(1).permutation(roster()).tolist()
    features = batch(N, 2)
    scores = frozen.score(loaded, features, frozen.schema())
    return dict(model_sha256=expected, cutoffs=list(zip(ids, features["cutoff"].tolist(), strict=True)),
                scores={k: list(zip(ids, v.tolist(), strict=True)) for k, v in scores.items()})


def run(root, replay=None):
    pin = replay
    if pin is None:
        pin = score_seal.seal(root, roster(), lambda: predict(root))
        print(f"Scores SHA-256 {pin}", flush=True)
    return score_seal.assess(root, pin, roster(), labels)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", metavar="SCORE_SHA256")
    try:
        report = run(OUTPUT, parser.parse_args().replay)
    except FileExistsError:
        parser.exit(1, "Attempt already reserved. Replay only with the original score digest.\n")
    print(json.dumps(report, indent=2))
