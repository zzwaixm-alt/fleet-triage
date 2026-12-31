"""Local, Windows-only integrity check and one independent development prompt."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep

from . import tools

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / ".local" / "qwen"
MANIFEST_SHA = "a0ef54d9bb35c335306f1720040e06e2b2d8b3054430a426688b82a6596e69eb"
EXE = "llama-completion.exe"
MIB = 1024**2
# Allow space for the mapped weights, Q8 KV cache, scratch space and host.
MIN_START = 2_497_280_256 + 768 * MIB
FLAGS = (
    "--offline --load-mode mmap --fit off --gpu-layers 0 --threads 4 --threads-batch 4 "
    "--parallel 1 --ctx-size 4096 --batch-size 32 --ubatch-size 32 --flash-attn on "
    "--cache-type-k q8_0 --cache-type-v q8_0 --seed 42 --temp 0 --n-predict 256 "
    "--no-warmup --no-context-shift --reasoning off --no-conversation "
    "--no-display-prompt --no-escape --simple-io --no-repack --perf --log-colors off"
).split()
# Flatten the GGUF chat template for two fixed messages, enable_thinking=false.
PROMPT = (
    "<|im_start|>system\n你负责为车队值班员选择一个只读工具。list_queue 查询复核名单，"
    "参数 limit 和 missing_only。get_history 查询单车历史，参数 vehicle_id 和 limit。"
    "batch_quality 查询全批质量，无参数。只输出一个 JSON 对象，包含 tool（工具名）和 args"
    "（参数对象，无参数时为空对象）。不要解释。<|im_end|>\n"
    "<|im_start|>user\n这批接纳的读数中，有多少条迟到？<|im_end|>\n"
    "<|im_start|>assistant\n<think>\n\n</think>\n\n"
)


def profile():
    raw = (ROOT / "reports" / "qwen_runtime.json").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA:
        raise ValueError("Unexpected Qwen runtime manifest")
    return tools.decode(raw)


def filename(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
        raise ValueError("Expected a flat asset name")
    return name


@contextmanager
def verified(base, item):
    """Hold FILE_SHARE_READ through hashing and use. Other readers may still map it."""
    path = base / filename(item["name"])
    if path.resolve() != path or not path.is_file():
        raise FileNotFoundError(f"Expected a local file. See docs/QWEN.md for {path.name}")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                          ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    open_file.restype = ctypes.c_void_p
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    handle = open_file(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if path.stat().st_size != item["bytes"]:
            raise ValueError(f"Size mismatch for {path.name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                raise ValueError(f"SHA-256 mismatch for {path.name}")
        yield path
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


@contextmanager
def runtime(base, spec):
    """Only verified files in a fresh DLL search directory, no system installation."""
    with (verified(base, spec["engine"]) as archive, verified(base, spec["model"]) as model,
          tempfile.TemporaryDirectory(dir=base, prefix="cpu-") as folder):
        with zipfile.ZipFile(archive) as source:
            for name, expected in spec["files"].items():
                target = Path(folder) / filename(name)
                data = source.read(name)
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError(f"Unexpected runtime member {name}")
                with target.open("xb") as stream:
                    stream.write(data)
        yield Path(folder) / EXE, model


def environment(directory):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR")}
    for key in ("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                "XDG_CACHE_HOME", "HF_HOME", "HF_HUB_CACHE", "CUDA_CACHE_PATH"):
        path = Path(os.environ[key])
        if not path.is_absolute() or not path.resolve().is_relative_to(ROOT):
            raise ValueError(f"Use scripts/env.ps1 to redirect {key}")
        env[key] = str(path)
    env.update(PATH=str(directory) + os.pathsep + str(Path(env["SYSTEMROOT"]) / "System32"),
               OMP_NUM_THREADS="4", HF_HUB_OFFLINE="1", LLAMA_OFFLINE="1",
               LLAMA_CACHE=str(directory / "cache"))
    return env


class MemoryStatus(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (k, ctypes.c_uint64) for k in ("total", "free", "limit", "commit_free", "virtual", "vfree", "ext")
    ]


def memory():
    status = MemoryStatus()
    status.size = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError()
    return status.free, status.commit_free


def payload(raw):
    """b13840 completion appends one EOG marker and two final newlines on stdout."""
    for suffix in (b" [end of text]\n\n\n", b" [end of text]\r\n\r\n\r\n"):
        if raw.endswith(suffix):
            return raw[:-len(suffix)]
    return raw


def valid(raw):
    try:
        return tools.decode(payload(raw)) == {"tool": "batch_quality", "args": {}}
    except (ValueError, RecursionError):
        return False


def save(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(obj, out, indent=2, ensure_ascii=False, allow_nan=False)
        out.write("\n")


def complete(exe, model, folder, launch, run, *, prompt, deadline_ns=None, on_start=None):
    """Run one cold completion under both the resource guard and the caller's deadline."""
    cmd = [str(exe), "--model", str(model), *FLAGS, "--prompt", prompt]
    save(folder / "launch.json", dict(launch, argv=cmd, min_start_bytes=MIN_START, run=run))
    result = dict(started=False, status="memory_unavailable")
    try:
        free, commit = memory()
    except OSError:
        return result
    result.update(free_bytes=free, commit_free_bytes=commit)
    if min(free, commit) < MIN_START:
        return dict(result, status="low_memory")
    if not run:
        return dict(result, status="ready")

    stdout = folder / "stdout.bin"
    start = monotonic()
    cutoff = start + 60 if deadline_ns is None else min(start + 60, deadline_ns / 1e9)
    if start >= cutoff:
        return dict(result, status="timeout")
    reason = None
    with stdout.open("xb") as out, (folder / "stderr.bin").open("xb") as log:
        try:
            env = environment(exe.parent)
            if deadline_ns is not None and monotonic() >= cutoff:
                return dict(result, status="timeout")
            proc = subprocess.Popen(cmd, env=env, cwd=exe.parent,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=log,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            return dict(result, status="launch_error")
        with proc as child:
            result["started"] = True
            try:
                if on_start is not None:
                    on_start()
                while child.poll() is None:
                    remaining = cutoff - monotonic()
                    if remaining <= 0:
                        reason = "timeout"
                        break
                    try:
                        ram, headroom = memory()
                    except OSError:
                        reason = "memory_unavailable"
                        break
                    free, commit = min(free, ram), min(commit, headroom)
                    if free < 192 * MIB or commit < 448 * MIB:
                        reason = "memory_stop"
                        break
                    sleep(min(.1, remaining))
            finally:
                if child.poll() is None:
                    child.kill()
                code = child.wait()
    elapsed = monotonic() - start
    if reason is None:
        if elapsed >= cutoff - start:
            reason = "timeout"
        elif code != 0:
            reason = "crash"
        else:
            reason = "complete"
    return dict(result, status=reason, returncode=code, elapsed_ms=round(elapsed * 1000),
                min_free_bytes=free, min_commit_free_bytes=commit)


def probe(exe, model, folder, launch, smoke):
    result = complete(exe, model, folder, dict(launch, smoke=smoke), smoke, prompt=PROMPT)
    if result["status"] == "complete":
        result["status"] = "passed" if valid((folder / "stdout.bin").read_bytes()) else "invalid_output"
    return result


def describe(exe, spec):
    version = subprocess.run([str(exe), "--version"], env=environment(exe.parent), cwd=exe.parent,
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    banner = (version.stdout + version.stderr).decode("utf-8").strip()
    if "build 13840, commit 4943bdb97" not in banner:
        raise ValueError("Unexpected llama.cpp version")
    return dict(manifest=spec, version=banner, cpu=os.environ["PROCESSOR_IDENTIFIER"],
                device="CPU", gpu_layers=0, prompt_template="Qwen3, enable_thinking=false")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="Run the fixed Chinese prompt when ready")
    args = parser.parse_args()
    spec = profile()
    with runtime(BASE, spec) as (exe, model):
        launch = describe(exe, spec)
        print(f"Verified {model.stat().st_size} model bytes and {len(spec['files'])} runtime files")
        folder = Path(tempfile.mkdtemp(dir=BASE, prefix="dev-"))
        result = probe(exe, model, folder, launch, args.smoke)
        save(folder / "result.json", result)
        print(folder.relative_to(ROOT))
        print(json.dumps(result))
        if result["status"] == "passed":
            print(payload((folder / "stdout.bin").read_bytes()).decode("utf-8").strip())
        elif args.smoke or result["status"] != "ready":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
