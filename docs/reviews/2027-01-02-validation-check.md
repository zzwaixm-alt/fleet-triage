# 真实验证分区的无标签预检复核 · 2027-01-02

## 核验范围

在使用模型之前，检查车队名册、时点和发布版本是否彼此对应。北京时间 02:59 执行 `.\scripts\run.ps1 validation-check`，7.66 秒后返回 0。该时间包含启动器，仅记录本机一次运行，不能作为清洗压测成绩。本机汇总 `artifacts/validation-check/check-c7y54gg_/summary.json` 与[公开副本](../../reports/validation_check.json)逐字节一致。使用 `Get-FileHash reports/validation_check.json` 得到 SHA-256 `376a271cbed530cf6c5a1a443fcea24f21995ace906c25a2992da3b86447be3c`。

| 验证内容 | 本机观测 |
|---|---|
| 输入 | 规格 231,765 字节、读数 215,593,159 字节，与 [v3 清单](../scania-v3.json)相符 |
| 车辆与读数 | 5,046 辆、196,227 行，规格车号与读数车号完全相同 |
| 已发布分区 | v2 验证运行 4，重放新增 0。原批次接纳 196,227，重复和隔离各 0 |
| 逐行比对 | 车号、时点、源行号、乱序和迟到标记均一致，乱序与迟到各 0 |
| 历史 | 每车 1 至 209 条。历史条数为 1、2、3、4、5、超过 5 的车辆分别有 4、5、26、43、68、4,900 辆。最近五条窗口预计合计引用 25,104 行 |

只有一条历史的车仍要保留。在下一步核对特征时，应重点检查它们的相邻间隔、差分和变化率是否按冻结约定处理。真实输入没有乱序事件，无法用它来验证迟到处理的正例。

## 对抗审查与处理

| 审查意见 | 处理与验证 |
|---|---|
| 不能通过验证标签派生名册，也不应跟随外部路径或凭目录枚举选表 | 固定原始文件名、大小和摘要，先查公开清单，逐个检查项目路径与只读句柄。测试覆盖额外文件、缺项、跳转、摘要变化及同数量换车 |
| 账本可能存在孤儿指针、旧版本、回放或运行中间态 | 只接受验证指针对应的唯一已结束成功运行。已有写锁、遗留日志、两侧版本或原件摘要不一致时停止。用原始清单复核回放，新增仅允许全量或 0 |
| 同时改写 Parquet 和两份摘要可能绕过单纯的散列检查 | 全表先验列名、顺序和类型，逐行重算五列。测试改写五列各一项、删除传感器列、在两个回执中写入同样的错误计数。回执使用严格 JSON 对比，拒绝布尔值混充整数 |
| 可能以最后到达的记录替代最大事件时点，或在高精度场景丢失差值 | 独立重算每车水位与最大时点。小样包含相差 10⁻¹⁰ 的大数、同刻不同写法和恰好相差 12 的乱序记录。只对超过 12 的差值标记迟到 |
| 复审建议再测拒绝表被同步替换、回执重复键和缺历史 | 在初版 47 项上增加 5 项，分别覆盖空表结构被改、非空拒绝表、两处含重复字段的回执、缺车及读数截断。保留全部原有断言 |
| 说明预检的资源与证据边界 | 单线程 DuckDB 缓冲设置为 64 MB，判重集合随记录数增长，未测进程峰值。此处核对传感器列类型和文件摘要，未逐值比较传感器，未提取真实特征或评分 |

## 独立复算

独立验证者用 Python 标准库分别读取两份允许的 CSV，5.643 秒内复算文件长度、SHA-256、8 项计数和 2 个指纹，差异为 0。未使用业务代码、Parquet 或其他车辆文件。这项独立复算仅覆盖原始输入与汇总。发布链和 Parquet 校验由预检命令及其合成负测覆盖。

可在项目根目录按下列步骤核对公开汇总。输出按 1 至 5、6 及以上分组。正常结果为 `5046 196227 [(1, 4), (2, 5), (3, 26), (4, 43), (5, 68), (6, 4900)] 0 0`。

