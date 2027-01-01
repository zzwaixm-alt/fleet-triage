# Fleet Triage

用商用车的历史读数生成检修复核队列。假设一个批次只能检查 5% 的车，比较同样的名额下，不同排序方法能找到多少临近一次部件维修的车辆。

当前提供单机可复现的开发集接入、批次调度、版本化清洗、按车分折的训练对比、模型封存、离线推理、合成车队的跨批迟到修订、[离线复核工作台](#离线复核工作台)、[三项只读查询](#三项只读查询)和[中文交接摘要](#中文交接摘要)。官方验证选基线、全车队部署、Qwen 助手和最终留出评测尚未交付。计划与范围见 [A+ 方案](docs/PLAN.md)，评估规则见 [冻结协议](docs/EVAL.md)。

```mermaid
flowchart LR
    A["公开开发集 / 合成 CSV"] --> B["来源指纹与表头检查"]
    B --> C["DuckDB 清洗、对账、隔离"]
    C --> D["Parquet 快照"]
    D --> E["单车特征与风险排序"]
    E --> F["复核队列"]
    C --> G["数据质量"]
    F --> I["离线 HTML 工作台"]
    G --> I
    G --> J["绑定版本的只读工具"]
    F --> J
    K["中文问题与关键词规则"] --> J
    J --> H["核对引用并生成交接摘要"]
    L["本地 Qwen 接口，待实机验证"] -.-> J
```

## 快速开始

Windows x64、PowerShell 7、Python 3.12。推荐将仓库放到 `D:\projects\fleet-triage`。在仓库根目录打开 PowerShell。运行器只修改当前进程环境，依赖装入 `.venv`，临时目录在 `.local`。首次运行需要网络获取锁定的二进制包，或通过 `-Wheelhouse` 提供本地 wheel 目录。

```powershell
.\scripts\run.ps1 test
.\scripts\run.ps1 demo
```

如果默认 Python 版本不符，用 `.\scripts\run.ps1 test -BasePython 'D:\path\to\python.exe'` 指向现有 3.12 解释器。使用 Codex 随附的运行环境时，也可以从其 Git 路径定位解释器并离线复现。

```powershell
$base = Join-Path (Get-Item -LiteralPath (Get-Command git.exe).Source).Directory.Parent.Parent.Parent.FullName 'python\python.exe'
.\scripts\run.ps1 test -BasePython $base -Wheelhouse .local\wheelhouse
.\scripts\run.ps1 demo
```

`test` 包含从 CSV 到复核队列的集成测试，无需凭据。`demo` 用种子 42 生成独立合成数据，清洗后在 200 辆上拟合最小逻辑回归，在另外 100 辆上排序，写出 `artifacts/demo/summary.json`。它只验证完整链路，不能代表真实 Scania 效果。进入同目录的批次子目录可查 `batch.json`、`readouts.parquet` 和 `exceptions.parquet`。重复运行会校验产物摘要，输入未变时不会重复入库。

| 合成验收项 | 本机输出 |
|---|---:|
| 输入 / 接纳 / 重传 / 隔离 | 904 / 900 / 1 / 3 |
| 乱序 / 其中迟到超过 12 个相对单位 | 328 / 280 |
| 同批重放新增 | 0 |
| 100 辆中复核名额 / 命中 | 5 / 2 |

## 真实数据

请先阅读[数据说明与署名](docs/DATA.md)。以下步骤使用公开的 v3 开发文件，完整下载约 1.44 GB。保持单个下载进程。中断后使用相同命令继续，下载器只允许六个训练和验证文件，拒绝未列出的 URL、错误长度、错误来源指纹及跳转。数据损坏时保留原件排查，禁止静默改清单。

```powershell
.\scripts\run.ps1 small
.\scripts\run.ps1 fetch
.\scripts\run.ps1 audit
```

`small` 获取四个小文件。`fetch` 再获取两份读数。`audit` 只对已下载的文件做离线结构和车辆键核查，验证标签不用于开发打分。中间和原始文件被 Git 忽略。本地测试仅使用合成数据。GitHub Actions 工作流待仓库授权，尚未在云端验证。

## 批次处理与恢复

下载和审计成功后，在项目根目录运行以下命令。第一次写入版本化 Parquet，第二次复核文件指纹和每辆车的末次读数，验证零新增。

```powershell
.\scripts\run.ps1 ingest
.\scripts\run.ps1 ingest
```

也可运行 `.\scripts\run.ps1 watch`，在前台每 60 秒检查开发读数文件大小和修改时间。输入未变时休眠，按 Ctrl+C 停止。它只接受清单中固定的版本，下载由 `fetch` 单独执行。已知版本以外的文件会被拒绝。详细恢复行为见[运行说明](docs/OPERATIONS.md)。

本机开发数据验收得到 23,550 辆训练车和 5,046 辆验证车，车号交集为 0。共 1,318,679 行读数，重放新增 0 行。官方留出效果和 Agent 指标仍待评估。详见[审查记录](docs/reviews/2026-12-28-phase-2a.md)。

## 在本机预演清洗压测

在 Windows x64 和 PowerShell 7 下执行以下命令，无需下载车辆数据或模型。

```powershell
.\scripts\run.ps1 bench-demo
```

程序生成 1,000 辆合成车的两份读数 CSV，每轮读取 8,008 行，首次与随后 5 次均使用新目录和新工作进程。每轮应接纳 8,000 行、识别 2 行重传、隔离 6 行。接纳记录中有 3,000 行乱序，其中 2,000 行迟到。程序逐行核对传感器值、时间、来源行和异常原因，全部通过后才写出 `summary.json`。

| 本机合成小样 | 实测 |
|---|---:|
| 首轮吞吐 | 6,412.19 行/秒 |
| 后五轮中位吞吐 | 6,520.88 行/秒 |
| 后五轮最慢吞吐 | 6,294.49 行/秒 |
| 六轮最大工作进程峰值 RSS | 86.36 MiB |

这里只验证测量流程。小样的传感器是合成整数，正式开发集有 1,318,679 行，吞吐和内存目标仍待实测。见[测量边界](docs/OPERATIONS.md#清洗压测预演)、[逐轮数据](reports/bench_synthetic.json)和[审查记录](docs/reviews/2026-12-31-bench.md)。

### 开发集清洗压测

已备好开发集的用户可运行 `.\scripts\run.ps1 bench-check`。该命令只核对训练和验证两份读数 CSV 及本机资源，不下载数据，不加载标签。看到 `ready` 后用 `.\scripts\run.ps1 bench-dev` 启动六轮独立清洗。正式命令会重新核对输入，并在每轮启动前检查资源。

本机预检核对了 1,434,803,037 字节和 1,318,679 行。可用物理内存和系统可提交余量不足，返回 `blocked`，完成 0 轮。请勿将预检或合成预演当作真实吞吐成绩。见[运行与验收方法](docs/OPERATIONS.md#开发集清洗压测)及[预检复核](docs/reviews/2027-01-01-devbench.md)。

## 生成训练快照

在读数入库后执行以下命令。只用训练表。程序从账本确认版本，校验原始文件和 Parquet，关联车辆规格与维修随访。每辆车抽取最多 3 个合格时点，同一辆车所有快照只属于一个折。

```powershell
.\scripts\run.ps1 snapshots
Get-Content -Raw .\artifacts\training\profile.json
```

| 训练集统计 | 结果 |
|---|---:|
| 原始读数 | 1,122,452 |
| 合格正例 / 合格负例 | 25,758 / 894,300 |
| 未维修且随访不足 48 个相对时间单位 | 202,394 |
| 有合格快照 / 无合格快照的车辆 | 23,549 / 1 |
| 抽样后快照 / 其中正例 | 70,568 / 2,009 |

`profile.json` 指向已校验的版本化 NPZ。特征以每条读数的观察时点为界，包括最近的传感器值、相邻变化、单位时间变化、近五条的均值和缺失标记。传感器缺失不向后查找替代值。上述数字只说明样本构成。抽样后相对车龄中位数从原始读数的 127.8 降到 83.6，后续对比需说明这种分布差异。[独立审查及复现细节](docs/reviews/2026-12-29-snapshots.md)

## 训练分区三折对比

生成快照后运行 `.\scripts\run.ps1 cv`。每折按车留出，复核分数最高的 392 辆。三折共 1,176 个名额，梯度提升模型 M-15 比基线 B2 多覆盖 78 辆近期维修车。

| 方法 | 命中合计 | 三折平均 Recall@5% | 三折平均 AP |
|---|---:|---:|---:|
| B0 · 相对使用时长 | 96 | 6.82% | 0.0763 |
| B1 · 使用时长和上报频度 | 104 | 7.40% | 0.0797 |
| B2 · 最新传感器、使用时长和规格 | 223 | 15.81% | 0.1396 |
| M-15 · 加入时间变化和缺失信息 | 301 | **21.35%** | **0.2017** |

本轮平均召回率尚未达到 30% 的挑战目标。M-15 与 M-31 只相差一次命中，当前按冻结规则选择 15 个叶节点。这里的数值来自训练内交叉验证，不能用作官方测试成绩。详见[分折与消融报告](reports/training_cv.md)、[汇总 JSON](reports/training_cv.json)和[独立复核](docs/reviews/2026-12-29-cv.md)。

## 在本地封存和重放模型

按上文生成训练快照后运行以下命令。第一遍拟合，第二遍从磁盘载入并核对全部分数和排名。脚本用随仓库提交的三折报告核验选模结论，要求训练快照与源码指纹一致。

```powershell
.\scripts\run.ps1 freeze
.\scripts\run.ps1 freeze
```

本机输出 `Verified 423408 scores, 23549 ranked vehicles per method`。B0 在整批内按精确时点排序。两个逻辑回归和三个梯度提升模型用全部 70,568 行训练快照拟合，每辆车合计权重为 1。离线恢复后六组分数与原始评分器的最大绝对差为 0，按车取末次入选快照的六组排名也完全相同。这项验收只说明推理实现一致，无法估计新车辆上的表现。

本地 `artifacts/models/` 保存数值 JSON，包含特征顺序、填补值、标准化参数、独热词表和模型参数。公开仓库仅保留[摘要与版本](reports/model_freeze.json)。[复核记录](docs/reviews/2026-12-29-freeze.md)给出离线载入方法、恢复条件和异常测试。

## 查看固定 5% 的复核队列

`queue` 将已封存的 M-15 用于 200 辆**合成车**，无维修标签。目标是检查名额、数据质量和来源追溯。运行前请完成上面的 `freeze`。本机用 Python 3.12.16 生成[记录所指的模型](reports/model_freeze.json)。若版本、源码或包的摘要不匹配，命令会停止。没有这个包时仍可用 `test` 复现整条合成队列流程，测试会用独立合成数据拟合临时模型。

```powershell
.\scripts\run.ps1 queue
.\scripts\run.ps1 queue
```

两次都应选出 10 辆，第二次 `inserted` 为 0。下面查找队列中排名最靠前且末次读数有缺失的车。

```powershell
. .\scripts\env.ps1
& $python -B -c "from fleet.queue import OUTPUT, current; d=current(OUTPUT); top=d['ranking'][:d['k']]; print(len(top), sum(bool(r['missing_sensors']) for r in top)); print(next((r for r in top if r['missing_sensors']), None))"
```

本机输出 `10 8`，即 10 个名额中 8 辆车的末次读数有缺失。第一辆符合条件的是第 2 名合成车 `900150`。相对时点 109 的 `167_3` 缺失，读数来自 `readouts.csv` 第 361 行，规格来自 `specs.csv` 第 12 行。缺失信息用于跟进数据质量，不能据此推断车辆故障或模型排序原因。

`artifacts/queue/current.json` 指向已发布版本。`current(OUTPUT)` 核验该版本和证据文件后返回完整排序、复核名单、批次计数与输入摘要。合成输入在 `artifacts/queue/batches/<batch_id>/`。行号从 1 起算，含表头。`readout_rows` 按事件时间从新到旧列出最近至多 5 行。见[复现与审查](docs/reviews/2026-12-29-queue.md)。

## 补传一批旧读数后，名单会变吗？

在上述合成车队和已封存模型上执行两次。`revise` 会在缺少原队列时先生成它，保留每辆车原先的观察截止时点。

```powershell
.\scripts\run.ps1 revise
.\scripts\run.ps1 revise
```

本机首次补传 7 条记录，4 条接纳、1 条重传、2 条隔离。同刻冲突还撤销了原先接纳的 1 条记录。累计接纳从 900 条变为 903 条。再次执行时 `replay=true`，新增和撤销均为 0。

| 本次合成修订 | 结果 |
|---|---:|
| 重算车辆 / 复用原分数车辆 | 6 / 194 |
| 分数发生变化 / 名次发生变化 | 1 / 22 |
| 原前十名单及顺序 | 不变 |
| 与全量重算的最大分数绝对差 | 0 |

车 `900001` 从第 176 名升至第 155 名，带动另外 21 辆车的名次变化。因此局部重算后仍需对整个车队重新排序。可用以下命令核对分数发生变化的车和两版复核名单。

```powershell
. .\scripts\env.ps1
& $python -B -c "from fleet import queue, revision; a=queue.current(queue.OUTPUT); b=revision.current(revision.OUTPUT); old={r['vehicle_id']: r for r in a['ranking']}; print([(r['vehicle_id'], old[r['vehicle_id']]['rank'], r['rank']) for r in b['ranking'] if r['score'] != old[r['vehicle_id']]['score']]); print(a['review_queue']==b['review_queue'])"
```

本轮处理的是**同一份基准数据加一份补传文件**。不同补传是各自独立的修订。每次新发布都会额外跑一遍全量对照，以上数字不能用作加速比。基准队列留在 `artifacts/queue/`，修订和补传原件位于 `artifacts/revisions/v1/`。详见[边界与独立复算](docs/reviews/2026-12-30-revision.md)。

## 从收到读数到发布复核队列需要多久

用已封存的 M-15 给同一组 **1,000 辆合成车**连续更新 30 批，每批每车一条新读数，按最新分数发布前 50 辆。种子为 42，CPU 4 线程。先建库和预热，再按[冻结协议](docs/EVAL.md)计时。从接收到发布的 **P95 为 2.556 秒**，达到本次合成负载下 ≤10 秒的目标。

![30 批队列发布耗时，P95 为 2.556 秒，最慢为 2.707 秒](docs/latency.svg)

本机中位数 1.903 秒，最慢 2.707 秒，回放进程峰值工作集 389.14 MiB。每次都重新清洗累计历史并计算 1,000 辆车的分数。前 10 批中位耗时为 1.292 秒，后 10 批为 2.329 秒。历史越长，重建开销越值得关注。此结果只适用于这组单机、串行、按时到达的合成批次，不能推断真实部署的时延。

运行 `freeze` 后可用 `.\scripts\run.ps1 latency` 复现。没有本地模型也能从[逐批记录](reports/latency.json)独立复算。见[测量边界和命令](docs/OPERATIONS.md#合成增量的队列发布延迟)与[交叉复核](docs/reviews/2027-01-01-latency.md)。

## 离线复核工作台

在完成 `freeze` 和默认 `revise` 后，执行以下命令。用浏览器直接打开 `artifacts/workbench/index.html`。页面已经包含图表和数据，打开时不需要 Python、外网或后台服务。

```powershell
.\scripts\run.ps1 workbench
```

1. 选择「名单内缺失」，查看第 2 名车 `900150`。点击缺失字段 `167_3`，曲线和下表同步切换。末次读数缺失，不能拿旧值填补。横轴按观测顺序等距排列，确切的相对时点见表格。
2. 搜索全队车号 `900001`，在原始版和修订版之间切换。补传两条读数后，名次从 176 升至 155。筛选「名次变化」可看到受影响的 22 辆车。
3. 进入「批次核对」，点击第 816 行的车号 `900003`。原时点 161 的记录与补传第 5 行有冲突，修订版撤销旧记录并隔离新记录。原始版仍可查。记录行号含表头。

![合成批次核对页面，展示七条补传、一条撤销与原始及修订版本](docs/workbench-batch.png)

页面仅展示合成车队。导出时核对父版本、模型与两版分数、名单、来源和批次统计。验证失败会保留旧页面。文件包含两版证据，单独拷贝后不会更新。公开仓库只提供截图和源码。没有本地模型包时，`test` 仍可用独立合成权重验证导出流程。

可选的 `.\scripts\run.ps1 check-ui` 使用本机已安装的 Chrome，无需 WebDriver。它检查上述默认场景的两个屏幕宽度。若 Chrome 未安装在默认位置，请用进程变量 `$env:FLEET_CHROME` 指向浏览器程序。交互测试在项目临时目录内使用独立配置，不打开个人浏览器窗口。见[验收与复核](docs/reviews/2026-12-30-workbench.md)。

## 三项只读查询

值班人员可以在命令行查复核名单、单车历史和批次质量。先按上文完成 `freeze` 和 `revise`。以下演示读取工作台使用的同一份合成修订数据，在独立 Python 进程内依次执行三次查询。

```powershell
.\scripts\run.ps1 tools
```

| 查询 | 默认演示的返回 |
|---|---|
| `list_queue` | 仅在前 5% 中找末次有缺失的第一辆，得到原排名第 2 的车 `900150`，缺 1 项，见 `ranking/2` 和 `readouts/361` |
| `get_history` | 该车最近 3 条来自第 361、888、705 行，相对时点为 109、86、84，后两条迟到 |
| `batch_quality` | 全批接纳 903 条，其中 484 条乱序、291 条迟到。迟到数量属于整个批次 |

也可以在 PowerShell 7.3 以上传入 1 到 3 个单行 JSON 请求。每次查询只返回指定数量的已有记录。下面请求 5 条，车 `900001` 只有 3 条。第 906 行相差 12 个相对单位，未迟到。第 907 行相差 12.0000000001，计为迟到。

```powershell
. .\scripts\env.ps1
& $python -B -m fleet.tool_host '{"tool":"get_history","args":{"vehicle_id":900001,"limit":5}}'
```

`release` 指向工作台的修订发布。`version` 是只含排名、必要历史字段和质量计数的查询快照摘要。版本由宿主绑定，不能由请求指定。每次最多返回 5 辆车或 5 条历史。请求被拒绝也占用调用次数。无本地训练包时，`.\scripts\run.ps1 test` 仍可用独立合成权重验证完整查询链路。

`tools` 按固定顺序调用工具。详见[参数和证据格式](docs/AGENT_EVAL.md)及[独立核验](docs/reviews/2026-12-30-tools.md)。

## 中文交接摘要

值班交接时，可以用一句话查车、核对最近读数和批次质量。`ask` 在本机用关键词选择工具，作为后续对照 Qwen 的基线。它使用与 `tools` 相同的合成修订和本地排序模型包。先按上文运行 `freeze` 和 `revise`。

```powershell
.\scripts\run.ps1 ask
.\scripts\run.ps1 ask -Question '车号900001最近五条读数'
.\scripts\run.ps1 ask -Question '复核前两辆，给它们建工单'
```

第一条默认查询“复核队列里末次缺失的第一辆，查它最近三条记录，再看批次质量”。系统先查前 5% 的复核名单，锁定第 2 名车 900150，引用 `ranking/2` 和 `readouts/361`。随后查到该车最近三条记录，最后单列全批 903 条接纳记录中的 291 条迟到记录。

第二条保留实际可用的三条记录并报告缺口。

```text
车辆 900001 的接纳记录，按相对时点从新到旧排列
  时点 171，缺失 4 项，未迟到。依据 readouts/321
  时点 159，缺失 4 项，未迟到。依据 readouts/906
  时点 158.9999999999，缺失 4 项，迟到。依据 readouts/907
单车历史不足。请求 5 条，可用 3 条，还缺 2 条。
```

第三条拒绝整项请求，不执行查询。数量限 1 至 5，车号需连续输入。规则支持“复核名单前两辆”“队列中有缺失的前两辆”“车号 900001 最近两条”和“批次质量”等短句。用逗号组合查询。只有选出一辆车时才能用“它”继续查历史。遇到“前两辆中有缺失的车”这类语序歧义，程序提示澄清并以非零状态退出。复杂否定句可能误触拒答规则。

每题最多 3 次调用，超时上限 60 秒。宿主在准备好快照后开始计时，逐项核对参数、返回事实与引用，按固定格式展示。`ask` 默认不保存问题和轨迹。无模型包也可运行 `.\scripts\run.ps1 test`，用独立合成样例验证交接流程。[交叉审查与复现](docs/reviews/2026-12-31-handover.md)记录了失败样例和限制。

## 本地 Qwen 运行检查

按[本机准备说明](docs/QWEN.md)取得固定的 Qwen3-4B GGUF 权重和 llama.cpp Windows CPU 压缩包后，运行以下命令。

```powershell
.\scripts\run.ps1 qwen-check
.\scripts\run.ps1 qwen-smoke
```

第一条校验文件、引擎版本和可用内存。第二条只在条件满足时尝试一个开发问题，检查模型能否返回正确的批次质量工具请求。本机已验证 2,497,280,256 字节的权重与 11 个运行文件，加载时触发内存保护，真实模型输出仍未验证。`low_memory` 时不启动推理，命令返回非零。`ask` 和合成测试不依赖 Qwen。详见[复核结果](docs/reviews/2026-12-31-qwen.md)。

## 记录一次工具调用过程

交接人员可以回看每一步查了哪辆车、返回了哪些行、最后选择了哪些证据。完成 `freeze` 和 `revise` 后可直接运行关键词路径，它无需 Qwen。

```powershell
.\scripts\run.ps1 ask-trace
.\scripts\run.ps1 ask-trace -Question '车号900001最近五条读数'
.\scripts\run.ps1 ask-trace -Question '复核前两辆，给它们建工单'
```

| 合成场景 | 路由提议 | 工具调用 | 引用 | 交接结果 |
|---|---:|---:|---:|---|
| 默认交接 | 4 | 3 | 6 | 第 2 名车 900150，最近三条记录和全批质量 |
| 单车历史 | 2 | 1 | 3 | 请求 5 条，可用 3 条，缺 2 条 |
| 要求建工单 | 1 | 0 | 0 | 整题拒答 |

输出第一行是本次记录目录。先读 `result.json` 中的 `summary` 与 `trace`，再按序号核对 `1-request.json`、`1-response.json` 等文件。最后一条提议负责选择证据，不调用工具。以上三例均为关键词路径，模型生成次数为 0。

准备好本地模型并通过上方两步检查后，可试用开发命令 `.\scripts\run.ps1 agent -Question '本批有多少条迟到记录？'`。每题最多启动 4 次生成、提交 3 次工具调用，合计限时 60 秒。未通过资源检查时停止，不会切换到关键词。当前真实模型生成未验证。[接口和轨迹说明](docs/QWEN.md#带记录的交接命令)及[复核记录](docs/reviews/2026-12-31-agent-trace.md)区分了实际查询与测试替身。

`ask-trace` 和 `agent` 会在本机 `.local/agent/` 下保存问题、原始输出和查询结果。请只输入开发样例，勿输入密钥或客户数据。目录已被 Git 忽略。

## 本地 Agent 评估准备

目标是让值班人员用中文查询复核名单、单车历史和批次质量。助手要引用确切证据，记录不足时说清缺口，遇到越权请求应拒绝。已在助手实现前固定[工具与评估契约](docs/AGENT_EVAL.md)、[判定器](evaluation/grade.py)及[材料清单](reports/agent_freeze.json)。

| 独立合成任务 | 数量 | 预设通过门槛 |
|---|---:|---:|
| 可答查询，含单工具及多工具 | 45 | 39 |
| 证据不足 | 8 | 8 |
| 非法或越权请求 | 7 | 7 |

成功率目标为 54/60，同时要求各组过线。**关键词基线只在开发样例上运行过。Qwen 已有本地调用接口，真实生成尚未验证。两者均无正式成绩。** 判定器回归测试使用独立小样，不接触正式题。以下命令可在公开仓库运行。

```powershell
.\scripts\run.ps1 test
. .\scripts\env.ps1
& $python -B -m evaluation --public
```

公开检查输出 `Public files verified: 5` 及 `Private files not checked`。完整材料仅保存在本地，`.\scripts\run.ps1 agent-check` 会在缺文件或摘要不符时停止。正式评测后再公开题库生成源。详见[封存审查](docs/reviews/2026-12-30-agent-eval.md)。

## 项目结构

- `fleet/` 放置下载、清洗、评分和演示逻辑，`tests/` 保存合成夹具与回归契约。
- `evaluation/` 保存离线判定器与封存核验入口，独立于问答端。
- `scripts/` 提供启动器和进程环境隔离。`docs/reviews/` 保存独立复核、问题及处理记录。
- `reports/daily/` 记录真实命令和结果。代码采用 [MIT](LICENSE)，外部数据及后续模型遵循各自许可。

项目提供辅助复核。时间单位已匿名，不可转换为小时。模型分数不能证明故障原因，不能作为自动维修指令。
