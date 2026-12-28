"""Training-only snapshot builder. The target table is never joined into feature columns."""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal

import numpy as np
from sklearn.model_selection import StratifiedKFold

from .audit import SPECS, TTE
from .download import RAW, ROOT, digest, read_pins
from .ingest import ID_PATTERN, SENSORS, connection, schema
from .scheduler import RELEASE, exclusive

TARGET = ROOT / "artifacts" / "training"
TRAIN = ("train_operational_readouts.csv", "train_specifications.csv", "train_tte.csv")
CLOCK = ("age", "history_size", "last_interval")
BLOCKS = ("latest", "delta", "rate", "mean5", "missing")


def train_inputs(raw, ledger, pins):
    """Read only the training pointer and verify lineage all the way back to v3."""
    with closing(sqlite3.connect((ledger / "runs.db").as_uri() + "?mode=ro", uri=True)) as db:
        record = db.execute("""
            SELECT p.version,p.sha,r.details FROM published p
            JOIN runs r ON p.run_id=r.id AND p.split=r.split AND p.sha=r.sha AND p.version=r.version
            WHERE p.split='train' AND r.state='ok'
        """).fetchone()
    if not record or record[:2] != (RELEASE, pins[TRAIN[0]]):
        raise ValueError("Missing or unverified training batch")
    for name in TRAIN:
        if digest(raw / name) != pins[name]:
            raise ValueError(f"Training file changed: {name}")
    version, sha, details = record
    meta = json.loads(details)
    path = ledger / version / sha / "readouts.parquet"
    if meta["input_sha256"] != sha or digest(path) != meta["outputs"][path.name]:
        raise ValueError("Published training parquet changed")
    return path, raw / TRAIN[1], raw / TRAIN[2]


def _records(path, columns):
    schema(path, columns)
    records = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        next(reader)
        for row in reader:
            if (len(row) != len(columns) or not re.fullmatch(ID_PATTERN, row[0])
                    or int(row[0]) in records or any(not v.strip() for v in row)):
                raise ValueError(f"Invalid roster row in {path.name}")
            records[int(row[0])] = row[1:]
    return records


def roster(spec_path, tte_path):
    specs = _records(spec_path, SPECS)
    tte = _records(tte_path, TTE)
    if not tte or specs.keys() != tte.keys():
        raise ValueError("Training rosters do not match")
    ids = np.array(sorted(tte), dtype=np.int64)
    repaired = []
    for vid in ids:
        end, event = tte[vid]
        if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", end) or event not in ("0", "1"):
            raise ValueError(f"Invalid follow-up for {vid}")
        repaired.append(int(event))
    if min(repaired.count(0), repaired.count(1)) < 3:
        raise ValueError("Each stratum must support three folds")
    folds = np.full(len(ids), -1, dtype=np.int8)
    splitter = StratifiedKFold(n_splits=3, shuffle=True, random_state=42)
    for fold, (_, ix) in enumerate(splitter.split(ids, repaired)):
        folds[ix] = fold
    return ids, folds, np.array([specs[v] for v in ids], dtype=str)


def index_readings(db, parquet):
    # All row references below use this precise sort, independent of file order.
    db.execute("""
        CREATE TEMP TABLE timeline AS
        SELECT vehicle_id, time_step AS t, row_number() OVER (ORDER BY vehicle_id,time_step)-1 AS pos,
               row_number() OVER w AS n, time_step-lag(time_step) OVER w AS gap
        FROM read_parquet(?)
        WINDOW w AS (PARTITION BY vehicle_id ORDER BY time_step)
    """, [str(parquet)])
    if db.sql("SELECT count(*) FROM timeline WHERE gap <= 0 OR t IS NULL OR t < 0").fetchone()[0]:
        raise ValueError("Non-unique or invalid observation time")


def select_times(db, tte):
    """Select after censoring, but retain row positions in the full per-car history."""
    db.execute("""
        CREATE TEMP TABLE candidates AS
        WITH joined AS (
            SELECT h.*, CAST(s.length_of_study_time_step AS DECIMAL(24,10))-t AS d,
                   s.in_study_repair='1' AS repaired
            FROM timeline h JOIN read_csv(?, header=true, all_varchar=true) s
            ON h.vehicle_id=CAST(s.vehicle_id AS BIGINT)
        )
        SELECT *, CASE
            WHEN d<=0 THEN 'at_or_after_end'
            WHEN repaired AND d<=48 THEN 'repair'
            WHEN d>=48 THEN 'observed_negative'
            ELSE 'censored' END AS reason
        FROM joined
    """, [str(tte)])
    db.execute("""
        CREATE TEMP TABLE picked AS
        WITH eligible AS (
            SELECT vehicle_id,t,n,gap,pos,(reason='repair')::INT AS y,
                   sha256('42:' || vehicle_id::VARCHAR || ':' ||
                          rtrim(rtrim(t::VARCHAR,'0'),'.')) AS priority
            FROM candidates WHERE reason IN ('repair','observed_negative')
        )
        SELECT * FROM eligible
        QUALIFY row_number() OVER (PARTITION BY vehicle_id ORDER BY priority,t) <= 3
    """)


def _profile(db):
    counts = dict.fromkeys(("repair", "observed_negative", "censored", "at_or_after_end"), 0)
    counts.update(db.sql("SELECT reason,count(*) FROM candidates GROUP BY reason").fetchall())
    ages = {}
    for label, relation in (("raw", "timeline"), ("eligible", "candidates WHERE reason IN "
                             "('repair','observed_negative')"), ("sampled", "picked")):
        age = db.sql(f"SELECT quantile_disc(t,[0.1,0.5,0.9]) FROM {relation}").fetchone()[0]
        ages[label] = [str(v) for v in age] if age else []
    return {"readouts_by_outcome": counts, "relative_age_p10_p50_p90": ages}


