"""No development files or actual model needed. All records are generated here."""
import hashlib
import json

import pytest

from fleet import frozen, latency, queue, revision
from fleet.ingest import HEADER


def samples():
    rows = []
    # Construction and warm-up are slower than even the worst measured batch.
    seconds = [120, 100, 90, 10] + [9] * 28
    for i, duration in enumerate(seconds, -1):
        rows.append(dict(index=i, vehicles=1000, k=50, received=5000 if i == -1 else 1000,
                         history_rows=(i + 6)*1000, wall_ns=duration*10**9,
                         arrival_sha256=f"{i+3:064x}", release=f"{i+100:064x}",
                         parent=rows[-1]["release"] if rows else None))
    return rows


def test_nearest_rank_excludes_base_and_warmup_and_keeps_slow_tail():
    rows = samples()
    assert latency.summarize(rows) == dict(p95_ns=10**10, max_ns=90*10**9, target_met=True)
    rows[3]["wall_ns"] += 1
    assert latency.summarize(rows) == dict(p95_ns=10**10+1, max_ns=90*10**9, target_met=False)


@pytest.mark.parametrize("problem", ["short", "extra", "order", "parent", "replay", "same_delta",
                                     "size", "records", "prefix", "quota", "warmup", "bool",
                                     "bad_index", "float", "missing", "negative"])
def test_incomplete_or_reused_measurements_rejected(problem):
    rows = samples()
    if problem == "short":
        rows.pop()
    elif problem == "extra":
        rows.append(rows[-1])
    elif problem == "order":
        rows[5], rows[6] = rows[6], rows[5]
    elif problem == "warmup":
        rows[1]["received"] = 0
    elif problem == "bad_index":
        rows[2]["index"] = True
    else:
        name, value = {
            "parent": ("parent", rows[0]["release"]), "replay": ("release", rows[0]["release"]),
            "same_delta": ("arrival_sha256", rows[1]["arrival_sha256"]),
            "size": ("vehicles", 999), "records": ("received", 1001),
            "prefix": ("history_rows", 6000), "quota": ("k", 49),
            "bool": ("wall_ns", True), "float": ("wall_ns", 0.5),
            "missing": ("wall_ns", 0), "negative": ("wall_ns", -1),
        }[problem]
        rows[4][name] = value
    with pytest.raises(ValueError):
        latency.summarize(rows)


def test_stream_distinct_cohort_and_reproducible_prefix():
    a, b = latency.stream(1000), latency.stream(1000)
    for number in range(3):
        raw = next(a)
        assert raw == next(b)
        rows = revision.parse(raw, HEADER)
        ids = {int(r[0]) for r in rows}
        assert len(rows) == (5000 if number == 0 else 1000)
        assert len(ids) == 1000
        if number == 0:
            roster = ids
        assert ids == roster


