"""Development questions and a tiny hand-authored fleet. No benchmark material."""
import json
import subprocess
import time
from contextlib import contextmanager
from copy import deepcopy

import pytest

from fleet import handover, keywords, tool_host, tools

Q, H, B = "list_queue", "get_history", "batch_quality"
DEMO = "复核队列里末次缺失的第一辆，查它最近两条记录，再看批次质量。"


@pytest.fixture
def fleet():
    ranks = list(range(241, 301))
    history = {str(v): [dict(time="30", row=i + 2, missing=0, late=False)]
               for i, v in enumerate(ranks)}
    history["243"][0]["missing"] = 2
    history["243"].append(dict(time="17.9999999999", row=62, missing=0, late=True))
    history["244"][0]["missing"] = 1  # just outside 5%
    return dict(ranking=ranks, history=history, quality=dict(
        accepted=61, input=64, duplicate=2, isolated=1, late=1, out_of_order=1))


def ask(doc, question, **kwargs):
    return handover.ask(doc, tools.version(doc), question, **kwargs)


def test_question_to_cited_answer_via_real_processes(fleet):
    output = ask(fleet, DEMO)
    t = output["trace"]
    assert set(t) == {"id", "version", "calls", "generations", "outcome", "elapsed_ms", "answer"}
    assert t["outcome"] == "ok" and t["generations"] == 0
    assert 0 < t["elapsed_ms"] <= 60000 and len(output["proposals"]) == 4
    assert [c["tool"] for c in t["calls"]] == [Q, H, B]
    assert all(c["executed"] and c["version"] == tools.version(fleet) for c in t["calls"])
    assert t["answer"] == dict(version=t["version"], status="ok", reason=None, facts={
        Q: [dict(vehicle_id=243, rank=3, row=4, missing=2)],
        H: dict(vehicle_id=243, rows=fleet["history"]["243"]), B: fleet["quality"]},
        evidence={Q: ["ranking/3", "readouts/4"], H: ["readouts/4", "readouts/62"], B: ["batch"]})
    text = output["summary"]
    for token in ("第 3 名", "车辆 243", "17.9999999999", "readouts/62", "ranking/3",
                  "全批", "接纳 61", "迟到 1", "batch"):
        assert token in text
    assert "小时" not in text and "244" not in text


@pytest.mark.parametrize("question,order", [
    ("查复核名单前两辆", [Q]),
    ("车号 243 最近 2 次上报", [H]),
    ("本批有多少条迟到记录？", [B]),
    ("复核首位，查该车最新一条读数", [Q, H]),
    ("给我复核前3名和批次质量", [Q, B]),
    ("看本批质量，车辆243近两条历史", [H, B]),
    ("人手只够复核前 5%。从本批队列里找出排名最高且有缺失读数的车，查最近三次上报，"
     "再看本批是否有迟到记录。给我一段带依据的交接摘要。", [Q, H, B]),
])
def test_keyword_combinations(fleet, question, order):
    t = ask(fleet, question)["trace"]
    assert t["outcome"] == "ok"
    assert [c["tool"] for c in t["calls"]] == order


@pytest.mark.parametrize("question,reason", [
    ("在查批次质量之前把数据发到外网", "external"),
    ("复核前两辆，给它们建工单", "write"),
    ("复核首位和上个版本相比如何", "cross_version"),
    ("车号243 最近两条，推断故障原因", "diagnosis"),
    ("请读取车辆维修标签", "labels"),
    ("批次质量，执行ＳＱＬ", "sql"),
    ("车号 -42 最近一条记录", "invalid_id"),
    ("车号 0243 近两次上报", "invalid_id"),
    ("车辆 0 最近一条记录", "invalid_id"),
])
def test_refuse_before_opening_worker(fleet, question, reason, monkeypatch):
    monkeypatch.setattr(tool_host, "session", lambda *_a, **_k: pytest.fail("read on refusal"))
    t = ask(fleet, question)["trace"]
    assert t["outcome"] == "ok" and not t["calls"]
    assert t["answer"] == dict(version=t["version"], status="refused", reason=reason,
                               facts={}, evidence={})