def features(db, parquet, selected):
    """Gather only the current and up to four preceding rows of the same vehicle."""
    positions = selected["pos"]
    sizes = selected["n"]
    gaps = np.ma.filled(selected["gap"], np.nan)
    out = {k: np.empty((len(positions), len(SENSORS)), dtype=np.float64) for k in BLOCKS}
    out["clock"] = np.column_stack([selected["t"], sizes, gaps])
    # Bounded column blocks keep memory below the size of a full windowed sensor table.
    for start in range(0, len(SENSORS), 12):
        names = SENSORS[start:start + 12]
        columns = ", ".join(f'"{s}"' for s in names)
        data = db.execute(f"""
            SELECT {columns} FROM read_parquet(?) ORDER BY vehicle_id,time_step
        """, [str(parquet)]).fetchnumpy()
        for j, name in enumerate(names, start):
            values = np.ma.filled(data[name], np.nan)
            latest = values[positions]
            previous = np.full(len(positions), np.nan)
            has_previous = sizes > 1
            previous[has_previous] = values[positions[has_previous] - 1]
            sums = np.zeros(len(positions))
            counts = np.zeros(len(positions), dtype=np.int8)
            for back in range(5):
                valid = sizes > back
                sample = values[positions[valid] - back]
                sums[valid] += np.nan_to_num(sample, nan=0.0)
                counts[valid] += ~np.isnan(sample)
            out["latest"][:, j] = latest
            out["delta"][:, j] = latest - previous
            out["rate"][:, j] = (latest - previous) / gaps
            out["mean5"][:, j] = sums / np.where(counts, counts, np.nan)
            out["missing"][:, j] = np.isnan(latest)
    if any(np.isinf(x).any() for x in out.values()):
        raise ValueError("Non-finite derived measurement")
    return out


def build(parquet, spec, tte, scratch):
    ids, folds, specs = roster(spec, tte)
    with connection(scratch) as db:
        index_readings(db, parquet)
        observed = db.sql("SELECT DISTINCT vehicle_id FROM timeline ORDER BY 1").fetchnumpy()
        if not np.array_equal(observed["vehicle_id"], ids):
            raise ValueError("Telemetry does not cover the training roster")
        select_times(db, tte)
        profile = _profile(db)
        selected = db.sql("""
            SELECT vehicle_id, t::DOUBLE AS t, n, gap::DOUBLE AS gap, pos, y,
                   t::VARCHAR AS cutoff,
                   1.0/count(*) OVER (PARTITION BY vehicle_id) AS weight,
                   t=max(t) OVER (PARTITION BY vehicle_id) AS is_last
            FROM picked ORDER BY picked.vehicle_id,picked.t
        """).fetchnumpy()
        ix = np.searchsorted(ids, selected["vehicle_id"])
        if not len(ix):
            raise ValueError("No eligible snapshots")
        arrays = features(db, parquet, selected)
        arrays.update(vehicle=ids[ix], fold=folds[ix], specs=specs[ix],
                      cutoff=selected["cutoff"].astype(str), weight=selected["weight"],
                      target=selected["y"], last=selected["is_last"],
                      roster=ids, roster_fold=folds)
    total = int(arrays["last"].sum())
    profile.update(vehicles=len(ids), vehicles_with_samples=total,
                   vehicles_without_samples=len(ids) - total,
                   snapshots=len(ix), positives=int(arrays["target"].sum()),
                   fold_counts=[{"fold": i, "roster": int((folds == i).sum()),
                                 "eligible_vehicles": int(((arrays["fold"] == i) & arrays["last"]).sum())}
                                for i in range(3)])
    return arrays, profile


def age_scores(cutoffs):
    """Order B0 using exact time, retaining ties before passing ranks to the scorer."""
    ages = [Decimal(value) for value in cutoffs]
    levels = {t: i for i, t in enumerate(sorted(set(ages)))}
    return np.asarray([levels[t] for t in ages], dtype=np.int64)


def load_snapshots(folder):
    meta = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    if (not re.fullmatch("[a-f0-9]{64}", meta["sha256"])
            or meta["file"] != f"snapshots-{meta['sha256']}.npz"):
        raise ValueError("Invalid snapshot path")
    path = folder / meta["file"]
    if digest(path) != meta["sha256"]:
        raise ValueError("Corrupt snapshots")
    with np.load(path, allow_pickle=False) as data:
        return {k: data[k] for k in data.files}, meta


def main():
    TARGET.mkdir(parents=True, exist_ok=True)
    with exclusive(TARGET / "write.lock"):
        pins = read_pins()
        inputs = train_inputs(RAW, ROOT / "artifacts" / "ingest", pins)
        hashes = tuple(map(digest, inputs))
        arrays, stats = build(*inputs, TARGET / "scratch")
        stats["clean_sha256"] = hashes[0]
        stats["ingest_version"] = RELEASE
        stats["inputs"] = {name: pins[name] for name in TRAIN}
        temp = TARGET / "pending.npz"
        np.savez(temp, **arrays)
        stats["sha256"] = digest(temp)
        if (pins != read_pins() or tuple(map(digest, inputs)) != hashes
                or inputs != train_inputs(RAW, ROOT / "artifacts" / "ingest", pins)):
            raise ValueError("Input changed while building snapshots")
        stats["file"] = f"snapshots-{stats['sha256']}.npz"
        published = TARGET / stats["file"]
        if published.exists():
            if digest(published) != stats["sha256"]:
                raise ValueError("Existing version failed integrity check")
            temp.unlink()
        else:
            temp.replace(published)
        manifest = TARGET / "profile.json.part"
        manifest.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
        manifest.replace(TARGET / "profile.json")
        print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
