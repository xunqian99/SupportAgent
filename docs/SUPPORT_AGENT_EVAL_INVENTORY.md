# SupportAgent 评测题库与运行记录清单

2026 年 12 月 17 日 · [返回阶段报告](SUPPORT_AGENT_STAGE_REPORT.md)

本清单核对固定 v2 题库和本地 S6 评测题单。31 份去重题单共有 **800 道题**，其中 **776 道**能匹配到至少一份运行记录。这里只核对文件、题号和题目来源，未对这些历史回答重新判分。

| 来源 | 文档问答 | 缺证 | 冲突 | 诊断 | 题数 | 有记录 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 固定 v2 | 24 | 6 | 6 | 24 | 60 | 60 |
| 历史留出 | 384 | 96 | 0 | 0 | 480 | 456 |
| RAG 迭代 | 80 | 20 | 0 | 0 | 100 | 100 |
| 整答复核 | 96 | 24 | 0 | 0 | 120 | 120 |
| 跨资料 | 40 | 0 | 0 | 0 | 40 | 40 |
| 合计 | **624** | **146** | **6** | **24** | **800** | **776** |

## 如何理解这些数字

- 题目文本采用 Unicode NFKC 归一化，忽略大小写、标点与空白，仅保留字母和数字。相同文本只计一次。改写问法、相似主题仍可能对应同一知识点。
- 固定题库采用 `candidates-v2.jsonl`。按题号核对 v24 检索和诊断记录。36 道检索类题各有 3 组结果，24 道诊断题各有 2 组结果，共 156 份，合计仍为 60 道题。旧占位题库、单元测试和派生改写样例未计入。
- 历史留出批次有 10 份 20 题和 7 份 40 题。数量以清单内的实际题数为准。按题单 SHA-256 关联运行计划，再核对题号和问题文本摘要。分段运行与合并目录只取同一批的完整记录。
- RAG、整答复核和跨资料批次按启动文件中的题号、题目及结果文件核对。v4 验证与 v5 首测共用 20 题，K 批的预登记副本也只计一次。P 批每题的两组答案合并计算题目数。
- `aggregate32` 的 40 题中仅 16 题匹配到记录，剩余 24 题的曝光状态未知。`step30` 的 H15 和 H31 记录为 `failed`。有记录包含失败、部分回答和等待用户补充信息，不能用这个数字代替有效评分数。
- 早期的“留出”表示当时的分组方式。下一轮盲测需要新的未曝光资料和题目。上述记录跨版本、跨环境、跨评分口径，不能直接拼成一份泛化测试成绩。

## 逐批索引

固定题库在 Git 中。其他链接依赖本地 `artifacts/support-agent/S6/`，克隆仓库不会带入这些实验文件。摘要列取题单 SHA-256 前 12 位，便于定位当时的文件。

