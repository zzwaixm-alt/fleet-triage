# 项目状态

2026-12-28 北京时间 21:28。**A+ 已获用户批准。阶段 1 和 2A 本地通过，下一步进入 2B。** 无需再次请求开工。仅发布和云端 CI 等待 GitHub 授权。

## 每次开始

只在 `D:\projects\fleet-triage` 工作。用无配置文件 PowerShell 指定此 cwd，执行 `. .\scripts\env.ps1`，然后依次读取 `Get-Content -Raw STATE.md`、`git status --short --branch`、`git log -3 --oneline` 和 `Get-Content -Raw BLOCKERS.md`。确认无并发运行，不覆盖用户改动。项目脚本和依赖都在根目录内。工具缓存、日志、模型与临时目录限项目内部，不改注册表或全局配置。仅 Codex 调度元数据获例外。当前设备的沙箱写入范围可能需要逐次申请仅限此根目录的写权限。

## 已验证

- [冻结协议](docs/EVAL.md) 在 `48ba173` 提交。阶段 1 的环境、接入和合成测试在 `b19c617`。见[阶段 1 审查](docs/reviews/2026-12-28-phase-1.md)。
- 六个开发文件在 `data/scania-v3`，校验见 [清单](docs/scania-v3.json)。`.\scripts\run.ps1 audit` 证实训练 23,550 辆、验证 5,046 辆，车号交集为 0。
- [阶段 2A 审查](docs/reviews/2026-12-28-phase-2a.md) 与[运行说明](docs/OPERATIONS.md)。主环境和独立副本 65 项测试均通过。`.\scripts\run.ps1 ingest` 运行两遍，1,318,679 条读数接纳，重放新增 0。`artifacts/ingest/runs.db` 的 published 指向 v2 训练及验证两个 Parquet 目录。v1 为早期预检目录，勿使用。

## 下一步

1. 进入 2B，只使用训练分区，从发布账本取得固定快照，关联规格和随访表。按协议先交付建标、删失对账、三折按车切分、时序前缀特征与未来扰动测试。之后实现 B0、B1、B2、M 和消融，仅在训练内比较。
2. 训练配置锁定前不得看验证结果。验证标签仅核查主键。官方测试文件严禁提前访问，最终统一一次评估。Agent 合成验收题库和判定器须在 Agent 实现前另行冻结。真实预测效果、正式压测和本地推理尚未验证。
3. 按 [A+ 方案](docs/PLAN.md) 继续。主代理编码和提交，子代理仅对抗审查、独立验证。先复现后修复。每个里程碑更新 [进度](PROGRESS.md)、[决策](DECISIONS.md)、[阻塞](BLOCKERS.md)、审查记录和日报，测试后提交。续跑每 6 小时，北京时间 16:15 日报。设备离线或额度不足时可能错过运行。
