"""Offline synthetic acceptance run. No Scania files, service or model download."""
import csv
import json
import random
from pathlib import Path

from sklearn.linear_model import LogisticRegression

from .download import ROOT, digest
from .ingest import HEADER, SENSORS, connection, normalize
from .metrics import evaluate, rank


def fixture(path):
    rng = random.Random(42)
    truth = {}
    rows = []
    for vid in range(300):
        drift = rng.gauss(0, 1)
        truth[vid] = 1 if drift + rng.gauss(0, 0.6) > 1.4 else 0
        for t in (1, 5, 23):
            values = [round((drift + 3) * t + rng.gauss(0, 5), 4), t + 17]
            rows.append([vid, t, *values, *([0] * (len(SENSORS) - len(values)))])
    rows[3][3] = ""  # a valid missing sensor
    rows.extend([rows[0].copy(), ["", *rows[1][1:]], [400, 1, *([0] * len(SENSORS))],
                 [400, 1, *([1] * len(SENSORS))]])
    rng.shuffle(rows)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(HEADER)
        writer.writerows(rows)
    return truth


def run(root: Path):
    root.mkdir(exist_ok=True, parents=True)
    source = root / "synthetic.csv"
    truth = fixture(source)
    destination = root / digest(source)[:16]
    batch = normalize(source, destination)
    replay = normalize(source, destination)
    with connection(root / "scratch") as db:
        snapshots = db.execute("""
            SELECT vehicle_id, arg_max("171_0",time_step), avg("171_0")
            FROM read_parquet(?) GROUP BY vehicle_id ORDER BY vehicle_id
        """, [str(destination / "readouts.parquet")]).fetchall()
    train = [r for r in snapshots if r[0] < 200]
    holdout = [r for r in snapshots if r[0] >= 200]
    model = LogisticRegression(random_state=42, max_iter=2000)
    model.fit([r[1:] for r in train], [truth[r[0]] for r in train])
    prob = model.predict_proba([r[1:] for r in holdout])[:, 1]
    scores = [(row[0], float(p)) for row, p in zip(holdout, prob, strict=True)]
    roster = list(range(200, 300))
    metrics = evaluate(roster, scores, [(i, truth[i]) for i in roster])
    summary = {
        "source": "synthetic-only", "batch": {k: batch[k] for k in (
            "input", "accepted", "duplicate", "isolated", "out_of_order", "late")},
        "replay_inserted": replay["inserted"], "metrics": metrics,
        "review_queue": rank(scores)[:metrics["k"]],
    }
    temp = root / "summary.json.part"
    temp.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    temp.replace(root / "summary.json")
    return summary


if __name__ == "__main__":
    print(json.dumps(run(ROOT / "artifacts" / "demo"), indent=2))
