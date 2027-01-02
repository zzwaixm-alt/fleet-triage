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

## 合成增量的队列发布延迟

在 PowerShell 7 进入项目根目录。按 [README](../README.md) 完成本地模型封存后，单独执行以下命令。无需车联网服务、Qwen 或车辆标签。已有正式回放时，优先使用下文的复算命令。

```powershell
.\scripts\run.ps1 latency
```

每次在 `artifacts/latency/replay-*/` 下新建一组，控制台打印相对路径。使用同一进程、固定模型和一组车辆。脚本以项目内文件锁阻止同类任务重叠。请将训练、起模型、单元测试和其他压测放在不同时间。每批前检查可用物理内存、可提交余量均至少 512 MiB，磁盘至少 2 GiB。这是合成小批的启动保护估计，与两份大型 CSV 的内存要求分开。

1. **输入**使用种子 42 和同一组 1,000 辆合成车。每车有 8 项模拟规格和每个时点 105 个传感器值。为每个传感器生成固定增长率，读数叠加小幅随机扰动，每个值有 1% 概率缺失。静态规格类别不在训练集内。车辆顺序逐批打乱，每车的相对时点严格递增。这组负载不测试补传或乱序。
2. **准备**按 [模型清单](../reports/model_freeze.json) 校验模型来源并在进程内只加载一次。`model_load_ns` 只计 `frozen.load` 的读取、解析及校验，不含解释器启动。编号 −1 的 5,000 条读数建立初始队列，编号 0 的 1,000 条读数用于一次预热，两者都进入历史并单列耗时。
3. **测量**从第 1 至第 30 批，每批恰好 1,000 个不同车号。以生成完毕的原始 CSV 字节交给接收函数为起点，使用单调高精度时钟。计入解析、前版核对、历史拼接、全量清洗与 Parquet 写入、截点核验、特征构造、M-15 推理、全队排序、证据和版本文件写入，直到原子替换 `current.json` 返回。接收的是增量，每批计算覆盖整个已到达的前缀。此前的 `revise` 用于补传修订，不能串成这组向前推进的批次。
4. **核验**在停止计时后检查刚发布的指针和发布前保留的摘要，独立累积原始 CSV 前缀摘要与每车来源行，核对 5% 名额、排名、历史条数、截止时点和最近五条引用。最后检查全部旧版本、文件、收据和源码摘要。输入生成、提交后读回、离线复核不计入单批时延，外部网络不在边界内。`orchestration_ns` 另计寻找模型到最终核验的总耗时。Windows 作业对象核对单进程，`peak_rss_bytes` 为整个回放进程自启动至采集时的峰值工作集，含建库、预热与核验。
5. **结果**以 `summary.json` 为整组完成记录，`measure-*.json` 记录各次原始测量。缺批、重放、断链、审核失败均不能产生成功统计。批次执行中发生可捕获的错误时检查 `failure.json`，资源不足另查 `shortage.json`。断电等情况可能只有部分文件。保留失败目录，不补轮、不跨组拼接或剔除慢样本。可用 `fleet.queue.current(root)` 核对最后发布的快照，切勿把缺少完整汇总的快照当成测量结果。

### 只用公开记录复算

以下命令仅读取 [reports/latency.json](../reports/latency.json)。第 0 批是预热，取第 1 至 30 批耗时升序的第 29 项作为 P95。先用纳秒判断达标，再换算为秒。

```powershell
$r = Get-Content -Raw -Encoding utf8 reports\latency.json | ConvertFrom-Json
if (($r.samples.index -join ',') -ne ((-1..30) -join ',')) { throw 'Incomplete sequence' }
$ns = @($r.samples[2..31].wall_ns | Sort-Object)
[pscustomobject]@{
    MedianSeconds = ($ns[14] + $ns[15]) / 2e9
    P95Seconds = $ns[28] / 1e9
    MaxSeconds = $ns[29] / 1e9
    TargetMet = $ns[28] -le 10000000000
    PeakMiB = $r.peak_rss_bytes / 1MB
}
```

已配置项目 Python 环境时，还可运行下列命令检查 32 份记录的车辆数、名额、输入唯一性、父版本和历史行数。

