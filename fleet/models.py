"""Fixed estimators and fold-local transforms for EVAL v1."""
from __future__ import annotations

import warnings

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.exceptions import ConvergenceWarning
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .snapshots import age_scores

# The only permitted inputs. In particular, neither vehicle IDs nor sampling weights
# or outcome metadata may enter the feature matrix.
NUMERIC = {
    "B1": ("clock",),
    "B2": ("age", "latest"),
    "M": ("clock", "latest", "delta", "rate", "mean5", "missing"),
    "M1": ("clock", "latest", "missing"),
    "M2": ("age", "latest", "delta", "rate", "mean5"),
}
LEAVES = (15, 31)


def numeric(data, indices, kind):
    return np.column_stack([
        data["clock"][indices, :1] if key == "age" else data[key][indices]
        for key in NUMERIC[kind]
    ])


class FleetModel:
    """Fit on a row subset, then score any matching batch without accessing its target."""

    def __init__(self, kind, leaves=None):
        if kind not in ("B0", *NUMERIC):
            raise ValueError(f"Unknown model: {kind}")
        self.kind = kind
        self.encoder = None
        if kind.startswith("M"):
            if leaves not in LEAVES:
                raise ValueError("Only the two frozen leaf budgets are permitted")
            self.estimator = HistGradientBoostingClassifier(
                learning_rate=0.08, max_iter=150, max_leaf_nodes=leaves,
                min_samples_leaf=20, l2_regularization=1.0, early_stopping=False,
                random_state=42,
            )
        else:
            if leaves is not None:
                raise ValueError("Leaf budgets are invalid for baselines")
            if kind != "B0":
                self.estimator = LogisticRegression(
                    C=1.0, penalty="l2", solver="lbfgs", max_iter=2000, random_state=42
                )
        if kind != "B0":
            self.preprocessing = make_pipeline(
                SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler()
            )
            if kind != "B1":
                self.encoder = OneHotEncoder(handle_unknown="ignore", sparse_output=False)

    def _matrix(self, data, indices, fit):
        x = numeric(data, indices, self.kind)
        transform = self.preprocessing
        x = transform.fit_transform(x) if fit else transform.transform(x)
        if self.encoder is not None:
            spec = data["specs"][indices]
            codes = self.encoder.fit_transform(spec) if fit else self.encoder.transform(spec)
            x = np.column_stack((x, codes))
        return x

    def fit(self, data, indices):
        if self.kind != "B0":
            x = self._matrix(data, indices, fit=True)
            with warnings.catch_warnings():
                warnings.simplefilter("error", ConvergenceWarning)
                self.estimator.fit(x, data["target"][indices], sample_weight=data["weight"][indices])
        return self

    def score(self, data, indices):
        if self.kind == "B0":
            return age_scores(data["cutoff"][indices])
        return self.estimator.predict_proba(self._matrix(data, indices, fit=False))[:, 1]