| 来源 | 题单 | 有记录 / 题数 | 记录目录或说明 | 题单摘要 |
| --- | --- | ---: | --- | --- |
| 固定 | [candidates-v2](../data/support-agent/evaluation/candidates-v2.jsonl) | 60/60 | [v24 历史对照](AI_EVALUATION.md) | `4ab1afdbf461` |
| 历史留出 | [aggregate32-holdout-20-1216](../artifacts/support-agent/S6/aggregate32-holdout-20-1216/inputs/questions.json) | 16/40 | [aggregate32-blind-20-1216](../artifacts/support-agent/S6/aggregate32-blind-20-1216/answers/) | `39a0eff0a544` |
| 历史留出 | [anchor27-holdout-20-1216](../artifacts/support-agent/S6/anchor27-holdout-20-1216/inputs/questions.json) | 40/40 | [anchor27-blind-20-1216](../artifacts/support-agent/S6/anchor27-blind-20-1216/answers/) | `8240d018793f` |
| 历史留出 | [bound-holdout-20-1216](../artifacts/support-agent/S6/bound-holdout-20-1216/inputs/questions.json) | 20/20 | [context19-blind-20-1216](../artifacts/support-agent/S6/context19-blind-20-1216/answers/) | `3419489a80a6` |
| 历史留出 | [fields26-holdout-20-1216](../artifacts/support-agent/S6/fields26-holdout-20-1216/inputs/questions.json) | 40/40 | [fields26-blind-20-1216](../artifacts/support-agent/S6/fields26-blind-20-1216/answers/) | `392f2463abe1` |
| 历史留出 | [intent-holdout-20-1216](../artifacts/support-agent/S6/intent-holdout-20-1216/inputs/questions.json) | 20/20 | [intent-blind-20-1216](../artifacts/support-agent/S6/intent-blind-20-1216/answers/) | `57a4f4014875` |
| 历史留出 | [local31-holdout-20-1216](../artifacts/support-agent/S6/local31-holdout-20-1216/inputs/questions.json) | 40/40 | [local31-blind-20-1216](../artifacts/support-agent/S6/local31-blind-20-1216/answers/) | `0b9ba7ef97ce` |
| 历史留出 | [metric29-holdout-20-1216](../artifacts/support-agent/S6/metric29-holdout-20-1216/inputs/questions.json) | 40/40 | [metric29-blind-20-1216](../artifacts/support-agent/S6/metric29-blind-20-1216/answers/) | `ec83f19bd8f3` |
| 历史留出 | [pilot21-holdout-20-1216](../artifacts/support-agent/S6/pilot21-holdout-20-1216/inputs/questions.json) | 20/20 | [pilot21-blind-20-1216](../artifacts/support-agent/S6/pilot21-blind-20-1216/answers/) | `82292b2abc46` |
| 历史留出 | [plan25-holdout-20-1216](../artifacts/support-agent/S6/plan25-holdout-20-1216/inputs/questions.json) | 20/20 | [plan25-blind-20-1216](../artifacts/support-agent/S6/plan25-blind-20-1216/answers/) | `6a2a01c1a2b0` |
| 历史留出 | [proof20-holdout-20-1216](../artifacts/support-agent/S6/proof20-holdout-20-1216/inputs/questions.json) | 20/20 | [proof20-combined-1216](../artifacts/support-agent/S6/proof20-combined-1216/answers/) | `0fe75547fa6e` |
| 历史留出 | [quote28-holdout-20-1216](../artifacts/support-agent/S6/quote28-holdout-20-1216/inputs/questions.json) | 40/40 | [quote28-blind-20-1216](../artifacts/support-agent/S6/quote28-blind-20-1216/answers/) | `0cd59933f5bc` |
| 历史留出 | [repeat25-holdout-20-1216](../artifacts/support-agent/S6/repeat25-holdout-20-1216/inputs/questions.json) | 20/20 | [repeat25-blind-20-1216](../artifacts/support-agent/S6/repeat25-blind-20-1216/answers/) | `0149fb238eb7` |
| 历史留出 | [review23-holdout-20-1216](../artifacts/support-agent/S6/review23-holdout-20-1216/inputs/questions.json) | 20/20 | [review23-blind-20-1216](../artifacts/support-agent/S6/review23-blind-20-1216/answers/) | `05742fcccd07` |
| 历史留出 | [semantic-holdout-20-1215](../artifacts/support-agent/S6/semantic-holdout-20-1215/inputs/questions.json) | 20/20 | [relations-blind-20-1216](../artifacts/support-agent/S6/relations-blind-20-1216/answers/) | `73766b5e4201` |
| 历史留出 | [signature22-holdout-20-1216](../artifacts/support-agent/S6/signature22-holdout-20-1216/inputs/questions.json) | 20/20 | [signature22-blind-20-1216](../artifacts/support-agent/S6/signature22-blind-20-1216/answers/) | `c8146845dea8` |
| 历史留出 | [step30-holdout-20-1216](../artifacts/support-agent/S6/step30-holdout-20-1216/inputs/questions.json) | 40/40 | [step30-combined-1216](../artifacts/support-agent/S6/step30-combined-1216/answers/) | `16a1158b99bf` |
| 历史留出 | [window24-holdout-20-1216](../artifacts/support-agent/S6/window24-holdout-20-1216/inputs/questions.json) | 20/20 | [window24-blind-20-1216](../artifacts/support-agent/S6/window24-blind-20-1216/answers/) | `620731061fdd` |
| RAG | [rag-v1-paid20-1216](../artifacts/support-agent/S6/rag-v1-paid20-1216/questions.json) | 20/20 | [rag-v1-paid20-1216](../artifacts/support-agent/S6/rag-v1-paid20-1216/answers/) | `6def42903f93` |
| RAG | [rag-v2-paid20-1216](../artifacts/support-agent/S6/rag-v2-paid20-1216/questions.json) | 20/20 | [rag-v2-paid20-1216](../artifacts/support-agent/S6/rag-v2-paid20-1216/answers/) | `256c7fab0522` |
| RAG | [rag-v3-paid20-1217](../artifacts/support-agent/S6/rag-v3-paid20-1217/questions.json) | 20/20 | [rag-v3-paid20-1217](../artifacts/support-agent/S6/rag-v3-paid20-1217/answers/) | `80155dfb24e3` |
| RAG | [rag-v5-bound-eval20-1217](../artifacts/support-agent/S6/rag-v5-bound-eval20-1217/questions.json) | 20/20 | [rag-v5-bound-eval20-1217](../artifacts/support-agent/S6/rag-v5-bound-eval20-1217/answers/) | `5f4b3317ff0d` |
| RAG | [rag-v5-eval20-1217](../artifacts/support-agent/S6/rag-v5-eval20-1217/questions.json) | 20/20 | [rag-v5-eval20-1217](../artifacts/support-agent/S6/rag-v5-eval20-1217/answers/) | `eb30dd3b1c13` |
| 整答复核 | [full-review-F20-1217](../artifacts/support-agent/S6/full-review-F20-1217/questions.json) | 20/20 | [full-review-F20-1217](../artifacts/support-agent/S6/full-review-F20-1217/answers/) | `fc00854768ec` |
| 整答复核 | [full-review-G20-1217](../artifacts/support-agent/S6/full-review-G20-1217/questions.json) | 20/20 | [full-review-G20-1217](../artifacts/support-agent/S6/full-review-G20-1217/answers/) | `c823cc06acd9` |
| 整答复核 | [full-review-H20-1217](../artifacts/support-agent/S6/full-review-H20-1217/questions.json) | 20/20 | [full-review-H20-1217](../artifacts/support-agent/S6/full-review-H20-1217/answers/) | `95f94f79a64c` |
| 整答复核 | [full-review-I20-1217](../artifacts/support-agent/S6/full-review-I20-1217/questions.json) | 20/20 | [full-review-I20-1217](../artifacts/support-agent/S6/full-review-I20-1217/answers/) | `752d582fae7c` |
| 整答复核 | [full-review-J20-1217](../artifacts/support-agent/S6/full-review-J20-1217/questions.json) | 20/20 | [full-review-J20-1217](../artifacts/support-agent/S6/full-review-J20-1217/answers/) | `30c32dbe620e` |
| 整答复核 | [full-review-K20-1217](../artifacts/support-agent/S6/full-review-K20-1217/questions.json) | 20/20 | [full-review-K20-1217](../artifacts/support-agent/S6/full-review-K20-1217/answers/) | `6c3fc0efa3b6` |
| 跨资料 | [adaptive-parent-check-1217](../artifacts/support-agent/S6/adaptive-parent-check-1217/questions.json) | 20/20 | [adaptive-parent-check-1217](../artifacts/support-agent/S6/adaptive-parent-check-1217/answers/) | `7538a47da051` |
| 跨资料 | [adaptive-parent-lab-1217](../artifacts/support-agent/S6/adaptive-parent-lab-1217/questions.json) | 20/20 | [adaptive-parent-lab-1217](../artifacts/support-agent/S6/adaptive-parent-lab-1217/answers/) | `a644596c82cd` |
