import csv
from contextlib import closing
import sqlite3

import pytest

from fleet import scheduler
from fleet.download import digest
from fleet.ingest import HEADER, SENSORS, normalize


@pytest.fixture
def inputs(tmp_path):
    pins = {}
    for idx, split in enumerate(scheduler.PARTS):
        path = tmp_path / f"{split}_operational_readouts.csv"
        with path.open("w", newline="", encoding="utf-8") as stream:
            w = csv.writer(stream)
            w.writerow(HEADER)
            w.writerow([idx, 1] + [0] * len(SENSORS))
        pins[path.name] = digest(path)
    return tmp_path, tmp_path / "batches", pins


def test_status_and_replay(inputs):
    assert scheduler.run_once(*inputs)["train"]["inserted"] == 1
    assert scheduler.run_once(*inputs)["validation"]["inserted"] == 0
    with closing(sqlite3.connect(inputs[1] / "runs.db")) as db:
        assert db.execute("SELECT count(*) FROM runs WHERE state='ok'").fetchone() == (4,)
        assert db.execute("SELECT count(*) FROM published").fetchone() == (2,)


def test_interrupted_run_restores_before_new_commit(inputs):
    def crash(source, dest):
        normalize(source, dest)
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        scheduler.run_once(*inputs, worker=crash)
    assert scheduler.run_once(*inputs)["train"]["inserted"] == 0
    with closing(sqlite3.connect(inputs[1] / "runs.db")) as db:
        assert db.execute("SELECT state FROM runs ORDER BY id").fetchall() == [
            ("interrupted",), ("ok",), ("ok",)
        ]


def test_failure_preserves_published_batch(inputs):
    scheduler.run_once(*inputs)
    (inputs[0] / "train_operational_readouts.csv").write_text("truncated")
    with pytest.raises(ValueError, match="hash mismatch"):
        scheduler.run_once(*inputs)
    with closing(sqlite3.connect(inputs[1] / "runs.db")) as db:
        assert db.execute("SELECT state FROM runs ORDER BY id DESC LIMIT 1").fetchone() == ("failed",)
        assert db.execute("SELECT run_id FROM published WHERE split='train'").fetchone() == (1,)


def test_exclusive_lock(inputs):
    inputs[1].mkdir()
    with scheduler.exclusive(inputs[1] / "writer.lock"):
        with pytest.raises(RuntimeError, match="writer"):
            scheduler.run_once(*inputs)


def test_poller_ignores_unchanged_inputs(inputs):
    calls = []
    def pause(seconds):
        calls.append(seconds)
        if len(calls) == 2:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        scheduler.watch(*inputs, seconds=3, pause=pause)
    assert calls == [3, 3]
    with closing(sqlite3.connect(inputs[1] / "runs.db")) as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone() == (2,)