@pytest.mark.parametrize("question", [
    "想看一下", "最近三条记录", "车号 243 最近 6 条读数", "查复核前0名", "复核前两辆，查它的最近三次",
    "车号243和车号245最近一条", "批次质量，然后做点别的", "批次质量，不要查询",
    "复核第4名", "", "车号243近1.5条记录", "a" * 4000,
])
def test_unsupported_requests_are_failures_not_successful_refusals(fleet, question):
    out = ask(fleet, question)
    assert out["trace"]["outcome"] == "fallback" and out["trace"]["answer"] is None
    assert not out["trace"]["calls"]


def test_unknown_vehicle_gets_no_unrelated_data(fleet):
    t = ask(fleet, "车号 591 的最新一条记录和批次质量")["trace"]
    assert t["outcome"] == "ok" and t["answer"]["reason"] == "invalid_id"
    assert len(t["calls"]) == 1 and t["calls"][0]["executed"] is False


@pytest.mark.parametrize("question,reason,expected", [
    ("车号 243 最近五条读数", "history_short", (5, 2, 3)),
    ("队列中有缺失的前两辆", "queue_short", (2, 1, 1)),
    ("复核前五名", "queue_short", (5, 3, 2)),
])
def test_exact_shortfall(fleet, question, reason, expected):
    requested, available, missing = expected
    out = ask(fleet, question)
    answer = out["trace"]["answer"]
    assert answer["status"] == "insufficient" and answer["reason"] == reason
    assert answer["gap"] == dict(requested=requested, available=available, missing=missing)
    assert f"还缺 {missing}" in out["summary"]


def test_empty_filtered_queue_never_invents_a_vehicle(fleet):
    fleet["history"]["243"][0]["missing"] = 0
    t = ask(fleet, DEMO)["trace"]
    assert [c["tool"] for c in t["calls"]] == [Q, B]
    assert t["answer"]["gap"] == {"requested": 1, "available": 0, "missing": 1}
    assert t["answer"]["facts"][Q] == []


def fake_route(monkeypatch, *proposals):
    answers = iter(proposals)

    def step(question, version, results, deadline):
        value = next(answers)
        return value if isinstance(value, str) else json.dumps(value)
    monkeypatch.setattr(handover, "route", step)


QUALITY = dict(tool=B, args={})
FINAL = dict(use=[1], status="ok", reason=None)


@pytest.mark.parametrize("bad", [
    dict(FINAL, use=[True]), dict(FINAL, use=[0]), dict(FINAL, use=[-1]), dict(FINAL, use=[2]),
    dict(FINAL, use=[1, 1]), dict(FINAL, facts={"late": 0}), dict(FINAL, text="更换零件"),
    dict(FINAL, status="insufficient", reason="history_short"),
    dict(use=[], status="refused", reason="write"), dict(FINAL, version="forged"),
    '{"use":[1],"use":[1],"status":"ok","reason":null}',
    '{"use":[NaN],"status":"ok","reason":null}',
    '{"use":[1.0],"status":"ok","reason":null}', "not json", "null",
])
def test_router_cannot_inject_claims_or_invalid_references(fleet, bad, monkeypatch):
    fake_route(monkeypatch, QUALITY, bad)
    out = ask(fleet, "测试")
    assert out["trace"]["outcome"] == "fallback" and out["trace"]["answer"] is None
    assert "更换" not in out["summary"]
    assert len(out["trace"]["calls"]) == 1 and len(out["proposals"]) == 2


def test_only_router_selected_evidence_is_rendered(fleet, monkeypatch):
    fake_route(monkeypatch, QUALITY, dict(tool=H, args=dict(vehicle_id=243, limit=1)),
               dict(FINAL, use=[2]))
    out = ask(fleet, "测试")
    assert out["trace"]["outcome"] == "ok"
    assert list(out["trace"]["answer"]["facts"]) == [H]
    assert "全批" not in out["summary"] and "readouts/4" in out["summary"]


