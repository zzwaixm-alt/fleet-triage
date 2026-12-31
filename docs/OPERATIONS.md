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

完整开发集压测需单独实现真实输入的只读核对，并在资源充足时按[冻结协议](EVAL.md)执行。不可将上述合成结果用于判定真实开发集目标。
