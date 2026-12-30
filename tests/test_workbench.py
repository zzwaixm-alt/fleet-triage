"""Offline dashboard contracts, using two actual synthetic publications."""
import base64
import hashlib
import json
import re
from copy import deepcopy

import pytest

from fleet import queue, revision, workbench
from fleet.download import digest
from fleet.ingest import HEADER, SENSORS


@pytest.fixture(scope="module")
def pair(tmp_path_factory, model):
    root = tmp_path_factory.mktemp("desk")
    base, edits = root / "base", root / "edits"
    queue.run(base, *model)
    revision.run(base, edits, *model)
    return base, edits


def extract(html):
    return json.loads(html.split('<script type="application/json" id="snapshot">')[1].split("</script>")[0])


def test_page_replay_and_evidence(pair, model, tmp_path):
    output = tmp_path / "index.html"
    before, after = queue.current(pair[0]), revision.current(pair[1])
    stats = workbench.build(*pair, *model, output)
    html = output.read_text(encoding="utf-8")
    assert stats["sha256"] == digest(output)
    assert stats == workbench.build(*pair, *model, output)
    data = extract(html)
    assert data["sensors"] == list(SENSORS)
    for side, doc in (("before", before), ("after", after)):
        view = data[side]
        assert view["release"] == queue.release_id(doc)
        assert view["quality"] == doc["quality"]
        assert [v["vehicle_id"] for v in view["ranking"][:10]] == doc["review_queue"]
        assert len(view["ranking"]) == 200
        for row, original in zip(view["ranking"], doc["ranking"], strict=True):
            assert {k: row[k] for k in original} == original
            assert len(row["history"]) == row["history_size"]
            assert [p["row"] for p in row["history"][:5]] == row["readout_rows"]
            assert [s for s, x in zip(SENSORS, data["values"][str(row["history"][0]["row"])],
                                        strict=True) if x is None] == row["missing_sensors"]
    assert len(data["values"]) == 904
    cars = {r["vehicle_id"]: r for r in data["after"]["ranking"]}
    assert cars[900150]["missing_sensors"] == ["167_3"]
    assert cars[900150]["history"][0]["row"] == 361
    history = cars[900001]["history"]
    assert [p["time"] for p in history] == ["171", "159", "158.9999999999"]
    assert [p["late"] for p in history] == [False, False, True]
    assert data["values"]["906"][0] == "42"
    assert data["values"]["907"][0] == "41"
    changes = {r["row"]: r for r in data["changes"]}
    assert changes[816]["before"] == "late" and changes[816]["after"] == "conflict"
    assert changes[909]["after"] == "conflict" and changes[910]["after"] == "bad_value"
    assert "909" not in data["values"]
    assert data["revision"] == after["revision"]
    assert queue.current(pair[0]) == before and revision.current(pair[1]) == after


@pytest.mark.parametrize("damage", [
    "parent", "parent_sha256", "model", "method", "scope", "code", "roster", "queue",
    "rank", "score", "spec", "evidence", "missing", "quality", "affected", "offset",
    "arrivals", "entered", "rank_changes", "withdrawn", "max_score_error", "bool_rank",
])
def test_reject_mixed_pair_or_stale_fields(pair, model, tmp_path, monkeypatch, damage):
    bad = deepcopy(revision.current(pair[1]))
    row = bad["ranking"][0]
    info = bad["revision"]
    if damage in ("parent", "parent_sha256", "code"):
        info[damage] = "0" * 64
    elif damage == "model":
        bad["model_sha256"] = "0" * 64
    elif damage in ("method", "scope"):
        bad[damage] = "other"
    elif damage == "roster":
        bad["ranking"].pop()
    elif damage == "queue":
        bad["review_queue"].reverse()
    elif damage == "rank":
        row["rank"] = 2
    elif damage == "bool_rank":
        row["rank"] = True
    elif damage == "score":
        row["score"] += 0.01
    elif damage == "spec":
        row["spec_row"] += 1
    elif damage == "evidence":
        row["readout_rows"][0] += 1
    elif damage == "missing":
        row["missing_sensors"].append("bogus")
    elif damage == "quality":
        bad["quality"]["late"] += 1
    elif damage == "affected":
        info["affected"].pop()
    elif damage == "offset":
        info["arrival_offset"] += 1
    elif damage == "arrivals":
        info["arrivals"]["duplicate"] += 1
    elif damage == "entered":
        info["entered"] = [900001]
    else:
        info[damage] += 1
    monkeypatch.setattr(revision, "current", lambda _: bad)
    output = tmp_path / "index.html"
    output.write_bytes(b"previous")
    with pytest.raises(ValueError):
        workbench.build(*pair, *model, output)
    assert output.read_bytes() == b"previous"


def test_fixed_point_and_duckdb_numeric_separators(pair, model, tmp_path):
    base, edits = pair[0], tmp_path / "edits"
    extra = queue.csv_bytes(HEADER, [[900001, "0.0000000001", "1_234", *([10] * 104)]])
    revision.run(base, edits, *model, extra)
    old, new = queue.current(base), revision.current(edits)
    data = workbench.snapshot(base, edits, old, new, *model)
    cars = {r["vehicle_id"]: r for r in data["after"]["ranking"]}
    assert cars[900186]["history"][0]["time"] == "200"
    assert cars[900001]["history"][-1]["time"] == "0.0000000001"
    assert data["changes"][0]["time"] == "0.0000000001"
    assert json.loads(data["values"]["906"][0]) == 1234


def test_archive_corruption_does_not_replace_page(pair, model, tmp_path):
    from shutil import copytree

    base, edits = pair
    copy = copytree(edits, tmp_path / "edits")
    next((copy / "arrivals").glob("*.csv")).write_bytes(b"wrong")
    output = tmp_path / "index.html"
    with pytest.raises(ValueError, match="evidence"):
        workbench.build(base, copy, *model, output)
    assert not output.exists()


def test_changed_source_during_export(pair, model, tmp_path, monkeypatch):
    render = workbench.render
    before = queue.current(pair[0])

    def switch(data):
        monkeypatch.setattr(queue, "current", lambda _: dict(before, k=0))
        return render(data)

    output = tmp_path / "index.html"
    monkeypatch.setattr(workbench, "render", switch)
    with pytest.raises(ValueError, match="changed"):
        workbench.build(*pair, *model, output)
    assert not output.exists()


def test_script_context_isolation_and_offline_policy():
    payload = {"attack": "</script><script>alert(1)</script>\u2028&"}
    html = workbench.render(payload).decode()
    assert extract(html) == payload
    assert html.count("</script>") == 2
    assert "default-src 'none'" in html and "connect-src 'none'" in html
    assert "unsafe-inline" not in html and "unsafe-eval" not in html
    assert not re.search(r"\s(?:src|href)=", html)
    for tag in ("style", "script"):
        code = html.split(f"<{tag}>")[1].split(f"</{tag}>")[0]
        signature = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
        assert f"{tag}-src 'sha256-{signature}'" in html
    assert "innerHTML" not in html and "eval(" not in html
