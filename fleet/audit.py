"""Offline, key-only development audit. No target values enter any result."""
import json
from pathlib import Path

from . import download
from .ingest import HEADER, ID_PATTERN, connection, schema

SPECS = ("vehicle_id", *(f"Spec_{i}" for i in range(8)))
TTE = ("vehicle_id", "length_of_study_time_step", "in_study_repair")
LABELS = ("vehicle_id", "class_label")
EXPECTED = {"train": (23550, 1122452), "validation": (5046, 196227)}


def keys(db, name, source, header):
    schema(source, header)
    extra = ", time_step" if header == HEADER else ""
    db.execute(f"""
        CREATE TEMP TABLE {name} AS
        SELECT vehicle_id {extra} FROM read_csv(?, header=true, delim=',',
            all_varchar=true, strict_mode=true)
    """, [str(source)])
    bad = db.execute(f"""
        SELECT count(*) FROM {name}
        WHERE vehicle_id IS NULL OR NOT regexp_full_match(vehicle_id,'{ID_PATTERN}')
            OR try_cast(vehicle_id AS BIGINT) IS NULL
    """).fetchone()[0]
    if bad:
        raise ValueError(f"{name}: {bad} invalid vehicle keys")


def inspect_partition(db, raw: Path, split):
    if split not in EXPECTED:
        raise ValueError("Unexpected partition")
    sensors, vehicles, targets = (f"{split}_{key}" for key in ("sensors", "vehicles", "targets"))
    keys(db, sensors, raw / f"{split}_operational_readouts.csv", HEADER)
    keys(db, vehicles, raw / f"{split}_specifications.csv", SPECS)
    target = "train_tte.csv" if split == "train" else "validation_labels.csv"
    keys(db, targets, raw / target, TTE if split == "train" else LABELS)
    for table in (vehicles, targets):
        total, unique = db.execute(
            f"SELECT count(*),count(DISTINCT vehicle_id) FROM {table}"
        ).fetchone()
        if total != unique:
            raise ValueError(f"Duplicate vehicle in {table}")
        unmatched = db.execute(f"""
            SELECT count(*) FROM (SELECT DISTINCT vehicle_id FROM {sensors}) AS r
            FULL JOIN {table} AS v ON r.vehicle_id=v.vehicle_id
            WHERE v.vehicle_id IS NULL OR r.vehicle_id IS NULL
        """).fetchone()[0]
        if unmatched:
            raise ValueError(f"{unmatched} unmatched vehicle IDs in {table}")
    total, unique, invalid, duplicates = db.execute(f"""
        SELECT count(*), count(DISTINCT vehicle_id),
        count(*) FILTER (WHERE time_step IS NULL
            OR NOT regexp_full_match(time_step,'[0-9]+([.][0-9]{{1,10}})?')
            OR try_cast(time_step AS DECIMAL(24,10)) IS NULL),
        count(*)-count(DISTINCT (vehicle_id,try_cast(time_step AS DECIMAL(24,10))))
        FROM {sensors}
    """).fetchone()
    if invalid or (unique, total) != EXPECTED[split]:
        raise ValueError(f"{split}: vehicles={unique} rows={total} invalid_times={invalid}")
    return dict(vehicles=unique, readouts=total, extra_same_time_rows=duplicates)


def inspect(raw, scratch):
    with connection(scratch) as db:
        report = {part: inspect_partition(db, raw, part) for part in EXPECTED}
        overlap = db.sql("""
            SELECT count(*) FROM train_vehicles INNER JOIN validation_vehicles USING(vehicle_id)
        """).fetchone()[0]
        if overlap:
            raise ValueError(f"{overlap} ID collisions: check source partition rules before training")
        report["shared_vehicle_ids"] = overlap
        return report


def main():
    pins = download.read_pins()
    for name in download.FILES:
        path = download.RAW / name
        if path.stat().st_size != download.FILES[name] or download.digest(path) != pins[name]:
            raise ValueError(f"Integrity check failed for {name}")
    report = inspect(download.RAW, download.ROOT / ".local" / "audit")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