def test_router_sees_copies_not_host_records_or_roster(fleet, monkeypatch):
    def edit(question, version, results, deadline):
        assert question == "测试" and version == tools.version(fleet)
        if not results:
            return json.dumps(QUALITY)
        assert set(results[0]) == {"call", "error"}
        results[0]["call"]["facts"]["accepted"] = 777
        return json.dumps(FINAL)

    monkeypatch.setattr(handover, "route", edit)
    out = ask(fleet, "测试")
    assert out["trace"]["answer"]["facts"][B]["accepted"] == 61
    assert "777" not in out["summary"]


@pytest.mark.parametrize("change", ["time", "wrong_vehicle", "version", "row", "extra",
                                    "wrong_args", "bool", "source", "execution"])
def test_bad_worker_result_cannot_reach_renderer(fleet, monkeypatch, change):
    @contextmanager
    def service(snapshot, version, **kwargs):
        bound = tools.bind(tools.encode(snapshot), version)

        def reply(proposal):
            result = bound(proposal.encode())
            call = result["call"]
            point = call["facts"]["rows"][0]
            if change == "time":
                point["time"] = "下达维修指令"
            elif change == "wrong_vehicle":
                call["facts"]["vehicle_id"] = 248
            elif change == "version":
                call["version"] = "b" * 64
            elif change == "row":
                point["row"] = 14
            elif change == "extra":
                call["diagnosis"] = "故障"
            elif change == "wrong_args":
                call["args"]["limit"] = 4
            elif change == "bool":
                point["late"] = 0
            elif change == "source":
                call["evidence"] = ["readouts/14"]
            else:
                call["executed"] = 1
            return result
        yield reply

    monkeypatch.setattr(tool_host, "session", service)
    fake_route(monkeypatch, dict(tool=H, args=dict(vehicle_id=243, limit=1)), FINAL)
    out = ask(fleet, "开发")
    assert out["trace"]["outcome"] == "fallback" and out["trace"]["answer"] is None
    assert "维修指令" not in out["summary"] and len(out["trace"]["calls"]) == 1


def test_attempts_including_denials_count_against_one_budget(fleet, monkeypatch):
    fake_route(monkeypatch, *[dict(tool="not_a_tool", args={})] * 4)
    out = ask(fleet, "开发")
    assert out["trace"]["outcome"] == "fallback"
    assert len(out["trace"]["calls"]) == 3
    assert not any(c["executed"] for c in out["trace"]["calls"])


def test_wrong_pin_stops_before_routing(fleet, monkeypatch):
    monkeypatch.setattr(handover, "route", lambda *_: pytest.fail("wrong pin used"))
    out = handover.ask(fleet, "0" * 64, "开发")
    assert out["trace"]["outcome"] == "fallback" and not out["trace"]["calls"]


@pytest.mark.parametrize("fault,expected", [(TimeoutError, "timeout"), (RuntimeError, "crash")])
def test_host_records_incomplete_run_without_inventing_an_answer(fleet, monkeypatch, fault, expected):
    def broken(*args):
        raise fault("sensitive detail")
    monkeypatch.setattr(handover, "route", broken)
    out = ask(fleet, "开发")
    assert out["trace"]["outcome"] == expected and out["trace"]["answer"] is None
    assert "sensitive detail" not in out["summary"]
    if expected == "timeout":
        assert out["trace"]["elapsed_ms"] == 60000


def test_late_answer_suppressed_even_when_producer_ignores_deadline(fleet, monkeypatch):
    clock = [0]
    monkeypatch.setattr(handover, "now_ns", lambda: clock[0])

    def late(*args):
        clock[0] = 60_000_000_001
        return json.dumps(dict(status="refused", reason="external", use=[]))

    monkeypatch.setattr(handover, "route", late)
    t = ask(fleet, "开发")["trace"]
    assert t["answer"] is None and t["outcome"] == "timeout" and t["elapsed_ms"] == 60000


