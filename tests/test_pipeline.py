import csv

import pytest

from fleet.demo import run
from fleet.ingest import HEADER, SENSORS, connection, normalize


def write(path, rows, header=HEADER):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for vid, t, value in rows:
            writer.writerow([vid, t, value] + [0] * (len(SENSORS) - 1))


def test_synthetic_e2e(tmp_path):
    summary = run(tmp_path)
    assert summary == run(tmp_path)
    assert summary["source"] == "synthetic-only"
    assert summary["batch"]["input"] == 904
    assert summary["batch"]["accepted"] == 900
    assert summary["batch"]["duplicate"] == 1
    assert summary["batch"]["isolated"] == 3
    assert summary["replay_inserted"] == 0
    assert summary["metrics"]["k"] == len(set(summary["review_queue"])) == 5
    assert min(summary["review_queue"]) >= 200
    assert summary["batch"]["late"] > 0


def test_invalid_rows_and_reconciliation(tmp_path):
    source = tmp_path / "a.csv"
    folder = tmp_path / "snap"
    write(source, [(1, 15, 2.1), (1, 3, None), (1, 2, 0), (1, 2, 0),
                   (2, 10, 4), (2, 10, 5), ("", 1, 1), (4, "", 1), (5, 1, "inf"),
                   ("1.3", 8, 4), (7, -1, 6), (7, 1, "broken")])
    s = normalize(source, folder)
    assert (s["input"], s["accepted"], s["duplicate"], s["isolated"]) == (12, 3, 1, 8)
    assert s["out_of_order"] == 2 and s["late"] == 1
    with connection(tmp_path / "work") as db:
        rows = db.execute('SELECT source_row, "171_0", late FROM read_parquet(?) ORDER BY time_step',
                          [str(folder / "readouts.parquet")]).fetchall()
        assert rows == [(4, 0.0, True), (3, None, False), (2, 2.1, False)]
        reasons = dict(db.execute("SELECT reason,count(*) FROM read_parquet(?) GROUP BY reason",
                                  [str(folder / "exceptions.parquet")]).fetchall())
        assert reasons == dict(conflict=2, null_key=2, bad_time=1, bad_value=2, duplicate=1, bad_id=1)


def test_schema_and_integrity(tmp_path):
    source = tmp_path / "a.csv"
    folder = tmp_path / "snap"
    write(source, [], header=HEADER[:-1])
    with pytest.raises(ValueError, match="columns"):
        normalize(source, folder)
    write(source, [(5, 1, 3)])
    assert normalize(source, folder)["inserted"] == 1
    write(source, [(6, 1, 3)])
    with pytest.raises(ValueError, match="different batch"):
        normalize(source, folder)
    write(source, [(5, 1, 3)])
    (folder / "readouts.parquet").write_bytes(b"bad")
    with pytest.raises(ValueError, match="artifacts"):
        normalize(source, folder)
