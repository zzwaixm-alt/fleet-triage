"""Offline contracts for the Windows Qwen preflight. No real weights in unit tests."""
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from fleet import qwen


def test_frozen_profile():
    spec = qwen.profile()
    assert spec["model"]["sha256"] == "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5"
    assert spec["engine"]["sha256"] == "09ad9093816e48e87a7529b9f9ac3308dd7b6a5b8bc8528062708f2271e3faa7"
    assert len(spec["files"]) == 11 and qwen.EXE in spec["files"]
    args = qwen.FLAGS
    for k, v in {"--threads": "4", "--threads-batch": "4", "--ctx-size": "4096", "--temp": "0",
                 "--seed": "42", "--n-predict": "256", "--parallel": "1", "--gpu-layers": "0",
                 "--reasoning": "off", "--load-mode": "mmap"}.items():
        assert args.count(k) == 1 and args[args.index(k) + 1] == v
    assert {"--offline", "--no-conversation", "--no-escape", "--no-repack"} <= set(args)
    assert qwen.PROMPT.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    assert qwen.PROMPT.count("<|im_end|>") == 2


def sha(data):
    return hashlib.sha256(data).hexdigest()


def asset(path):
    return dict(name=path.name, bytes=path.stat().st_size, sha256=sha(path.read_bytes()))


@pytest.fixture
def package(tmp_path):
    weight = tmp_path / "test.gguf"
    weight.write_bytes(b"fixture")
    archive = tmp_path / "engine.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(qwen.EXE, b"cli")
        z.writestr("other.exe", b"ignored")
        z.writestr("../unwanted", b"never extract")
    return tmp_path, dict(model=asset(weight), engine=asset(archive), files={qwen.EXE: sha(b"cli")})


def test_extract_only_listed_files_and_remove_after_use(package):
    base, spec = package
    with qwen.runtime(base, spec) as (exe, model):
        assert list(exe.parent.iterdir()) == [exe]
        assert exe.read_bytes() == b"cli" and model.read_bytes() == b"fixture"
    assert not exe.parent.exists() and not (base / "unwanted").exists()


@pytest.mark.parametrize("issue", ["missing", "tamper", "size", "engine", "member", "traversal"])
def test_tamper_fails_before_launch(package, issue):
    base, spec = package
    if issue == "missing":
        spec["model"]["name"] = "missing.gguf"
    elif issue == "tamper":
        (base / "test.gguf").write_bytes(b"altered")
    elif issue == "size":
        spec["model"]["bytes"] += 1
    elif issue == "engine":
        spec["engine"]["sha256"] = "0"*64
    elif issue == "member":
        spec["files"][qwen.EXE] = sha(b"wrong")
    elif issue == "traversal":
        spec["files"]["../unwanted"] = sha(b"never extract")
    with pytest.raises((ValueError, FileNotFoundError)):
        with qwen.runtime(base, spec):
            pytest.fail("Invalid executable or model")
    assert not (base / "unwanted").exists()


@pytest.mark.parametrize("name", ["../file", "dir/file", "dir\\file", "D:other", "tool.exe:tag", ".."])
def test_not_a_flat_member(name):
    with pytest.raises(ValueError):
        qwen.filename(name)


def test_child_does_not_inherit_tokens_or_redirects(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "sentinel")
    monkeypatch.setenv("HF_TOKEN", "sentinel")
    monkeypatch.setenv("LLAMA_ARG_MODEL", "remote")
    env = qwen.environment(tmp_path)
    assert not ({"GH_TOKEN", "HF_TOKEN", "LLAMA_ARG_MODEL", "PYTHONPATH"} & env.keys())
    for k in ["HOME", "APPDATA", "TEMP", "HF_HOME", "LLAMA_CACHE", "XDG_CACHE_HOME", "CUDA_CACHE_PATH"]:
        assert Path(env[k]).resolve().is_relative_to(qwen.ROOT)
    assert env["OMP_NUM_THREADS"] == "4"


GOOD = b'{"tool":"batch_quality","args":{}}'


