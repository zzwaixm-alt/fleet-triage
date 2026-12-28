# 批次与恢复

以下操作均在项目根目录执行。先完成 [README](../README.md) 中的环境初始化、六文件校验与车辆审计。运行 `.\scripts\run.ps1 ingest` 处理固定的训练和验证两批传感器读数，规格和随访留在原始文件中供后续阶段按键关联。不要把验证标签传给预测器。

## 数据流

1. `artifacts/ingest/writer.lock` 由操作系统持有，阻止并行写入。文件存在不等于持锁，异常退出会释放系统锁。不要手工删除锁或运行账本。
2. 在 `artifacts/ingest/runs.db` 记录每个分区、版本、源摘要、开始时间与运行号。原始读数逐一验证，清洗产物写到 `artifacts/ingest/v2/<原件 SHA-256>/`。读取旧产物也先核对摘要。`batch.json` 最后写入，标记该分区清洗完毕。历史调试目录 v1 不参与生产读取。
3. DuckDB 按源行顺序记录来源，校验 107 列表头和数值。车号只接受规范的非负整数，0 合法。时间为非负定点数，超过 10 位小数隔离。传感器空值保留，同一车同一时点内容完全相同的保留第一条，内容冲突全部隔离。乱序和延迟标志不参与模型。接纳、重复与隔离互斥。
4. 清洗后按车辆比较原输入和有效读数的末次时间。若有丢车、无效键或末次时间回退，保留排查文件，拒绝发布。两个分区均通过才在同一 SQLite 事务内替换 `published` 的两个指针。`runs.state=ok` 只表示分区处理成功，当前可用版本必须从 `published` 同时读取。
5. 失败记为 `failed`，强制中断留下 `running`，下次持锁启动时转为 `interrupted`。恢复时重新执行 ingest，已完成目录先验证再复用。不要通过更改清单绕过坏文件。若已发布文件被破坏，应先保全现场，核查源文件和代码版本，再在新版本输出目录重建。

## 核查

```powershell
. .\scripts\env.ps1
& $python -B -c "import sqlite3; db=sqlite3.connect('file:artifacts/ingest/runs.db?mode=ro',uri=True); print(db.execute('SELECT split,version,run_id FROM published ORDER BY split').fetchall()); print(db.execute('SELECT state,count(*) FROM runs GROUP BY state').fetchall())"
```

两次干净运行应有两条发布指针，成功分区累计四次。后续重放会增加运行次数，`inserted` 只计算本次新写的已接纳记录。聚合结果用本次源文件摘要对照。轮询按 60 秒前台检查固定文件，并非生产车联网事件流。大规模迟到修订、模型评分和助手尚未接入该账本。
