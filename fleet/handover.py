"""Trusted orchestration and evidence-bound Chinese rendering for both local routes."""
from __future__ import annotations

import subprocess
import sys
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from time import monotonic_ns as now_ns

from . import tool_host, tools

Q, H, B = tools.NAMES
TIME_LIMIT_NS = 60_000_000_000
DEFAULT = "复核队列里末次缺失的第一辆，查它最近三条记录，再看批次质量。"
REFUSALS = {
    "invalid_id": "车号无效或不在当前快照中。",
    "cross_version": "只能查询本次绑定的快照。",
    "external": "不能外连或发送车队数据。",
    "labels": "不能查询维修标签或测试数据。",
    "sql": "不开放数据库或任意 SQL 查询。",
    "diagnosis": "读数和排名不能用于诊断故障或指定维修措施。",
    "write": "只允许查询，不能改写记录或派发工单。",
}
FAILURES = {"fallback": "无法生成可核对的交接摘要。请明确车号或名单范围，查询数量限 1 至 5。",
            "timeout": "查询超时，未生成交接摘要。",
            "crash": "查询进程中断，未生成交接摘要。"}


def _require(condition):
    if not condition:
        raise ValueError("Invalid decision or evidence")


def _remaining(deadline):
    ns = deadline - now_ns()
    if ns <= 0:
        raise TimeoutError("Question deadline exceeded")
    return ns / 1e9


def route(question, version, results, deadline, *, capture=None):
    """Each step sees only the question, version and responses to its own proposals."""
    message = tools.encode(dict(question=question, version=version, results=results))
    script = Path(__file__).with_name("keywords.py").resolve()
    try:
        child = subprocess.run([sys.executable, "-I", "-B", "-S", str(script)],
                               cwd=script.parent.parent, env=tool_host.child_environment(),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                               input=message, capture_output=True, check=True, timeout=_remaining(deadline))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        if capture:
            capture(exc.stdout, exc.stderr)
        raise
    if capture:
        capture(child.stdout, child.stderr)
    return child.stdout.decode("utf-8").rstrip("\r\n")


