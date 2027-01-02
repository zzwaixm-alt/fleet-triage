# 项目状态

北京时间 2027-01-02。A+ 已明确批准。阶段 2C 的离线工作台已通过验收。A+ 本地助手的独立合成评估材料与判定器已封存。三项只读工具和中文关键词交接已在合成样例上跑通。已接入本地模型提议和记录接口，已验证关键词路径与独立测试替身。受可用内存限制，真实 Qwen 生成尚未通过。阶段 3 已在合成小样上预演 CSV 至 Parquet 的吞吐和内存测量，并核对两份真实开发读数。实际六轮压测尚受可用内存限制。合成增量队列已完成一次完整的 30 批测量，P95 为 2.556 秒，达到 ≤10 秒的目标。六方法评分封存与无标签输入对齐已分别通过合成演练，已核对真实验证分区的名册、全部读数键、传感器值、缺失位置与最近五条来源，未提取真实验证特征或正式评分。

## 会话恢复

只在 `D:\projects\fleet-triage` 工作。显式指定 cwd，无配置文件 PowerShell，先 `. .\scripts\env.ps1`，再 `Get-Content -Raw STATE.md`、`git status --short --branch`、`git log -3 --oneline` 和 `Get-Content -Raw BLOCKERS.md`。检查是否有并发写入，保留未提交的他人工作。所有项目文件、模型、临时目录、日志和环境均在 D 盘项目内。仅 Codex 调度元数据获项目外例外。禁止改系统配置、安装服务和强推。

## 当前进度

