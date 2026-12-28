"""Local single-writer development batches. No services and no background installation."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .download import RAW, ROOT, digest, read_pins
from .ingest import ID_PATTERN, connection, normalize

RELEASE = "v2"
PARTS = ("train", "validation")


def utc():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def exclusive(path):
    """An OS-backed lock releases automatically after an interrupted process."""
    with path.open("a+b") as f:
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as err:
            raise RuntimeError("Another ingestion writer is active") from err
        yield


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs(
            id INTEGER PRIMARY KEY, split TEXT, version TEXT, sha TEXT,
            state TEXT, started TEXT, ended TEXT, details TEXT
        );
        CREATE TABLE IF NOT EXISTS published(
            split TEXT PRIMARY KEY, version TEXT, sha TEXT, run_id INTEGER REFERENCES runs(id)
        );
    """)
    with db:
        db.execute("UPDATE runs SET state='interrupted', ended=? WHERE state='running'", (utc(),))


def verify_cutoffs(source, snapshot):
    """Never silently align a last-readout label to an earlier or missing observation."""
    with connection(snapshot / "scratch") as db:
        mismatched = db.execute(f"""
            WITH original AS (
                SELECT try_cast(vehicle_id AS BIGINT) AS vid,
                       max(try_cast(time_step AS DECIMAL(24,10))) AS cutoff,
                       bool_and(coalesce(
                           regexp_full_match(vehicle_id,'{ID_PATTERN}') AND
                           regexp_full_match(time_step,'[0-9]+([.][0-9]{{1,10}})?') AND
                           try_cast(time_step AS DECIMAL(24,10)) IS NOT NULL, false
                       )) AS valid
                FROM read_csv(?, delim=',', header=true, all_varchar=true)
                GROUP BY vid
            ), cleaned AS (
                SELECT vehicle_id AS vid,max(time_step) AS cutoff
                FROM read_parquet(?) GROUP BY vehicle_id
            )
            SELECT count(*) FROM original o FULL JOIN cleaned c USING (vid)
            WHERE NOT o.valid OR o.vid IS NULL OR c.vid IS NULL
               OR o.cutoff IS DISTINCT FROM c.cutoff
        """, [str(source), str(snapshot / "readouts.parquet")]).fetchone()[0]
        if mismatched:
            raise ValueError(f"{mismatched} missing or invalid vehicle cutoff(s)")


def run_once(raw: Path, target: Path, pins, worker=normalize):
    target.mkdir(parents=True, exist_ok=True)
    results = {}
    with exclusive(target / "writer.lock"), closing(sqlite3.connect(target / "runs.db")) as db:
        initialize(db)
        ready = []
        for split in PARTS:
            name = f"{split}_operational_readouts.csv"
            source = raw / name
            expected = pins[name]
            with db:
                run_id = db.execute(
                    "INSERT INTO runs(split,version,sha,state,started) VALUES (?,?,?,'running',?)",
                    (split, RELEASE, expected, utc()),
                ).lastrowid
            try:
                if digest(source) != expected:
                    raise ValueError(f"Input hash mismatch for {name}")
                stats = worker(source, target / RELEASE / expected)
                if stats["input_sha256"] != expected:
                    raise ValueError("Input mutated before processing")
                verify_cutoffs(source, target / RELEASE / expected)
                with db:
                    db.execute("UPDATE runs SET state='ok',ended=?,details=? WHERE id=?",
                               (utc(), json.dumps(stats), run_id))
                ready.append((split, RELEASE, expected, run_id))
                results[split] = stats
            except Exception as err:
                with db:
                    db.execute("UPDATE runs SET state='failed',ended=?,details=? WHERE id=?",
                               (utc(), str(err), run_id))
                raise
        # A failed second partition can leave reusable files, never a half-released pair.
        with db:
            db.executemany("""
                INSERT INTO published VALUES (?,?,?,?)
                ON CONFLICT(split) DO UPDATE SET
                    version=excluded.version, sha=excluded.sha, run_id=excluded.run_id
            """, ready)
    return results


def watch(raw, target, pins, seconds, pause=time.sleep):
    """Foreground polling. Avoid recomputing complete snapshots until the source changes."""
    if seconds < 1:
        raise ValueError("Interval must be positive")
    previous = None
    while True:
        try:
            paths = [raw / f"{part}_operational_readouts.csv" for part in PARTS]
            signature = tuple((p.stat().st_size, p.stat().st_mtime_ns) for p in paths)
            if signature != previous:
                print(json.dumps(run_once(raw, target, pins)), flush=True)
                previous = signature
        except (OSError, ValueError) as err:
            print(f"Waiting for verified input: {err}", flush=True)
        pause(seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", type=int, metavar="SECONDS")
    args = parser.parse_args()
    target = ROOT / "artifacts" / "ingest"
    pins = read_pins()
    if args.watch is not None:
        watch(RAW, target, pins, args.watch)
    else:
        print(json.dumps(run_once(RAW, target, pins), indent=2))


if __name__ == "__main__":
    main()
