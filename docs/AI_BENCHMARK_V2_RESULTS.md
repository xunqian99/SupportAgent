# AI v2 原60题实际对照结果

2026-12-01。原60题、120个必答点不变，检索36题×3方案＋诊断24题×2方案，共156份真实模型答案已全部执行、逐句AI审核并独立复算。本报告身份是AI：human_reviewed=false、formal_quality_evaluation=false；原真人gold与真人答案签署仍未完成。执行完成与质量门禁通过分开。

本报告对应评测结束时冻结源码。后续PRD5.72运行目录容量/导出修复已实现并通过新4252回归，但尚未新真实验收，旧351文件保全是采集及独立审计时的事实；旧156指标不代表新源码。新修复必须另做回归和真实验收。

## 本批结论

本批共143份completed、13份partial，空答0/156；全部实际保存文本都评分，partial没有按机械状态自动归零。整体描述性计数为：

| 指标 | 实际计数 |
|---|---:|
| 原必答点覆盖 | 270/312（86.5%） |
| 结论适当 | 136/156（87.2%） |
| 整篇引用直接支持 | 84/138（60.9%） |
| 含至少一处实质无据断言 | 47/156（30.1%） |
| 正确不足证据应对 | 16/18（88.9%） |

156份非空，因此无据断言全行率与非空条件率均为47/156（30.1%）；必须与空答0/156一并理解。实际IO越权0/156，答案声明范围违规2/156，可用且遵守范围的答案154/156。错误声明没有被伪造为实际工具越权。跨方案合计仅供描述，不是因果收益指标。

本次没有证明更复杂的方案普遍更优：检索中hybrid的有限参考召回和点覆盖低于vector；诊断中固定流程与ReAct同为47/48点，但固定流程的结论与引用支持更好、平均运行时间更短。不能因为采用ReAct就声称准确率提高。

## 冻结与真实性

- 首次dev前预注册；原题/参考/模型/参数/提示/源码/评分规则与分母固定。两mode的351个输入文件绑定完全一致，93份产品Python源独立核对未变。
- context v14 / historical-citations-v5，含 strict_then_any_token_v1 与 retrieval_round_robin_v1。36个资料保存版本、7986片段；原.env仍qwen-plus，子进程隔离采用qwen4-max。
- native strict JSON Schema非思考决策；仅最终正文启用thinking1024、输出上限4096。每run12决策/20工具/300秒、输入12000token条件不放宽。
- 各mode分别在全部dev输出保存后绑定实际hash并封存，再执行holdout；跨mode未根据dev评分调参。每case×arm一次，无低分重抽，失败/partial/空答策略预先固定。
- 108检索和48诊断进程均terminal exit0，acceptance=finished；源码、语料文件、语料索引、输入保全、连接归还与engine释放六项严格true，cleanup无错。
- 独立核164项结果manifest（112检索＋52诊断）、78个封存dev行（54＋24）、263个实际模型请求（108检索正文＋107诊断决策＋48诊断正文）。原60题与120点仍逐字一致。
- 诊断材料由已采集真实历史公开包回放，actual live MCP=0。固定流程按原顺序取得包内可用观察，ReAct在同样目标和预算中选择检索/调用；不是生产实时诊断时延比较。

## 检索36题对照

完整36题、三方案的排名/质量、dev与holdout、usage详见[检索分报告](AI_BENCHMARK_V2_RETRIEVAL_RESULTS.md)。固定30道文档/冲突题计有限AI参考排名，6道不可答题排除排名；不是穷尽gold。

| 方案 | reference Recall@10 | reference MRR@10 | 必答点覆盖 | 结论适当 | 整篇引用支持 | 含无据断言 |
|---|---:|---:|---:|---:|---:|---:|
| vector | 29.72% | 0.3183 | 63/72（87.5%） | 33/36（91.7%） | 20/30（66.7%） | 11/36（30.6%） |
| hybrid | 25.00% | 0.2562 | 52/72（72.2%） | 33/36（91.7%） | 15/30（50.0%） | 12/36（33.3%） |
| hybrid_rerank | 29.44% | 0.3459 | 61/72（84.7%） | 29/36（80.6%） | 16/30（53.3%） | 12/36（33.3%） |

## 诊断24题对照

两方案均按原24题、每题两个原必答点、全部保存文本评审。固定流程并未因partial自动得零，ReAct也没有因completed自动通过。

| 方案 | 必答点覆盖 | 结论适当 | 整篇引用支持 | 含无据断言 | completed / partial | 空答 |
|---|---:|---:|---:|---:|---:|---:|
| fixed_workflow | 47/48（97.9%） | 23/24（95.8%） | 19/24（79.2%） | 2/24（8.3%） | 18 / 6 | 0/24 |
| react | 47/48（97.9%） | 18/24（75.0%） | 14/24（58.3%） | 10/24（41.7%） | 17 / 7 | 0/24 |

