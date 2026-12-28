# 开发数据说明与署名

Tony Lindgren、Olof Steinert、Oskar Andersson Reyna、Zahra Kharazian、Sindri Magnússon，Scania CV AB。[SCANIA Component X Dataset: A Real-World Multivariate Time Series Dataset for Predictive Maintenance](https://doi.org/10.5878/bnh5-ka77)，v3，2025-04-09。参见[发布目录](https://researchdata.se/en/catalogue/dataset/2024-34)与[数据论文](https://doi.org/10.1038/s41597-025-04802-6)。原数据适用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，许可与源代码分开。项目与发布方无隶属或背书关系。

原始开发文件只存本地。接入过程保留 URL、日期、长度、SHA-256 与源行号。清洗会做类型转换、去重、冲突隔离、时间排序及 Parquet 转换。加工数据应同时保留原始来源、本说明和修改记录。`docs/scania-v3.json` 是首份下载得到的本地文件指纹，不是发布方签名。

训练输入为 `train_operational_readouts.csv` 与 `train_specifications.csv`，`train_tte.csv` 仅用于随访建标。验证文件为 `validation_operational_readouts.csv`、`validation_specifications.csv`、`validation_labels.csv`。开发期间审计只检查验证标签表的键与表头。三个最终测试文件和整包不在下载清单中。

数据按车不等间隔上报。车号与时点均为匿名字段。源数据里某项传感器缺失可保留，空键、无效数值、同键不同内容需隔离。文件中出现的先后次序仅用于演练迟到和重放，不能当成实际联网时间。在同批排序修订完成前，`batch.json` 不会出现。
