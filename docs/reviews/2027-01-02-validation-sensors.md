# 验证传感器与窗口来源复核 · 2027-01-02 上午

## 结果与边界

使用 [Scania v3 两份输入](../scania-v3.json)及既有 v2 验证分区。程序先核对[上轮审计](../../reports/validation_check.json)的固定摘要，再复查本地账本和分区、车号、时点、源行对应及乱序、迟到标记。5,046 辆车共 196,227 条读数，4 辆只有单条历史。对 105 列逐值比对，所有数值和缺失位置一致。

| 范围 | 记录数 | 传感器单元数 | 其中缺失 |
|---|---:|---:|---:|
| 全部验证读数 | 196,227 | 20,603,835 | 60,339 |
| 每车最近至多五条 | 25,104 | 2,635,920 | 8,128 |
| 每车最后一条 | 5,046 | 529,830 | 1,519 |

全体有 20,543,496 个有限数值。表中后两行是第一行的子集。分母是传感器单元数，不能由缺失数推出缺失车辆数。这里只核对来源和值，未提取模型特征。单条历史车的间隔、差分和变化率留待特征阶段复查。未调用模型、读取验证标签、最终测试集或助手题库。

## 对抗审查与逐项处理

| 风险 | 处理与证据 |
|---|---|
| 只看总数可能漏报换车、列互换、窗口之外的变更 | 逐个源行、逐个传感器按列序直接比较。小样在两份回执均指向新产物时改写旧行、互换相邻分组中的两列、修改最后一格的最低有效位，全部拒绝。复审增加保留原键及缺失总数的跨车整行互换用例 |
| 把空值变零，或者以非有限值代替 NULL | 只接受四种明确的原始缺失表示。SQLite 二进制向量内部用 NaN 代表缺失，只有 Parquet NULL 能与之匹配。分别测空变零、零变空、Parquet NaN、非法数值及溢出。双精度数值直接比较，正负零相等，已单独测试。未声明浮点位模式相同 |
| 堆会淘汰旧数据，无法独立判定所有重复键 | 原始 CSV 使用 SQLite 全量唯一索引判重，按固定宽度的精确时点排序。Parquet 按车用堆取最近五条。对 25,104 个引用逐车逐位核对。小样覆盖 1 与 1.0、相差 10⁻¹⁰ 的时点、恰好相隔 12、乱序及单条历史 |
| 分列比较会漏掉行或错认行序 | 15 批各自核查源行号范围、唯一性和完整性。测试倒序写入 Parquet、错误时间标记、错行号、少一行、改写截止时点指纹或原件摘要 |
| 内存不足、未完成发布或临时原件泄露 | 12 MB 是 DuckDB 缓冲配置，未测进程峰值。临时 SQLite 文件本机曾观测到 209,723,392 字节，位于项目已忽略目录。两次正常返回后各只保留一个汇总。中断未必能清理，不能上传遗留索引。捕获异常后仅记录阶段和类型，模拟写入失败时没有成功汇总 |

## 测试和复现

