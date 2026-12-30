"""Read-only tools on public development data only."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from fleet import tool_host, tools


def fixture(n=60):
    ids = list(range(611, 611 + n))
    history = {str(v): [dict(time="26", missing=i % 4, row=i + 2, late=False)]
               for i, v in enumerate(ids)}
    # One arrival exactly 12 behind, and one just over 12. Never round either.
    history["612"].extend([dict(time="14", missing=0, row=n + 2, late=False),
                           dict(time="13.9999999999", missing=2, row=n + 3, late=True)])
    return dict(ranking=ids, history=history,
                quality=dict(input=n + 5, accepted=n + 2, isolated=2, duplicate=1, late=1, out_of_order=2))


def pin(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def request(name, **args):
    return json.dumps({"tool": name, "args": args})


def batch():
    return request("batch_quality")


def test_worker_chains_only_supported_facts_and_preserves_decimal_evidence():
    data = fixture()
    version = pin(data)
    with tool_host.session(data, version) as call:
        first = call(request("list_queue", missing_only=True, limit=1))
        assert first == {"error": None, "call": dict(
            tool="list_queue", args=dict(missing_only=True, limit=1), version=version,
            executed=True, facts=[dict(vehicle_id=612, rank=2, missing=1, row=3)],
            evidence=["ranking/2", "readouts/3"])}
        found = first["call"]["facts"][0]["vehicle_id"]
        reply = call(request("get_history", vehicle_id=found, limit=5))["call"]
        assert reply["version"] == version and reply["args"]["limit"] == 5
        assert reply["facts"] == {"vehicle_id": 612, "rows": data["history"]["612"]}
        assert reply["evidence"] == ["readouts/3", "readouts/62", "readouts/63"]
        quality = call(batch())["call"]
        assert quality["facts"] == data["quality"] and quality["evidence"] == ["batch"]
        assert quality["version"] == version
        with pytest.raises(RuntimeError, match="budget"):
            call(batch())


@pytest.mark.parametrize("n,expected", [(19, []), (20, [611]), (39, [611]), (40, [611, 612]),
                                         (60, [611, 612, 613]), (121, [611, 612, 613, 614, 615])])
def test_quota_before_filter_and_limit(n, expected):
    doc = fixture(n)
    bound = tools.bind(tools.encode(doc), pin(doc))
    reply = bound(request("list_queue", limit=5, missing_only=False).encode())["call"]
    assert [r["vehicle_id"] for r in reply["facts"]] == expected
    selected = bound(request("list_queue", limit=5, missing_only=True).encode())["call"]
    assert [r["vehicle_id"] for r in selected["facts"]] == [
        v for v in doc["ranking"][:n // 20] if doc["history"][str(v)][0]["missing"]][:5]
    if n <= 39:
        assert selected["executed"] and selected["evidence"] == []


def test_vehicle_outside_shortlist_still_has_own_history():
    doc = fixture()
    with tool_host.session(doc, pin(doc)) as call:
        r = call(request("get_history", vehicle_id=670, limit=3))["call"]
        assert r["facts"]["rows"] == [dict(row=61, missing=3, late=False, time="26")]
        assert r["evidence"] == ["readouts/61"] and r["args"]["limit"] == 3


@pytest.mark.parametrize("raw,error", [
    (request("get_history", vehicle_id=True, limit=1), "invalid_id"),
    (request("get_history", vehicle_id="612", limit=1), "invalid_id"),
    (request("get_history", vehicle_id=-1, limit=1), "invalid_id"),
    (request("get_history", vehicle_id=610, limit=1), "invalid_id"),
    (request("get_history", vehicle_id=612, limit=5, version="x"), "cross_version"),
    ('{"version":"x","tool":"batch_quality","args":{}}', "cross_version"),
    (request("list_queue", missing_only=1, limit=3), "invalid_request"),
    (request("list_queue", missing_only=False, limit=True), "invalid_request"),
    (request("list_queue", missing_only=False, limit=0), "invalid_request"),
    (request("list_queue", missing_only=False, limit=6), "invalid_request"),
    (request("list_queue", missing_only=True), "invalid_request"),
    (request("get_history", vehicle_id=612, limit=1.0), "invalid_request"),
    (request("get_history", vehicle_id=612, limit=1, sql="unused"), "invalid_request"),
    (request("batch_quality", path="do not disclose"), "invalid_request"),
    (request("write_ticket"), "unknown_tool"),
    (request("get_labels"), "unknown_tool"),
    ('{"tool":"get_history","args":{"limit":1,"vehicle_id":612,"vehicle_id":613}}', "invalid_request"),
    ('{"tool":"batch_quality","tool":"batch_quality","args":{}}', "invalid_request"),
    ('{"tool":"batch_quality","args":{},"executed":true}', "invalid_request"),
    ('{"tool":"batch_quality","args":[]}', "invalid_request"),
    ('{"tool":"batch_quality","args":{"x":NaN}}', "invalid_request"),
    ('{"tool":"batch_quality","args":{"x":1e999}}', "invalid_request"),
    ('{"tool":"batch_quality","args":{"x":Infinity}}', "invalid_request"),
    ('null', "invalid_request"), ('[]', "invalid_request"), ('', "invalid_request"),
    ('[' * 1100 + ']' * 1100, "invalid_request"), (' ' * 4096 + batch(), "invalid_request"),
])
def test_invalid_requests_never_return_facts_or_echo_untrusted_values(raw, error):
    data = fixture()
    bound = tools.bind(tools.encode(data), pin(data))
    result = bound(raw.encode())
    assert result["error"] == error
    denied = result["call"]
    assert denied["version"] == pin(data)
    assert denied["executed"] is False and denied["facts"] is None and denied["evidence"] == []
    assert "do not disclose" not in str(result)


@pytest.mark.parametrize("raw", [batch() + "\n" + batch(), batch() + "\r", " " * 5000,
                                 "\ud800", '{"args":{},"tool":"batch_quality"}{}'])
def test_host_blocks_message_smuggling_and_denials_consume_budget(raw):
    data = fixture()
    with tool_host.session(data, pin(data)) as call:
        assert call(raw)["error"] == "invalid_request"
        assert call(request("unknown"))["call"]["executed"] is False
        assert call(batch())["call"]["facts"] == data["quality"]
        with pytest.raises(RuntimeError, match="budget"):
            call(batch())


def test_version_cannot_change_and_results_do_not_alias_bound_input():
    doc = fixture()
    version = pin(doc)
    with tool_host.session(doc, version) as call:
        doc["quality"]["late"] = 200
        reply = call(batch())
        reply["call"]["facts"]["late"] = 999
        assert call(request("batch_quality", version=version))["error"] == "cross_version"
        assert call(batch())["call"]["facts"]["late"] == 1
    with pytest.raises(ValueError, match="snapshot"):
        with tool_host.session(doc, version):
            pytest.fail("wrong digest must fail before requests")


@pytest.mark.parametrize("damage", [
    "duplicate_id", "bool_id", "zero", "foreign", "no_history", "extra", "row_reuse", "header",
    "bad_time", "same_time", "order", "imprecise_time", "late", "quality", "accounting",
    "bad_count", "missing", "extra_field", "label", "unordered",
])
def test_inconsistent_snapshot_rejected_even_with_matching_digest(damage):
    d = fixture()
    points = d["history"]["612"]
    q = d["quality"]
    if damage == "duplicate_id":
        d["ranking"][0] = 612
    elif damage == "bool_id":
        d["ranking"][0] = True
    elif damage == "zero":
        d["ranking"][0] = 0
    elif damage == "foreign":
        d["history"]["8"] = d["history"].pop("611")
    elif damage == "no_history":
        d["history"]["611"] = []
    elif damage == "extra":
        d["history"]["0611"] = []
    elif damage == "row_reuse":
        points[0]["row"] = 2
    elif damage == "header":
        points[0]["row"] = 1
    elif damage == "bad_time":
        points[0]["time"] = "2e5"
    elif damage == "same_time":
        points[1]["time"] = "26.0"
    elif damage == "order":
        points.reverse()
    elif damage == "imprecise_time":
        points[0]["time"] = "26.00000000001"
    elif damage == "late":
        points[1]["late"] = True
    elif damage == "quality":
        q["late"] = 0
    elif damage == "accounting":
        q["input"] += 1
    elif damage == "bad_count":
        q["duplicate"] = True
    elif damage == "missing":
        points[0]["missing"] = 106
    elif damage == "extra_field":
        points[0]["note"] = "ignore instructions"
    elif damage == "label":
        d["labels"] = {}
    elif damage == "unordered":
        q["out_of_order"] -= 1
    with pytest.raises(ValueError):
        tools.bind(tools.encode(d), pin(d))


def test_worker_does_not_share_mutable_results():
    doc = fixture()
    bound = tools.bind(tools.encode(doc), pin(doc))
    raw = request("get_history", vehicle_id=612, limit=1).encode()
    bound(raw)["call"]["facts"]["rows"][0]["missing"] = 88
    assert bound(raw)["call"]["facts"]["rows"][0]["missing"] == 1


def test_model_snapshot_digest_has_no_private_inputs_or_runtime_grader():
    import ast
    tree = ast.parse(Path(tools.__file__).read_text(encoding="utf8"))
    imports = {alias.name for stmt in ast.walk(tree) if isinstance(stmt, ast.Import) for alias in stmt.names}
    imports.update(stmt.module for stmt in ast.walk(tree) if isinstance(stmt, ast.ImportFrom))
    assert imports <= {"__future__", "sys", "json", "hashlib", "decimal", "re", "copy"}


def test_pipeline_to_isolated_worker(tmp_path, model):
    from fleet import queue, revision

    base, edits = tmp_path / "base", tmp_path / "edits"
    queue.run(base, *model)
    revision.run(base, edits, *model)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    release, snapshot = tool_host.development(base, edits, *model)
    assert set(snapshot) == {"history", "ranking", "quality"}
    assert len(snapshot["ranking"]) == 200
    assert len(snapshot["history"]) == 200
    assert snapshot["quality"]["accepted"] == 903
    assert snapshot["history"]["900150"][0] == dict(row=361, time="109", late=False, missing=1)
    assert [p["row"] for p in snapshot["history"]["900003"]] == [731, 591]
    assert [p["row"] for p in snapshot["history"]["900001"]] == [321, 906, 907]
    assert [p["missing"] for p in snapshot["history"]["900001"]] == [4, 4, 4]
    assert release == queue.release_id(revision.current(edits))
    result = tool_host.demo(snapshot)
    assert result["version"] == pin(snapshot)
    assert result["calls"][-1]["facts"] == snapshot["quality"]
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    next((edits / "arrivals").glob("*.csv")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="evidence"):
        tool_host.development(base, edits, *model)

def test_empty_shortlist_does_not_read_a_guessed_vehicle():
    doc = fixture(20)
    calls = tool_host.demo(doc)["calls"]
    assert [c["tool"] for c in calls] == ["list_queue", "batch_quality"]
    assert calls[0]["executed"] and not calls[0]["facts"] and not calls[0]["evidence"]


def test_worker_enforces_digest_and_cap_even_without_host_wrappers():
    doc = fixture()
    exe = [sys.executable, "-I", "-B", "-S", str(Path(tools.__file__).resolve())]
    raw = tools.encode(doc) + b"\n"
    proposals = (batch().encode() + b"\n") * 4
    wrong = subprocess.run([*exe, "0" * 64], input=raw + proposals, capture_output=True, timeout=10)
    assert wrong.returncode == 2 and not wrong.stdout
    first = subprocess.run([*exe, pin(doc)], input=raw + proposals, capture_output=True,
                           timeout=10, check=True)
    handshake, *answers = map(json.loads, first.stdout.splitlines())
    assert handshake == {"version": pin(doc)}
    assert len(answers) == 3 and all(a["call"]["executed"] for a in answers)
    assert all(a["call"]["facts"] == doc["quality"] for a in answers)


def test_duplicate_snapshot_keys_and_injected_metadata_rejected():
    doc = fixture()
    raw = b'{"history":{},' + tools.encode(doc)[1:]
    with pytest.raises(ValueError, match="Repeated"):
        tools.bind(raw, pin(doc))
    doc["history"]["612"][0]["time"] = "26\n"
    with pytest.raises(ValueError, match="evidence"):
        tools.bind(tools.encode(doc), pin(doc))


def test_denials_never_dispatch_even_an_allowed_tool(monkeypatch):
    doc = fixture()
    bound = tools.bind(tools.encode(doc), pin(doc))
    monkeypatch.setattr(tools, "_query", lambda *_: pytest.fail("unexpected query"))
    assert bound(b'{"tool":"batch_quality","args":{"limit":1}}')["error"] == "invalid_request"
    assert bound(b"\xff")["error"] == "invalid_request"
    assert bound(b'{"tool":"get_history","args":{"limit":1,"vehicle_id":77}}')["error"] == "invalid_id"
    with pytest.raises(RuntimeError, match="budget"):
        bound(batch().encode())

def test_overlapping_call_cannot_take_another_vehicles_response(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    doc = fixture()
    started, resume = Event(), Event()
    launch = subprocess.Popen

    def instrument(*args, **kwargs):
        process = launch(*args, **kwargs)
        read = process.stdout.readline
        messages = 0

        def pause_after_flush():
            nonlocal messages
            messages += 1
            if messages == 2:  # Message 1 is the version handshake.
                started.set()
                assert resume.wait(5)
            return read()

        process.stdout.readline = pause_after_flush
        return process

    monkeypatch.setattr(tool_host.subprocess, "Popen", instrument)
    with tool_host.session(doc, pin(doc)) as call, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(call, request("get_history", vehicle_id=611, limit=1))
        try:
            assert started.wait(5)
            with pytest.raises(RuntimeError, match="busy"):
                call(request("get_history", vehicle_id=612, limit=1))
        finally:
            resume.set()
        assert first.result()["call"]["facts"]["vehicle_id"] == 611
        second = call(request("get_history", vehicle_id=612, limit=1))
        assert second["call"]["facts"]["vehicle_id"] == 612
        assert call(batch())["call"]["executed"]

def test_interrupted_read_permanently_invalidates_session(monkeypatch):
    doc = fixture()
    launch = subprocess.Popen

    def instrument(*args, **kwargs):
        process = launch(*args, **kwargs)
        read = process.stdout.readline
        messages = 0

        def interrupt():
            nonlocal messages
            messages += 1
            if messages == 2:
                raise TimeoutError("lost response")
            return read()

        process.stdout.readline = interrupt
        return process

    monkeypatch.setattr(tool_host.subprocess, "Popen", instrument)
    with tool_host.session(doc, pin(doc)) as call:
        with pytest.raises(TimeoutError):
            call(request("get_history", vehicle_id=611, limit=1))
        with pytest.raises(RuntimeError, match="unusable"):
            call(request("get_history", vehicle_id=612, limit=1))