- [冻结协议](docs/EVAL.md) 在 `48ba173` 提交。开发集六文件已校验，审计车号交集 0。`.\scripts\run.ps1 ingest` 接纳 1,318,679 行，同批重放新增 0。当前读取 v2 的已发布分区。见[操作说明](docs/OPERATIONS.md)。
- `.\scripts\run.ps1 snapshots` 仅从训练分区生成 70,568 个快照，正例 2,009。使用 `fleet.snapshots.load_snapshots(TARGET)` 加载 `artifacts/training/profile.json` 指向的版本，忽略预检时的非版本化文件。凌晨键审计版本的 `.\scripts\run.ps1 test` 在主环境串行通过 797 项。[阶段 2B 快照复核](docs/reviews/2026-12-29-snapshots.md)。
- `.\scripts\run.ps1 cv` 生成 7 种方法、21 个模型折的训练内结果。按冻结规则选择 M-15，平均 Recall@5% 21.35%，训练内 B2 为 15.81%。见[训练报告](reports/training_cv.md)和[交叉审查](docs/reviews/2026-12-29-cv.md)。可从 `artifacts/cv/44692232be09a22cdfded20a95dc6d33fecde6d14dfe7dcbd6d101059137a376/summary.json` 读取本机结果。首轮 1f512138 开头的目录仅供审计。
- `.\scripts\run.ps1 freeze` 生成 545,032 字节的本地模型包。六种方法共 423,408 个训练快照分数均与原始评分器完全相同。加载时按 [封存记录](reports/model_freeze.json) 中的 `source_sha256` 和 `bundle_sha256` 定位 `artifacts/models/<source_sha256>/<bundle_sha256>.json`，始终传独立保存的摘要。先前 `456261c8` 开头的目录仅供审计。参见[复核](docs/reviews/2026-12-29-freeze.md)。
- `.\scripts\run.ps1 queue` 用已封存 M-15 对 200 辆合成车打分，选出 10 辆，重放新增 0。`fleet.queue.current(OUTPUT)` 复核指针、版本和证据后返回完整排名和来源行。当前版本 `96030153`，早期 `31113b9f` 仅供审计。见[复核](docs/reviews/2026-12-29-queue.md)。
- `.\scripts\run.ps1 revise` 处理 7 条合成补传，重算 6 辆、沿用 194 辆的 M 分数，22 辆排名变化，前 10 顺序不变。新增版本发布前还单独核对全量重算。`fleet.revision.current(revision.OUTPUT)` 从 `artifacts/revisions/v1/` 读取当前修订 `2196fe2e`，校验原始补传字节。旧预检目录上层的 `c18d0824` 不参与读取。[复核记录](docs/reviews/2026-12-30-revision.md)。
- `.\scripts\run.ps1 workbench` 对两版合成发布复算后生成 `artifacts/workbench/index.html`。`.\scripts\run.ps1 check-ui` 在 1422 与 390 像素下各通过 23 项检查。页面展示 200 辆、前 10 名、两版 1,803 条历史和 8 项变更。它是静态文件，不能接收实时补传。[验收记录](docs/reviews/2026-12-30-workbench.md)。
- A+ 助手评估已按[独立契约](docs/AGENT_EVAL.md)封存。[清单](reports/agent_freeze.json)的 SHA-256 为 `81bd7f5570cc5e6f474fd58c7296edabd93ff8354005dd51916cdb02d3510f4a`。`.\scripts\run.ps1 agent-check` 核验 5 份公开文件及 5 份私有文件的摘要，不运行评测。公开副本用 `& $python -B -m evaluation --public`。不得直接查看 `artifacts/agent-v1/`、在开发中加载题库或刷新清单。见[审查](docs/reviews/2026-12-30-agent-eval.md)。
- `.\scripts\run.ps1 tools` 将工作台修订 `2196fe2e` 投影为只读快照 `02c107cf`。默认示例返回第 2 名车 900150、最近三条历史和批次计数。两个环境各 368 项通过，独立核对 211 次查询、813 条引用，差异 0。见[工具审查](docs/reviews/2026-12-30-tools.md)。工具进程不导入 `evaluation`。
- `.\scripts\run.ps1 ask` 按中文问题选择查询，以真实返回生成引用。默认示例执行 3 次，引用 6 处。`-Question '车号900001最近五条读数'` 可用 3 条，缺 2 条。主环境和独立副本各通过 453 项测试，含 85 项交接测试。见[审查](docs/reviews/2026-12-31-handover.md)。这是独立的关键词基线，未做正式评测。
- `.\scripts\run.ps1 qwen-check` 核对项目 `.local/qwen/` 下的权重、引擎压缩包、11 个运行文件及 b13840 版本。按[说明](docs/QWEN.md)读取本地资源检测结果。低内存时两条命令都会返回非零，不能当成推理通过。三次早期开发加载被内存保护中止，均无输出。[审查](docs/reviews/2026-12-31-qwen.md)记录试验条件和停止原因。
- `.\scripts\run.ps1 ask-trace` 在合成车队上实测 3 个场景、7 次提议、4 次工具调用和 9 处引用。`agent` 接入同一交接宿主，模型失败不回退关键词。本机实际入口被内存检查拦截。模型输出、正式成绩仍未验证。见[交叉复核](docs/reviews/2026-12-31-agent-trace.md)。记录保存在 `.local/agent/`，默认 `ask` 不记录。
- `.\scripts\run.ps1 bench-demo` 用 1,000 辆合成车、每轮 8,008 行完成 6 次独立清洗。主环境首轮 6,412.19 行/秒，后五轮中位数 6,520.88 行/秒，最慢 6,294.49 行/秒，六轮最大峰值 RSS 86.36 MiB。修复后主环境预演目录为 `artifacts/bench-synthetic/synthetic-gxnpm31m/`，初版 `synthetic-lvtv1ck1` 只供排查。参见[逐轮结果](reports/bench_synthetic.json)与[复核](docs/reviews/2026-12-31-bench.md)。正式开发集未压测。
- `.\scripts\run.ps1 bench-check` 已核对 Scania v3 两份读数的名称、大小、107 列表头、行数和 SHA-256。两份共 1,434,803,037 字节、1,318,679 行。物理内存和可提交余量不足，返回 `blocked`、退出 1，正式运行 0 轮。`bench-dev` 的互斥、资源检查、慢轮保留和发布审计在独立合成夹具上验证。见[运行条件](docs/OPERATIONS.md#开发集清洗压测)与[交叉审查](docs/reviews/2027-01-01-devbench.md)。
- `.\scripts\run.ps1 latency` 固定 1,000 辆合成车和 M-15。每车 5 条建库、1 条预热后连续更新 30 批。每批发布 50 个复核名额，P95 为 2.5556593 秒，最慢 2.7072809 秒，峰值工作集 389.14 MiB。已保留完整组 `artifacts/latency/replay-e297666e12be4546aa6cc79129591cc8/`。复查请用[逐批记录](reports/latency.json)和[复算命令](docs/OPERATIONS.md#只用公开记录复算)，不重新挑选样本。见[交叉审查](docs/reviews/2027-01-01-latency.md)。
- `.\scripts\run.ps1 seal-demo` 已在合成夹具完成一次全分区评分。5,046 辆车、六方法、30,276 个分数，名额 252。合成基线 B2 不用于正式对照。主环境 `artifacts/seal-demo/v1/` 已保留，禁止为重复演示删除目录。复核只用 `& $python -B -m fleet.seal_demo --replay 09b6c7e68f5209e03f3a646ed8d5d4cac21aac871154ce2dde31f6731c22c36b`。见[演练汇总](reports/seal_demo.json)、[交叉审查](docs/reviews/2027-01-01-score-seal.md)和[操作说明](docs/OPERATIONS.md#合成评分封存与复算)。
- `.\scripts\run.ps1 align-demo` 对同一组 5,046 辆合成车、20,181 条读数分别用种子 42 和 43 改变行序。两组完整记录和特征摘要相同，来源证据不同。每组 18,020 个历史行引用和 5,046 个规格行均经独立复核。工作目录 `artifacts/alignment/alignment-fd5aa96368ac4bac9a8d1f932a668ca7/`。见[汇总](reports/alignment.json)、[复核](docs/reviews/2027-01-01-alignment.md)和[运行说明](docs/OPERATIONS.md#无标签输入对齐演练)。未调用模型或读取标签。
- `.\scripts\run.ps1 validation-check` 只从规格和读数核对 v2 已发布的验证分区。5,046 辆、196,227 行的业务键、源行号、乱序和迟到标记均一致，4 辆只有单条历史，最近至多五条预计引用 25,104 行。独立复算 8 项计数与 2 个指纹一致。工作目录 `artifacts/validation-check/check-c7y54gg_/`。见[汇总](reports/validation_check.json)、[操作说明](docs/OPERATIONS.md#真实验证分区的无标签预检)与[复核](docs/reviews/2027-01-02-validation-check.md)。
- `.\scripts\run.ps1 validation-sensors` 逐项核对 20,603,835 个传感器单元，20,543,496 个有限值、60,339 个缺失均一致。最近至多五条共 25,104 个源行引用，CSV 索引和 Parquet 堆排序结果相符。单次读事务版本在 `artifacts/validation-sensors/check-2borqxu9/`，60.82 秒，汇总与初版一致。主环境与隔离副本各通过 22 项新测试，全套回归尚待资源允许。见[结果](reports/validation_sensors.json)、[运行说明](docs/OPERATIONS.md#验证传感器和最近五条来源)与[复核](docs/reviews/2027-01-02-validation-sensors.md)。
- [GitHub](https://github.com/zzwaixm-alt/fleet-triage) 已发布源码。只有 CI 工作流受 GitHub OAuth 权限阻塞，见 [BLOCKERS](BLOCKERS.md)。每次远程操作先检查 `gh auth status` 与账号。源代码公开提交和完整本地提交的哈希可不同。保留本地历史和工作流，用户已在网页确认过授权，CLI 换取凭据时两次 EOF。当前无 workflow 权限，继续只发布源码，不后台触发设备码或操作浏览器。

已写入[今日凌晨及上午记录](reports/daily/2027-01-02.md)，16:15 继续汇总。当前可提交内存偏低，主环境、隔离副本、较大的 DuckDB 测试和独立复算应串行运行。保留并发初次运行的内存错误记录。

## 下一步

1. 轻负载时先单独运行 `.\scripts\run.ps1 qwen-check`。若 `ready`，才尝试独立开发题 `qwen-smoke`，通过后再用 `agent` 核对原始输出、计数和耗时。仅用 1 至 999999 的开发车号。低内存时不重复加载、重下模型或调整系统。
2. 独立运行 `.\scripts\run.ps1 bench-check`。若 `ready`，按[操作说明](docs/OPERATIONS.md#开发集清洗压测)运行 `bench-dev`，只允许两份固定读数，禁止与推理或整套测试并行。六轮结束后用 `published()` 核验，交由独立验证者复算，保留所有轮次及目标未达情况。若已存在有效的一组正式测量，优先审计并记录，避免重复执行。
3. 资源允许时单独跑 `.\scripts\run.ps1 test`，核对凌晨 797 项加本轮 22 项。内存仍低时先单跑 `& $python -B -m unittest discover -s tests -p test_validation_sensors.py`，不得把专项通过写成全量通过。下一个增量是验证集无标签特征核对。沿用固定两份原件、v2 发布身份、名册、截止及窗口指纹。先用小样覆盖单条历史、整列缺失、末条缺失、精确间隔与最近五条不足等边界，再根据资源按车或分块核对冻结特征计算。特别检查 4 辆单条历史车的相邻间隔、差分和变化率。禁止改动训练封存涉及的源码，禁止调用真实评分、读取验证标签、最终测试文件或助手题库。
4. 验证只允许冻结后一次选基线。先固定独立名册、来源、运行版本和模型，确保分数持久化成功后再按车联结标签。最终测试文件禁止提前获取，最后一轮统一评价。Agent 封存材料只在最终统一评测时用于两方案各一次，平时只核对摘要。完整开发集清洗性能、官方留出效果与助手性能未验证。
5. 主代理实现，子代理只做审查或独立验证。先写失败用例再修复。每个里程碑更新四份状态、审查、日报，验证后提交。保持每 6 小时续跑和北京时间 16:15 日报。
