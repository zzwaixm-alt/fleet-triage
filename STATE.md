# 项目状态

更新于 2026-12-28 晚，北京时间。**阶段 0 · 等待用户确认方案。** 仅调度元数据例外已获授权，不代表项目选题已获批。

## 继续前先核对

项目根目录为 `D:\projects\fleet-triage`。显式指定此工作目录，使用无配置文件的 PowerShell。当前桌面目录不是项目目录，不得在其中保存任何项目文件。沙箱写入授权若缺失，只请求在指定项目内写入，禁止改到别处。读状态和 Git 历史时可先使用以下会话级设置，绝不永久更改环境。

```powershell
$root = 'D:\projects\fleet-triage'
Set-Location -LiteralPath $root -ErrorAction Stop
$env:TEMP = $env:TMP = $env:TMPDIR = "$root\.local\tmp"
$env:HOME = "$root\.local\home"
$env:XDG_CACHE_HOME = "$root\.local\cache"
$env:PIP_CACHE_DIR = "$root\.local\pip"
$env:UV_CACHE_DIR = "$root\.local\uv"
$env:npm_config_cache = "$root\.local\npm"
$env:HF_HOME = "$root\.local\hf"
$env:HF_HUB_CACHE = "$root\.local\hf\hub"
$env:HF_DATASETS_CACHE = "$root\.local\hf\datasets"
$env:TORCH_HOME = "$root\.local\torch"
$env:MPLCONFIGDIR = "$root\.local\mpl"
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
$env:GH_NO_UPDATE_NOTIFIER = $env:GH_NO_EXTENSION_UPDATE_NOTIFIER = '1'
$env:GH_CACHE_DIR = "$root\.local\gh"
$env:GIT_OPTIONAL_LOCKS = '0'
Get-Content -LiteralPath STATE.md -Raw
git status --short --branch
git log -3 --oneline
```

只读已有登录信息时不得把凭据复制进项目。新环境、工具配置和调试日志均限项目内部，不写 C 盘用户目录。唯一例外为经用户批准的 Codex 调度元数据。项目根目录内缺少空目录时仅按需重建。新工具如不能约束写入位置，先记录阻塞。不得申请管理员权限、安装系统服务或修改注册表。

## 进度与下一步

- 方案、来源核查、审查与首日日报见 [PLAN](docs/PLAN.md)、[阶段审查](docs/reviews/2026-12-28-phase-0.md)、[日报](reports/daily/2026-12-28.md)。本轮只提交阶段 0 文件，未下载数据、安装依赖、训练、评测或发布。
- 本机已启用每 6 小时续跑和北京时间 16:15 日报。任务触发时先核实最新用户指示和是否有并发运行。未明确批准前，续跑只读，日报只更新文档。断电、离线、权限或额度不足可能导致错过执行。
- 当前决策见 [BLOCKERS](BLOCKERS.md)。用户明确同意后记录批准时间，再启动阶段 1。先验证隔离环境、依赖和协议，建立合成测试与开发集下载入口，严禁触碰官方测试文件。
- 维护 [PROGRESS](PROGRESS.md)、[DECISIONS](DECISIONS.md) 和阻塞清单。各里程碑由主代理提交，子代理仅做对抗审查或独立验证，所有问题和答复落在 `docs/reviews/`。不得为通过测试而降低断言、删除测试或改动评估集。

## 阶段 0 补充 · 21:00 后

用户询问本地模型和 Agent 能力。方案第 8 节新增 A+ 选项，尚未确认 A 或 A+。本轮只核查本机硬件和模型发布信息，未安装推理引擎或下载模型，未启动服务。继续等待明确选项。
