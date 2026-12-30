"""Trusted host for the three read-only tools. No router or LLM is involved."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, Timer
from time import monotonic_ns

from . import tools


def development(base, edits, package, sha):
    """Project the verified revised release, omitting scores and raw sensor values."""
    from . import queue, revision, workbench
    from .download import digest
    from .scheduler import exclusive

    if not all((root / "current.json").is_file() for root in (base, edits)):
        raise FileNotFoundError("Run revise first")
    with exclusive(base / "writer.lock"), exclusive(edits / "writer.lock"):
        old, new = queue.current(base), revision.current(edits)
        data = workbench.snapshot(base, edits, old, new, package, sha)
        if (old != queue.current(base) or new != revision.current(edits)
                or digest(package) != sha or revision.version() != new["revision"]["code"]):
            raise ValueError("Evidence changed during projection")
    view = data["after"]
    ranking = [r["vehicle_id"] for r in view["ranking"]]
    if any(not 1 <= v <= 999999 for v in ranking):
        raise ValueError("Outside development roster")
    history = {}
    for car in view["ranking"]:
        points = []
        for p in car["history"]:
            missing = data["values"][str(p["row"])].count(None)
            points.append(dict(time=p["time"], row=p["row"], late=p["late"], missing=missing))
        if points[0]["missing"] != len(car["missing_sensors"]):
            raise ValueError("Latest missing count mismatch")
        history[str(car["vehicle_id"])] = points
    return view["release"], dict(ranking=ranking, history=history, quality=view["quality"])


def _frame(proposal):
    """One untrusted proposal must never be able to inject a second protocol frame."""
    if type(proposal) is not str or len(proposal) > tools.MAX_REQUEST:
        return b"null"
    try:
        raw = proposal.encode("utf-8")
    except UnicodeError:
        return b"null"
    if b"\n" in raw or b"\r" in raw or len(raw) > tools.MAX_REQUEST:
        return b"null"
    return raw


def child_environment():
    keep = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME")
    return {k: os.environ[k] for k in keep if k in os.environ}


@contextmanager
def _watch(process, deadline_ns):
    """An absolute deadline must also interrupt a blocked pipe or handshake."""
    if deadline_ns is None:
        yield
        return
    timer = Timer(max(0, deadline_ns - monotonic_ns()) / 1e9, process.kill)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()
        if monotonic_ns() >= deadline_ns:
            raise TimeoutError("Tool deadline exceeded")


@contextmanager
def session(snapshot, expected, *, deadline_ns=None):
    """Start a fresh stdlib-only child. Never inherit API keys or the parent's Python path."""
    if tools.version(snapshot) != expected:
        raise ValueError("Wrong snapshot version")
    raw = tools.encode(snapshot)
    if len(raw) > tools.MAX_SNAPSHOT:
        raise ValueError("Oversize snapshot")
    worker = Path(tools.__file__).resolve()
    env = child_environment()
    if deadline_ns is not None and monotonic_ns() >= deadline_ns:
        raise TimeoutError("Tool deadline exceeded")
    with subprocess.Popen([sys.executable, "-I", "-B", "-S", str(worker), expected],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=worker.parent.parent,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          env=env) as process, _watch(process, deadline_ns):
        sent = 0
        busy = Lock()
        usable = True

        def exchange(frame):
            process.stdin.write(frame + b"\n")
            process.stdin.flush()
            response = process.stdout.readline()
            if deadline_ns is not None and monotonic_ns() >= deadline_ns:
                raise TimeoutError("Tool deadline exceeded")
            if not response:
                raise ValueError("Worker rejected snapshot or stopped")
            return tools.decode(response)

        def submit(proposal):
            nonlocal sent, usable
            # Both directions share a pipe pair. A second reader could steal the first reply.
            if not busy.acquire(blocking=False):
                raise RuntimeError("Tool session busy")
            try:
                if not usable:
                    raise RuntimeError("Tool session unusable after close or interrupted exchange")
                if sent == tools.MAX_CALLS:
                    raise RuntimeError("Call budget exhausted")
                # If the request left our pipe but its reply was lost, never reuse this stream.
                usable = False
                sent += 1
                result = exchange(_frame(proposal))
                if type(result) is not dict or type(result.get("call")) is not dict:
                    raise ValueError("Invalid worker response")
                if result["call"].get("version") != expected:
                    raise ValueError("Worker snapshot changed")
                usable = True
                return result
            finally:
                busy.release()

        try:
            if exchange(raw) != {"version": expected}:
                raise ValueError("Unbound worker")
            yield submit
        finally:
            usable = False
            process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def demo(snapshot):
    """The published walkthrough: the first shortlisted vehicle with a gap, then batch context."""
    version = tools.version(snapshot)
    calls = []
    with session(snapshot, version) as submit:
        def read(name, **args):
            result = submit(json.dumps(dict(tool=name, args=args)))
            if result["error"]:
                raise ValueError("Walkthrough request denied")
            calls.append(result["call"])
            return calls[-1]["facts"]

        selected = read("list_queue", limit=1, missing_only=True)
        if selected:
            read("get_history", vehicle_id=selected[0]["vehicle_id"], limit=3)
        read("batch_quality")
    return dict(version=version, calls=calls)


def main(requests):
    from . import queue, revision

    if len(requests) > tools.MAX_CALLS:
        raise SystemExit("Expected at most three proposals")
    release, snapshot = development(queue.OUTPUT, revision.OUTPUT, *queue.pinned_model())
    if not requests:
        result = demo(snapshot)
    else:
        version = tools.version(snapshot)
        with session(snapshot, version) as submit:
            result = dict(version=version, responses=[submit(req) for req in requests])
    print(json.dumps(dict(release=release, **result), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
