"""Low-memory integration tests using only temporary, synthetic v2 partitions."""
import csv
import json
import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import duckdb

from fleet import scheduler, validation_check as keys, validation_sensors as sensors
from fleet.download import ROOT, digest
from fleet.ingest import HEADER, SENSORS


class SensorAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / ".local" / "tmp")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.raw = self.base / "raw"
        self.raw.mkdir()
        self.ledger = self.base / "ledger"
        self.out = self.base / "checks"
        self.source = self.base / "reference.json"
        self.pins = {}
        self.replace(keys, RAW=self.raw, LEDGER=self.ledger, EXPECTED=(3, 9), V3=self.pins,
                     read_pins=lambda: {name: v[1] for name, v in self.pins.items()})
        self.replace(sensors, OUTPUT=self.out, REFERENCE=self.source)
        self.events = [(11, "1"), (33, "99999999999999.0000000002"), (11, "30"), (11, "18"),
                       (22, "0"), (11, "17.9999999999"), (33, "99999999999999.0000000001"),
                       (11, "28"), (11, "31")]
        self.data = [[str(1000 * n + j) for j in range(len(SENSORS))] for n in range(9)]
        self.data[0][:3] = ["0", "NA", ""]
        self.data[1][7] = "NaN"
        self.data[4][-1] = "null"
        self.data[-1][-1] = "1.25e-4"
        self.ref = dict(scope="scania-v3-validation-keys",
                        roster_sha256=keys.fingerprint([11, 22, 33]),
                        cutoffs_sha256=keys.fingerprint([[11, "31.0000000000", 10, 6, 3],
                                                        [22, "0.0000000000", 6, 1, 4],
                                                        [33, self.events[1][1], 3, 2, 2]]),
                        counts=dict(vehicles=3, rows=9, singletons=1, min_history=1, max_history=6,
                                    history_references=8, out_of_order=4, late=1))

    def replace(self, module, **kwargs):
        change = patch.multiple(module, **kwargs)
        change.start()
        self.addCleanup(change.stop)

    def write(self, name, header, rows):
        path = self.raw / name
        with path.open("w", newline="", encoding="utf8") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
        self.pins[name] = (path.stat().st_size, digest(path))

    def stage(self, modify=None):
        self.write(keys.SPEC, keys.audit.SPECS, [[v, *(["x"]*8)] for v in (33, 11, 22)])
        self.write(keys.READ, HEADER, [[*event, *row] for event, row in zip(self.events, self.data)])
        self.ref["inputs"] = {k: v[1] for k, v in self.pins.items()}
        self.source.write_text(json.dumps(self.ref), encoding="utf8")
        self.replace(sensors, REFERENCE_SHA=digest(self.source))
        sha = self.pins[keys.READ][1]
        folder = self.ledger / "v2" / sha
        folder.mkdir(parents=True)
        values = []
        for i, (vid, t) in enumerate(self.events):
            row = [None if x in ("", "NA", "NaN", "null") else float(x) for x in self.data[i]]
            values.append([vid, t, i + 2, i in (3, 5, 6, 7), i in (5,), *row])
        if modify:
            modify(values)
        staged = self.base / "shuffled.csv"
        with staged.open("w", newline="", encoding="utf8") as f:
            csv.writer(f).writerows(values[::-1])
        with duckdb.connect(config={"threads": 1, "memory_limit": "12MB",
                                    "temp_directory": str(self.base / "temp")}) as db:
            columns = dict(vehicle_id="BIGINT", time_step="DECIMAL(24,10)", source_row="BIGINT",
                           out_of_order="BOOLEAN", late="BOOLEAN")
            columns.update(dict.fromkeys(SENSORS, "DOUBLE"))
            db.execute(f"""CREATE TABLE observed AS SELECT * FROM read_csv(?, columns={columns!r},
                       header=false, auto_detect=false, parallel=false, buffer_size=32768,
                       max_line_size=4096)""", [str(staged)])
            db.execute("COPY observed TO ? (FORMAT PARQUET)", [str(folder / "readouts.parquet")])
            db.execute("COPY (SELECT source_row, vehicle_id, time_step, 'x' AS reason "
                       "FROM observed LIMIT 0) TO ? (FORMAT PARQUET)", [str(folder / "exceptions.parquet")])
        outputs = {p.name: digest(p) for p in folder.glob("*.parquet")}
        details = dict(input_sha256=sha, outputs=outputs, accepted=9, input=9, inserted=9, duplicate=0,
                       isolated=0, out_of_order=4, late=1)
        raw = json.dumps(details)
        (folder / "batch.json").write_text(raw, encoding="utf8")
        (self.ledger / "writer.lock").write_bytes(b"0")
        with closing(sqlite3.connect(self.ledger / "runs.db")) as db, db:
            scheduler.initialize(db)
            db.execute("INSERT INTO runs VALUES (4,'validation','v2',?,'ok','start','end',?)", (sha, raw))
            db.execute("INSERT INTO published VALUES ('validation','v2',?,4)", (sha,))

    def reject(self, stage):
        with self.assertRaises((ValueError, OSError)):
            sensors.run()
        folder, = self.out.iterdir()
        self.assertEqual([p.name for p in folder.iterdir()], ["failure.json"])
        error = json.loads((folder / "failure.json").read_bytes())
        self.assertEqual(set(error), {"stage", "error"})
        self.assertEqual(error["stage"], stage)

    def test_full_values_missing_singleton_and_exact_window(self):
        self.stage()
        folder, report = sensors.run()
        self.assertEqual([p.name for p in folder.iterdir()], ["summary.json"])
        self.assertEqual(report, json.loads((folder / "summary.json").read_bytes()))
        self.assertEqual(report["windows_sha256"],
                         keys.fingerprint([[11, [10, 4, 9, 5, 7]], [22, [6]], [33, [3, 8]]]))
        self.assertEqual(report["counts"], self.ref["counts"])
        self.assertEqual(report["cells"], dict(columns=105, total=945, finite=941, missing=4,
                                               window=840, window_missing=2, latest_missing=2))
        self.assertEqual(sensors.run()[1], report)

    def test_change_outside_window_with_both_receipts_rehashed(self):
        self.stage(lambda r: r[0].__setitem__(5, 1.0))
        self.reject("values")

    def test_cross_vehicle_swap_preserving_keys_and_totals(self):
        def swap(rows):
            rows[1][5:], rows[4][5:] = rows[4][5:], rows[1][5:]

        self.stage(swap)
        self.reject("values")

    def test_signed_zero_is_numerically_equal(self):
        self.stage(lambda rows: rows[0].__setitem__(5, -0.0))
        self.assertEqual(sensors.run()[1]["cells"]["finite"], 941)

    def test_null_to_zero(self):
        self.stage(lambda r: r[4].__setitem__(-1, 0))
        self.reject("values")

    def test_zero_to_null(self):
        self.stage(lambda r: r[0].__setitem__(5, None))
        self.reject("values")

    def test_swapped_sensor_columns(self):
        self.stage(lambda r: r[5].__setitem__(slice(11, 13), r[5][11:13][::-1]))
        self.reject("values")

    def test_nonfinite_is_not_null(self):
        self.stage(lambda r: r[0].__setitem__(6, math.nan))
        self.reject("values")

    def test_last_cell_small_change(self):
        self.stage(lambda r: r[-1].__setitem__(-1, math.nextafter(r[-1][-1], math.inf)))
        self.reject("values")

    def test_wrong_source_row(self):
        self.stage(lambda r: r[1].__setitem__(2, 2))
        self.reject("keys")

    def test_wrong_order_flag(self):
        self.stage(lambda r: r[3].__setitem__(3, False))
        self.reject("keys")

    def test_row_missing(self):
        self.stage(lambda r: r.pop())
        self.reject("keys")

    def test_cutoff_fingerprint_not_trusted(self):
        self.ref["cutoffs_sha256"] = "0" * 64
        self.stage()
        self.reject("keys")

    def test_mismatched_reference_hash(self):
        self.stage()
        self.source.write_text("{}", encoding="utf8")
        self.reject("reference")

    def test_wrong_raw_digest(self):
        self.stage()
        (self.raw / keys.READ).write_bytes(b"")
        self.reject("inputs")

    def test_wrong_publication(self):
        self.stage()
        with closing(sqlite3.connect(self.ledger / "runs.db")) as db, db:
            db.execute("UPDATE runs SET state='failed'")
        self.reject("publication")

    def test_repeat_even_outside_recent_window(self):
        self.events[-1] = (11, "1.0")
        self.stage()
        self.reject("csv")

    def test_illegal_numeric_literals(self):
        for text in ("inf", "-Infinity", "nan", "None", "Null", "1e1000", "1_0", " ", "x", " NaN "):
            with self.subTest(text=text), self.assertRaises(ValueError):
                sensors.number(text)

    def test_invalid_csv_value(self):
        self.data[0][7] = "inf"
        self.stage()
        self.reject("csv")

    def test_incomplete_column_pass_fails(self):
        for values in ([2, 2, 3], [2, 3], [1, 2, 3], [2, 3, 5]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                list(sensors.complete(((n, 0) for n in values), 3))

    def test_lookups_share_one_read_only_transaction(self):
        self.stage()
        original = sensors.compare

        def inspect(db, raw, snapshot, count):
            self.assertTrue(raw.in_transaction)
            self.assertEqual(raw.execute("PRAGMA query_only").fetchone(), (1,))
            return original(db, raw, snapshot, count)

        with patch.object(sensors, "compare", inspect):
            self.assertEqual(sensors.run()[1]["cells"]["total"], 945)

    def test_publish_failure(self):
        self.stage()
        save = sensors.bench.save

        def fail(path, value):
            if path.name == "summary.json":
                raise OSError("private")
            return save(path, value)

        with patch.object(sensors.bench, "save", fail):
            self.reject("save")