```powershell
. .\scripts\env.ps1
& $python -B -c "import json,pathlib; from fleet.latency import summarize; r=json.loads(pathlib.Path('reports/latency.json').read_bytes()); s=summarize(r['samples']); assert s==r['stats']; print(s)"
```

## 合成评分封存与复算

这个入口只构造测试夹具，不接受外部数据路径、分区名称或现成模型。用 [README](../README.md#快速开始) 中的环境在 PowerShell 7 下运行。只想做回归时执行 `.\scripts\run.ps1 test`，测试使用独立临时目录，不占用演练目录。

### 首次执行

```powershell
.\scripts\run.ps1 seal-demo
```

脚本先独占创建 `artifacts/seal-demo/v1/`，在模型工作前写 `started.json`，随后用种子 42 的独立随机流生成训练样本和验证特征。80 辆合成训练车各提供一个快照。首次拟合后保存并用预先计算的摘要读回合成模型。评分时只向 `frozen.score` 传入允许的特征，不传车号或验证标签。按车号将每辆车的精确截点与六组未取整分数对齐，检查车辆集合、类型、有限性、概率范围及 B0 的全局时间秩。

分数先写到独立临时文件，同卷重命名成 `scores.json`。写入前的预期摘要通过回读校验后，程序写入 `sealed.json`，随后在控制台打印 `Scores SHA-256`。**请将该行的 64 位十六进制值另外保留**。读回时不应从待核验的文件重新生成可信摘要。

只有封存已提交、协议与独立名册一致、未记录评分失败且摘要匹配，才生成随机验证标签。标签按车号排序后绑定分数摘要，写入 `join.json`。`summary.json` 只保存汇总和摘要。使用每种方法整批原始分数计算 AP，同分组保持原值。前 5% 名额按[协议](EVAL.md)打破同分。基线只在 B0、B1、B2 中按召回率、AP 和简单优先规则选择，指标无定义时保持空值。

### 已有分数时复算

把 `$pin` 设为本副本首次打印并独立留存的值。以下命令用已配置好的本地虚拟环境执行，运行时不重新拟合、载入模型或调用预测。

```powershell
. .\scripts\env.ps1
$pin = Read-Host '输入本次演练首次输出的 Scores SHA-256'
& $python -B -m fleet.seal_demo --replay $pin
```

| 现场状态 | 处理 |
|---|---|
| 已存在演练目录，直接再次执行 `seal-demo` | 退出码 1，不重算，不覆盖已有记录 |
| 评分中断、缺 `sealed.json`、已有 `failure.json` 或原摘要不可用 | 保留现场，不用目录里的散列替代独立记录。可用临时测试夹具排查 |
| 分数已封存，联结或汇总写入时中断 | 有首次摘要时只运行复算。已绑定标签的顺序可以改变，按车号联结后的内容必须不变 |
| 已有成功汇总 | 逐字段复算后核对规范化字节，结果不同则报错，原文件保留 |

每个副本用固定目录和 Windows 文件锁避免误重跑。联结阶段持有只读共享句柄。该机制针对单机流程故障，无法阻止有权限的人删除整套记录或替换可信摘要。演练没有提供真实验证或最终测试入口。真实分区还需核对输入来源、官方名册、特征与车辆的对应关系及外部留存的原摘要。

## 无标签输入对齐演练

在项目根目录使用 PowerShell 7 运行 `.\scripts\run.ps1 align-demo`。该命令只生成合成文件，没有模型、标签、下载或真实分区参数。每次运行创建 `artifacts/alignment/alignment-*/`，首行打印相对路径。它不占用 `seal-demo` 的一次评分机会。

1. 独立名册固定为车号 820001 至 825046。每车有 8 项合成规格和 1 至 7 条读数，每条含 105 个传感器值。用种子 42 和 43 分别打乱相同记录的行序，模拟两次不同的到达过程。每个目录有单独的 `readouts.csv`、`specs.csv`、两张 Parquet 表、`batch.json` 与 `evidence.json`。
2. 两份输入的字节摘要在交给清洗程序前计算。按 CSV 解析每条完整记录，分别求摘要、排序并保留重复次数，连同表头计算 `records_sha256`。这一步覆盖最近五条窗口之前的历史。两次运行的文件字节和行号应改变，完整记录集合必须相同。
3. 逐行比较原 CSV 与清洗结果，包括车号、十进制时点、传感器值、来源行和顺序标志。乱序依据已见最高时点判断，落后严格超过 12 个相对单位才记为迟到。本次专门检查预期全接纳的分区，重复键、隔离行或不完整名册都会导致失败。日常接入的重传和冲突处理规则保持不变。
4. 调用 `fleet.queue.prepare` 生成特征。独立读取规格文件和原始读数，按车保留最近五个时点，再核对截止时点、规格、历史总数、相邻间隔、末值、差分、变化率、窗口均值及末次缺失标志。相邻间隔先用十进制相减再转浮点。窗口内逐列跳过空值，不能引入第六条。仅一条历史时，间隔、差分和变化率为空。来源行从 2 起，含表头，按 CSV 记录计数。
5. 两组证据文件保留至汇总发布完成，全程核对原始摘要、清洗返回与清单。按车号顺序给完整特征和空值掩码计算 `features_sha256`，来源行号单独记在 `evidence_sha256`。两组完整记录、特征必须一致，来源文件与证据必须变化。中断或异常时保留现场，缺少 `summary.json` 就没有成功结果。

### 快速核对公开汇总

以下命令检查[已提交的两组摘要](../reports/alignment.json)。逐车复核需要运行上述演练。

```powershell
$r = Get-Content -Encoding utf8 -Raw reports\alignment.json | ConvertFrom-Json
$a, $b = $r.orders
if ($r.orders.Count -ne 2 -or $r.scope -ne 'synthetic-alignment') { throw 'Unexpected report' }
foreach ($file in 'readouts.csv', 'specs.csv') {
    if ($a.inputs.$file -eq $b.inputs.$file -or $a.records_sha256.$file -ne $b.records_sha256.$file) {
        throw 'Files unchanged or records differ'
    }
}
if ($a.features_sha256 -ne $b.features_sha256 -or $a.evidence_sha256 -eq $b.evidence_sha256) {
    throw 'Check features and provenance'
}
$r.orders | Select-Object seed, rows, singletons, history_references, out_of_order, late
```

演练与 `seal-demo` 使用不同的合成车群。这里检查输入到特征的环节，尚未把结果交给评分封存入口，也没有对真实车辆作效果判断。

## 真实验证分区的无标签预检

在已按本页接入流程发布 v2 的项目根目录运行以下命令。此步骤离线使用本地文件，不下载数据、不启动调度器或模型。只有两张验证 CSV 获准作为原始输入，文件名、字节数和 SHA-256 都须与固定版本相符。缺文件时停止。无需重新运行 `ingest` 或再次读取标签。

```powershell
. .\scripts\env.ps1
& $python -B -m pytest -q tests/test_validation_check.py
.\scripts\run.ps1 validation-check
```

成功首行打印本次 `artifacts\validation-check\check-…` 的路径。把首行路径赋给 `$folder` 后核对与[公开汇总](../reports/validation_check.json)的稳定字段。示例给出本机记录路径，新环境请使用对应的实际路径。

```powershell
$folder = 'artifacts\validation-check\check-c7y54gg_'
$r = Get-Content -LiteralPath (Join-Path $folder 'summary.json') -Raw | ConvertFrom-Json
$ref = Get-Content -LiteralPath reports/validation_check.json -Raw | ConvertFrom-Json
foreach ($k in 'scope','inputs','counts','roster_sha256','cutoffs_sha256') {
    if (($r.$k | ConvertTo-Json -Compress) -cne ($ref.$k | ConvertTo-Json -Compress)) {
        throw "Mismatch in $k"
    }
}
$r.counts
```

1. 名册由 `validation_specifications.csv` 唯一车号生成。8 个规格字段不得为空白。`validation_operational_readouts.csv` 中的车号必须全部在册，核对结束时每辆车至少有一条读数。
2. 持有现有写入锁文件的只读句柄。存在 SQLite 恢复文件时停止。按 `published` 的验证指针读取唯一的成功运行，核对两侧的分区、版本、输入及运行回执，校验 `batch.json` 和两张 Parquet 的摘要。`publication` 保存本次具体发布身份，运行号和二进制文件摘要可能随重建而异。首次接纳 196,227 行，同一批重放可新增 0 行。
3. 先核对完整列名和类型。拒绝表必须为空。只对读数表的车号、十进制时点、源行号、乱序和迟到五列按源行号排序。流式读取 CSV，按车拒绝重复时点，逐行与排序结果核对。时点低于此前最高值为乱序，差值严格大于 12 才标为迟到。程序保留所有业务键用于判重。该步骤单线程，DuckDB 缓冲内存设置为 64 MB，Python 集合和进程总占用另计。这个配置只用于预检，开发集清洗压测的配置保持不变。
4. `roster_sha256` 对应按数值升序的车号数组。`cutoffs_sha256` 对应同顺序的二维数组，每项为 `[车号, 最大时点字符串, 最大时点读数行号, 该车读数总数, 规格行号]`。时点保留 10 位小数，首条记录行号为 2。两者都使用无多余空格的 JSON、UTF-8、SHA-256。历史引用数按每车条数与 5 中较小者求和，只表示预计窗口大小。

本次应看到 5,046 辆、196,227 条、4 辆仅单条历史、每车 1 至 209 条、最近窗口合计 25,104 条。该输入没有乱序和迟到。异常场景由合成测试单独覆盖。程序不导出逐车信息，未检查传感器数值、特征或预测结果。

每次创建独立目录。预检失败时返回非零，在本次目录中记录 `failure.json` 的步骤与异常类型，无成功汇总。按 `inputs`、`roster`、`publication`、`keys`、`save` 定位到输入校验、规格名册、发布身份、逐行比对或落盘。目录不可写或进程中断时可能没有失败文件，缺少本次完整 `summary.json` 时不得使用旧汇总代替。遇到活动写入或未清理的日志文件，先核对接入状态，禁止手工删除账本、日志或改写摘要。

## 验证传感器和最近五条来源

在已有 v2 开发分区的项目根目录运行。先按上节核对名册和事件时间。`validation-sensors` 读取已固定摘要的[键审计报告](../reports/validation_check.json)，独立核对当前输入及发布分区。无网络、训练、推理或标签入口。

```powershell
. .\scripts\env.ps1
& $python -B -m unittest discover -s tests -p test_validation_sensors.py
.\scripts\run.ps1 validation-sensors
```

第一条 Python 命令只用合成小样。第二条命令要求本地已具备验证读数、验证规格、发布账本与验证分区。它不会在缺失文件时重新下载或运行接入。只读句柄从输入校验保持到汇总写入完成。复现时请按一次运行打印的具体目录读取 `summary.json`，比较[本次报告](../reports/validation_sensors.json)中的 `counts`、`cells`、`windows_sha256` 和 `key_audit_sha256`。不同接入批次的运行号和二进制产物摘要可能不同。

- 对 CSV 从第 2 行开始编号。将精确时点规范为 14 位整数加小数点和 10 位小数，左侧补零，使文本排序与事件时间排序一致。以车号和时点联合判重，按到达顺序计算乱序和迟到。传感器只接受有限双精度数及四种缺失标记，分别是空串、`NA`、`NaN` 和 `null`。
- 核对批次摘要、v2 回执与完整表结构，拒绝表须为空。读数的车号、时点、源行号、两个时间标记必须对应。对每辆车，用 SQLite 按事件时间倒序取前五行，与扫描 Parquet 时用最小堆保留的五行逐一比较。名册和末次时点必须重现键审计指纹。`windows_sha256` 对按车号数值升序的 `[[车号, [从新到旧的源行号]], ...]` 计算 SHA-256，编码为无多余空格的 UTF-8 JSON。
- 每次读取 7 个传感器列，15 次覆盖 105 列。每次要求所有源行号出现且仅出现一次，逐项检查数值和缺失位置。只有 Parquet 的 NULL 可以与原始缺失标记对应，数值 0 不能代替缺失。双精度值直接比较，不设容差，正负零相等。汇总不包含逐行数据，也没有生成模型特征或评分。
- 单线程 DuckDB 缓冲上限为 12 MB。Python、SQLite、系统页缓存等另计。临时 SQLite 索引在本次 `artifacts/validation-sensors/check-*/` 子目录中，写完后以同一只读事务执行查询。正常退出及可捕获异常会清理临时目录。强制中断可能遗留含原始读数的缓存，应留在被忽略的本地目录，不要发布。成功仅保留 `summary.json`。可捕获错误在本次目录写入 `failure.json`，记录阶段和异常类型。没有本次成功记录时不得采用其他目录的结果。
