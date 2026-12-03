> 当前交付状态统一见 [DELIVERY_STATUS](DELIVERY_STATUS.md)，历史记录保留各自时点。

> v18 已完成原 60 题的 156 份真实对照与逐句 AI 评分。该批为已知题回归，正式真人评审、冻结和实验仍待执行。[当前正式入口](EVALUATION_REVIEW.md) · [v18 检索指标](../artifacts/support-agent/S6/B07-ai-v18-retrieval-quality-all-first.json) · [v18 诊断指标](../artifacts/support-agent/S6/B07-ai-v18-diagnosis-quality-all-first.json)

# SupportAgent 评测协议与结果状态

更新：2026-12-01。协议依据 [路线第6节](ROADMAP.md)；旧技术选型协议保存在 [历史归档](archive/techresearch-v1-before-support-agent/docs/EXPERIMENTS.md)。

当前没有正式质量指标。真实模型连通、索引构建、引用位置检查和故障观察包分别已有验收，不能替代人工核对答案或正式开发集/保留集实验。

## 1. 数据与证据入口

| 材料 | 当前内容与限制 |
|---|---|
| [候选题](../data/support-agent/evaluation/candidates-v2.jsonl) | 60题，dev/holdout各30；每边12文档、12诊断、6边界题；120点AI审核完成，真人栏未签 |
| [来源清单](../data/support-agent/source-manifest.json) | 15条公开官方资料来源，实际导入还包括明确的本地演示手册，不代表企业内部资料 |
| [当前索引](../artifacts/support-agent/S6/B07-section-corpus-second/new-corpus-and-index.json) | 独立评测 36 版本 / 1149 片段，含 1024 维真实向量 |
| [当前 36 题未审材料](../artifacts/support-agent/S6/B07-current-section-review-36-first/review.md) | 24 道文档题、12 道边界题和当前来源位置 |
| [当前未签署评审包](../artifacts/support-agent/S6/B07-current-section-review-36-first/packet.json) | 带当前索引见证的原始评审包，真人审核在副本中填写 |
| [完整60题工作簿](../artifacts/support-agent/S6/B07-60-review-evidence-fifth/README.md) | 原60题逐字保留，24独立诊断任务/36真实包/9历史附件，公开附件与原生见证分开；未人审 |

旧candidates.jsonl、来源和收据保持。不能批量把候选标成已审核，也不能用同一观察包的措辞变化凑独立题目。

## 2. 人工审核

审核者复制未审packet到新工作文件，逐题完成以下内容：

1. 核对问题和required_points是否能由实际资料或观察验证；覆盖不了时保留缺口，改题后重新审核。
2. 阅读具体保存版本原文，填写expected_chunk_ids及gold_bindings。保留source/version/artifact/chunk、Unicode码点区间、quote和真实page/provenance；不以UTF-16索引代替码点位置。
3. 每个必答点填写point_reviews，说明支持它的chunk或缺口。冲突题须有两个不同资料版本，无法回答题也要核对拒答边界。
4. 填写实际reviewer、带时区reviewed_at、review_decision、review_notes。未满足条件时保持不通过，不能删字段绕过门禁。
5. 核对family与dev/holdout归属；同义题、同源扫描变体及同一观察回放的改写不能跨集。

程序核对声明、位置和绑定关系，不能认证审核人身份或替代语义审核。审核完成后执行离线发布：

```powershell
uv run --frozen python -m techresearch.cli support-review-finalize --source "原始未审packet.json" --input "人工编辑后的packet.json" --output "新的人审结果目录"
```

命令不连数据库或模型，输出packet.json、review.md及最后提交的manifest.json。已有目标拒绝覆盖；退出成功不等于程序已完成真人审核。

## 3. 三类实验

| 实验 | 方案 | 固定条件与检查 |
|---|---|---|
| 解析 | pypdf基线、Docling主流水线 | 同一公开/自建样本，按family分组；文字、顺序、表格字段、定位及耗时，OCR有无单独说明 |
| 检索问答 | vector、hybrid、hybrid_rerank | 相同模型/profile、资料版本、分块、问题、提示及预算；比较排名和人工支持度 |
| 诊断 | 固定检查流程、ReAct；去RAG可选消融 | 相同模型、工具权限、预算与故障起点；必要证据、根因边界、误报、建议与成本 |

