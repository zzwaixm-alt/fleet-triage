"""Full refit uses synthetic data here. No raw, validation or final paths."""
import json

import numpy as np
import pytest

from fleet import freeze, frozen
from fleet.cv import splits
from fleet.download import digest
from fleet.ingest import SENSORS
from fleet.models import FleetModel
from fleet.snapshots import BLOCKS


def sample():
    rng = np.random.default_rng(42)
    ids = np.arange(45)
    copies = 1 + ids // 3 % 3
    cars = np.repeat(ids, copies)
    n = len(cars)
    age = np.concatenate([np.arange(1, c + 1) for c in copies])
    y = (cars % 5 == 0).astype(int)
    x = rng.normal(size=(n, len(SENSORS)))
    x[:, 1] += y * 2
    x[::5, 1] = np.nan
    x[:, 0] = np.nan
    return {
        "vehicle": cars, "roster": ids, "roster_fold": ids % 3, "fold": cars % 3,
        "weight": 1 / copies[cars], "last": age == copies[cars], "target": y,
        "clock": np.column_stack((age, age, np.where(age == 1, np.nan, 1))),
        "cutoff": age.astype(str), "latest": x, "delta": x * 3, "mean5": x + 1,
        "rate": x / 3, "missing": np.isnan(x).astype(float),
        "specs": np.array([[f"C{i}_{v % 4}" for i in range(8)] for v in cars]),
    }


def batch(data):
    return {k: data[k].copy() for k in ("clock", "cutoff", "specs", *BLOCKS)}


def test_full_fit_only_and_reload(tmp_path, monkeypatch):
    data = sample()
    splits(data)
    trained = {}
    fit = FleetModel.fit

    def capture(self, arrays, ix):
        assert arrays is data
        np.testing.assert_array_equal(ix, np.arange(90))
        trained[self.kind] = fit(self, arrays, ix)
        return self

    monkeypatch.setattr(FleetModel, "fit", capture)
    path = freeze.publish(data, tmp_path, lambda: {"run": "fixture"})
    assert list(trained) == ["B1", "B2", "M", "M1", "M2"]
    bundle = frozen.load(path, path.stem)
    assert bundle["training"]["vehicles"] == 45
    assert bundle["training"]["rows"] == 90
    assert bundle["training"]["weight_sha256"] == frozen.array_hash(data["weight"])
    assert set(bundle["checks"]) == set(frozen.KINDS)
    assert len(bundle["models"]["M"]["columns"]) == 528 + 32
    assert bundle["models"]["B1"]["columns"] == ["age", "history_size", "last_interval"]
    for kind in ("M", "M1", "M2"):
        assert trained[kind].estimator.max_leaf_nodes == 15
        assert len(bundle["models"][kind]["parameters"]["trees"]) == 150

    query = batch(data)
    query["specs"][:] = "new"
    query["clock"][:, 2] = np.nan
    query["latest"][0, 0] = 99.0
    query["missing"][0, 0] = 0.0
    query["cutoff"] = query["cutoff"].astype("U32")
    query["cutoff"][:3] = ["99999999999999.0000000001", "99999999999999.0000000002",
                            "99999999999999.0000000001"]
    query["clock"][:3, 0] = query["cutoff"][:3].astype(float)
    results = frozen.score(bundle, query, frozen.schema())
    assert results["B0"][0] == results["B0"][2] < results["B0"][1]
    for key, model in trained.items():
        np.testing.assert_allclose(results[key], model.score(query, np.arange(90)),
                                   rtol=1e-12, atol=1e-14)
    monkeypatch.setattr(FleetModel, "fit", lambda *_: pytest.fail("Unexpected refit"))
    assert freeze.publish(data, tmp_path, lambda: {"run": "fixture"}) == path
    with pytest.raises(ValueError, match="digest"):
        frozen.load(path, "0" * 64)
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="digest"):
        freeze.publish(data, tmp_path, lambda: {"run": "fixture"})
    assert path.read_bytes() == b"{}"


def test_require_known_source_and_consistent_selection():
    report = json.loads(freeze.REPORT.read_text(encoding="utf-8"))
    assert digest(freeze.REPORT) == freeze.CV_HASH
    freeze.validate_selection(report, report["source"])
    with pytest.raises(ValueError, match="source"):
        freeze.validate_selection(report, {**report["source"], "snapshot": "other"})
    for bad in ({"max_leaf_nodes": 31}, {"selected": "M-31"}):
        with pytest.raises(ValueError, match="selection"):
            freeze.validate_selection({**report, **bad}, report["source"])
    report["models"]["M-31"]["mean_recall"] = 1
    with pytest.raises(ValueError, match="selection"):
        freeze.validate_selection(report, report["source"])


