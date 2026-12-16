# v27 文档复核验证

冻结产品 `da3d717` 后与 312 个历史输入对照，封存 [40 道新题](answer-quality-anchor27-holdout.json)。**31/40（77.5%）**，未达预设 37 题。要点 71/80，结论 34/40。资料 26/32，缺证 5/8。历史送达区间相交的题目 22/28，不相交的 4/4。不同批次题目难度不一，不直接归因为版本变动。

所需原文 6,317 字符，送达 6,315。51 处引文坐标回查通过。七题丢失部分有效草稿，两题补证方法不当。H34 未进缺证核查路径。对 H17、H23，引用的另一段同名方法说明确实包含全部所需信息。所有题目 AI 编写和复核，无真人签署。

[逐题](answer-quality-anchor27.csv) · [完整统计](answer-quality-anchor27.json) · [本机原文核对](../artifacts/support-agent/S6/anchor27-blind-review-1216/review.md)

371 次请求，包括对话 109 次、向量化和重排各 131 次，估算 5.413728 元，累计计入 41.33315 元。每题一次。复核可用 `python -B -m scripts.verify_support_holdout --batch anchor27 --review`。
