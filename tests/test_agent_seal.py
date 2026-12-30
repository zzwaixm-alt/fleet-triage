"""Check public pins and disposable stand-ins. No test opens the private benchmark."""
import hashlib
import json

import pytest

from evaluation import seal
from evaluation.__main__ import PIN, ROOT


def test_public_contract_and_grader_are_pinned():
    receipt = seal.verify(ROOT, PIN, private=False)
    assert receipt["groups"] == {"answerable": 45, "insufficient": 8, "refused": 7}
    assert receipt["seed"] == 42
    assert receipt["public"]["docs/EVAL.md"] == "47d4d31fb230c23b0586ed2d9eaaad668f67238a2b7e031e131a9cb97948bc18"


def sample(tmp_path):
    doc = json.loads((ROOT / seal.RECEIPT).read_bytes())
    for kind in ("public", "private"):
        for name in doc[kind]:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
            doc[kind][name] = hashlib.sha256(name.encode()).hexdigest()
    return doc


def save(root, doc):
    path = root / seal.RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(doc).encode())
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", seal.PUBLIC + seal.PRIVATE)
def test_file_tamper_detected_and_not_repaired(tmp_path, name):
    receipt = sample(tmp_path)
    pin = save(tmp_path, receipt)
    assert seal.verify(tmp_path, pin, private=True) == receipt
    target = tmp_path / name
    target.write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        seal.verify(tmp_path, pin, private=True)
    assert target.read_bytes() == b"changed"


@pytest.mark.parametrize("damage", ["path", "missing", "group", "swap", "seed"])
def test_bad_receipts_fail_before_reading_files(tmp_path, damage):
    doc = sample(tmp_path)
    pin = save(tmp_path, doc)
    if damage == "path":
        doc["private"]["../foreign"] = "a" * 64
    elif damage == "missing":
        doc["private"].pop(seal.PRIVATE[0])
    elif damage == "group":
        doc["groups"]["refused"] = 6
    elif damage == "seed":
        doc["seed"] = 41
    else:
        doc["private"][seal.PRIVATE[0]] = "0" * 64
    other = save(tmp_path, doc)
    with pytest.raises(ValueError):
        seal.verify(tmp_path, pin if damage == "swap" else other, private=True)


def test_public_verification_never_implies_private_availability(tmp_path):
    doc = sample(tmp_path)
    pin = save(tmp_path, doc)
    (tmp_path / seal.PRIVATE[-1]).unlink()
    seal.verify(tmp_path, pin, private=False)
    with pytest.raises(FileNotFoundError):
        seal.verify(tmp_path, pin, private=True)