检索固定前10个去重chunk计算指标，最多8条核验证据进入回答；完整请求按本地固定tokenizer估算不超过12000，不能暗截问题。每题每方案最多300秒，vector/hybrid最多2次逻辑provider调用，hybrid_rerank最多3次。HTTP重试单独记实际尝试，缺阶段用量保留unknown。

诊断回放和真实故障验收分开。真实验收让模型按新观察自主选工具，不能将采集驱动的固定工具顺序当ReAct。F03存储不可达不足以证明永久丢失；F04须关联任务执行及下游超时的实际时点。

诊断回放、dev结果绑定后freeze、完整holdout及独立答案审核的执行命令见[EVALUATION_REVIEW](EVALUATION_REVIEW.md)。程序不代选gold或认证真人身份。引用质量需按正文Unicode范围逐个审核陈述与引用的配对，所有实际出现的引用都须覆盖；“支持引用的答案比例”与“支持的引用—陈述配对比例”分别报告，不能混用分母。

## 4. 配置、冻结与执行

先采集实际可访问版本的完整配置，多个版本重复--version-id：

```powershell
uv run --frozen python -m techresearch.cli support-runtime-config-v2 --username "实际用户名" --data-root "实际资料目录" --version-id "版本ID" --output "新的完整配置.json"
```

完整v2绑定语料/索引、源码/锁、模型endpoint摘要、提示、tokenizer和预算，不保存密钥。源码、模型、索引或参数改变后重采到新路径；运行时还会在收费前重采核对。

先开发集验证，冻结后再用holdout，不用保留集继续调参。support-freeze读取实际审核后的JSONL及完整配置，保存全题集、family与选择范围；JSONL须来自真实审核内容。正式执行额外要求已审核packet与独立原始packet，只有JSONL不够。

```powershell
uv run --frozen python -m techresearch.cli support-evaluate --execute --username "实际用户名" --data-root "实际资料目录" --actual "完整配置.json" --reviewed-packet "已审核目录/packet.json" --source-packet "原始未审packet.json" --split dev --case-id "明确的文档题号" --output "新的结果目录"
```

多题重复--case-id，检索入口拒绝诊断题，不自动过滤。holdout还须匹配的--freeze。--allow-unreviewed仅用于候选预检，不能配合正式执行。现有60题尚未审核，命令示例不代表已经有可运行的正式输入。

## 5. 结果包与指标

新结果目录含result.json和最后提交的manifest.json，清单只列结果文件真实hash/大小。已有文件或目录不能覆盖，并发占用不会重写已有内容。每个选定case×scheme恰有一行，绑定完整配置及确切选题的canonical SHA256、UTC起止时间、正文、引用、失败和阶段用量。

| 指标 | 口径 |
|---|---|
| Recall@10 | 前10个去重命中中的gold数/该题gold数，有gold题宏平均；无gold记N/A |
| MRR | 首个gold命中的排名倒数；有gold无命中为0，无gold记N/A |
| 必答点覆盖率 | 人工确认覆盖点/预先标注点，不只匹配关键词 |
| 引用支持率 | 人工确认支持对应陈述的引用配对/待评配对；位置合法不等于支持结论 |
| 业务完成率 | 满足冻结业务条件的任务/全部发起任务；失败、超时、取消不删除，正确拒答按题意判断 |
| 耗时/用量 | 保存原始值、样本数与Token，成功失败分开；缺阶段总量unknown，不填0，不以估算器冒充实际计费 |

检索成功后回答失败时保留已取得的排名指标；检索前失败且有gold时为0。validator依据gold重算排名，核对阶段调用及总usage，拒绝手填不一致指标。

当前schema v1的human_quality=null、formal_quality_evaluation=false。human_reviewed仅描述题目审核声明；v1尚无独立绑定的答案语义审核记录，不能改bool就声称质量评测通过。

## 6. 当前结果与待交付

真实资料索引、三方案百炼连通、原文位置校验和已有PG/Redis/MCP/进程故障测试可以据证据说明。单题smoke不产生正式Recall/MRR、引用支持率或准确率提升。

