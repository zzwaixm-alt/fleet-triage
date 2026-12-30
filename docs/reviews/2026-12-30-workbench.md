# 2026-12-30 · 阶段 2C 离线复核工作台

## 验收范围

在 [迟到修订](2026-12-30-revision.md) 的原始发布 `96030153` 和修订发布 `2196fe2e` 上对照 200 辆合成车。用封存的 M-15 核对两版输入、评分、名单、读数来源和统计。未使用官方验证或测试数据，没有在合成车队上估计故障率。

页面支持固定前 5%、名单内末次缺失、名次变化、收到补传和全队搜索。单车历史包含所有已接纳行，可切换 105 个字段。横向距离只表示观测顺序，表格提供确切的相对时点、读数、迟到标记和行号。批次视图列出补传和处理发生变化的旧记录。[本机截图](../workbench-batch.png)

## 操作与结果

按 [README](../../README.md) 配置 PowerShell 7 和 Python 3.12。`test` 用合成权重，无需外部数据。`revise` 和页面演示需先生成[封存模型](../../reports/model_freeze.json)。交互验收针对默认修订样例。

```powershell
.\scripts\run.ps1 test
.\scripts\run.ps1 revise
.\scripts\run.ps1 workbench
.\scripts\run.ps1 workbench
.\scripts\run.ps1 check-ui
```

- 主环境 218 项通过，用时 74.87 秒。其中工作台 27 项通过。未修改旧测试和[冻结协议](../EVAL.md)。
- 独立副本仅从本地复制封存权重，Python 3.12.16 和 13 个锁定 wheel 重建环境，37 份源码、脚本和测试文件与主环境一致。218 项通过，用时 68.80 秒。首次修订新增 4、撤销 1，重放新增和撤销均为 0。
- 两环境各导出两次，均为 1,262,545 字节，HTML 的 SHA-256 为 `193d4da38b34fd7b90f786ed3e1bf92fc6e348da383aaacc63b697257f40e25e`。模型与完整页面仅留在本地。
- 主环境 Chrome 159 在 1422 像素桌面和 390 像素窄视口各通过 23 项检查，包含缺失字段选择、精确小数时点、版本切换、空搜索、从冲突行跳转和历史撤销。Chrome 桌面窗口有最小宽度，第二组使用固定宽度框架。未验证真机触控、其他浏览器、连续多批和生产性能。

## 对抗审查与修复

| 审查发现 | 复现与回应 |
|---|---|
| 基准与修订可能来自不同的发布 | 核对发布摘要、代码、父标识与父内容指纹、原件和合并输入。对两版复算 M 分数、名次和证据。覆盖错版、队列乱序、陈旧字段等 22 类异常。写入前再查来源，失败保留原页面 |
| 审查者发现 77 条修订历史的时点会显示为科学计数 | 固定小数格式，覆盖 `200`、`0.0000000001` 和 `158.9999999999`。表格直接使用十进制文本，浏览器不解析时点来排序 |
| 异常误差和布尔排名可能被当成正确数字 | 用全量复算结果核查最大分数差，比较结构时保留数字与布尔类型的差异 |
| DuckDB 接受带分隔符的读数 `1_234`，浏览器数值转换会失败 | 去掉数字分隔符再绘图，测试核对显示值 1234。原始补传文件仍按原字节归档 |
| 同车切换版本时传感器重置 | 浏览器先报告 `FAIL 8 keep sensor across version switch`。仅在更换车号时重置，复测两个视口均通过 |
| 导出文件带脚本，可能混入非预期指令 | JSON 在独立数据块内，转义左尖括号。动态文案用文本节点。页面按哈希允许内置脚本和样式，禁用网络连接。通过脚本结束标签、内容策略和浏览器渲染检查。散列校验不能抵御有权限整体替换页面的写入者 |

三个后端回归用例在修复前均失败，修复后得到 `3 passed, 24 deselected`。

```powershell
. .\scripts\env.ps1
& $python -B -m pytest tests/test_workbench.py -q -k 'max_score_error or bool_rank or fixed_point'
```

## 独立验证

验证者仅用 Python 标准库解析合成 CSV、两份发布文档和 HTML 的 JSON 数据，独立重建清洗决定和历史。400 辆次分数及排名与两版发布一致。1,803 条历史中的时点、行号、乱序和迟到标志均与独立重建结果一致。近五次读数行引用 1,502 条，规格引用 400 条。两版共用相同行号的原始读数，任一版本曾接纳的记录共 904 条，其中包含修订版不再接纳的第 816 行。逐格核对 94,920 个单元，其中 965 个缺失，8 项处理变化全部一致。独立验证范围为导出数据和来源，未重新训练模型。

以下命令可复算内嵌数据的规模。

```powershell
. .\scripts\env.ps1
& $python -I -B -c @'
from pathlib import Path
import json
doc = Path('artifacts/workbench/index.html').read_text(encoding='utf-8')
data = json.loads(doc.split('<script type="application/json" id="snapshot">')[1].split('</script>')[0])
for key in ('before', 'after'):
    view = data[key]
    rows = view['ranking']
    print(key, len(rows), len(view['review_queue']), sum(len(x['history']) for x in rows),
          sum(len(x['readout_rows']) for x in rows))
cells = list(data['values'].values())
print(len(cells), len(data['sensors']), sum(map(len, cells)), sum(v.count(None) for v in cells),
      len(data['changes']))
'@
```

```text
before 200 10 900 750
after 200 10 903 752
904 105 94920 965 8
```
