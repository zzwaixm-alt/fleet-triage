# 项目状态

2026-12-28 北京时间 21:24。A+ 已明确获批。**阶段 1 已本地验收，阶段 2A 正在处理跨分区发布。** 无需等待用户再次批准开发。

## 会话恢复

只在 `D:\projects\fleet-triage` 工作。使用无配置文件 PowerShell 并显式指定 cwd。首先 `. .\scripts\env.ps1`，随后 `Get-Content -Raw STATE.md`、`git status --short --branch`、`git log -3 --oneline` 和 `Get-Content -Raw BLOCKERS.md`。检查未提交内容和并发，不覆盖别人的修改。工具配置、环境、缓存、日志、运行产物都在项目内，不改全局环境或注册表。仅 Codex 调度元数据已获项目外例外。

## 当前可复现增量

- [冻结协议](docs/EVAL.md) 在 `48ba173` 提交。禁止为改善结果修改评估定义、断言和数据。六份开发文件在 `data/scania-v3`，校验值见 [清单](docs/scania-v3.json)。测试集严禁提前获取。验证标签只检查车辆键。未训练真实模型。
- [阶段 1 审查](docs/reviews/2026-12-28-phase-1.md) 记录 53 个阶段 1 测试与合成演示，`.\scripts\run.ps1 audit` 核实两分区车号交集为 0。GH 登录阻塞只影响外部发布，见 [BLOCKERS](BLOCKERS.md)。
- 2A 先修复 `tests/test_publication.py` 揭示的 7 个问题用例，验证批次账本、跨分区原子发布、清洗后截点不回退及重放。保留未提交的 2A 文件。初次训练分区清洗产物在 `artifacts/ingest/v1`，不用于最终评价。

主代理编码测试，子代理只做独立验证和对抗审查。每个里程碑记录证据并单独提交。每 6 小时续跑、北京时间 16:15 日报已设，设备离线或超额可能错过运行。更新 [进度](PROGRESS.md)、[决策](DECISIONS.md)、阻塞项及日报后提交。