```powershell
. .\scripts\env.ps1
@'
import csv, hashlib, json, re
from collections import Counter
from decimal import Decimal
from pathlib import Path

base = Path.cwd()
folder = base / "data" / "scania-v3"
ref = json.loads((base / "reports" / "validation_check.json").read_bytes())
pins = json.loads((base / "docs" / "scania-v3.json").read_bytes())

def records(name, size):
    p = folder / ("validation_" + name + ".csv")
    assert p.resolve() == p and p.stat().st_size == size
    with p.open("rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == pins[p.name] == ref["inputs"][p.name]
    with p.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f, strict=True)
        header = next(rows)
        for i, r in enumerate(rows, 2):
            assert len(r) == len(header) and str(int(r[0])) == r[0]
            yield i, int(r[0]), r[1]

spec = {v: i for i, v, _ in records("specifications", 231765)}
assert len(spec) == 5046 and max(spec.values()) == 5047
events = {v: [] for v in spec}
for i, v, t in records("operational_readouts", 215593159):
    assert re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,10})?", t)
    events[v].append((Decimal(t), i))

cutoffs = []
out = late = 0
for v in sorted(spec):
    history = events[v]
    assert history and len({t for t, _ in history}) == len(history)
    high = history[0][0]
    for t, _ in history:
        out += t < high
        late += high - t > 12
        high = max(high, t)
    t, i = max(history)
    cutoffs.append([v, format(t, ".10f"), i, len(history), spec[v]])
sizes = [len(a) for a in events.values()]
assert ref["counts"] == dict(vehicles=len(spec), rows=sum(sizes), singletons=sizes.count(1),
    min_history=min(sizes), max_history=max(sizes), out_of_order=out, late=late,
    history_references=sum(min(n, 5) for n in sizes))
for k, values in (("roster_sha256", sorted(spec)), ("cutoffs_sha256", cutoffs)):
    assert hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest() == ref[k]
print(len(spec), sum(sizes), sorted(Counter(min(n, 6) for n in sizes).items()), out, late)
'@ | & $python -I -B -
```

## 回归与离线复现

先写测试。首次运行 `& $python -B -m pytest -q tests/test_validation_check.py --tb=short` 因缺少 `fleet.validation_check` 收集失败。实现后，测试夹具同时为 `COPY` 和 `read_parquet` 传入未编号参数，实际读到了尚不存在的输出路径。将两个操作拆成临时表与导出，原 47 项通过。复审补充 5 项后，同一命令得到 **52 项通过，10.15 秒**。

独立副本放在 `.local/verify-validation-0102/`，使用公开源码，不复制真实数据、主环境虚拟环境、模型或历史产物。按 [README](../../README.md#快速开始) 使用 Python 3.12.16 和 13 个本地 wheel 离线安装，DuckDB 1.4.4，`pip check` 无错误。副本运行 `.\scripts\run.ps1 validation-check -BasePython $base -Wheelhouse $wheels` 后退出 1，仅生成 `failure.json`，记录 `inputs` 和 `FileNotFoundError`，符合缺输入即停止的预期。

首次测试的两个进程时间重叠。主环境 `.\scripts\run.ps1 test` 在 175.29 秒内 788 项通过、9 项失败。9 项均位于 `tests/test_benchmark.py`，均出现 DuckDB 内存分配失败。副本的专项首次运行 37 项通过、15 项在准备夹具时报错，10.48 秒。副本用 `& $python -B -m pytest --lf -x --tb=short` 追踪到 `ingest.normalize` 的 CSV 读取，观察到可提交余量仅 221,483,008 字节。保留原依赖、测试、断言与系统设置，两次全量复跑按顺序执行。

| 串行命令 | 主环境 | 独立离线副本 |
|---|---|---|
| `.\scripts\run.ps1 test` | 797 项通过，174.44 秒 | 797 项通过，175.61 秒 |

主环境另运行 `& $python -B -m evaluation --public`，输出公开文件 5 份核验通过，未检查私有文件或执行正式评估。真实传感器值和特征、验证分数、最终测试、助手表现及开发集六轮压测均未在本次预检中验证。

离线副本运行前后核对 `Get-FileHash fleet/validation_check.py,tests/test_validation_check.py,scripts/run.ps1`，三个 SHA-256 与主目录一致。两套环境均通过新增的 52 项和所有既有测试。
