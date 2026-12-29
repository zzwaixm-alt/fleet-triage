"""Synthetic weights shared by queue and revision integration tests."""
import numpy as np
import pytest

from fleet import freeze, frozen
from fleet.download import digest
from fleet.ingest import SENSORS


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    # Independent synthetic training cohort. No real package or external files in CI.
    n = 60
    ids = np.arange(n)
    x = np.random.default_rng(42).normal(size=(n, len(SENSORS)))
    batch = {"latest": x, "mean5": x * 2, "delta": x - 1, "rate": x / 2,
             "missing": np.zeros_like(x), "cutoff": (ids + 1).astype(str),
             "clock": np.column_stack((ids + 1, np.ones(n), np.full(n, np.nan))),
             "specs": np.full((n, 8), "TRAIN")}
    arrays = dict(batch, vehicle=ids, last=np.ones(n, dtype=bool),
                  weight=np.ones(n), target=(x[:, 1] > 0).astype(int))
    path = tmp_path_factory.mktemp("queue_model") / "test.json"
    path.write_bytes(frozen.encode(freeze.fit(arrays, batch, {"max_leaf_nodes": 15})))
    return path, digest(path)
