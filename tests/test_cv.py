"""Regression contracts for training-only vehicle-fold evaluation."""
import numpy as np
import pytest

from fleet import cv
from fleet.models import FleetModel, numeric


def tiny(n=90, width=2):
    rng = np.random.default_rng(42)
    ids = np.arange(n)
    vehicles = np.repeat(ids, 2)
    target = ((vehicles // 3) % 5 == 0).astype(int)
    clock = np.tile([[1, 1, np.nan], [3, 2, 2]], (n, 1))
    readings = rng.normal(size=(n * 2, width))
    readings[:, 0] += target
    readings[::9, 0] = np.nan
    return {
        "vehicle": vehicles, "fold": vehicles % 3, "roster": ids, "roster_fold": ids % 3,
        "last": np.tile([False, True], n), "cutoff": np.tile(["1.0", "3.00"], n),
        "weight": np.full(2 * n, 0.5), "target": target, "clock": clock, "latest": readings,
        "delta": readings + 2, "rate": readings / 2,
        "mean5": readings - 3, "missing": np.isnan(readings).astype(float),
        "specs": np.array([["Cat" + str(v % 3)] * 8 for v in vehicles])
    }


def test_training_uses_all_snapshots_holdout_uses_only_last_per_vehicle():
    data = tiny()
    partitions = cv.splits(data)
    assert set(partitions) == {0, 1, 2}
    for fold, (train, hold) in partitions.items():
        assert (len(train), len(hold)) == (120, 30)
        assert set(data["fold"][train]) == {0, 1, 2} - {fold}
        assert not set(data["vehicle"][train]) & set(data["vehicle"][hold])
        assert data["last"][hold].all()
        assert data["weight"][train].sum() == 60


@pytest.mark.parametrize("key,index,value,reason", [
    ("weight", 0, 1.0, "weights"), ("last", 0, True, "marker"),
    ("last", 1, False, "marker"), ("fold", 1, 2, "folds"),
    ("roster_fold", 0, 1, "folds"), ("cutoff", 0, "3", "cutoff"),
    ("target", 0, 2, "binary"), ("roster", 0, 1, "roster")
])
def test_invalid_snapshot_rejected_before_fit(key, index, value, reason):
    data = tiny()
    data[key][index] = value
    with pytest.raises(ValueError, match=reason):
        cv.splits(data)


def test_feature_allowlist_and_ablation():
    data = tiny(width=105)
    data["in_study_repair"] = np.full(180, 1234567)
    for kind, width in {"B1": 3, "B2": 106, "M": 528, "M1": 213, "M2": 421}.items():
        x = numeric(data, [0, 1], kind)
        assert x.shape == (2, width)
        assert not (x == 1234567).any()
    rows = [2, 3]
    x1, x2 = (numeric(data, rows, name) for name in ("M1", "M2"))
    data["delta"][:] = 500
    data["rate"][:] = 100
    data["mean5"][:] = 200
    np.testing.assert_equal(numeric(data, rows, "M1"), x1)
    assert not np.array_equal(numeric(data, rows, "M2"), x2)
    x2 = numeric(data, rows, "M2")
    data["missing"][:] = 1
    data["clock"][:, 1:] = 700
    np.testing.assert_equal(numeric(data, rows, "M2"), x2)


def test_fit_has_no_holdout_data_and_unseen_categories_are_safe():
    data = tiny()
    train, hold = cv.splits(data)[0]
    data["latest"][train, 1] = np.nan
    data["latest"][hold, :] = 1e6
    model = FleetModel("B2").fit(data, train)
    assert all(set(cats) == {"Cat1", "Cat2"} for cats in model.encoder.categories_)
    median, scaler = model.preprocessing.steps
    assert median[1].statistics_[1] == pytest.approx(np.nanmedian(data["latest"][train, 0]))
    assert median[1].statistics_[2] == 0
    assert scaler[1].mean_[2] == 0
    assert model.estimator.n_features_in_ == 3 + 2 * 8
    query = {k: data[k] for k in ["specs", "clock", "latest"]}
    assert np.isfinite(model.score(query, hold)).all()


def test_model_parameters_and_training_weights(monkeypatch):
    data = tiny()
    train, _ = cv.splits(data)[0]
    with pytest.raises(ValueError):
        FleetModel("M", 63)
    for kind in ("M", "M1", "M2"):
        params = FleetModel(kind, 31).estimator.get_params()
        assert params["max_leaf_nodes"] == 31
        assert params["early_stopping"] is False
        assert params["l2_regularization"] == 1.0
        assert params["random_state"] == 42 and params["max_iter"] == 150
        assert params["learning_rate"] == 0.08 and params["min_samples_leaf"] == 20
    model = FleetModel("B1")
    assert model.encoder is None
    assert model.estimator.max_iter == 2000
    seen = []
    def check(x, y, sample_weight):
        seen.append(len(x))
        np.testing.assert_array_equal(y, data["target"][train])
        np.testing.assert_array_equal(sample_weight, data["weight"][train])
    monkeypatch.setattr(model.estimator, "fit", check)
    model.fit(data, train)
    assert seen == [120]


def test_selection_order():
    metrics = {"M-15": {"mean_recall": 0.2, "mean_ap": 0.1},
               "M-31": {"mean_recall": 0.2, "mean_ap": 0.1},
               "M1": {"mean_recall": 0.8, "mean_ap": 0.6}}
    assert cv.choose(metrics) == "M-15"
    metrics["M-31"]["mean_ap"] += 0.01
    assert cv.choose(metrics) == "M-31"
    metrics["M-15"]["mean_recall"] += 1e-8
    assert cv.choose(metrics) == "M-15"
    with pytest.raises(ValueError):
        cv.average([{"recall": 0.1}, {"recall": None}, {"recall": 0.0}], "recall")


def test_resume_and_integrity(tmp_path, monkeypatch):
    data = tiny()
    result = cv.run(data, tmp_path)
    assert result["max_leaf_nodes"] in (15, 31)
    assert set(result["models"]) == {"B0", "B1", "B2", "M-15", "M-31", "M1", "M2"}
    for values in result["models"].values():
        assert len(values["folds"]) == 3
        for row in values["folds"]:
            assert row["k"] == 1 and row["vehicles"] == 30
            assert "recall_1_3" not in row and "recall_4" not in row
    monkeypatch.setattr(FleetModel, "fit", lambda *_: pytest.fail("cache not used"))
    assert cv.run(data, tmp_path) == result
    (tmp_path / "B1-fold1.npz").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="digest mismatch"):
        cv.run(data, tmp_path)


@pytest.mark.parametrize("key", ["target", "specs", "clock", "cutoff", "delta", "mean5", "rate", "latest", "missing"])
def test_extra_rows_must_not_shift_labels_or_features(key):
    data = tiny()
    data[key] = np.concatenate([data[key][:1], data[key]])
    with pytest.raises(ValueError, match="shape"):
        cv.splits(data)


def test_checkpoint_cannot_change_its_identity(tmp_path):
    data = tiny()
    train, hold = cv.splits(data)[0]
    cv.fold_scores(tmp_path, "B0", 0, FleetModel("B0"), data, train, hold)
    for suffix in (".json", ".npz"):
        (tmp_path / ("M-31-fold0" + suffix)).write_bytes(
            (tmp_path / ("B0-fold0" + suffix)).read_bytes())
    with pytest.raises(ValueError, match="identity"):
        cv.fold_scores(tmp_path, "M-31", 0, FleetModel("M", 31), data, train, hold)


def test_ablation_cache_binds_chosen_leaves_and_run(tmp_path):
    data = tiny()
    train, hold = cv.splits(data)[0]
    cv.fold_scores(tmp_path, "M2", 0, FleetModel("M2", 15), data, train, hold)
    other = tmp_path / "other"
    other.mkdir()
    for suffix in (".json", ".npz"):
        (other / ("M2-fold0" + suffix)).write_bytes((tmp_path / ("M2-fold0" + suffix)).read_bytes())
    for folder, leaves in [(tmp_path, 31), (other, 15)]:
        with pytest.raises(ValueError, match="identity"):
            cv.fold_scores(folder, "M2", 0, FleetModel("M2", leaves), data, train, hold)
