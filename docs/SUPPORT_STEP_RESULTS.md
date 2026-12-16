# v30 核查方案实测

产品 `f921b0c` 冻结后封存 [40 道题](answer-quality-step30-holdout.json)，对照历史 432 个输入。严格通过 **32/40（80%，Wilson 95% 区间 65.24% 到 89.50%）**，未达 37 题。要点 68/80，结论 36/40。资料 29/32，历史送达有交集 29/31，无交集 0/1。缺证 3/8。AI 编写与复核，未经真人签署。

H15、H31 在规划时 45 秒超时，均计为失败。每次中止后只在新目录继续从未发起的题，未重跑。两次用量未知，分别预留 0.18075 和 0.18042 元。三段原始账本逐字核对，341 次请求含 105 次对话、118 次向量化和 118 次重排。合计 5.014512 元，累计计入 56.968462 元，含历次预留，不等于账单。其余题参考送达与超时题一并计入 5568/5846 字符，51 处坐标可回查。

H02 的字段归属与 H04、H19、H29、H34 的核查步骤遭过滤。H14 未识别所问总量，生成了无关的任务事件说明。已知问题不通过重抽修正。

[逐题](answer-quality-step30.csv) · [完整统计](answer-quality-step30.json) · [本机三段合并收据](../artifacts/support-agent/S6/step30-combined-1216/freeze.json) · [逐答核验](../artifacts/support-agent/S6/step30-blind-review-1216/review.md)

运行 `python -B -m scripts.verify_support_holdout --batch step30 --review` 可核对原始分段、失败题、评分与费用。
