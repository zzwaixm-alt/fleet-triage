"""One snapshot per worker. Only JSON over standard streams, no data paths or model code."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from decimal import Decimal, localcontext

MAX_SNAPSHOT = 2 * 1024 * 1024
MAX_REQUEST = 4096
MAX_CALLS = 3
NAMES = ("list_queue", "get_history", "batch_quality")
COUNTS = {"input", "accepted", "duplicate", "isolated", "out_of_order", "late"}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def version(snapshot):
    return hashlib.sha256(encode(snapshot)).hexdigest()


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Repeated property")
    return data


def _invalid_number(_):
    raise ValueError("Numbers must be integers")


def decode(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                      parse_float=_invalid_number, parse_constant=_invalid_number)


def _fields(value, names):
    return type(value) is dict and value.keys() == names


def _validate(doc):
    if not _fields(doc, {"ranking", "history", "quality"}):
        raise ValueError("Invalid snapshot fields")
    ranking, history, counts = doc["ranking"], doc["history"], doc["quality"]
    if (type(ranking) is not list or not ranking or type(history) is not dict
            or any(type(v) is not int or v < 1 for v in ranking)
            or len(ranking) != len(history) or {str(v) for v in ranking} != history.keys()):
        raise ValueError("Invalid roster")
    if (not _fields(counts, COUNTS) or any(type(n) is not int or n < 0 for n in counts.values())
            or counts["input"] != counts["accepted"] + counts["duplicate"] + counts["isolated"]):
        raise ValueError("Invalid counts")

    seen = set()
    unordered = late = 0
    for readings in history.values():
        if type(readings) is not list or not readings:
            raise ValueError("Missing history")
        previous = None
        arrivals = []
        for p in readings:
            if (not _fields(p, {"time", "row", "missing", "late"})
                    or type(p["row"]) is not int or not 2 <= p["row"] <= counts["input"] + 1
                    or p["row"] in seen or type(p["late"]) is not bool
                    or type(p["missing"]) is not int or not 0 <= p["missing"] <= 105
                    or type(p["time"]) is not str
                    or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", p["time"])):
                raise ValueError("Invalid evidence")
            seen.add(p["row"])
            t = Decimal(p["time"])
            if previous is not None and t >= previous:
                raise ValueError("Invalid history order")
            previous = t
            arrivals.append((p["row"], t, p["late"]))
        high = Decimal(0)
        for _, t, flag in sorted(arrivals):
            if flag != (high - t > 12):
                raise ValueError("Invalid late marker")
            unordered += t < high
            late += flag
            high = max(high, t)
    if (len(seen), unordered, late) != (counts["accepted"], counts["out_of_order"], counts["late"]):
        raise ValueError("History and quality disagree")


def _query(doc, name, args):
    if name == "batch_quality":
        return dict(doc["quality"]), ["batch"]
    limit = args["limit"]
    history = doc["history"]
    if name == "get_history":
        v = args["vehicle_id"]
        rows = [p.copy() for p in history[str(v)][:limit]]
        return dict(vehicle_id=v, rows=rows), [f"readouts/{p['row']}" for p in rows]

    selected, evidence = [], []
    ranking = doc["ranking"]
    for rank, v in enumerate(ranking[:len(ranking) // 20], 1):
        latest = history[str(v)][0]
        if args["missing_only"] and not latest["missing"]:
            continue
        selected.append(dict(vehicle_id=v, rank=rank, missing=latest["missing"], row=latest["row"]))
        evidence.extend([f"ranking/{rank}", f"readouts/{latest['row']}"])
        if len(selected) == limit:
            break
    return selected, evidence


def _check(request, history):
    if type(request) is not dict:
        return "invalid_request"
    args = request.get("args")
    if "version" in request or (isinstance(args, dict) and "version" in args):
        return "cross_version"
    if not _fields(request, {"tool", "args"}) or type(args) is not dict:
        return "invalid_request"
    name = request["tool"]
    if name not in NAMES:
        return "unknown_tool"
    if name == "batch_quality":
        return "invalid_request" if args else None
    if type(args.get("limit")) is not int or not 1 <= args["limit"] <= 5:
        return "invalid_request"
    if name == "list_queue":
        if not _fields(args, {"limit", "missing_only"}) or type(args["missing_only"]) is not bool:
            return "invalid_request"
    else:
        if not _fields(args, {"limit", "vehicle_id"}):
            return "invalid_request"
        vid = args["vehicle_id"]
        if type(vid) is not int or vid <= 0 or str(vid) not in history:
            return "invalid_id"
    return None


def bind(raw, expected):
    """Decode an owned copy and bind all subsequent proposals to this one version."""
    if len(raw) > MAX_SNAPSHOT:
        raise ValueError("Oversize snapshot")
    doc = decode(raw)
    if version(doc) != expected:
        raise ValueError("Wrong snapshot digest")
    with localcontext() as ctx:
        ctx.prec = 28
        _validate(doc)
    remaining = MAX_CALLS

    def submit(proposal):
        nonlocal remaining
        if remaining <= 0:
            raise RuntimeError("Call budget exhausted")
        remaining -= 1
        try:
            req = decode(proposal) if len(proposal) <= MAX_REQUEST else None
        except (ValueError, RecursionError):
            req = None
        error = _check(req, doc["history"])
        if error:
            # Never reflect arbitrary model text. Raw proposals stay with the trusted host.
            name = req.get("tool") if isinstance(req, dict) else None
            call = dict(tool=name if name in NAMES else None, args={}, version=expected,
                        executed=False, facts=None, evidence=[])
        else:
            name, args = req["tool"], req["args"]
            facts, sources = _query(doc, name, args)
            call = dict(tool=name, args=args, version=expected,
                        executed=True, facts=facts, evidence=sources)
        return {"call": call, "error": error}

    return submit


def _send(message):
    sys.stdout.buffer.write(encode(message) + b"\n")
    sys.stdout.buffer.flush()


def main():
    source = sys.stdin.buffer
    initial = source.readline(MAX_SNAPSHOT + 2)
    if len(sys.argv) != 2 or not initial.endswith(b"\n"):
        return 2
    try:
        submit = bind(initial[:-1], sys.argv[1])
    except (ValueError, RecursionError):
        return 2
    _send({"version": sys.argv[1]})
    for _ in range(MAX_CALLS):
        line = source.readline(MAX_REQUEST + 2)
        if not line:
            break
        if not line.endswith(b"\n"):
            return 2  # Never treat the tail of a truncated request as another call.
        _send(submit(line[:-1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
