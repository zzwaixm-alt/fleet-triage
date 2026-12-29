# 项目状态

北京时间 2026-12-29。A+ 已明确批准。阶段 2B 已完成训练内三折比较，获选最大叶节点数 15。下一增量是全训练分区拟合、模型与预处理封存、离线推理一致性测试。

## 会话恢复

只在 `D:\projects\fleet-triage` 工作。显式指定 cwd，无配置文件 PowerShell，先 `. .\scripts\env.ps1`，再 `Get-Content -Raw STATE.md`、`git status --short --branch`、`git log -3 --oneline` 和 `Get-Content -Raw BLOCKERS.md`。检查是否有并发写入，保留未提交的他人工作。所有项目文件、模型、临时目录、日志和环境均在 D 盘项目内。仅 Codex 调度元数据获项目外例外。禁止改系统配置、安装服务和强推。

## 当前进度

- [冻结协议](docs/EVAL.md) 在 `48ba173` 提交。开发集六文件已校验，审计车号交集 0。`.\scripts\run.ps1 ingest` 接纳 1,318,679 行，同批重放新增 0。当前读取 v2 的已发布分区。见[操作说明](docs/OPERATIONS.md)。
- `.\scripts\run.ps1 snapshots` 仅从训练分区生成 70,568 个快照，正例 2,009。使用 `fleet.snapshots.load_snapshots(TARGET)` 加载 `artifacts/training/profile.json` 指向的版本，忽略预检时的非版本化文件。`.\scripts\run.ps1 test` 通过 102 项。[阶段 2B 快照复核](docs/reviews/2026-12-29-snapshots.md)。
- `.\scripts\run.ps1 cv` 生成 7 种方法、21 个模型折的训练内结果。按冻结规则选择 M-15，平均 Recall@5% 21.35%，训练内 B2 为 15.81%。见[训练报告](reports/training_cv.md)和[交叉审查](docs/reviews/2026-12-29-cv.md)。可从 `artifacts/cv/44692232be09a22cdfded20a95dc6d33fecde6d14dfe7dcbd6d101059137a376/summary.json` 读取本机结果。首轮 1f512138 开头的目录仅供审计。
- [GitHub](https://github.com/zzwaixm-alt/fleet-triage) 已发布源码。只有 CI 工作流受 GitHub OAuth 权限阻塞，见 [BLOCKERS](BLOCKERS.md)。每次远程操作先检查 `gh auth status` 与账号。源代码公开提交和完整本地提交的哈希可不同。保留本地历史和工作流，远端不得新增或修改工作流，直至本人批准该权限。避免后台重新弹出授权页。

## 下一步

1. 仅在全量训练快照上拟合 B1/B2/M/M1/M2，固定 15 叶。B0 读取精确截止时点。先补模型导出与恢复后预测一致性测试，记录特征顺序、版本、权重和预处理指纹。仅使用合成数据或训练快照演练评分，不得提前访问验证标签或最终测试文件。
2. 验证只允许冻结后一次选基线。最终测试文件禁止提前获取，最后一轮统一评价。Agent 评测题库和判定器在助手实现前冻结。正式压测、官方留出效果与助手性能未验证。
3. 主代理实现，子代理只做审查或独立验证。先写失败用例再修复。每个里程碑更新四份状态、审查、日报，验证后提交。保持每 6 小时续跑和北京时间 16:15 日报。
