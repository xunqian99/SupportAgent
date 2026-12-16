# v22 新题验证

**严格通过 11/20（55%）**，主结论 14/20，要点 29/40。手册题中历史检索区间有交集的通过 9/15，其余通过 1/1。缺证通过 1/4。Wilson 95% 区间约为 34% 至 74%。不同题集上前轮的 85% 未复现。两批结果无法单独区分版本差异和抽样难度。

[题包摘要](answer-quality-signature22-holdout.json) · [逐题判分](answer-quality-signature22.csv) · [统计与哈希](answer-quality-signature22.json) · [本机证据](../artifacts/support-agent/S6/signature22-blind-review-1216/review.md)

参考区间 3,802 个字符送达 3,591 个。已核对 34 处可见引文坐标。H02、H05、H07、H16、H18 的草稿包含需要的默认值、约束或定义，发布时丢失。H08 缺少关键定义。H04、H14 未完整说明筛选或计算方法。H19 仍把调度事件作为实际尝试的充分依据。

源码 `4a8aac1`，题包 `cd4d95d`。每题一次，AI 出题和评审，未经人工验收。调用 212 次，其中对话 66 次，向量化和重排各 73 次。按用量计 3.4156545 元，含此前预留累计 17.775356 元。复核可运行 `python -B -m scripts.verify_support_holdout --batch signature22 --review`。