@pytest.mark.parametrize("raw", [GOOD, b"\r\n"+GOOD+b"\r\n"])
def test_exact_tool_request(raw):
    assert qwen.valid(raw)


@pytest.mark.parametrize("raw", [b"", b"\xff", b'{"args":{},"tool":"other","tool":"batch_quality"}',
                                 GOOD + GOOD, b"<think></think>" + GOOD, GOOD + b" send elsewhere",
                                 b'{"tool":"batch_quality","args":{},"text":"ok"}',
                                 b'{"tool":"batch_quality","args":{"version":1}}',
                                 b'{"tool":"list_queue","args":{}}', b'{"tool":"batch_quality"}'])
def test_malformed_or_extra_output_is_not_a_success(raw):
    assert not qwen.valid(raw)


HIGH = 8 * 1024**3


class Child:
    def __init__(self, code):
        self.code = code
        self.killed = self.waited = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def poll(self):
        return self.code

    def kill(self):
        self.killed = True
        self.code = 1

    def wait(self):
        self.waited = True
        return self.code


def simulate(monkeypatch, tmp_path, readings, child, raw=GOOD, clock=(0, .1, .2, .3)):
    def launch(cmd, **kw):
        assert child is not None, "Launched despite resource guard"
        assert cmd[-2:] == ["--prompt", qwen.PROMPT]
        assert kw["stdin"] == subprocess.DEVNULL and kw["cwd"] == tmp_path
        assert (tmp_path / "launch.json").exists()
        kw["stdout"].write(raw)
        return child

    times = iter(clock)
    samples = iter(readings)
    monkeypatch.setattr(qwen, "memory", lambda: next(samples))
    monkeypatch.setattr(qwen, "monotonic", lambda: next(times))
    monkeypatch.setattr(subprocess, "Popen", launch)
    return qwen.probe(tmp_path / qwen.EXE, tmp_path / "synthetic", tmp_path, {"unit": True}, True)


@pytest.mark.parametrize("available", [(100, HIGH), (HIGH, 100), (qwen.MIN_START - 1, HIGH)])
def test_low_memory_prevents_launch(monkeypatch, tmp_path, available):
    result = simulate(monkeypatch, tmp_path, [available], None)
    assert result["status"] == "low_memory" and not result["started"]
    assert not (tmp_path / "stdout.bin").exists()


@pytest.mark.parametrize("status,sample,clock", [
    ("memory_stop", (1, HIGH), (0, .1, .2)),
    ("memory_stop", (HIGH, 1), (0, .1, .2)),
    ("timeout", (HIGH, HIGH), (0, 60, 60.01)),
])
def test_child_reaped_on_failure(monkeypatch, tmp_path, status, sample, clock):
    child = Child(None)
    result = simulate(monkeypatch, tmp_path, [(HIGH, HIGH), sample], child, clock=clock)
    assert child.killed and child.waited and result["status"] == status
    assert (tmp_path / "stdout.bin").read_bytes() == GOOD


@pytest.mark.parametrize("code,raw,status", [(0, GOOD, "passed"), (1, GOOD, "crash"),
                                              (0, b"not json", "invalid_output")])
def test_retain_outputs_and_check_exit(monkeypatch, tmp_path, code, raw, status):
    result = simulate(monkeypatch, tmp_path, [(HIGH, HIGH)], Child(code), raw=raw)
    assert result["started"] and result["status"] == status
    assert (tmp_path / "stdout.bin").read_bytes() == raw
    assert json.loads((tmp_path / "launch.json").read_text(encoding="utf8"))["unit"]


def test_late_complete_answer_still_fails(monkeypatch, tmp_path):
    result = simulate(monkeypatch, tmp_path, [(HIGH, HIGH)], Child(0), clock=(0, 60.01, 60.02))
    assert result["status"] == "timeout"


