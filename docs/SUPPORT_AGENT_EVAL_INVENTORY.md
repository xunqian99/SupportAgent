# SupportAgent 评测题库与运行记录清单

2026 年 12 月 18 日 · [返回阶段报告](SUPPORT_AGENT_STAGE_REPORT.md)

原 31 份去重题单共有 800 道题，其中 776 道能匹配到至少一份运行记录。其后 N 100 题、JX 12 题、V、W、Y、AA、AB 含各自混合专项各 110 题，Z 含混合专项 12 题。合计 **1474 道文本去重题，1450 道有运行记录**。失败计入有记录。重复对照、旧草稿回放和重新复核不增加题数。M、X 的 40 个专项场景单列。

## AA、AB 两轮全新资料

[分项结果、误删、版本和费用](SUPPORT_AGENT_AB_RESULTS.md)按两轮首次回答分别报告。每批 75 篇新资料，按来源、原始哈希和正文哈希同 N、V、W、Y、Z 及两批之间核对。AA 与此前 1,254 题核对，AB 与此前 1,364 题核对，两批都另查 40 个专项。规范化题面未重复，不能排除语义相近。已曝光，AI 评判，未独立人审。

- AA001～AA100 严格通过 84/100，AAM01～AAM10 另计 7/10。题单指纹 `bf24c2ce32cf`。共 580 个子块、197 个参考区间，其中 10 个属混合题。[题单](../artifacts/support-agent/S6/parent-blind-aa-1218/registered/questions.json) · [资料](../artifacts/support-agent/S6/parent-blind-aa-1218/registered/documents.json) · [要点](../artifacts/support-agent/S6/parent-blind-aa-1218/registered/gold.json) · [收据](../artifacts/support-agent/S6/parent-blind-aa-1218/live/freeze.json) · [逐题表](../artifacts/support-agent/S6/parent-blind-aa-1218/audit/detail.csv)
- AB001～AB100 严格通过 85/100，ABM01～ABM10 另计 7/10。题单指纹 `b9ac04633ffb`。共 200 个子块、160 个参考区间，其中 10 个属混合题。[题单](../artifacts/support-agent/S6/parent-blind-ab-1218/registered/questions.json) · [资料](../artifacts/support-agent/S6/parent-blind-ab-1218/registered/documents.json) · [要点](../artifacts/support-agent/S6/parent-blind-ab-1218/registered/gold.json) · [收据](../artifacts/support-agent/S6/parent-blind-ab-1218/live/freeze.json) · [逐题表](../artifacts/support-agent/S6/parent-blind-ab-1218/audit/detail.csv)
- 此后[版本检索回放](../artifacts/support-agent/S6/parent-version-line-1218/checks-result.json)使用 AA 原有输入与固定向量，未生成新答案，不增加题数。

## Y 和 Z 两批新资料

[结果、版本与费用](SUPPORT_AGENT_Y_RESULTS.md)区分两版首次实测、旧题回归和离线对照。Y 与此前 1132 题核对，Z 与此前 1242 题核对，另查 40 个专项。经 NFKC、忽略大小写和非字母数字字符后无题面重复。两批共 109 篇新资料，对照 N、V、W 和两批之间的来源、原始哈希与入库正文哈希无重复。不能排除语义相近。均已曝光，AI 出题及评分，无真人签署。

