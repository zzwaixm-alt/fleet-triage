"""Rehearse the score-before-label contract. No official data source or split selector."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from pathlib import Path

from . import frozen, metrics, snapshots
from .download import ROOT
from .scheduler import exclusive
from .win_resources import readonly

SCOPE = "synthetic-validation"
PROTOCOL = "47d4d31fb230c23b0586ed2d9eaaad668f67238a2b7e031e131a9cb97948bc18"
BASELINES = ("B0", "B1", "B2")


def _local(path: Path):
    if path.resolve() != path or not path.is_relative_to(ROOT):
        raise ValueError("Expected a project-local path without redirects")
    return path


def _save(path, data):
    """Use a new file and publish without replacing a prior Windows destination."""
    _local(path)
    pending = path.with_suffix(f".{uuid.uuid4().hex}.part")
    raw = frozen.encode(data)
    with pending.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    pending.rename(path)
    if path.read_bytes() != raw:
        raise ValueError("Unexpected publication bytes")


def _roster(vehicles):
    ids = list(vehicles)
    if (not ids or any(type(v) is not int or v < 0 for v in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Invalid vehicle roster")
    return sorted(ids)


def _align(pairs, ids):
    values = {}
    for vid, value in pairs:
        if type(vid) is not int or vid in values:
            raise ValueError("Invalid or repeated vehicle")
        values[vid] = value
    if sorted(values) != ids:
        raise ValueError("Incomplete vehicle roster")
    return [[vid, values[vid]] for vid in ids]


def _context(ids):
    raw = (ROOT / "docs" / "EVAL.md").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != PROTOCOL:
        raise ValueError("Protocol changed")
    return dict(scope=SCOPE, protocol_sha256=PROTOCOL, roster_sha256=frozen.fingerprint(ids))


def _document(ids, predictions):
    if (set(predictions) != {"cutoffs", "scores", "model_sha256"}
            or set(predictions["scores"]) != set(frozen.KINDS)
            or not re.fullmatch("[0-9a-f]{64}", predictions["model_sha256"])):
        raise ValueError("Expected exactly the six registered methods and a model digest")
    cutoffs = _align(predictions["cutoffs"], ids)
    times = [t for _, t in cutoffs]
    if any(type(t) is not str or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", t) for t in times):
        raise ValueError("Invalid exact cutoff")
    scores = {}
    for name in frozen.KINDS:
        pairs = _align(predictions["scores"][name], ids)
        for _, value in pairs:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Invalid score")
            if name != "B0" and not 0 <= value <= 1:
                raise ValueError("Expected a probability")
        scores[name] = pairs
    if [v for _, v in scores["B0"]] != snapshots.age_scores(times).tolist():
        raise ValueError("B0 must use exact cutoffs across the entire partition")
    return dict(**_context(ids), model_sha256=predictions["model_sha256"], cutoffs=cutoffs, scores=scores)


def _verified(root, ids, expected):
    raw = _local(root / "scores.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Score digest mismatch")
    doc = json.loads(raw)
    context = _context(ids)
    if _local(root / "started.json").read_bytes() != frozen.encode(context):
        raise ValueError("Different attempt or roster")
    body = {k: v for k, v in doc.items() if k not in context}
    if raw != frozen.encode(_document(ids, body)):
        raise ValueError("Unexpected score layout or identity")
    return doc


def seal(root, roster, produce):
    """Reserve before any model work. A partial attempt is never silently retried."""
    ids = _roster(roster)
    context = _context(ids)
    _local(root).mkdir(parents=True, exist_ok=False)
    with exclusive(_local(root / "join.lock")):
        try:
            _save(root / "started.json", context)
            doc = _document(ids, produce())
            expected = frozen.fingerprint(doc)
            _save(root / "scores.json", doc)
            with readonly(_local(root / "scores.json")):
                _verified(root, ids, expected)
                _save(root / "sealed.json", dict(scores_sha256=expected))
            return expected
        except (Exception, KeyboardInterrupt) as exc:
            _save(root / "failure.json", dict(stage="scoring", error=type(exc).__name__))
            raise


def choose(methods):
    """Tie priority is recall, AP, then the first of B0, B1 and B2."""
    if any(methods[k]["recall_at_5pct"] is None or methods[k]["ap"] is None for k in BASELINES):
        return None
    return max(BASELINES, key=lambda k: (methods[k]["recall_at_5pct"], methods[k]["ap"]))


def assess(root, expected, roster, read_labels):
    """Require an independently retained score digest. Replays do not load any model."""
    ids = _roster(roster)
    with exclusive(_local(root / "join.lock")), readonly(_local(root / "scores.json")):
        marker = frozen.encode(dict(scores_sha256=expected))
        if (_local(root / "failure.json").exists()
                or _local(root / "sealed.json").read_bytes() != marker):
            raise ValueError("Scores were not successfully sealed under this digest")
        doc = _verified(root, ids, expected)
        output = _local(root / "summary.json")
        joined = _local(root / "join.json")
        if output.exists() and not joined.exists():
            raise ValueError("Missing original label binding")
        labels = _align(read_labels(), ids)
        if any(type(label) is not int or not 0 <= label <= 4 for _, label in labels):
            raise ValueError("Expected integer class labels from 0 to 4")
        identity = dict(scores_sha256=expected, labels_sha256=frozen.fingerprint(labels))
        if joined.exists():
            if joined.read_bytes() != frozen.encode(identity):
                raise ValueError("Label binding changed")
        else:
            _save(joined, identity)
        methods = {k: metrics.evaluate(ids, doc["scores"][k], labels) for k in frozen.KINDS}
        result = dict(scope=SCOPE, protocol_sha256=PROTOCOL, **identity,
                      model_sha256=doc["model_sha256"], methods=methods, baseline=choose(methods))
        if output.exists():
            if output.read_bytes() != frozen.encode(result):
                raise ValueError("Recomputed results differ from the first report")
        else:
            _save(output, result)
        return result