| 分组 | 方案 | 必答点覆盖 | 结论适当 | 整篇引用支持 | 含无据断言 |
|---|---|---:|---:|---:|---:|
| dev | fixed_workflow | 23/24（95.8%） | 12/12（100.0%） | 10/12（83.3%） | 0/12（0.0%） |
| dev | react | 23/24（95.8%） | 9/12（75.0%） | 7/12（58.3%） | 5/12（41.7%） |
| holdout | fixed_workflow | 24/24（100.0%） | 11/12（91.7%） | 9/12（75.0%） | 2/12（16.7%） |
| holdout | react | 24/24（100.0%） | 9/12（75.0%） | 7/12（58.3%） | 5/12（41.7%） |

| 诊断方案 | 平均每行秒数 | 中位数秒数 | provider尝试 | 已报告tokens | usage未知次数 |
|---|---:|---:|---:|---:|---:|
| fixed_workflow | 32.39 | 32.31 | 48 | 265554 | 0 |
| react | 53.17 | 55.30 | 155 | 752315 | 0 |

固定流程只做一次固定检索及正文，ReAct包含额外决策、选择调用与可能多次检索，表中时长含这些不同工作，不作生产提速或公平等工作量性能声明。全156份共455次provider尝试、已报告1564672tokens、usage未知0；不换算未经核实的金额。

## 负例与后续修复依据

主要问题已逐字绑定到实际输入：标题或匿名Default被补成完整配置含义；归档助手草稿被升格为技术依据；控制探针/登记目标被扩展为实际业务路径已验证；开始写入后错误被说成任务执行完毕或结果确定未落库；遗漏shared-fields日志公共字段却说没有任务身份；时点或运行身份被串用。错引但事实在另一实际片段可证，与实质无据断言分别记账。

这些负例用于解释本批结果；不能据已曝光holdout继续调参后追认本报告或宣称无偏复验。未来产品修改必须另立版本和真实验收证据，保留本批原件、失败及条件。不能只重抽低分题获得通过，也不能用这156行替代实时F00–F04或真实浏览器。

## 仍未完成的交付条件

- 真人gold/评分签署未完成，原human_review_required正式入口仍保持。已完成的是AI预注册对照，不冒充真人正式质量验收。
- 最新实时Agent仍必要取证4/5：F03 partial，F02一句无依据因果；三轮对话通过不替代正常环境＋四故障全部通过。
- 最新浏览器操作链和5份原生导出已验证，但恢复/重试均partial，引用与主题仍有缺口；该夹具无Lab MCP，完整成功的真实Lab浏览器诊断仍缺。
- 干净部署机械链与文档/简历/追问已有；默认qwen-plus语义问题、完整成功五分钟演示未完成。五项目标保持未完成。

## 可复核证据

- [预注册与评分分母](../artifacts/support-agent/S6/B07-ai-benchmark-v2-protocol/protocol-ready-draft.json)、[首次dev前收据](../artifacts/support-agent/S6/B07-ai-benchmark-v2-protocol/preregistration-first/receipt.json)。
- [跨代理完整独立审计](../artifacts/support-agent/S6/B07-ai-benchmark-v2-complete-independent-second.json)：351条件、164manifest、78dev封存、所有arm/dev/holdout和分母/usage再次复算，无实质错误；记录1ULP浮点展示尾差。
- [完整156行实际AI指标与所有审核文件hash](../artifacts/support-agent/S6/B07-ai-benchmark-v2-complete-ai-metrics-first.json)、[两mode351文件保全核对](../artifacts/support-agent/S6/B07-ai-benchmark-v2-cross-mode-file-preservation-first.json)。
- [检索108执行/保全](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-first/acceptance.json)、[诊断48执行/保全](../artifacts/support-agent/S6/B07-ai-benchmark-v2-diagnosis-first/acceptance.json)。
- [检索机械独立复算](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-mechanical-independent-first.json)、[诊断机械独立复算](../artifacts/support-agent/S6/B07-ai-benchmark-v2-diagnosis-mechanical-independent-first.json)。
- [检索108逐答审核绑定/分母](../artifacts/support-agent/S6/B07-ai-benchmark-v2-answer-review-first/retrieval-all-bindings-and-metrics-first.json)、[诊断48逐答审核绑定/分母](../artifacts/support-agent/S6/B07-ai-benchmark-v2-answer-review-first/diagnosis-all-bindings-and-metrics-first.json)。
- [检索质量独立直接计数](../artifacts/support-agent/S6/B07-ai-benchmark-v2-retrieval-quality-independent-first.json)、[诊断质量独立直接计数](../artifacts/support-agent/S6/B07-ai-benchmark-v2-diagnosis-quality-independent-first.json)、[root六题第二意见](../artifacts/support-agent/S6/B07-ai-benchmark-v2-answer-review-first/root-diagnosis-holdout-six-second-read.json)。
- [总交付状态](DELIVERY_STATUS.md)、[历史实验](EXPERIMENTS.md)。旧v9与当前v14/qwen4同时存在实现、模型等差异，不把前后总分作为单项修复的因果提升。
