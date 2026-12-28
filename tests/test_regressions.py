"""Regression cases from the independent phase 1 review."""
import json
from decimal import localcontext
from pathlib import Path
import subprocess
import sys

import pytest

from fleet import download
from fleet.metrics import evaluate, label, sample_times


@pytest.mark.parametrize("bad", [None, "", "z" * 64, "f" * 63, "missing"])
def test_incomplete_source_pins_fail_before_any_request(tmp_path, monkeypatch, bad):
    (tmp_path / "docs").mkdir()
    pins = dict.fromkeys(download.FILES, "1" * 64)
    if bad == "missing":
        pins.pop("validation_labels.csv")
    else:
        pins["validation_labels.csv"] = bad
    (tmp_path / "docs/scania-v3.json").write_text(json.dumps(pins))
    monkeypatch.setattr(download, "ROOT", tmp_path)
    monkeypatch.setattr(download, "RAW", tmp_path / "out")
    monkeypatch.setattr(download, "check_policy", lambda *_: pytest.fail("must not hit network"))
    monkeypatch.setattr(sys, "argv", ["download"])
    with pytest.raises(ValueError, match="manifest"):
        download.main()


def test_refuse_unpinned_completed_partial(tmp_path, monkeypatch):
    name = "train_tte.csv"
    monkeypatch.setitem(download.FILES, name, 5)
    (tmp_path / (name + ".part")).write_bytes(b"junk!")
    with pytest.raises(ValueError, match="unpinned"):
        download.fetch(tmp_path, name)
    assert not (tmp_path / name).exists()


def test_no_rounding_at_window_boundary():
    assert label(0, "48." + "0" * 27 + "1", 1) == (0, "observed_negative")
    with localcontext() as ctx:
        ctx.prec = 2
        assert label("0.1", "48.11", 1) == (0, "observed_negative")
        assert sample_times(100, range(1, 9)) == [2, 6, 7]


def test_average_precision_uses_actual_scores():
    assert evaluate([2, 3], [(2, 0.5), (3, 0.5)], [(2, 1), (3, 0)])["ap"] == 0.5


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell environment contract")
def test_pip_install_targets_ignored():
    root = Path(__file__).resolve().parents[1]
    cmd = ("$env:PIP_PREFIX=$env:PIP_USER=$env:PIP_TARGET='sentinel'; "
           ". ./scripts/env.ps1; "
           "if($env:PIP_PREFIX -or $env:PIP_USER -or $env:PIP_TARGET){exit 1}")
    subprocess.run(["pwsh.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
                   cwd=root, check=True)
