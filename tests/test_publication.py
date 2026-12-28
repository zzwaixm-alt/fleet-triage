"""A pair of partitions must be published atomically with intact cutoffs."""
import csv
import sqlite3
from contextlib import closing

import pytest

from fleet.ingest import HEADER, SENSORS, normalize
from fleet.scheduler import run_once, digest


def fixture(folder, invalid=None, offset=0):
    pins = {}
    for i, split in enumerate(("train", "validation")):
        file = folder / f"{split}_operational_readouts.csv"
        vid = 1 + i + offset
        with file.open("w", encoding="utf-8", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(HEADER)
            writer.writerow([vid, 1, *([0] * len(SENSORS))])
            if split == "validation" and invalid:
                time, reading = (1, 23) if invalid == "conflict" else (2, "broken")
                writer.writerow([vid, time, reading, *([0] * (len(SENSORS) - 1))])
        pins[file.name] = digest(file)
    return pins


def published(folder):
    with closing(sqlite3.connect(folder / "runs.db")) as db:
        return db.execute("SELECT split,sha,run_id FROM published ORDER BY split").fetchall()


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_validation_failure_does_not_publish_a_mixed_pair(tmp_path, existing, error):
    dest = tmp_path / "artifacts"
    old = []
    if existing:
        run_once(tmp_path, dest, fixture(tmp_path))
        old = published(dest)
    pins = fixture(tmp_path, offset=10)
    def crash(src, dst):
        if src.name.startswith("validation"):
            raise error
        return normalize(src, dst)
    with pytest.raises(error):
        run_once(tmp_path, dest, pins, worker=crash)
    assert published(dest) == old
    run_once(tmp_path, dest, pins)
    assert [row[1] for row in published(dest)] == list(pins.values())


@pytest.mark.parametrize("mode", ["conflict", "bad_last"])
def test_invalid_validation_cutoff_cannot_publish(tmp_path, mode):
    dest = tmp_path / "artifacts"
    with pytest.raises(ValueError, match="cutoff"):
        run_once(tmp_path, dest, fixture(tmp_path, mode))
    assert published(dest) == []


def test_leading_zero_is_not_a_duplicate(tmp_path):
    fixture(tmp_path)
    file = tmp_path / "train_operational_readouts.csv"
    with file.open("a", encoding="utf-8", newline="") as fp:
        csv.writer(fp).writerow(["01", 1, *([0] * len(SENSORS))])
    stats = normalize(file, tmp_path / "snap")
    assert (stats["accepted"], stats["duplicate"], stats["isolated"]) == (1, 0, 1)