在项目根目录使用 PowerShell 7，先点载 `. .\scripts\env.ps1`。具体数据准备见[运行说明](../OPERATIONS.md#验证传感器和最近五条来源)。

- 先写 19 个测试，首次收集因模块未实现而失败。系统可提交内存紧张时，逐行插入的小样准备两次出现 DuckDB 分配失败。换为显式列类型和有限缓冲的小样 CSV 后仍遇到一次分配失败。余量恢复后 19 项通过，2.805 秒。保留所有断言。
- 复审增加两项数据错配与浮点语义测试。另加 `& $python -B -m unittest discover -s tests -p test_validation_sensors.py -k lookups_share`，先以 `raw.in_transaction` 为假复现逐次取锁，再改成一次只读事务。最终执行 `& $python -B -m unittest discover -s tests -p test_validation_sensors.py`，主环境 **22 项通过，2.785 秒**。
- 独立离线副本 `.local/verify-sensors-0102/` 使用 Python 3.12.16、DuckDB 1.4.4，13 个本地 wheel，`pip check` 通过。执行 `.\scripts\run.ps1 validation-sensors -BasePython $base -Wheelhouse $wheels`，无数据时退出 1，仅生成 `failure.json`，内容为 `inputs` 和 `FileNotFoundError`。同一专项命令 **22 项通过，2.743 秒**。`Get-FileHash fleet/validation_sensors.py,tests/test_validation_sensors.py,scripts/run.ps1` 三份摘要在复验前后与主环境相同。
- 主环境 `& $python -B -m evaluation --public` 核对 5 份公开文件，未检查私有材料或执行评测。09:10 的可提交余量为 128,741,376 字节，低于此前完整测试期间单个 Python 进程的实际占用。本轮全量回归未验证，凌晨 797 项的通过记录属于上一版本。

| 本机命令 `.\scripts\run.ps1 validation-sensors` | 目录名 | 包含启动的时长 |
|---|---|---:|
| 分次获取读锁 | `check-bie0n2ih` | 332.71 秒 |
| 一次只读事务 | `check-2borqxu9` | 60.82 秒 |

两次输出与[公开汇总](../../reports/validation_sensors.json)的 SHA-256 均为 `82cca4da199916b5136ecf8fa7a13d608cdff1846db479814011187fa27f0348`。两次单次观测可能受缓存与系统负载影响，未用作正式清洗性能或稳定提速的依据。

```powershell
Get-FileHash artifacts/validation-sensors/check-bie0n2ih/summary.json,artifacts/validation-sensors/check-2borqxu9/summary.json,reports/validation_sensors.json
```

## 独立复算

独立验证者只读两份原始 CSV，使用标准库有序插入保留每车最近五条，耗时 12.239 秒。与汇总对照，4 项车辆及历史计数、7 项单元统计、窗口来源指纹均无差异。该复算覆盖原始输入与结果摘要，未独立复读 Parquet。另用下面的命令在主环境复核，输出 `total=20603835`、`finite=20543496`、`missing=60339`、`window_missing=8128` 和 `latest_missing=1519`。

```powershell
. .\scripts\env.ps1
@'
import bisect, csv, hashlib, json, math
from decimal import Decimal
from pathlib import Path

root = Path.cwd()
report = json.loads((root / "reports/validation_sensors.json").read_bytes())
pins = json.loads((root / "docs/scania-v3.json").read_bytes())

def records(name, size, width):
    file = root / "data/scania-v3" / name
    assert file.resolve() == file and file.stat().st_size == size
    with file.open("rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == pins[name]
    with file.open(encoding="utf-8-sig", newline="") as f:
        r = csv.reader(f, strict=True)
        assert len(next(r)) == width
        for i, row in enumerate(r, 2):
            assert len(row) == width and str(int(row[0])) == row[0]
            yield i, int(row[0]), row

recent = {}
for _, v, _ in records("validation_specifications.csv", 231765, 9):
    assert v not in recent
    recent[v] = []
missing = count = 0
for i, v, row in records("validation_operational_readouts.csv", 215593159, 107):
    gaps = 0
    for x in row[2:]:
        if x in ("", "null", "NaN", "NA"):
            gaps += 1
        else:
            assert math.isfinite(float(x))
    count += 1
    missing += gaps
    bisect.insort(recent[v], (Decimal(row[1]), i, gaps))
    if len(recent[v]) > 5:
        recent[v].pop(0)

assert all(recent.values())
refs = [[v, [i for t, i, gaps in reversed(recent[v])]] for v in sorted(recent)]
assert hashlib.sha256(json.dumps(refs, separators=(",", ":")).encode()).hexdigest() == report["windows_sha256"]
n = sum(map(len, recent.values()))
assert (len(refs), count, n, sum(len(a) == 1 for a in recent.values())) == (5046, 196227, 25104, 4)
cells = dict(columns=105, total=105*count, finite=105*count-missing, missing=missing, window=105*n,
             window_missing=sum(g for a in recent.values() for t, i, g in a),
             latest_missing=sum(a[-1][2] for a in recent.values()))
assert cells == report["cells"]
print(cells)
'@ | & $python -I -B -
```
