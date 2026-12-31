# 批次与恢复

以下操作均在项目根目录执行。先完成 [README](../README.md) 中的环境初始化、六文件校验与车辆审计。运行 `.\scripts\run.ps1 ingest` 处理固定的训练和验证两批传感器读数，规格和随访留在原始文件中供后续阶段按键关联。不要把验证标签传给预测器。

## 数据流

1. `artifacts/ingest/writer.lock` 由操作系统持有，阻止并行写入。文件存在不等于持锁，异常退出会释放系统锁。不要手工删除锁或运行账本。
2. 在 `artifacts/ingest/runs.db` 记录每个分区、版本、源摘要、开始时间与运行号。原始读数逐一验证，清洗产物写到 `artifacts/ingest/v2/<原件 SHA-256>/`。读取旧产物也先核对摘要。`batch.json` 最后写入，标记该分区清洗完毕。历史调试目录 v1 不参与生产读取。
3. DuckDB 按源行顺序记录来源，校验 107 列表头和数值。车号只接受规范的非负整数，0 合法。时间为非负定点数，超过 10 位小数隔离。传感器空值保留，同一车同一时点内容完全相同的保留第一条，内容冲突全部隔离。乱序和延迟标志不参与模型。接纳、重复与隔离互斥。
4. 清洗后按车辆比较原输入和有效读数的末次时间。若有丢车、无效键或末次时间回退，保留排查文件，拒绝发布。两个分区均通过才在同一 SQLite 事务内替换 `published` 的两个指针。`runs.state=ok` 只表示分区处理成功，当前可用版本必须从 `published` 同时读取。
5. 失败记为 `failed`，强制中断留下 `running`，下次持锁启动时转为 `interrupted`。恢复时重新执行 ingest，已完成目录先验证再复用。不要通过更改清单绕过坏文件。若已发布文件被破坏，应先保全现场，核查源文件和代码版本，再在新版本输出目录重建。

## 核查

```powershell
. .\scripts\env.ps1
& $python -B -c "import sqlite3; db=sqlite3.connect('file:artifacts/ingest/runs.db?mode=ro',uri=True); print(db.execute('SELECT split,version,run_id FROM published ORDER BY split').fetchall()); print(db.execute('SELECT state,count(*) FROM runs GROUP BY state').fetchall())"
```

两次干净运行应有两条发布指针，成功分区累计四次。后续重放会增加运行次数，`inserted` 只计算本次新写的已接纳记录。聚合结果用本次源文件摘要对照。轮询按 60 秒前台检查固定文件，并非生产车联网事件流。大规模迟到修订、模型评分和助手尚未接入该账本。

## 清洗压测预演

`.\scripts\run.ps1 bench-demo` 仅使用程序本次生成的 CSV，无需执行真实数据接入步骤。每次在 `artifacts/bench-synthetic/synthetic-*/` 新建目录。命令打印相对路径、每轮质量计数和吞吐汇总。与日常 `ingest` 的发布表、模型及评估数据分开。

1. 种子 42，800 辆和 200 辆合成车各自组成一份输入。车号范围互斥。沿用调度器的 `train` 和 `validation` 文件命名，不含官方记录或标签。每车 8 个时点、105 项传感器，最后一次留一项空值。每份另加一次重传、两条同键冲突和一个非法数值。时点 32 之后的 20 与 19.9999999999 分别测试恰好落后 12 和超过 12 的边界。
2. 每轮使用新进程，限定 DuckDB 4 线程。进程创建、模块导入、输入生成和输出根目录准备在计时前。使用 `perf_counter_ns` 包住完整的 `scheduler.run_once`。计入读取和哈希核验、清洗、Parquet 写入、末次时点核查、SQLite 两分区发布及关闭。不访问外网，不清空操作系统缓存，首轮不代表物理冷盘。
3. 工作进程加入无资源限制的临时 Windows 作业对象。读取操作系统记录的[进程峰值工作集](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters)，包括解释器和依赖自启动以来至采集时的驻留内存。用[作业累计进程数](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information)确认这棵进程树只有一个进程。出现后代、计数缺失或内存查询失败时整轮报错。外层编排和独立核验进程不在被测树内。
4. 六轮完整运行后，用原始返回值对照落盘记录。每轮要求两个全新发布分区、两个成功账本记录、每份 `inserted=accepted`，同时检查输入与输出摘要、Parquet 列名和类型、每一行接纳值及异常原因。已有轮次目录、记录改写、重放、测量缺失或核验失败都不能生成成功汇总。不要把中断目录拼入后续轮次。
5. 吞吐量以去表头的两份输入行数之和除以墙钟秒数。第 0 轮单列，第 1 至 5 轮取逐轮吞吐中位数和最小值。内存取六次峰值的最大值。`orchestration_ns` 另计启动子进程至核验汇总的耗时，不参与吞吐计算。

