"""Normalize one batch of sensor readouts using DuckDB and immutable output files."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import duckdb

from .download import digest

ID_PATTERN = "0|[1-9][0-9]*"
BINS = ((171, 1), (666, 1), (427, 1), (837, 1), (167, 10), (309, 1),
        (272, 10), (835, 1), (370, 1), (291, 11), (158, 10), (100, 1),
        (459, 20), (397, 36))
SENSORS = tuple(f"{number}_{i}" for number, count in BINS for i in range(count))
HEADER = ("vehicle_id", "time_step", *SENSORS)


def schema(path: Path, columns):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream), [])
    if tuple(header) != tuple(columns):
        raise ValueError(f"Unexpected columns in {path.name} (expected {len(columns)})")


def connection(scratch):
    scratch.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(config={
        "threads": 4, "memory_limit": "3GB", "temp_directory": str(scratch.resolve()),
        "autoinstall_known_extensions": False, "autoload_known_extensions": False,
    })


def normalize(source: Path, destination: Path):
    """Create one output snapshot. Repeated identical inputs leave all rows intact."""
    schema(source, HEADER)
    fingerprint = digest(source)
    done = destination / "batch.json"
    clean = destination / "readouts.parquet"
    rejects = destination / "exceptions.parquet"
    destination.mkdir(parents=True, exist_ok=True)
    if done.exists():
        stats = json.loads(done.read_text(encoding="utf-8"))
        if stats["input_sha256"] != fingerprint:
            raise ValueError("A different batch already owns this output path")
        for path in (clean, rejects):
            if digest(path) != stats["outputs"][path.name]:
                raise ValueError("Published artifacts have changed")
        return dict(stats, inserted=0)

    # Keep source row numbers before filtering. Missing sensors are valid, bad numbers are not.
    casts = ", ".join(f'try_cast("{s}" as double) AS "{s}"' for s in SENSORS)
    invalid = " OR ".join(
        f'("{s}" IS NOT NULL AND NOT coalesce(isfinite(try_cast("{s}" AS double)),false))'
        for s in SENSORS
    )
    quoted = ", ".join(f'"{s}"' for s in SENSORS)
    with connection(destination / "scratch") as db:
        db.execute(f"""
            CREATE TEMP TABLE parsed AS
            SELECT row_number() OVER () + 1 AS source_row,
                   try_cast(vehicle_id AS BIGINT) AS vid,
                   try_cast(time_step AS DECIMAL(24,10)) AS t,
                   CASE
                    WHEN vehicle_id IS NULL OR time_step IS NULL THEN 'null_key'
                    WHEN NOT regexp_full_match(vehicle_id, '{ID_PATTERN}')
                         OR try_cast(vehicle_id AS BIGINT) IS NULL THEN 'bad_id'
                    WHEN NOT regexp_full_match(time_step, '[0-9]+([.][0-9]{{1,10}})?')
                         OR try_cast(time_step AS DECIMAL(24,10)) IS NULL THEN 'bad_time'
                    WHEN {invalid} THEN 'bad_value'
                   END AS reason, {casts}
            FROM read_csv(?, header=true, all_varchar=true, parallel=false, delim=',',
                          nullstr=['', 'NA', 'NaN', 'null'], strict_mode=true)
        """, [str(source)])
        # Compare all sensor fields only for repeated keys. Quarantine all conflicting versions.
        db.execute(f"""
            CREATE TEMP TABLE repeated AS
            WITH keys AS (
                SELECT vid, t FROM parsed WHERE reason IS NULL
                GROUP BY vid,t HAVING count(*) > 1
            ), variants AS (
                SELECT vid, t, {quoted}, min(source_row) AS first_row
                FROM parsed JOIN keys USING (vid,t) WHERE reason IS NULL GROUP BY ALL
            )
            SELECT vid,t,min(first_row) AS first_row,count(*) AS variants
            FROM variants GROUP BY vid,t
        """)
        db.execute("""
            CREATE TEMP TABLE decisions AS
            WITH ordered AS (
                SELECT p.source_row, p.vid, p.t,
                       CASE WHEN p.reason IS NOT NULL THEN p.reason
                            WHEN r.variants > 1 THEN 'conflict'
                            WHEN p.source_row > r.first_row THEN 'duplicate'
                       END AS reason
                FROM parsed p LEFT JOIN repeated r USING (vid,t)
            ), watermark AS (
                SELECT *, max(t) FILTER (WHERE reason IS NULL) OVER (
                    PARTITION BY vid ORDER BY source_row
                    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                ) AS highest
                FROM ordered
            )
            SELECT *, coalesce(t < highest,false) AS out_of_order,
                   coalesce(highest - t > 12,false) AS late FROM watermark
        """)
        counts = db.sql("""
            SELECT count(*), count(*) FILTER (WHERE reason IS NULL),
                   count(*) FILTER (WHERE reason='duplicate'),
                   count(*) FILTER (WHERE reason IS NOT NULL AND reason<>'duplicate'),
                   count(*) FILTER (WHERE reason IS NULL AND out_of_order),
                   count(*) FILTER (WHERE reason IS NULL AND late)
            FROM decisions
        """).fetchone()
        stats = dict(zip(("input", "accepted", "duplicate", "isolated", "out_of_order", "late"),
                         counts, strict=True))
        if stats["input"] != sum(counts[1:4]):
            raise RuntimeError("Input did not reconcile")
        db.execute(f"""
            COPY (
                SELECT p.vid AS vehicle_id, p.t AS time_step, p.source_row,
                       d.out_of_order, d.late, {quoted}
                FROM parsed p JOIN decisions d USING (source_row)
                WHERE d.reason IS NULL ORDER BY p.vid,p.t
            ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)
        """, [str(clean)])
        db.execute("""
            COPY (SELECT source_row,vid AS vehicle_id,t AS time_step,reason
                  FROM decisions WHERE reason IS NOT NULL ORDER BY source_row)
            TO ? (FORMAT PARQUET)
        """, [str(rejects)])
    if digest(source) != fingerprint:
        raise ValueError("CSV changed while processing")
    stats.update(input_sha256=fingerprint, inserted=stats["accepted"],
                 outputs={p.name: digest(p) for p in (clean, rejects)})
    pending = destination / "batch.json.part"
    pending.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    pending.replace(done)
    return stats
