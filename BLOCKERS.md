# 阻塞与用户操作

## GitHub Actions 工作流尚未发布

[公开仓库](https://github.com/zzwaixm-alt/fleet-triage) 已创建，账号登录正常，代码发布权限已验证。当前 GitHub CLI 授权没有 `workflow`。直接推送包含 `.github/workflows/ci.yml` 的历史会被 GitHub 拒绝。旧设备码已失效。

项目源码、测试与文档可正常公开。工作流文件仅保留在本地，未在 GitHub 执行。此项不阻塞本地开发。用户已经在 GitHub 网页确认过授权。暂不再自动申请设备码，后续以实际凭据范围为准。

成功后先用 `gh auth status` 核实同一账号与范围，再检查远程最新提交与本地历史，正常快进推送并核查 CI。禁止强推或覆盖其他人的改动。不要修改全局 Git 配置。

## 已解决

2026-12-28 用户确认 A+ 和调度元数据例外。已验证本机 GitHub 登录、公开仓库创建与 HTTPS 源码推送。项目代码、缓存和环境仍限项目内部。

## 2026-12-29 上午复核

`gh auth status` 显示登录有效，权限仍未包含 `workflow`。未重新触发浏览器授权。训练分区的交叉验证可以本地运行，当前无新的用户决策项。

## 2026-12-29 下午复核

本地模型已封存，未新增依赖或付费服务。`gh auth status` 仍只有 `gist`、`read:org`、`repo`。沿用现有源码发布流程，CI 工作流仅存本地。自动续跑可继续开发阶段 2C，无需新增授权。

## 2026-12-29 晚间复核

已核实登录和远程分支，`workflow` 仍缺。合成队列所需模型包已在本地核验，不用安装额外组件。下一步迟到修订无需新增用户操作，GitHub Actions 仍待账号本人授权。

## 2026-12-30 凌晨复核

12 月 29 日网页曾提示设备连接成功，CLI 在领取凭据时两次连接中断（`EOF`），GitHub 应用提交工作流也返回 403。12 月 30 日重新执行 `gh auth status` 仍是 `gist`、`read:org`、`repo`。普通代码发布正常，云端 CI 未验证。未更改执行策略、系统配置或仓库设置。本轮未重新发起授权。

Windows PowerShell 使用 `Restricted` 时，可以直接逐行核对登录，不需要执行 `env.ps1` 或修改系统策略。

```powershell
Set-Location -LiteralPath D:\projects\fleet-triage
$env:TEMP = $env:TMP = $env:TMPDIR = "$PWD\.local\tmp"
$env:GH_CONFIG_DIR = "$PWD\.local\gh-config"
$env:GH_CACHE_DIR = "$PWD\.local\gh"
$env:GH_NO_UPDATE_NOTIFIER = $env:GH_NO_EXTENSION_UPDATE_NOTIFIER = '1'
& .\.local\bin\gh.exe auth status --hostname github.com
```

若以后在网络稳定的交互窗口主动重试，只需在同一窗口运行 `& .\.local\bin\gh.exe auth refresh --hostname github.com --scopes workflow --clipboard`，网页确认后须等终端成功返回并复查权限。不在聊天或仓库中留下任何凭据。当前开发不依赖此操作。

## 2026-12-30 上午复核

本地工作台无需新增运行依赖，交互验收使用已安装的 Chrome。无新增用户操作。`gh auth status --hostname github.com` 仍显示 `gist`、`read:org`、`repo`，没有 `workflow`。保留本地工作流，仅发布源码、测试和文档。未发起设备码或更改仓库设置，云端 CI 未验证。

## 2026-12-30 下午复核

`gh auth status --hostname github.com` 显示已登录，当前仍只有 `gist`、`read:org`、`repo`。保留本地工作流，未重启设备认证。Agent 评估材料和判定器只用标准库，无需安装、付款或访问外部数据。无新增用户决策项。本地推理引擎和权重尚未下载或验证。

## 2026-12-30 晚间复核

`gh auth status --hostname github.com` 仍显示已登录，权限为 `gist`、`read:org`、`repo`。本轮不发起设备授权，云端 CI 仍未验证。工具子进程仅用 Python 标准库，无新增依赖或用户操作。关键词基线、本地 Qwen 推理、整题超时处理和问答端隔离尚未验证。

## 2026-12-31 凌晨复核

`gh auth status --hostname github.com` 显示登录有效，范围仍为 `gist`、`read:org`、`repo`。继续保留本地工作流，不重复触发网页授权。GitHub Actions 未验证。中文关键词交接与超时处理只用标准库，无新增用户操作。本地 Qwen 权重和 llama.cpp 运行条件仍待下一轮核验，暂未安装或下载。

## 2026-12-31 上午 · 本机内存不足，Qwen 输出未验证

权重和 llama.cpp 已在项目内核对长度与摘要。三次低内存保护中止，未获得模型输出。08:50 的 `.\scripts\run.ps1 qwen-smoke` 报 `low_memory`，可用物理内存 2,121,666,560 字节，可提交余量 2,788,601,856 字节，均低于本机开发保护值 3,302,586,624 字节。命令退出 1，未再次加载。机器可用内存会变化，下轮在没有其他测试运行时先检查，不重复下载。无需新增授权或付费。不调整系统分页、关闭用户程序或安装服务。

这只阻塞真实生成验收和正式模型评估。可用独立合成夹具继续做模型请求、调用预算及失败轨迹验证。`gh auth status --hostname github.com` 仍只有 `gist`、`read:org`、`repo`，云端工作流继续留在本机。

## 2026-12-31 下午 · 交接记录可复现，Qwen 等待空闲内存

14:41 在其他测试启动前执行 `.\scripts\run.ps1 qwen-check`，可用物理内存 1,961,791,488 字节，可提交余量 2,674,098,176 字节。14:51 用 `.\scripts\run.ps1 agent -Question '本批有多少条迟到记录？'` 核验实际开发入口，记录 `low_memory`、`started=false`，模型生成和工具调用均为 0，退出 1。没有加载推理权重、重新下载文件或修改系统。此项仍阻塞真实 Qwen 效果与正式对照，暂不需要用户批准或付费。

本次已验证关键词记录和测试替身驱动的宿主流程。后续检查可用内存后再决定是否尝试真实开发提问。低内存期间优先开展独立的数据管道压测准备。GitHub 账号已登录，`workflow` 仍未包含在授权中，继续保留本地 CI 文件。

## 2026-12-31 晚 · 内存状态与压测准备

独立执行 `.\scripts\run.ps1 qwen-check` 得到 `low_memory`、`started=false`、退出 1。物理可用 1,544,159,232 字节，可提交余量 2,228,703,232 字节，均低于 3,302,586,624 字节的本机开发保护值。本轮未加载推理模型。真实 Qwen 输出和助手对照仍未验证。无新增授权、依赖或付费决策。

合成清洗压测预演可独立执行。完整开发集 1,318,679 行的吞吐和峰值尚未测量，后续需先验证只读输入与资源条件。`gh auth status --hostname github.com` 仍只含 `gist`、`read:org`、`repo`。云端工作流保留本地，未重试授权。

## 2027-01-01 凌晨 · 两项独立资源检查

- `.\scripts\run.ps1 qwen-check` 核验本地文件后返回 `low_memory`、`started=false`，退出 1。物理可用 1,297,854,464 字节，可提交余量 1,776,730,112 字节，均低于启动保护值 3,302,586,624 字节。真实 Qwen 生成及助手对照仍未验证。
- `.\scripts\run.ps1 bench-check` 首次核对 1,318,679 行，两份读数摘要均匹配。物理可用 1,272,123,392 字节，可提交余量 1,718,534,144 字节，均低于本机启动估计 3,536,870,912 字节。磁盘满足要求。退出 1，开发集压测 0 轮，吞吐和内存峰值未验证。
- 后续在空闲窗口分别预检，不调整系统设置、不强制关闭其他程序、不购买算力。当前无新增用户决策项。`gh auth status --hostname github.com` 登录有效，范围为 `gist`、`read:org`、`repo`，本地保留工作流，GitHub Actions 仍未验证。

测试结束后 03:01 复查，`bench-check` 物理可用 1,182,371,840 字节，可提交余量 1,674,043,392 字节。输入核验结果与首次相同，仍为 `blocked`。本机记录见 `artifacts/bench-development/development-c4220je6/`。

## 2027-01-01 上午 · 合成增量计时通过

北京时间 08:51 在无其他项目测试运行时分别预检。`.\scripts\run.ps1 qwen-check` 已核验 2,497,280,256 字节模型和 11 个运行文件，可用物理内存 1,027,985,408 字节，可提交余量 1,270,439,936 字节。`low_memory`、退出 1，未启动推理。`.\scripts\run.ps1 bench-check` 的两份输入核对通过，可用物理内存 1,130,012,672 字节，可提交余量 1,316,544,512 字节，`blocked`、退出 1，完成 0 轮。本机记录在 `artifacts/bench-development/development-2mka3wk1/`。真实 Qwen 和完整开发集清洗性能仍未验证。

合成增量队列的独立测量已完成，峰值工作集 389.14 MiB，未修改系统设置。当前 `gh auth status --hostname github.com` 显示登录有效，仍只有 `gist`、`read:org` 和 `repo`。GitHub Actions 工作流继续保留在本地，云端未验证。没有新增授权或付费决策。

## 2027-01-01 下午 · 评分封存演练可离线运行

14:55 单独执行 `.\scripts\run.ps1 qwen-check`，已核验模型 2,497,280,256 字节与运行文件 11 份，可用物理内存 1,032,298,496 字节，可提交余量 863,338,496 字节。`low_memory`、`started=false`、退出 1。`.\scripts\run.ps1 bench-check` 返回 `blocked`、退出 1，物理可用 1,103,921,152 字节，可提交余量 876,896,256 字节，正式运行 0 轮。本机记录在 `artifacts/bench-development/development-8iv4hg73/`。这两项仍受本机内存限制，未调整系统、重下模型或增加付费服务。

`seal-demo` 只需要已锁定的 Python 依赖，未访问真实验证标签、最终测试集或助手题库。演练记录可按[原始摘要](docs/reviews/2027-01-01-score-seal.md)复算。`gh auth status --hostname github.com` 登录有效，仍只有 `gist`、`read:org`、`repo`。云端工作流未验证，继续保留在本地。无新增用户决策项。

## 2027-01-01 晚 · 无标签输入对齐不依赖模型加载

20:54 单独执行 `.\scripts\run.ps1 qwen-check`，核验 2,497,280,256 字节模型与 11 份运行文件。可用物理内存 741,945,344 字节，可提交余量 1,004,085,248 字节。返回 `low_memory`、`started=false`、退出 1。单独执行 `.\scripts\run.ps1 bench-check`，物理可用 785,149,952 字节，可提交余量 1,003,085,824 字节，返回 `blocked`、完成 0 轮、退出 1。记录在 `artifacts/bench-development/development-bgncnrck/`。真实 Qwen 生成和六轮开发集性能仍未验证。

本次只用合成读数和规格做特征对应检查，不加载模型或验证标签。无新增授权、依赖或付费决策。`gh auth status --hostname github.com` 仍显示 `gist`、`read:org`、`repo`，源码可发布，GitHub Actions 工作流仍保留在本地。

## 2027-01-02 凌晨 · 真实验证输入可以核对，推理和压测仍受限

北京时间 02:56，`.\scripts\run.ps1 qwen-check` 核验模型 2,497,280,256 字节和 11 份运行文件。可用物理内存 591,732,736 字节，可提交余量 505,315,328 字节，返回 `low_memory`、`started=false`、退出 1。独立执行 `.\scripts\run.ps1 bench-check`，可用物理内存 627,290,112 字节，可提交余量 498,929,664 字节，均低于 3,536,870,912 字节，返回 `blocked`、完成 0 轮、退出 1。见本地 `artifacts/bench-development/development-93pf2xoq/resources-0.json`。未启动正式压测或真实模型推理，未更改系统设置。

`gh auth status --hostname github.com` 显示账号已登录，范围为 `gist`、`read:org`、`repo`。缺少 `workflow`，GitHub Actions 尚未发布或运行。此前用户已完成网页确认，暂不重复申请设备码。预检无新增授权、依赖或付费决策。

## 2027-01-02 上午 · 可提交内存仍限制重任务

北京时间 08:56，单独执行 `.\scripts\run.ps1 qwen-check`，2,497,280,256 字节模型与 11 份运行文件核验成功。物理可用 474,906,624 字节，可提交余量 60,043,264 字节，返回 `low_memory`、`started=false`、退出 1。单独执行 `.\scripts\run.ps1 bench-check`，物理可用 518,561,792 字节，可提交余量 28,282,880 字节，均低于 3,536,870,912 字节。返回 `blocked`、完成 0 轮、退出 1。见 `artifacts/bench-development/development-y4cg2jzr/resources-0.json`。

分列核查传感器已经跑通。未启动真实模型推理或六轮正式清洗。未改系统或下载依赖。`gh auth status --hostname github.com` 仍仅有 `gist`、`read:org`、`repo`，代码可以发布，GitHub Actions 工作流仍保留在本地。无新增授权或付费决策。