### 核对汇总

在项目根目录打开 PowerShell，将 `$folder` 设为第一行输出的相对目录。`inputs.json` 保存原始 CSV 摘要，`measure-N.json` 保存工作进程返回，`trial-N/` 保存发布账本及 Parquet。缺少 `summary.json` 表示没有可用汇总。也可以直接从项目已提交的合成小样记录重新计算。

```powershell
$report = Get-Content -Raw -Encoding utf8 reports\bench_synthetic.json | ConvertFrom-Json
$rates = @($report.samples | ForEach-Object { $_.counts.input * 1e9 / $_.wall_ns })
$ordered = @($rates[1..5] | Sort-Object)
$peak = ($report.samples | Measure-Object -Property peak_rss_bytes -Maximum).Maximum
[pscustomobject]@{ First = $rates[0]; Median = $ordered[2]; Slowest = $ordered[0]; PeakMiB = $peak / 1MB }
```

合成结果仅用于验证测量流程。真实开发集目标见[冻结协议](EVAL.md)。

## 开发集清洗压测

在项目根目录的 PowerShell 7 中先运行 `.\scripts\run.ps1 bench-check`。输入限于 `data/scania-v3/` 下的两份本地文件。命令只读取白名单中的文件和仓库内的摘要清单，不联网。首次安装 Python 依赖可按 [README](../README.md#快速开始) 指定离线 wheel 目录。

| 文件 | 字节 | 去表头行数 |
|---|---:|---:|
| `train_operational_readouts.csv` | 1,219,209,878 | 1,122,452 |
| `validation_operational_readouts.csv` | 215,593,159 | 196,227 |

按固定名称、字节数、[SHA-256](scania-v3.json) 和 107 列表头核对。两份固定文件为无跨行字段的数值表，预检按物理行数计数，处理末尾有无换行两种情况。正式运行时父进程从输入核验至输出审计持有 Windows 只读共享句柄，禁止修改或替换文件。预检会读取全部字节，首轮可能命中系统文件缓存。

- `ready` 表示预检通过，完成轮次仍是 0。此时可运行 `.\scripts\run.ps1 bench-dev`。该命令也会完整预检。两条命令共用组锁，任何时刻只允许一组进入测量。请避免与推理、训练或整套测试并行。
- `blocked` 表示资源不够。每轮前物理可用内存和系统可提交余量均需至少 3,536,870,912 字节，按 DuckDB 的 3 GB 配置加 512 MiB 启动余量估算。磁盘需留足剩余轮数加两份临时空间的输入体积，另留 1 GiB，首轮共 12,552,166,120 字节。预检不能保证后续峰值，也不改变冻结的 6 GiB RSS 目标。
- `failed` 表示输入、组锁、读取资源、工作进程或核对出错。`blocked` 与 `failed` 均返回非零。查看首行相对目录中的 `status.json` 和已落盘的记录。若强制中断或磁盘不可写，状态也可能缺失。保留原目录，排除故障后从新组开始，不能单独补一轮或选快的轮次拼接。

`artifacts/bench-development/development-*/` 中的 `run.json` 记录启动时间与环境，`inputs.json` 记录两份读数，`resources-N.json` 为逐轮资源检查，`measure-N.json` 与 `trial-N/` 对应同轮计时和实际产物。暂不公开原始车辆数据。开发集沿用上面的单进程测量边界和六轮统计，正式轮次不使用合成预演的 180 秒超时。在 5,000 行/秒时单轮预计耗时约 264 秒，慢轮与超出内存目标的轮次均保留。`orchestration_ns` 另计本次从准备运行记录、输入核验至汇总前的总耗时。

六轮后逐轮重算来源及产物摘要、检查账本和两个分区的发布状态。按[已核验的 v3 输入](reviews/2026-12-28-phase-2a.md)要求所有行接纳，异常表为空。独立 CSV 解析按来源行对照车号、精确时点、105 个传感器、空值和按车历史最大时点重算的乱序与迟到标志。同一组内，仅当输入和两份输出摘要全部相同，才复用先前的逐行比对结果。

### 读取可采信的结果

将 `$folder` 设为命令打印的实际相对路径。下列检查同时要求完成状态、六轮数据、匹配的汇总摘要和可复算的统计。只出现 `status.json` 或 `summary.pending` 时没有可用成绩。

```powershell
. .\scripts\env.ps1
$folder = 'artifacts\bench-development\development-替换为本次目录后缀'
& $python -B -c "import sys; from pathlib import Path; from fleet.bench_dev import published; r=published(Path(sys.argv[1]).absolute()); print(r['stats'], r['targets'])" $folder
```

吞吐与内存达标标记分别按后五轮中位数 ≥5,000 行/秒、六轮最大峰值 ≤6 GiB 判断。另报首轮及后五轮最慢值。正式测量前只能报告预检状态和合成测试数据。