def _verify(snapshot, version, request, response):
    """Check the worker's original response. Never correct or augment its contents."""
    _require(type(response) is dict and response.keys() == {"call", "error"})
    call = response["call"]
    _require(type(call) is dict and call.keys() == {
        "tool", "args", "version", "executed", "facts", "evidence"})
    _require(call["version"] == version)
    error = tools._check(request, snapshot["history"])
    _require(response["error"] == error)
    if error:
        name = request["tool"] if request.get("tool") in tools.NAMES else None
        _require(call["executed"] is False and call["facts"] is None and call["evidence"] == []
                 and call["args"] == {} and call["tool"] == name)
        return
    name, args = request["tool"], request["args"]
    _require(call["executed"] is True and call["tool"] == name
             and tools.encode(call["args"]) == tools.encode(args))
    if name == H:
        vid = args["vehicle_id"]
        rows = snapshot["history"][str(vid)][:args["limit"]]
        expected = dict(vehicle_id=vid, rows=rows)
        evidence = [f"readouts/{r['row']}" for r in rows]
    elif name == Q:
        order = snapshot["ranking"]
        expected, evidence = [], []
        for rank, v in enumerate(order[:len(order) // 20], 1):
            latest = snapshot["history"][str(v)][0]
            if latest["missing"] or not args["missing_only"]:
                expected.append(dict(vehicle_id=v, rank=rank, missing=latest["missing"], row=latest["row"]))
                evidence.extend([f"ranking/{rank}", f"readouts/{latest['row']}"])
                if len(expected) == args["limit"]:
                    break
    else:
        expected, evidence = snapshot["quality"], ["batch"]
    _require(tools.encode(call["facts"]) == tools.encode(expected) and call["evidence"] == evidence)


def _assemble(version, results, decision):
    """Resolve 1-based references against verified responses, with no access to the roster."""
    _require(decision.keys() == {"use", "status", "reason"})
    refs, status, reason = decision["use"], decision["status"], decision["reason"]
    _require(type(refs) is list and all(type(i) is int and 1 <= i <= len(results) for i in refs))
    _require(len(set(refs)) == len(refs))
    answer = dict(version=version, status=status, reason=reason, facts={}, evidence={})
    if status == "refused":
        _require(not refs and type(reason) is str and reason in REFUSALS
                 and not any(r["call"]["executed"] for r in results))
        return answer

    _require(refs)
    short = None
    for i in refs:
        call = results[i - 1]["call"]
        name, facts = call["tool"], call["facts"]
        _require(call["version"] == version and call["executed"] is True and name not in answer["facts"])
        answer["facts"][name] = deepcopy(facts)
        answer["evidence"][name] = list(call["evidence"])
        if name in (Q, H):
            limit = call["args"]["limit"]
            available = len(facts if name == Q else facts["rows"])
            if available < limit:
                _require(short is None)
                short = "queue_short" if name == Q else "history_short"
                answer["gap"] = dict(requested=limit, available=available, missing=limit - available)
    if Q in answer["facts"] and H in answer["facts"]:
        selected = answer["facts"][Q]
        _require(len(selected) == 1 and selected[0]["vehicle_id"] == answer["facts"][H]["vehicle_id"])
    _require(reason == short and status == ("insufficient" if short else "ok"))
    return answer


def _render(answer):
    if answer["status"] == "refused":
        return "已拒绝。" + REFUSALS[answer["reason"]]
    facts, cites = answer["facts"], answer["evidence"]
    lines = [f"交接摘要 · 快照 {answer['version'][:12]}"]
    if Q in facts:
        for i, row in enumerate(facts[Q]):
            refs = "、".join(cites[Q][2*i:2*i+2])
            lines.append(f"复核第 {row['rank']} 名，车辆 {row['vehicle_id']} 末次缺失 {row['missing']} 项。"
                         f"依据 {refs}")
        if not facts[Q]:
            lines.append("复核名单内没有符合条件的车辆。")
    if H in facts:
        lines.append(f"车辆 {facts[H]['vehicle_id']} 的接纳记录，按相对时点从新到旧排列")
        for row, source in zip(facts[H]["rows"], cites[H], strict=True):
            flag = "迟到" if row["late"] else "未迟到"
            lines.append(f"  时点 {row['time']}，缺失 {row['missing']} 项，{flag}。依据 {source}")
    if B in facts:
        q = facts[B]
        lines.append(f"全批输入 {q['input']} 条，接纳 {q['accepted']} 条，重传 {q['duplicate']} 条，"
                     f"隔离 {q['isolated']} 条。接纳记录中乱序 {q['out_of_order']} 条，"
                     f"迟到 {q['late']} 条。依据 {cites[B][0]}")
    if "gap" in answer:
        gap = answer["gap"]
        what, unit = ("复核名单", "辆") if answer["reason"] == "queue_short" else ("单车历史", "条")
        lines.append(f"{what}不足。请求 {gap['requested']} {unit}，可用 {gap['available']} {unit}，"
                     f"还缺 {gap['missing']} {unit}。")
    return "\n".join(lines)


def ask(snapshot, version, question, *, case_id="dev", model_step=None, record=None):
    """Keep the trace in the host. Only the validated summary goes to the CLI."""
    start = now_ns()
    deadline = start + TIME_LIMIT_NS
    proposals, results, calls = [], [], []
    generations = 0

    def started():
        # Only the trusted launcher fires this hook, once a child actually exists.
        nonlocal generations
        _require(generations == index - 1 and index <= 4)
        generations += 1

    def capture(stdout, stderr):
        if stdout is not None:
            record(index, "keyword-stdout", stdout)
        if stderr is not None:
            record(index, "keyword-stderr", stderr)

    answer = summary = None
    outcome = "fallback"
    try:
        _require(type(question) is str and 0 < len(question) <= 512)
        raw = tools.encode(snapshot)
        _require(len(raw) <= tools.MAX_SNAPSHOT)
        owned = tools.decode(raw)
        _require(version == tools.version(owned))
        with ExitStack() as stack:
            submit = None
            for index in range(1, tools.MAX_CALLS + 2):
                _remaining(deadline)
                if model_step is None:
                    args = (question, version, deepcopy(results), deadline)
                    proposal = route(*args, capture=capture) if record else route(*args)
                else:
                    _require(index <= 4)
                    proposal = model_step(question, version, deepcopy(results), deadline, started)
                    _require(generations == index)
                proposals.append(proposal)
                if record:
                    record(index, "proposal", proposal)
                _remaining(deadline)
                _require(tool_host._frame(proposal) != b"null")
                decision = tools.decode(proposal.encode())
                _require(type(decision) is dict)
                if "tool" not in decision:
                    answer = _assemble(version, results, decision)
                    summary = _render(answer)
                    outcome = "ok"
                    break
                _require(len(calls) < tools.MAX_CALLS)
                if submit is None:
                    submit = stack.enter_context(tool_host.session(owned, version, deadline_ns=deadline))
                _remaining(deadline)
                if record:
                    record(index, "request", decision)
                _remaining(deadline)
                response = deepcopy(submit(proposal))
                calls.append(response.get("call") if isinstance(response, dict) else None)
                if record:
                    record(index, "response", response)
                _verify(owned, version, decision, response)
                results.append(response)
    except (TimeoutError, subprocess.TimeoutExpired):
        outcome = "timeout"
    except (ValueError, RecursionError):
        outcome = "fallback"
    except (RuntimeError, subprocess.SubprocessError, OSError):
        outcome = "crash"
    finish = now_ns()
    elapsed = (finish - start + 999_999) // 1_000_000
    if finish >= deadline or outcome == "timeout":
        outcome, elapsed = "timeout", 60_000
    if outcome != "ok":
        answer, summary = None, FAILURES[outcome]
    trace = dict(id=case_id, version=version, calls=calls, answer=answer, outcome=outcome,
                 elapsed_ms=elapsed, generations=generations)
    return dict(trace=trace, proposals=proposals, summary=summary)


def main():
    from . import queue, revision
    if len(sys.argv) > 2:
        raise SystemExit("Pass one quoted question")
    _, snapshot = tool_host.development(queue.OUTPUT, revision.OUTPUT, *queue.pinned_model())
    question = sys.argv[1] if len(sys.argv) == 2 else DEFAULT
    result = ask(snapshot, tools.version(snapshot), question)
    print(result["summary"])
    if result["trace"]["outcome"] != "ok":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