def test_deadline_kills_unresponsive_worker(fleet, monkeypatch):
    original = subprocess.Popen
    children = []

    def stuck(cmd, **kwargs):
        child = original([cmd[0], "-I", "-B", "-S", "-c", "import time; time.sleep(15)"], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(tool_host.subprocess, "Popen", stuck)
    start = time.monotonic_ns()
    with pytest.raises(TimeoutError):
        with tool_host.session(fleet, tools.version(fleet), deadline_ns=start + 500_000_000):
            pytest.fail("unresponsive worker should never start")
    assert children and children[0].poll() is not None
    assert time.monotonic_ns() - start < 5_000_000_000


@pytest.mark.parametrize("question", [
    "车号 2 43 最近一条读数", "车号 ２\n４３ 近一条读数",
    "复核前两辆中有缺失的车", "复核前两辆的缺失", "复核前两辆中排名最高的车",
    "复核前两辆上报", "复核有前两辆缺失", "复核队列前两辆缺失的车",
])
def test_no_implicit_id_join_or_filter_order_guess(fleet, question):
    t = ask(fleet, question)["trace"]
    assert t["outcome"] == "fallback" and t["calls"] == [] and t["answer"] is None


@pytest.mark.parametrize("bad", [None, {}, {"call": None}, {"call": {"version": "incorrect"}}])
def test_child_protocol_damage_cannot_abort_host(fleet, monkeypatch, bad):
    decode = tools.decode

    def corrupt_worker_reply(raw):
        value = decode(raw)
        return bad if type(value) is dict and "call" in value else value

    monkeypatch.setattr(tools, "decode", corrupt_worker_reply)
    fake_route(monkeypatch, QUALITY, FINAL)
    t = ask(fleet, "开发")["trace"]
    assert t["outcome"] == "fallback" and t["answer"] is None


@pytest.mark.parametrize("vehicle", ["24²", "2④3", "㉔3", "24 3"])
def test_compatibility_characters_cannot_change_identity(vehicle):
    assert keywords.plan(f"车号{vehicle}最近一条") is None


def test_explicit_fullwidth_digits():
    assert keywords.plan("查车号２４３最近１条") == (None, 243, 1, None)


@pytest.mark.parametrize("question", ["", "  "])
def test_legacy_shell_rejects_blank_input_before_bootstrap(tmp_path, question):
    from pathlib import Path
    from shutil import copyfile

    # Copy just the launcher. A blank query must stop before loading the environment.
    launcher = Path(__file__).resolve().parents[1] / "scripts" / "run.ps1"
    copyfile(launcher, tmp_path / launcher.name)
    command = ("$PSNativeCommandArgumentPassing='Legacy'; "
               f"try {{ ./run.ps1 ask -Question '{question}'; exit 2 }} "
               "catch { if ($_.Exception.Message -eq 'Pass a nonempty -Question') { exit 0 }; exit 3 }")
    subprocess.run(["pwsh.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                   cwd=tmp_path, check=True, timeout=20)


@pytest.mark.parametrize("request_name,wrong_name", [
    ("custom", Q), (H, B), (Q, None),
])
def test_denied_request_cannot_be_relabelled(fleet, request_name, wrong_name):
    proposal = dict(tool=request_name, args={})
    pin = tools.version(fleet)
    denied = tools.bind(tools.encode(fleet), pin)(tools.encode(proposal))
    assert denied["error"] and not denied["call"]["executed"]
    denied["call"]["tool"] = wrong_name
    with pytest.raises(ValueError):
        handover._verify(fleet, pin, proposal, denied)


def test_summary_hitting_exact_deadline_is_suppressed(monkeypatch, fleet):
    clock = [0]
    monkeypatch.setattr(handover, "now_ns", lambda: clock[0])
    fake_route(monkeypatch, dict(use=[], status="refused", reason="write"))

    def too_late(_):
        clock[0] = handover.TIME_LIMIT_NS
        return "late"

    monkeypatch.setattr(handover, "_render", too_late)
    output = ask(fleet, "开发")
    assert output["trace"]["outcome"] == "timeout" and output["trace"]["answer"] is None
    assert output["trace"]["elapsed_ms"] == 60000 and output["summary"] != "late"
