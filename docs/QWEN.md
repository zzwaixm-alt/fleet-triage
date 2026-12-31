# Qwen 本地推理预检

适用环境为 Windows x64、PowerShell 7、CPython 3.12。本步骤只验证模型运行条件和一条独立开发请求。已有的 `ask` 仍由关键词规则选择工具。

## 取得两个文件

[运行清单](../reports/qwen_runtime.json)记录固定的来源、长度和 SHA-256。文件只保存在项目忽略目录 `.local/qwen/`，不能提交模型或二进制文件。

| 文件 | 字节 | 来源及使用条件 |
|---|---:|---|
| `Qwen3-4B-Q4_K_M.gguf` | 2,497,280,256 | [Qwen 官方版本](https://huggingface.co/Qwen/Qwen3-4B-GGUF/tree/bc640142c66e1fdd12af0bd68f40445458f3869b)，[Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0)，与[冻结协议](EVAL.md)相同 |
| `llama-b13840-bin-win-cpu-x64.zip` | 27,825,806 | [llama.cpp 便携 CPU 发行包](https://github.com/ggml-org/llama.cpp/releases/tag/b13840)，[MIT](https://github.com/ggml-org/llama.cpp/blob/b13840/LICENSE)。包内另含 LLVM OpenMP 许可文件 |

两项均公开获取，无需登录、付费或安装服务。本次核对 [Hugging Face](https://huggingface.co/robots.txt) 与 [GitHub](https://github.com/robots.txt) 的下载路径没有发现禁止规则，两个下载 CDN 的 robots 文件返回 404。日后取用前需遵守当时发布方的许可和抓取规则。

本机已有完整文件时直接跳至离线检查。新副本先按 [README](../README.md) 配好环境。以下 PowerShell 命令使用系统已有的 `curl.exe`，仅在两个指定路径下载。临时文件后缀为 `.part`，中断后重新运行可续传，摘要不符则停止。需要预留约 2.6 GB 空间。

```powershell
. .\scripts\env.ps1
$manifest = Get-Content -Raw -Encoding UTF8 reports\qwen_runtime.json | ConvertFrom-Json
$folder = Join-Path $PWD '.local\qwen'
[IO.Directory]::CreateDirectory($folder) | Out-Null
foreach ($asset in @($manifest.engine, $manifest.model)) {
    $target = Join-Path $folder $asset.name
    if (Test-Path -LiteralPath $target) { continue }
    $part = "$target.part"
    if (!(Test-Path -LiteralPath $part) -or (Get-Item -LiteralPath $part).Length -lt $asset.bytes) {
        & curl.exe -q --fail --location --proto '=https' --proto-redir '=https' --continue-at - --output $part $asset.url
        if ($LASTEXITCODE) { throw 'Incomplete download' }
    }
    if ((Get-Item -LiteralPath $part).Length -ne $asset.bytes -or
        (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -ne $asset.sha256) {
        throw 'Asset mismatch'
    }
    Move-Item -LiteralPath $part -Destination $target -ErrorAction Stop
}
```

上述下载示例供干净副本使用。本机初次下载使用 Python 标准库按块读取，对照同一摘要后更名。没有为检验示例重复下载权重。

## 离线检查

```powershell
.\scripts\run.ps1 qwen-check
```

启动器先验证清单，再校验两个文件。只解出允许的 11 个文件，逐项核对摘要。运行 `llama-completion.exe --version` 后检查物理内存和可供本进程提交的内存余量。引擎临时目录用完移除，权重和原始压缩包保留。

| 状态 | 含义 |
|---|---|
| `ready` | 文件、版本和启动前资源检查通过。尚未加载权重 |
| `low_memory` | 两项内存余量中至少一项小于 3,302,586,624 字节。未启动推理，退出非零 |
| `memory_unavailable` | 读不到内存状态，停止 |
| `passed` | 仅限下方开发请求。真实子进程正常结束且严格匹配预期工具及参数 |

可用内存会随时间波动。启动下限取权重文件大小加 768 MiB，给上下文、计算缓冲和宿主留出空间。这是三次本机低内存中止后采用的工程保护值，不代表官方最低配置或峰值测量。运行中每约 100 毫秒检查一次，物理内存低于 192 MiB 或可提交余量低于 448 MiB 时终止本次子进程。采样无法保证瞬间不超限。不会修改分页文件、关闭其他应用或请求管理员权限。

## 验证一条开发请求

```powershell
.\scripts\run.ps1 qwen-smoke
```

程序重新校验和检查内存。条件满足才前台运行一次，最多 60 秒，包含本次加载模型时间。使用本地文件，不启动监听端口。问题为“这批接纳的读数中，有多少条迟到？”只检查模型是否选择 `{"tool":"batch_quality","args":{}}`，不执行工具或返回批次计数。它没有访问车队数据或题库。

- 固定 CPU、0 层 GPU 卸载、单并发、生成和批处理各 4 线程、4096 上下文、种子 42、温度 0、每次最多 256 token。采用内存映射，关闭权重重排和自动适配，批大小 32。注意力缓存使用 `q8_0`，权重仍为协议中的 `Q4_K_M`。
- [模板与命令](../fleet/qwen.py)使用权重所含模板的关闭思考分支，以空的 `<think>` 块结束助手前缀。通过原始补全接口传入，关闭二次对话格式化。只识别 [b13840 的结束标记](https://github.com/ggml-org/llama.cpp/blob/b13840/tools/completion/completion.cpp#L838-L857)，保留原始字节。拒绝多余文本、重复 JSON 键、额外断言和错误参数。
- 每次检查在 `.local/qwen/dev-*/` 留下 `launch.json` 和 `result.json`。尝试启动时另有 `stdout.bin` 和 `stderr.bin`，不纳入 Git。失败状态包含 `memory_stop`、`timeout`、`launch_error`、`crash` 和 `invalid_output`。开发命令不提供正式评估成绩。

本机首次验证见[交叉审查](reviews/2026-12-31-qwen.md)。模型输出、实际调用和正式推理性能仍需分别验收。
