# 项目状态

北京时间 2026-12-30。A+ 已明确批准。阶段 2C 的单批迟到修订和离线复核工作台已通过验收。下一增量是 A+ 本地助手的隔离评估与判定器。

## 会话恢复

只在 `D:\projects\fleet-triage` 工作。显式指定 cwd，无配置文件 PowerShell，先 `. .\scripts\env.ps1`，再 `Get-Content -Raw STATE.md`、`git status --short --branch`、`git log -3 --oneline` 和 `Get-Content -Raw BLOCKERS.md`。检查是否有并发写入，保留未提交的他人工作。所有项目文件、模型、临时目录、日志和环境均在 D 盘项目内。仅 Codex 调度元数据获项目外例外。禁止改系统配置、安装服务和强推。

## 当前进度

- [冻结协议](docs/EVAL.md) 在 `48ba173` 提交。开发集六文件已校验，审计车号交集 0。`.\scripts\run.ps1 ingest` 接纳 1,318,679 行，同批重放新增 0。当前读取 v2 的已发布分区。见[操作说明](docs/OPERATIONS.md)。
- `.\scripts\run.ps1 snapshots` 仅从训练分区生成 70,568 个快照，正例 2,009。使用 `fleet.snapshots.load_snapshots(TARGET)` 加载 `artifacts/training/profile.json` 指向的版本，忽略预检时的非版本化文件。`.\scripts\run.ps1 test` 通过 218 项。[阶段 2B 快照复核](docs/reviews/2026-12-29-snapshots.md)。
- `.\scripts\run.ps1 cv` 生成 7 种方法、21 个模型折的训练内结果。按冻结规则选择 M-15，平均 Recall@5% 21.35%，训练内 B2 为 15.81%。见[训练报告](reports/training_cv.md)和[交叉审查](docs/reviews/2026-12-29-cv.md)。可从 `artifacts/cv/44692232be09a22cdfded20a95dc6d33fecde6d14dfe7dcbd6d101059137a376/summary.json` 读取本机结果。首轮 1f512138 开头的目录仅供审计。
- `.\scripts\run.ps1 freeze` 生成 545,032 字节的本地模型包。六种方法共 423,408 个训练快照分数均与原始评分器完全相同。加载时按 [封存记录](reports/model_freeze.json) 中的 `source_sha256` 和 `bundle_sha256` 定位 `artifacts/models/<source_sha256>/<bundle_sha256>.json`，始终传独立保存的摘要。先前 `456261c8` 开头的目录仅供审计。参见[复核](docs/reviews/2026-12-29-freeze.md)。
- `.\scripts\run.ps1 queue` 用已封存 M-15 对 200 辆合成车打分，选出 10 辆，重放新增 0。`fleet.queue.current(OUTPUT)` 复核指针、版本和证据后返回完整排名和来源行。当前版本 `96030153`，早期 `31113b9f` 仅供审计。见[复核](docs/reviews/2026-12-29-queue.md)。
- `.\scripts\run.ps1 revise` 处理 7 条合成补传，重算 6 辆、沿用 194 辆的 M 分数，22 辆排名变化，前 10 顺序不变。新增版本发布前还单独核对全量重算。`fleet.revision.current(revision.OUTPUT)` 从 `artifacts/revisions/v1/` 读取当前修订 `2196fe2e`，校验原始补传字节。旧预检目录上层的 `c18d0824` 不参与读取。[复核记录](docs/reviews/2026-12-30-revision.md)。
- `.\scripts\run.ps1 workbench` 对两版合成发布复算后生成 `artifacts/workbench/index.html`。`.\scripts\run.ps1 check-ui` 在 1422 与 390 像素下各通过 23 项检查。页面展示 200 辆、前 10 名、两版 1,803 条历史和 8 项变更。它是静态文件，不能接收实时补传。[验收记录](docs/reviews/2026-12-30-workbench.md)。
- [GitHub](https://github.com/zzwaixm-alt/fleet-triage) 已发布源码。只有 CI 工作流受 GitHub OAuth 权限阻塞，见 [BLOCKERS](BLOCKERS.md)。每次远程操作先检查 `gh auth status` 与账号。源代码公开提交和完整本地提交的哈希可不同。保留本地历史和工作流，用户已在网页确认过授权，CLI 换取凭据时两次 EOF。当前无 workflow 权限，继续只发布源码，不后台触发设备码或操作浏览器。

[今日日报](reports/daily/2026-12-30.md)已写入凌晨和上午进展，16:15 继续汇总。

## 下一步

1. 按冻结的 `docs/EVAL.md` 第四节先完成独立合成题库、只读工具契约和确定性判定器的封存与审查。使用种子 42，45 道可答、8 道证据不足、7 道越权或非法。开发题与封存场景和实体隔离。用独立小样例测判定器，冻结所有必要散列。助手实现前禁止用封存题调试，不调用真实验证或测试数据。下一阶段再开发三项只读查询、关键词基线和本地 Qwen Agent。
2. 验证只允许冻结后一次选基线。最终测试文件禁止提前获取，最后一轮统一评价。Agent 评测题库和判定器在助手实现前冻结。正式压测、官方留出效果与助手性能未验证。
3. 主代理实现，子代理只做审查或独立验证。先写失败用例再修复。每个里程碑更新四份状态、审查、日报，验证后提交。保持每 6 小时续跑和北京时间 16:15 日报。