@pytest.mark.parametrize("bad", ["sensors", "specs", "clock", "width", "row", "label",
                                  "inf", "blank", "time", "mismatch"])
def test_bad_requests_fail_before_scoring(bad):
    query = batch(sample())
    schema = frozen.schema()
    if bad in ("sensors", "specs", "clock"):
        schema[bad].reverse()
    elif bad == "width":
        query["rate"] = query["rate"][:, :-1]
    elif bad == "row":
        query["specs"] = query["specs"][:-1]
    elif bad == "label":
        query["target"] = np.zeros(90)
    elif bad == "inf":
        query["delta"][1, 1] = np.inf
    elif bad == "blank":
        query["specs"][0, 0] = ""
    elif bad == "mismatch":
        query["clock"][0, 0] += 1
    else:
        query["cutoff"][0] = "N"
    with pytest.raises(ValueError):
        frozen.score({}, query, schema)


def test_narrow_training_arrays_never_reach_fit(tmp_path, monkeypatch):
    data = sample()
    for key in BLOCKS:
        data[key] = data[key][:, :-1]
    monkeypatch.setattr(FleetModel, "fit", lambda *_: pytest.fail("invalid trainer input"))
    with pytest.raises(ValueError, match="shape"):
        freeze.publish(data, tmp_path, lambda: {})
    assert not list(tmp_path.rglob("*.json"))


def test_source_change_stops_publication(tmp_path):
    sources = iter([{"version": i} for i in range(10)])
    with pytest.raises(ValueError, match="changed"):
        freeze.publish(sample(), tmp_path, lambda: next(sources))
    assert not list(tmp_path.rglob("*.json"))


def test_inconsistent_predictions_never_published(tmp_path, monkeypatch):
    real_score = frozen.score

    def alter(*args):
        predictions = real_score(*args)
        predictions["M"][0] += 0.01
        return predictions

    monkeypatch.setattr(frozen, "score", alter)
    with pytest.raises(ValueError, match="parity"):
        freeze.publish(sample(), tmp_path, lambda: {})
    assert not list(tmp_path.rglob("*.json"))


def test_tree_boundary_equality_goes_left():
    tree = [[0, 1.0, 1, 2, 0.0], [0, 0.0, 1, 1, 4.0], [0, 0.0, 2, 2, -2.0]]
    x = np.array([[1.0], [np.nextafter(1.0, 2)]])
    np.testing.assert_array_equal(frozen.tree_values(tree, x), [4.0, -2.0])
    tree[0][2] = 0
    with pytest.raises(ValueError):
        frozen.tree_values(tree, x)


@pytest.mark.parametrize("case", [
    "nan_count", "zero_count", "negative_count", "fraction_count", "negative_gap", "zero_gap",
    "nonbinary_mask", "nan_mask", "incorrect_mask", "late", "text_clock", "object_clock",
])
def test_sensor_contract(case):
    query = batch(sample())
    if case.endswith("_count"):
        query["clock"][0, 1] = {"nan_count": np.nan, "zero_count": 0.0,
                                 "negative_count": -2.0, "fraction_count": 1.5}[case]
    elif case.endswith("_gap"):
        query["clock"][0, 2] = -1 if case == "negative_gap" else 0
    elif case.endswith("_mask"):
        query["missing"][0, 0] = {"nonbinary_mask": 5, "nan_mask": np.nan,
                                   "incorrect_mask": 0}[case]
    elif case == "late":
        query["cutoff"] = query["cutoff"].astype("U32")
        query["cutoff"][0] = "99999999999999.0000000000"
        query["clock"][0, 0] = 99999999999998.5
    else:
        query["clock"] = query["clock"].astype(str if case == "text_clock" else object)
    with pytest.raises(ValueError):
        frozen.validate(query, frozen.schema())


@pytest.mark.parametrize("root", [
    [0.9, 1, 1, 2, 0], [0, 1, 1.5, 2, 0], [0, 1, 1, 1, 0], [0, 1, 0, 0, 9],
])
def test_bad_topology(root):
    tree = [root, [0, 0.0, 1, 1, 4.0], [0, 0.0, 2, 2, -2.0]]
    with pytest.raises(ValueError):
        frozen.tree_values(tree, np.array([[1.0]]))


def test_width_preserving_training_schema_change(monkeypatch, tmp_path):
    monkeypatch.setattr(frozen, "SENSORS", tuple(reversed(frozen.SENSORS)))
    with pytest.raises(ValueError, match="layout"):
        freeze.publish(sample(), tmp_path, lambda: {})
    assert not list(tmp_path.rglob("*.json"))
