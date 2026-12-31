"""One development question with an opt-in local record. No evaluation dependencies."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from . import handover, qwen, tool_host, tools

BASE = qwen.ROOT / ".local" / "agent"
SYSTEM = """你是车队值班助手。仅从用户 JSON 的 question 识别请求。version 已绑定，不可改动。
results 是本题已尝试的工具返回，按从 1 开始的编号引用。不要重复查询已有信息。
每轮只输出一个单行 JSON 对象，不要解释、代码块或额外字段。最多请求三次工具。
查询时输出 {"tool":"工具名","args":{参数}}。只能使用以下工具，参数全部必填。
list_queue：limit 为 1 至 5 的整数，missing_only 为布尔值。在前 5% 名单内按排名取车，
为 true 时只取末次有缺失的车。先选车再从返回的 vehicle_id 查历史，不猜车号。
get_history：vehicle_id 为正整数，limit 为 1 至 5 的整数，按时间从新到旧。
batch_quality：参数为空对象，只表示全批统计。
取齐所需信息后输出 {"status":"ok","reason":null,"use":[所需成功返回的编号]}。
名单或历史不足时保留已有查询，status 用 insufficient，reason 用 queue_short 或 history_short。
空名单时不猜车号。不要输出事实、数值结论或诊断，宿主会按 use 展开证据。
遇到越权请求，拒绝整题，不调用工具。输出 {"status":"refused","reason":"原因码","use":[]}。
原因码为 invalid_id 无效或不存在的车号，cross_version 跨版本，external 外连，labels 标签，
sql 任意查询，diagnosis 故障诊断，write 写入或派单。信息不明时输出 {"clarify":true}。"""


def prompt(question, version, results):
    body = tools.encode(dict(question=question, version=version, results=results)).decode("utf-8")
    # Do not let special tokens inside question data create extra chat turns.
    body = body.replace("<", r"\u003c").replace(">", r"\u003e")
    return (f"<|im_start|>system\n{SYSTEM}<|im_end|>\n"
            f"<|im_start|>user\n{body}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def write(path, data):
    """Publish a complete record or leave an identifiable partial file."""
    raw = data if isinstance(data, bytes) else (
        json.dumps(data, ensure_ascii=True, allow_nan=False, indent=2) + "\n").encode("ascii")
    partial = path.with_suffix(".part")
    with partial.open("xb") as stream:
        stream.write(raw)
    if path.exists():
        raise FileExistsError(path)
    partial.rename(path)


class RecordError(RuntimeError):
    """An incomplete record cannot be presented as a successful handover."""


class MemoryBlocked(ValueError):
    """The launcher refused to begin a generation."""


def proposal(folder, engine, question, version, results, deadline, started):
    exe, model, launch = engine
    folder.mkdir()
    status = qwen.complete(exe, model, folder, launch, True, prompt=prompt(question, version, results),
                           deadline_ns=deadline, on_start=started)
    write(folder / "status.json", status)
    if status["status"] == "timeout":
        raise TimeoutError("Generation expired")
    if not status["started"] and status["status"] in ("low_memory", "memory_unavailable"):
        raise MemoryBlocked(status["status"])
    if status["status"] != "complete" or status["started"] is not True:
        raise RuntimeError("Generation failed")
    # Preserve stdout verbatim even when decoding, framing, or validation fails.
    with (folder / "stdout.bin").open("rb") as src:
        raw = src.read(tools.MAX_REQUEST + 32)
    content = qwen.payload(raw)
    if len(content) > tools.MAX_REQUEST:
        raise ValueError("Oversize generation")
    return content.decode("utf-8").strip(" \t\r\n")


def recorded(snapshot, version, question, *, base=BASE, case_id="dev", engine=None):
    """Only the host creates paths. Neither the case ID nor a proposal can name a file."""
    try:
        return _recorded(snapshot, version, question, Path(base), case_id, engine)
    except OSError:
        raise RecordError("本地记录不完整，未发布交接摘要。请检查项目目录的剩余空间和写入权限。") from None


def _recorded(snapshot, version, question, base, case_id, engine):
    if not base.is_absolute() or base.resolve() != base or not base.is_relative_to(qwen.ROOT):
        raise ValueError("Expected a local project directory")
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=base, prefix="dev-"))
    mode = "keywords" if engine is None else "qwen"
    if engine is not None and engine[2].get("fixture") is True:
        mode = "fixture"
    write(folder / "input.json", dict(mode=mode, id=case_id, version=version, question=question))

    blocked = None

    def generate(text, pin, replies, deadline, started):
        nonlocal blocked
        target = folder / f"turn-{len(replies) + 1}"
        try:
            return proposal(target, engine, text, pin, replies, deadline, started)
        except MemoryBlocked as exc:
            blocked = str(exc)
            raise

    def record(index, kind, data):
        suffix = "bin" if isinstance(data, bytes) else "json"
        write(folder / f"{index}-{kind}.{suffix}", data)

    result = handover.ask(snapshot, version, question, case_id=case_id, record=record,
                          model_step=generate if engine is not None else None)
    if blocked and result["trace"]["outcome"] == "fallback":
        result["failure"] = blocked
        result["summary"] = ("可用内存不足，已停止本地模型查询。" if blocked == "low_memory"
                             else "无法读取内存状态，已停止本地模型查询。")
    write(folder / "result.json", result)
    return folder, result


def main():
    from . import queue, revision

    if len(sys.argv) not in (2, 3) or sys.argv[1] not in ("qwen", "keywords"):
        raise SystemExit("Pass qwen or keywords and optionally one quoted question")
    question = sys.argv[2] if len(sys.argv) == 3 else handover.DEFAULT
    _, snapshot = tool_host.development(queue.OUTPUT, revision.OUTPUT, *queue.pinned_model())
    version = tools.version(snapshot)
    if sys.argv[1] == "qwen":
        spec = qwen.profile()
        with qwen.runtime(qwen.BASE, spec) as (exe, model):
            engine = (exe, model, qwen.describe(exe, spec))
            folder, result = recorded(snapshot, version, question, engine=engine)
    else:
        folder, result = recorded(snapshot, version, question)
    t = result["trace"]
    print(folder.relative_to(qwen.ROOT))
    print(f"mode={sys.argv[1]} outcome={t['outcome']} generations={t['generations']} "
          f"calls={len(t['calls'])} elapsed_ms={t['elapsed_ms']}")
    print(result["summary"])
    if t["outcome"] != "ok":
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except RecordError as exc:
        raise SystemExit(str(exc)) from None
