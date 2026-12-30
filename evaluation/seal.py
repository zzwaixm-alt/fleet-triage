"""Read-only integrity check. Never decode the questions, answer key or tool data."""
import hashlib
import json

RECEIPT = "reports/agent_freeze.json"
PUBLIC = ("docs/EVAL.md", "docs/AGENT_EVAL.md", "evaluation/__init__.py",
          "evaluation/grade.py", "evaluation/seal.py")
PRIVATE = tuple("artifacts/agent-v1/" + name for name in (
    "prepare.py", "questions.json", "snapshots.json", "answers.json", "evidence.json"))
PROTOCOL = {"format": "fleet-agent-v1", "seed": 42, "python": "CPython 3.12.16",
            "groups": {"answerable": 45, "insufficient": 8, "refused": 7}}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(root, receipt_sha, *, private):
    raw = (root / RECEIPT).read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt_sha:
        raise ValueError("Changed receipt digest")
    doc = json.loads(raw)
    if ({k: v for k, v in doc.items() if k not in ("public", "private")} != PROTOCOL
            or set(doc.get("public", {})) != set(PUBLIC) or set(doc.get("private", {})) != set(PRIVATE)):
        raise ValueError("Changed benchmark contract or file set")
    for kind, paths in (("public", PUBLIC), ("private", PRIVATE if private else ())):
        for name in paths:
            path = root / name
            if path.resolve() != root.resolve() / name or digest(path) != doc[kind][name]:
                raise ValueError(f"Changed {kind} file digest: {name}")
    return doc