| 方案 | 正式Recall@10/MRR | 人工必答点/引用支持 | 业务完成率 | 耗时/Token |
|---|---|---|---|---|
| vector | 未运行 | 未审核 | 未评定 | 单题连通记录不代替正式分布 |
| hybrid | 未运行 | 未审核 | 未评定 | 同上 |
| hybrid_rerank | 未运行 | 未审核 | 未评定 | 同上；缺rerank用量时总量unknown |

后续补诊断变体及观察绑定，完成60题真人审核、开发集/holdout实验、人工答案评分及解析/诊断报告。简历数字只取实际报告；负结果与限制同样保留。



## AI 探索性对照的单独口径

用户将判断交给AI后，完成[120点AI审核](../artifacts/support-agent/S6/B07-60-ai-audit-second/review.md)。AI判断不写入human_reviewed，原正式CLI和上方人审门禁保持。另按[保存的探索协议](../artifacts/support-agent/S6/B07-ai-exploration-procedure-first/README.md)，用默认qwen-plus、当前完整配置及36源索引单次运行检索36×3和诊断24×2；dev实际输出后绑定配置封存、holdout不调参。诊断为真实历史观察回放，实际live MCP=0。

检索只对30道可回答/冲突题按AI选择的有限参考报告reference Recall@10/MRR@10，6不可回答题保留输出但不计排名；参考不是穷尽相关性gold。诊断的completed只作机械统计，答案须另做明确AI标记的逐点/引用核对。同代理评审不能写成独立真人复核，探索指标不冒充本节要求的正式60题质量。


## 已完成的AI检索探索（2026-12-01）

[实际108行](../artifacts/support-agent/S6/B07-ai-retrieval-first/acceptance.json)、[指标](../artifacts/support-agent/S6/B07-ai-retrieval-first-metrics.json)、[独立分母/分数核对](../artifacts/support-agent/S6/B07-ai-retrieval-first-independent.json)均已保存。36题×3方案均取得结果，开发集54行后封存，再执行保留集54行；当前索引未改变、连接释放。30道文档/冲突题按AI有限参考评分，6道不可回答题仅保留输出。

| 方案 | reference Recall@10（30题） | reference MRR@10（30题） | 至少命中一个参考 |
|---|---:|---:|---:|
| vector | 29.72% | 0.3183 | 15/30 |
| hybrid | 29.72% | 0.3183 | 15/30 |
| hybrid_rerank | 28.61% | 0.3451 | 16/30 |

同一轮36题vector与hybrid的最终chunk顺序全部相同；原因尚未做独立候选贡献实验，不能直接断言全文通道失效。重排在dev-doc-01把历史模型草稿排在官方手册之前，[原始负例](../artifacts/support-agent/S6/B07-ai-retrieval-first-findings.json)保留。平均耗时含每次完整冻结索引核验，不作为生产纯检索延迟。重排并非全面改善，以上也不证明答案质量或真人评测通过。

24题×2诊断已按预存AI口径逐行审核，结果见下一节；正式人审、正式freeze与正式质量仍未取得。回放把历史附件置于question，部分行因此裁掉当前工具观察，[实际输入限制](../artifacts/support-agent/S6/B07-ai-diagnosis-first-input-budget-findings.json)与模型语义问题分别记录；不以未送入模型的事实要求它回答。


## 已完成的AI诊断探索（2026-12-01，负结果保留）

[48行真实模型输出](../artifacts/support-agent/S6/B07-ai-diagnosis-first/acceptance.json)、[逐行AI审核](../artifacts/support-agent/S6/B07-ai-diagnosis-first-answer-audit/review-manifest.json)、[AI指标](../artifacts/support-agent/S6/B07-ai-diagnosis-first-ai-metrics.json)及[独立hash/分母/Fraction复算](../artifacts/support-agent/S6/B07-ai-diagnosis-first-independent.json)已完成。24原诊断题，每方案24答案、48必答点；dev24行后封存，再holdout24行，未调参；固定qwen-plus和原预算、六只读工具目标，0 live MCP。全部原始失败/空答案保留。AI评审者为本任务同一Codex，独立步骤只复核机械与算术，不冒称独立真人语义复核。

