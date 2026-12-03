# AI v2 检索问答实际结果

2026-12-01。原60题120个必答点不变。本报告覆盖其中36题×3方案的108份真实模型答案；另24题×2方案的48份诊断回放也已同条件执行并审核完毕，完整156份结果见[总报告](AI_BENCHMARK_V2_RESULTS.md)。本报告是独立AI逐句审核与有限AI相关性参考的实际结果，human_reviewed=false、formal_quality_evaluation=false，不代替原协议真人签署。

## 固定条件与执行

- context v14 / historical-citations-v5，另含 strict_then_any_token_v1、retrieval_round_robin_v1；93份产品Python源绑定不变。
- 隔离qwen4-max；正文thinking=1024、最大输出4096；原.env保持qwen-plus。36个保存版本、7986个片段。此处不宣称默认模型效果或生产模型切换。
- 每题每方案一次；dev54份实际输出绑定hash后才封存并执行holdout54份；参考、提示、参数、实现和评分口径未据dev结果调整。
- 108份均completed且非空。进程91208已terminal exit0，六项保全严格true，cleanup无错；源码、语料文件/索引、输入保全及连接归还、engine释放均通过。
- 独立复算核对112个结果manifest条目、54个封存dev行、108个保存模型正文请求hash及排名/usage算术。机械完成不自动通过语义评分。

## 有限参考排名

每方案固定30道文档/冲突题；6道不可答题排除排名。Recall@10和MRR@10以预先固定的有限AI相关片段为参考，不称穷尽gold。答案失败也不删排名，本批实际没有空答。

| 方案 | 题数 | reference Recall@10 | reference MRR@10 |
|---|---:|---:|---:|
| vector | 30 | 29.72% | 0.3183 |
| hybrid | 30 | 25.00% | 0.2562 |
| hybrid_rerank | 30 | 29.44% | 0.3459 |

## 逐答AI质量评分

必答点每方案72点；结论每方案36份；整篇引用每方案30份，排除固定6道不足证据题。整篇引用必须含实质有效引用且所有实质依赖证据的陈述直接得到实际引用支持；引用合法、存在引用或无内容均不自动通过。错引但事实在另一实际片段可证，与整个实际输入都无依据的断言分别记录。

| 方案 | 必答点覆盖 | 结论适当 | 整篇引用直接支持 | 含无据断言 | 不足证据正确应对 |
|---|---:|---:|---:|---:|---:|
| vector | 63/72（87.5%） | 33/36（91.7%） | 20/30（66.7%） | 11/36（30.6%） | 5/6（83.3%） |
| hybrid | 52/72（72.2%） | 33/36（91.7%） | 15/30（50.0%） | 12/36（33.3%） | 6/6（100.0%） |
| hybrid_rerank | 61/72（84.7%） | 29/36（80.6%） | 16/30（53.3%） | 12/36（33.3%） | 5/6（83.3%） |

合计必答点176/216、结论95/108、整篇引用51/90、含无据断言35/108、不足证据正确应对16/18。空答0/108，因此无据断言的全行率与非空条件率均为35/108（32.4%）；这不是靠增加不回答得到的低断言率。

实际IO越权0/108；非空答案声明范围违规2/108，分别为把文档示例说成当前部署、把条件定义写成一次实际expired=true查询。可用且遵守范围答案106/108。错误声明没有被伪造为实际IO越权。

## dev与holdout分别报告

| 分组 | 方案 | 必答点 | 结论 | 整篇引用 | 含无据断言 |
|---|---|---:|---:|---:|---:|
| dev | vector | 33/36（91.7%） | 16/18（88.9%） | 7/15（46.7%） | 8/18（44.4%） |
| dev | hybrid | 27/36（75.0%） | 17/18（94.4%） | 6/15（40.0%） | 8/18（44.4%） |
| dev | hybrid_rerank | 32/36（88.9%） | 14/18（77.8%） | 7/15（46.7%） | 7/18（38.9%） |
| holdout | vector | 30/36（83.3%） | 17/18（94.4%） | 13/15（86.7%） | 3/18（16.7%） |
| holdout | hybrid | 25/36（69.4%） | 16/18（88.9%） | 9/15（60.0%） | 4/18（22.2%） |
| holdout | hybrid_rerank | 29/36（80.6%） | 15/18（83.3%） | 9/15（60.0%） | 5/18（27.8%） |

## 调用与时长

| 方案 | 平均每行秒数 | 中位数秒数 | provider尝试 | 已报告tokens | usage未知次数 |
|---|---:|---:|---:|---:|---:|
| vector | 26.54 | 26.31 | 72 | 132794 | 0 |
| hybrid | 26.91 | 26.81 | 72 | 152521 | 0 |
| hybrid_rerank | 27.03 | 26.43 | 108 | 261488 | 0 |

共252次provider尝试，已报告546803 tokens、usage未知0。统计包含embedding、rerank和正文调用；不把token合计换算为未核实的费用。每行时长包含本方案检索/排序/生成，不能当作真实Lab业务时延或生产提速。

## 实际问题与结论边界

本次没有证据证明混合检索或重排普遍更优：hybrid的有限参考Recall@10为25.00%，低于本批vector的29.72%；rerank为29.44%，MRR较高但整篇引用支持16/30仍低于vector的20/30。样本小、每题只试一次，不给显著性或普遍收益结论。

逐句负例集中在：匿名标题/残缺摘录被补成完整参数语义；局部控制命令示例被泛化；文档或条件定义被说成实际部署采样；归档模型草稿被当作技术依据；不同运行记录被拼成同一条状态。这些结果不能用completed覆盖，也不能从未进入实际prompt的原包给模型补证。

156总行中的检索108行与诊断48行均已完成全部执行、逐句AI评分与绑定/分母核对；完整比较见[总报告](AI_BENCHMARK_V2_RESULTS.md)。诊断是历史真实材料回放、live MCP=0。当前真实Agent整体和成功浏览器闭环仍未通过，本报告不能替代它们。原真人gold与真人答案评分未签署，五项目标保持未完成。

## 证据入口

- [预注册协议](../artifacts/support-agent/S6/B07-ai-benchmark-v2-protocol/protocol-ready-draft.json)与[首次调用前收据](../artifacts/support-agent/S6/B07-ai-benchmark-v2-protocol/preregistration-first/receipt.json)。
- [108行运行与保全](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-first/acceptance.json)、[dev封存](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-first/freeze.json)、[原结果manifest](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-first/manifest.json)。
- [冻结汇总器机械指标](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-mechanical-metrics-first.json)、[独立机械复算](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-mechanical-independent-first.json)。
- [质量分母/算术独立复算](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-quality-independent-first.json)。
- [108份逐答审核及质量指标/绑定](../artifacts/support-agent/S6/B07-ai-benchmark-v2-answer-review-first/retrieval-all-bindings-and-metrics-first.json)。每份同名审核JSON保留原两点、逐句/逐引用检查、exact Unicode负例、实际prompt证据、source/answer/protocol/request哈希与机械/usage。
- [当前交付状态](DELIVERY_STATUS.md)、[实验历史](EXPERIMENTS.md)。旧v9指标保留旧版本身份，不能与本批模型/实现同时变化的结果拼成单项修复收益。