def test_real_publisher_clock_and_cumulative_history(tmp_path, model, monkeypatch):
    calls = []
    ticks = iter([1, 11, 21, 27, 41, 44, 51, 55])
    load, parse, stage, predict, write = (frozen.load, revision.parse, queue.stage,
                                          frozen.predict, queue.write)

    def tracked(fn, name):
        def wrap(*args, **kwargs):
            calls.append(name)
            return fn(*args, **kwargs)
        return wrap

    def watch(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if path.name == "current.json":
            calls.append("published")

    monkeypatch.setattr(latency, "clock", tracked(lambda: next(ticks), "tick"))
    monkeypatch.setattr(frozen, "load", tracked(load, "load"))
    monkeypatch.setattr(revision, "parse", tracked(parse, "parse"))
    monkeypatch.setattr(queue, "stage", tracked(stage, "stage"))
    monkeypatch.setattr(frozen, "predict", tracked(predict, "score"))
    monkeypatch.setattr(queue, "write", watch)
    root = tmp_path / "group"
    rows = latency.measure(root, *model, size=20, rounds=2)
    assert [r["wall_ns"] for r in rows] == [10, 6, 3, 4]
    assert [r["index"] for r in rows] == [-1, 0, 1, 2]
    assert rows[0]["model_load_ns"] > 0 and all("model_load_ns" not in r for r in rows[1:])
    assert [r["history_rows"] for r in rows] == [100, 120, 140, 160]
    assert calls[0] == "load" and calls.count("load") == 1
    for i in range(4):
        start = calls.index("tick")
        end = calls.index("tick", start + 1)
        assert calls[start+1:end] == ["parse", "stage", "score", "published"]
        calls = calls[end+1:]
    assert "tick" not in calls
    current = queue.current(root)
    assert current["quality"]["accepted"] == 160
    assert len(current["review_queue"]) == 1
    assert all(r["history_size"] == 8 and len(r["readout_rows"]) == 5 for r in current["ranking"])
    inputs = latency.stream(20)
    combined = next(inputs)
    for i, row in enumerate(rows):
        if i:
            delta = next(inputs)
            combined += delta.partition(b"\n")[2]
            assert row["arrival_sha256"] == hashlib.sha256(delta).hexdigest()
            assert row["parent"] == rows[i-1]["release"]
        doc = json.loads((root / "releases" / (row["release"] + ".json")).read_bytes())
        assert (root / "batches" / doc["batch_id"] / "readouts.csv").read_bytes() == combined
    with pytest.raises(ValueError):
        latency.summarize(rows)


@pytest.mark.parametrize("case", ["duplicate", "foreign", "backwards", "bad", "truncated", "header"])
def test_invalid_incoming_batch_cannot_replace_previous_pointer(tmp_path, model, monkeypatch, case):
    source = latency.stream(20)
    initial, warm, delta = next(source), next(source), next(source)
    rows = revision.parse(delta, HEADER)
    if case == "duplicate":
        rows[0][0] = rows[1][0]
    elif case == "foreign":
        rows[0][0] = "777777"
    elif case == "backwards":
        rows[0][1] = "0"
    elif case == "bad":
        rows[0][2] = "x"
    elif case == "truncated":
        rows.pop()
    header = HEADER[::-1] if case == "header" else HEADER
    monkeypatch.setattr(latency, "stream", lambda size: iter([initial, warm, queue.csv_bytes(header, rows)]))
    root = tmp_path / "group"
    with pytest.raises(ValueError):
        latency.measure(root, *model, size=20, rounds=1)
    assert queue.current(root)["quality"]["input"] == 120
    assert not (root / "summary.json").exists()
    failure = json.loads((root / "failure.json").read_bytes())
    assert failure["index"] == 1 and failure["completed"] == 0


@pytest.mark.parametrize("issue", ["interrupt", "stale", "receipt", "old_release"])
def test_failure_preserves_evidence_and_never_retries(tmp_path, model, monkeypatch, issue):
    root = tmp_path / "group"
    original = queue.write
    publications = []

    def write(path, raw, **kwargs):
        if path.name == "current.json":
            publications.append(json.loads(raw))
            if len(publications) == 4:
                if issue == "interrupt":
                    raise KeyboardInterrupt
                if issue == "stale":
                    return
                if issue == "receipt":
                    (root / "measure-1.json").write_text("{}", encoding="utf8")
                if issue == "old_release":
                    old = root / "releases" / (publications[0]["release"] + ".json")
                    old.write_text("{}", encoding="utf8")
        original(path, raw, **kwargs)

    monkeypatch.setattr(queue, "write", write)
    expected = KeyboardInterrupt if issue == "interrupt" else ValueError
    with pytest.raises(expected):
        latency.measure(root, *model, size=20, rounds=2)
    assert len(publications) == 4
    assert (root / "failure.json").exists() and not (root / "summary.json").exists()
    if issue in ("interrupt", "stale"):
        assert queue.current(root)["quality"]["input"] == 140
    with pytest.raises(FileExistsError):
        latency.measure(root, *model, size=20, rounds=2)


def test_first_read_cannot_approve_modified_scores_and_matching_pointer(tmp_path, model, monkeypatch):
    root = tmp_path / "group"
    original = queue.write

    def write(path, raw, **kwargs):
        original(path, raw, **kwargs)
        if path.name != "current.json":
            return
        pointer = json.loads(raw)
        release = root / "releases" / (pointer["release"] + ".json")
        doc = json.loads(release.read_bytes())
        if doc["replay"]["index"] == 1:
            for record in doc["ranking"]:
                record["score"] *= 0.5
            release.write_bytes(frozen.encode(doc))
            pointer["sha256"] = frozen.fingerprint(doc)
            path.write_bytes(frozen.encode(pointer))

    monkeypatch.setattr(queue, "write", write)
    with pytest.raises(ValueError, match="publisher"):
        latency.measure(root, *model, size=20, rounds=1)
    assert (root / "failure.json").is_file()
    assert not (root / "measure-1.json").exists()


@pytest.mark.parametrize("resource", ["ram", "commit", "disk"])
def test_resource_gate_retains_completed_batches(tmp_path, model, monkeypatch, resource):
    from types import SimpleNamespace
    root = tmp_path / "group"

    def available(key):
        return 0 if key == resource and (root / "measure-1.json").exists() else 10*1024**3

    monkeypatch.setattr(latency, "memory", lambda: (available("ram"), available("commit")))
    monkeypatch.setattr(latency.shutil, "disk_usage", lambda path: SimpleNamespace(free=available("disk")))
    with pytest.raises(RuntimeError, match="Insufficient"):
        latency.measure(root, *model, size=20, rounds=2, guard=latency.guard)
    assert json.loads((root / "failure.json").read_bytes())["completed"] == 1
    assert json.loads((root / "shortage.json").read_bytes())[resource] == 0
    assert not (root / "summary.json").exists() and not (root / "measure-2.json").exists()