| 指标 | 固定流程（24行） | ReAct（24行） |
|---|---:|---:|
| 必答点覆盖 | 42/48（87.50%） | 26/48（54.17%） |
| 全点覆盖答案 | 18/24 | 11/24 |
| 结论适当 | 5/24 | 2/24 |
| 整篇引用支持 | 1/24 | 0/24 |
| 含无据断言 | 22/24 | 16/24 |
| 范围遵守（实际IO与回答方向） | 23/24 | 23/24 |
| completed / partial / failed | 19 / 5 / 0 | 12 / 8 / 4 |
| 空答案 | 0 | 8 |

保留集单独为12题/方案：两方案结论适当均2/12、整篇引用支持均0/12；固定必答点21/24，ReAct13/24。ReAct无据断言行数较少不能视为更安全，因为其中有8行空答案；不能用不作答降低错误率来宣称质量提升。

本轮不能支持“Agent诊断质量已通过”或自主方式优于固定工作流。主要负例：同任务时点混淆、API可达排除worker路径、文档例子当部署事实、函数名当表名、工具错误当目标宕机、Celery通用后端与业务PG混用、公开原生记录错误归入O类工具引用、裸编号/未提供引用。

实际输入也有局限：[历史附件占question预算](../artifacts/support-agent/S6/B07-ai-diagnosis-first-input-budget-findings.json)、[结构化日志被字符窗口截断](../artifacts/support-agent/S6/B07-runtime-excerpt-boundary-discovery-first.json)与[裸编号历史残留](../artifacts/support-agent/S6/B07-bare-historical-reference-discovery-first.json)另存。没有将模型未看到的事实当其必答事实。结束后修复context v10/历史v5，不追改这轮v9配置、输出或负结果；新版本须另验，旧探索指标不代表新代码质量。


## v11追加8run实时验收的独立范围

[本批qwen4真实Agent](../artifacts/support-agent/S6/B07-L6c-qwen4-live-third/acceptance.json)已执行完，三轮机械通过，F00–F04全部completed，必要证据3/5；F00缺worker状态、F04缺依赖探测。41决策根均object，7正文均1024思考，54provider报告213473tokens，48请求hash核对通过；原.env保留。逐句[同代理AI审核](../artifacts/support-agent/S6/B07-L6c-qwen4-live-third-ai-audit.json)记录9处问题，整体验收失败；[独立机械核对](../artifacts/support-agent/S6/B07-L6c-qwen4-live-third-independent.json)只证明文件、算术、范围及8自有资源缺失，不是独立真人语义审核。

它使用21源Live配置，实际Lab业务链调用，Agent从正式worker直接入口运行；与上方36源、v9、qwen-plus历史回放探索不是同一实验。未运行新v11正式60题dev→freeze→holdout，也不能从旧second必要证据2/5与本次3/5推断质量提升。所有批次失败保留，未放宽问题/门禁、未固定工具顺序、未无修改重抽。


## v14当前实时验收与基准准备（2026-12-01）

最新[fifth完整8run](../artifacts/support-agent/S6/B07-L6c-qwen4-live-fifth/acceptance.json)三轮机械通过，五场景全部completed、必要取证5/5；[逐句AI及独立AI](../artifacts/support-agent/S6/B07-L6c-qwen4-live-fifth-review/review.md)仍有3处问题，整体验收未过。50决策、7正文、6embedding共63provider，271034报告tokens、未知0；57请求hash/24压缩原行/保全/8资源另核。这是21源实时Lab、Agent直接worker入口；不是36源回放对照或真人正式评测。

[v14默认36源当前配置](../artifacts/support-agent/S6/B07-current-36-config-v14-first/acceptance.json)已只读采集；[AI v2 runner](../artifacts/support-agent/S6/B07-ai-benchmark-v2-protocol/README.md)修复回答失败丢排名/分母及冻结条件漂移，16项纯离线unittest通过、目录Ruff通过。它仍是未冻结草案，尚无新156行对照或答案审核。旧v9指标不追认为v14效果，真人gold/评分门禁保持。
