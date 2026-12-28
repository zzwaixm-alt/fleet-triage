import csv
from pathlib import Path

import pytest

from fleet import audit


def save(path: Path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row + [0] * (len(header) - len(row)))


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    for split, vid in (("train", 0), ("validation", 10)):
        monkeypatch.setitem(audit.EXPECTED, split, (1, 2))
        save(tmp_path / f"{split}_operational_readouts.csv", audit.HEADER,
             [[vid, 3.5], [vid, 4]])
        save(tmp_path / f"{split}_specifications.csv", audit.SPECS, [[vid]])
    save(tmp_path / "train_tte.csv", audit.TTE, [[0, 50, 1]])
    save(tmp_path / "validation_labels.csv", audit.LABELS, [[10, "withheld"]])
    return tmp_path


def test_only_uses_development_keys(tiny):
    result = audit.inspect(tiny, tiny / "scratch")
    assert result["shared_vehicle_ids"] == 0
    assert result["validation"] == {"vehicles": 1, "readouts": 2, "extra_same_time_rows": 0}


@pytest.mark.parametrize("rows,reason", [([[9]], "unmatched"), ([[10], [10]], "Duplicate"),
                                         ([["not_an_id"]], "invalid vehicle")])
def test_audit_refuses_unpaired_tables(tiny, rows, reason):
    save(tiny / "validation_labels.csv", audit.LABELS, rows)
    with pytest.raises(ValueError, match=reason):
        audit.inspect(tiny, tiny / "scratch")


def test_cross_partition_collision(tiny):
    save(tiny / "validation_operational_readouts.csv", audit.HEADER, [[0, 3], [0, 5]])
    save(tiny / "validation_specifications.csv", audit.SPECS, [[0]])
    save(tiny / "validation_labels.csv", audit.LABELS, [[0]])
    with pytest.raises(ValueError, match="collisions"):
        audit.inspect(tiny, tiny / "scratch")