- 第一版 Y001～Y100 严格通过 81/100，YM01～YM10 另计 3/10。题单指纹 `b7cddcc3cbe4`。共 75 篇、638 个子块、214 个参考区间。[题单](../artifacts/support-agent/S6/parent-blind-y-1218/registered/questions.json) · [资料](../artifacts/support-agent/S6/parent-blind-y-1218/registered/documents.json) · [要点](../artifacts/support-agent/S6/parent-blind-y-1218/registered/gold.json) · [收据](../artifacts/support-agent/S6/parent-blind-y-1218/live/freeze.json) · [逐题表](../artifacts/support-agent/S6/parent-blind-y-1218/audit/detail.csv)
- 同版 W 旧题 4/7，W092 首字前超时，保留失败。没有新增题目。[收据](../artifacts/support-agent/S6/parent-w-seven-1218/live/freeze.json) · [分项结果](../artifacts/support-agent/S6/parent-w-seven-1218/audit/result.json)
- 第二版 Z001～Z010 严格通过 7/10，ZM01、ZM02 另计 2/2。题单指纹 `99f986f93709`。共 34 篇、280 个子块、24 个参考区间。[题单](../artifacts/support-agent/S6/parent-precision-z-1218/registered/questions.json) · [资料](../artifacts/support-agent/S6/parent-precision-z-1218/registered/documents.json) · [要点](../artifacts/support-agent/S6/parent-precision-z-1218/registered/gold.json) · [收据](../artifacts/support-agent/S6/parent-precision-z-1218/live/freeze.json) · [逐题表](../artifacts/support-agent/S6/parent-precision-z-1218/audit/detail.csv)

## W 批跨领域盲测

W001～W100 主评 80/100，WM01～WM10 混合专项 6/10。五个资料方向各十篇，主评中英文资料各 50 题。与旧 1022 题和 M、X 的 40 个场景比对无规范化题面重复。AI 出题和评分，未独立人审。首次运行后本批转为已曝光题。题单 SHA-256 前 12 位为 `7c0ee0984ba4`。

[盲测报告](SUPPORT_AGENT_W_RESULTS.md) · [问题](../artifacts/support-agent/S6/parent-blind-w-1217/registered/questions.json) · [资料](../artifacts/support-agent/S6/parent-blind-w-1217/registered/documents.json) · [参考点](../artifacts/support-agent/S6/parent-blind-w-1217/registered/gold.json) · [收据](../artifacts/support-agent/S6/parent-blind-w-1217/live/freeze.json) · [明细](../artifacts/support-agent/S6/parent-blind-w-1217/audit/detail.csv) · [失分题](../artifacts/support-agent/S6/parent-blind-w-1217/audit/failures.csv)

此前修复回放保留独立目录[统一评分](../artifacts/support-agent/S6/parent-blind-w-recovery-1218-score/unified-score.json)。80 道有答案或冲突题重新生成并评分，20 道缺证题沿用首次评分，合计 89/100。该结果是已曝光题同题回放，不覆盖原始 80/100，也不计作新留出样本。

## V 批全链路百题和 VM 混合专项

2026 年 12 月 17 日追加[修复回归](SUPPORT_AGENT_V_REPAIR_RESULTS.md)。首轮沿用原有 110 题和 50 篇资料，[主评 92/100、混合 9/10](../artifacts/support-agent/S6/parent-repair-v-1217/audit/result.json)。第二轮另选 9 道首轮失分题及 10 道正确对照。保留各次的计划、请求、回答与评分，均不增加去重题数。

V001～V100 主评 74/100，VM01～VM10 另计 0/10。两组共用同一配置和 50 篇中英文官方资料，均已曝光。题面经 NFKC 规范化、忽略大小写和标点后与此前 912 题及 M、X 的 40 个专项场景不同，不能排除语义重合。每题两个必答点，主评与专项分开报告。AI 探索性评分，未做人审。题单 SHA-256 前 12 位为 `22e97f38d3ad`。

[V 批复盘](SUPPORT_AGENT_V_RESULTS.md) · [题单](../artifacts/support-agent/S6/parent-transfer-1217/registered/questions.json) · [文档](../artifacts/support-agent/S6/parent-transfer-1217/registered/documents.json) · [参考位置](../artifacts/support-agent/S6/parent-transfer-1217/registered/gold.json) · [首次执行](../artifacts/support-agent/S6/parent-transfer-1217/live/freeze.json) · [逐题表](../artifacts/support-agent/S6/parent-transfer-1217/audit/detail.csv)

## 缺证追问与路由专项

N 批 20 道缺证原题复用原判分要点，原成绩不覆盖。另有 M、X 各 20 个专项场景，每组 12 道现场追问和 8 个路由对照，其中 2 道现场题带历史条件。40 个专项场景只执行规划与追问，单独存档，不计入上方完整问答题库。M 批参与调试，X 批在最终版本上首次执行，今后均作已曝光样例。