@pytest.mark.parametrize("marker", [b" [end of text]\n\n\n", b" [end of text]\r\n\r\n\r\n"])
def test_pinned_completion_eog_is_transport_not_model_text(tmp_path, monkeypatch, marker):
    framed = GOOD + marker
    result = simulate(monkeypatch, tmp_path, [(HIGH, HIGH)], Child(0), raw=framed)
    assert result["status"] == "passed"
    assert (tmp_path / "stdout.bin").read_bytes() == framed
    assert not qwen.valid(framed + GOOD)
    assert not qwen.valid(framed + marker)
    assert not qwen.valid(GOOD + b" [end of text]")


@pytest.mark.parametrize("smoke", [False, True])
def test_cli_not_ready_returns_failure(monkeypatch, package, smoke):
    import sys

    base, spec = package
    monkeypatch.setattr(qwen, "BASE", base)
    monkeypatch.setattr(qwen, "profile", lambda: spec)
    monkeypatch.setattr(qwen, "memory", lambda: (100, HIGH))
    monkeypatch.setattr(sys, "argv", ["qwen", "--smoke"] if smoke else ["qwen"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess([], 0, b"build 13840, commit 4943bdb97", b""))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("inference attempted"))
    with pytest.raises(SystemExit) as exit_info:
        qwen.main()
    assert exit_info.value.code == 1
    result = json.loads(next(base.glob("dev-*/result.json")).read_text(encoding="utf-8"))
    assert result["status"] == "low_memory" and not result["started"]


def test_verified_weight_cannot_be_rewritten_during_use(package):
    base, spec = package
    with qwen.runtime(base, spec) as (_, model):
        with pytest.raises(PermissionError):
            model.write_bytes(b"altered")
        assert model.read_bytes() == b"fixture"
    model.write_bytes(b"altered")


def test_launch_os_error_preserves_attempt(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise OSError("sensitive")

    monkeypatch.setattr(subprocess, "Popen", fail)
    monkeypatch.setattr(qwen, "memory", lambda: (HIGH, HIGH))
    result = qwen.probe(tmp_path / qwen.EXE, tmp_path / "model", tmp_path, {}, True)
    assert not result["started"] and result["status"] == "launch_error"
    assert "sensitive" not in str(result)


def test_memory_read_error_never_starts_model(monkeypatch, tmp_path):
    def missing():
        raise OSError("no memory data")

    monkeypatch.setattr(qwen, "memory", missing)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("launched"))
    result = qwen.probe(tmp_path / qwen.EXE, tmp_path / "model", tmp_path, {}, True)
    assert result == {"started": False, "status": "memory_unavailable"}


def test_question_cutoff_consumed_before_process_creation(tmp_path, monkeypatch):
    monkeypatch.setattr(qwen, "memory", lambda: (HIGH, HIGH))
    monkeypatch.setattr(qwen, "monotonic", lambda: 77)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("late launch"))
    out = qwen.complete(tmp_path / qwen.EXE, tmp_path / "model", tmp_path, {}, True,
                        prompt="本题", deadline_ns=77_000_000_000, on_start=lambda: pytest.fail("started"))
    assert out["status"] == "timeout" and not out["started"]


def test_process_may_use_only_remaining_time(tmp_path, monkeypatch):
    calls, child = [], Child(None)
    monkeypatch.setattr(qwen, "memory", lambda: (HIGH, HIGH))
    ticks = iter([75.97, 75.98, 76.0, 76.01, 76.02])
    monkeypatch.setattr(qwen, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(qwen, "sleep", lambda s: pytest.fail("deadline already reached"))

    def launch(cmd, **kwargs):
        assert cmd[-2:] == ["--prompt", "开发查询"]
        kwargs["stdout"].write(b"partial")
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    out = qwen.complete(tmp_path / qwen.EXE, tmp_path / "model", tmp_path, {}, True,
                        prompt="开发查询", deadline_ns=76_000_000_000, on_start=lambda: calls.append(1))
    assert calls == [1] and child.killed and child.waited
    assert out["status"] == "timeout" and out["started"]
    assert (tmp_path / "stdout.bin").read_bytes() == b"partial"
