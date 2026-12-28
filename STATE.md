# 项目状态

北京时间 2026-12-28 21:05，用户已在本会话明确确认 A+ 并要求开始开发。阶段 1 进行中。无需再次确认开工。

- 计划按 [A+](docs/PLAN.md) 执行。固定 5% 预算，两个进阶功能为迟到修订与本地中文复核 Agent。第 1 周准备依赖、下载器、评估协议、合成端到端测试与 CI。先看 git status 和进展日志，保留未完成工作。
- 当前在核验 Python 3.12 隔离环境与公开网络。无权访问测试集。所有外部操作先核实历史状态。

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