[M 题面](../artifacts/support-agent/S6/parent-missing-1217/cases.json) · [第三版原始输出](../artifacts/support-agent/S6/parent-missing-1217-v3/live/freeze.json) · [固定输出回放及费用](../artifacts/support-agent/S6/parent-missing-1217-final/report.json) · [X 题面](../artifacts/support-agent/S6/parent-missing-1217-final/cases.json) · [X 首次运行](../artifacts/support-agent/S6/parent-missing-1217-final/live/freeze.json) · [各版分数与遗漏](RAG_QUALITY.md#父段缺证追问实测)

## 联合核验回归与 JX 批

N 批固定原始输入复核 78 份，独立记录。JX01～JX12 在原有 50 篇资料中针对比较、声明和条件出题，12 道均有答案。NFKC 归一化后题面与原 900 道不同，复用资料且有知识点重合。后续仅对复核输入变化的 5 份草稿定向验证。均由 AI 核对，非正式评测。

[JX 题目和要点](../artifacts/support-agent/S6/parent-joint-review-1217/selected.json) · [首次全链路收据](../artifacts/support-agent/S6/parent-joint-review-1217/targeted/freeze.json) · [原草稿真实复核](../artifacts/support-agent/S6/parent-joint-review-1217/live/freeze.json) · [变化的五份输入](../artifacts/support-agent/S6/parent-joint-review-1217/delta-plan.json) · [分阶段结果](RAG_QUALITY.md#父段联合核验实测)

## N 批跨资料百题

[N001～N100](../artifacts/support-agent/S6/parent-holdout-1217/registered/questions.json) · [资料与来源](../artifacts/support-agent/S6/parent-holdout-1217/registered/documents.json) · [参考点和原文区间](../artifacts/support-agent/S6/parent-holdout-1217/registered/gold.json) · [对照名单](../artifacts/support-agent/S6/parent-holdout-1217/registered/pairs.json) · [冻结摘要](../artifacts/support-agent/S6/parent-holdout-1217/registered/packet.json)

50 篇资料各 2 题，涵盖 Python 标准库、CSS、JavaScript 数组、Godot 和 Blender。中文、英文资料分别有 35 道有答案题、10 道缺证题、5 道冲突辨析题。提问语言为中文 80 题、英文 20 题。20 组开关对照共用主评题号。题单 SHA-256 前 12 位为 `7878af8a7180`。

已核对 711 个向量化分块和 202 个参考区间。AI 出题，文本与旧 800 题无重复，语义及来源重合仍需复查。缺证题侧重缺失现场信息，冲突题侧重不同条件下的表面矛盾。尚无独立人审，[审核表](../artifacts/support-agent/S6/parent-holdout-1217/registered/reference-review.csv)留空。

| 本地收据 | 首次执行记录 | 结果 |
| --- | ---: | --- |
| [N001～N047](../artifacts/support-agent/S6/parent-holdout-1217/evaluation/freeze.json) | 59 | N047 首字前超时，保留为错 |
| [N048～N064](../artifacts/support-agent/S6/parent-holdout-1217/unstarted-048/freeze.json) | 20 | N064 在关闭组先执行共享查询时失败，主评也计错，开启组未另发请求 |
| [N065～N100](../artifacts/support-agent/S6/parent-holdout-1217/unstarted-065/freeze.json) | 40 | 其余题全部执行 |

共 119 份原始运行记录，主评 100 题包含两次失败，预登记的 20 对中有 19 对可比较。两次中断均保留独立终态，仅对尚未开始的题另建批次。AI 先按匿名正文、引文及要点评分，再查看分组与草稿。[结果及限制](SUPPORT_AGENT_N_RESULTS.md) · [逐题核验](../artifacts/support-agent/S6/parent-holdout-1217/audit/mechanical.json) · [误删追踪](../artifacts/support-agent/S6/parent-holdout-1217/audit/point-loss.json)

## 原 31 份历史题单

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
