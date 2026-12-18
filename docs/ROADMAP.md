# SupportAgent 开发路线与测试先行规范

版本：2.3 · 日期：2026-12-01 · 当前交付状态统一见 [DELIVERY_STATUS](DELIVERY_STATUS.md)。下文切片记录保留各自时点，不代替当前状态。

规格来源：[PRD](PRD.md) 定义 R01–R16，[ARCHITECTURE](ARCHITECTURE.md) 定义技术契约。本文件定义先后依赖、测试设计、验收命令及真实红绿记录方式。所有“计划”测试、接口、命令均待实现，不表示现在已经可以运行。

## 0. 执行摘要与阅读入口

先按第1节执行“规格 → 可执行测试 → 确认业务失败 → 最小实现 → 目标及相关回归 → 验收留证”。按第2节的S1–S6逐步交付；每个阶段拆成能独立验证的小功能，不等整阶段代码写完才测试。

| 阅读目的 | 位置 |
|---|---|
| 查看最新卡点、优化顺序与验收目标 | [阶段报告](SUPPORT_AGENT_STAGE_REPORT.md) · [下一阶段优化路线](SUPPORT_AGENT_OPTIMIZATION_ROADMAP.md) |
| 先写哪些测试、覆盖哪些边界 | 第3节40组Given/When/Then用例设计 |
| 测试对应哪项业务需求 | 第4节R01–R16映射 |
| 如何运行与保存测试结果 | 第5节命令，第1.2节红绿与验收字段 |
| 如何验证RAG与诊断效果 | 第6节数据划分、比较条件、指标及人审 |
| 从现有代码接着做什么 | 第7.2节顺序、第7.7节恢复子功能 |
| 遵守什么开发规范 | 第1节及第8节；开发规范并入本文件 |

当前事实统一见DELIVERY_STATUS与7.31：context v9，完整后端4165通过/18跳过；最新qwen4隔离8run收尾，三轮机械通过、五场景必要证据2/5且语义未通过。v9干净部署742字/5引用、93源码及双格式逐字核对通过。60题/120点AI审核完成，14点补充或收窄，正式人审仍缺；另行执行明确AI标记的探索对照。前端119为B06未重跑基线，不当作当前重新验证。

## 1. SDD 与测试先行：强制执行顺序

每一个可独立验收的功能切片执行以下闭环：

1. 先改 PRD 的需求及验收，更新架构和本路线的需求—测试映射；规格冲突先解决再实现。
2. 先写可执行测试，明确输入、状态、预期结果和失败原因；需要外部服务时先准备隔离 fixture。
3. 运行测试，保存实际红输出。确认失败是目标行为缺失/错误，而非服务未启动、缺依赖、凭据缺失或错误路径。
4. 实现满足用例的最小功能；修改已有功能前也先复现失败。
5. 跑目标测试与相关回归；通过后再做必要重构，重构后回归。
6. 分别记录离线、真实基础设施/工具、真实模型、浏览器和人工评测的结果，更新阶段状态。

不能先写实现再补测试来冒充测试先行；不能仅将 ModuleNotFoundError、空测试文件、全 skip、xfail 或构建失败计为业务红。新模块尚无测试入口时可以先记录收集失败，补最小可导入契约后，仍须看到目标行为断言失败，再写业务实现。测试应验证可观察行为，不照抄实现内部流程或追求数量。

当前已进入实施，从 S1 的可执行测试开始，不先批量完成所有业务代码。每个功能切片的状态与证据在文末追加，不把整阶段提前标完成；离线切片通过不等于真实门禁通过。

### 1.1 每个小功能的测试用例写法

用例必须先交代 Given（数据、用户、已有状态）、When（操作及故障点）、Then（可观察结果），再写测试代码。至少覆盖正常路径、一个失败路径和与本功能有关的边界；不机械地为每个函数凑相同数量。

| 对应用例 | Given / When | Then：实现前必须观察到的业务断言 |
|---|---|---|
| TC-S1-05、TC-S2-02 | 来源旧版本可用；新版本解析或 embedding 在一半时失败，再重试 | 不发布半成品，不改变可用旧指针；重试后无重复可检索块，错误可解释 |
| TC-S4-01、TC-S4-02、TC-S4-05 | 第一轮追问环境；第二轮补充；第三轮用“它”指代前文，再换环境 | 助手追问入库；后续决策实际收到历史；可提交下一轮；环境隔离且动态证据重新查询 |
| TC-S3-02、TC-S4-03 | 同一问题，两份不同 MCP 观察；通过正式 worker 执行 | 观察确实进入下一次模型请求，允许不同有效动作；不靠固定工具顺序或预设根因通过 |
| TC-S5-01、TC-S5-02 | 供应商在最后一段前暂停；随后数据库写入失败或供应商断开 | 结束前已收到并保存增量；不可写时不推送未保存内容；已提交正文可恢复且状态不伪装完成 |
| TC-S5-03、TC-S5-07 | snapshot 后产生新事件，或 finalized 后断流；另测 401/404/409 | 不漏尾部、不重复正文；401/404 停止；409 有界重读快照；旧会话回调不覆盖新会话 |

测试文件不存在时先建立可导入的最小契约，然后验证业务断言失败。已有行为本来就正确时，补充测试可记录为回归覆盖，但不能伪造一次红；需要修复的缺口必须保留修复前失败。历史记录中仅有导入/收集失败的切片维持原记录，并标注其尚不足以证明严格的业务红，不追补虚构时间线。

每个切片的交付记录至少包含：需求 ID、TC ID、测试文件与测试名、红/绿命令及实际输出、实现变更、回归结果、真实工具/模型/浏览器状态、剩余问题。**未看到有效失败，不开始对应业务实现；只完成离线测试，不关闭真实验收门禁。**

### 1.2 开始实现前与完成切片时的门禁

开始前必须具备：三份规格一致、需求/TC 编号、Given/When/Then、可运行的隔离前置环境，以及目标行为的实际失败记录。先写测试是实施顺序要求，文档里的测试表不能替代 pytest/Vitest 等可执行测试。

实现后检查目标用例、相关回归及边界；通过后才更新完成状态。每条证据分别标记 `passed`、`failed`、`not_run` 或 `blocked_configuration`，其中 not_run/blocked_configuration 不能计为通过。原本正确的行为记回归覆盖，不制造虚假的业务红。

阶段记录采用下列字段，实际填写命令和输出路径，不预填结果：

| 字段 | 需要记录的内容 |
|---|---|
| scope | 需求 ID、TC ID、该小功能的输入/输出与范围 |
| red | 测试文件/测试名、运行时间、命令、退出码、业务断言失败、日志路径 |
| green | 最小实现的文件、目标测试结果、相关回归、必要重构后的结果 |
| acceptance | 离线、真实 PG/Redis、真实 MCP、真实模型、浏览器、人审分别记录 |
| remaining | 未满足条件、缺失配置、下一切片；不能只写“测试全过” |

## 2. 阶段依赖与时间安排

S0 规格 → S1 资料与解析 → S2 向量化与检索 → S3 隔离环境与 MCP → S4 多轮 ReAct → S5 流式可靠性与工作台 → S6 实验与面试交付。

| 阶段 | 目标时间 | 需求 | 交付与阶段完成条件 |
|---|---|---|---|
| S0 | 当前 | 全局契约 | 三份规格、旧规格归档、依赖与需求映射一致；不计业务功能完成 |
| S1 | 第1周前半 | R01、R02、R03、R14 | 示例来源清单、20页解析样本、异步导入状态、Docling/OCR、结构与原文接口；A–D 切片及示例包导入已完成，向量质量门禁归 S2 |
| S2 | 第1周后半 | R04、R05、R11、R15 | embedding、版本与完整索引启用、三类检索、证据定位；真实向量/重排 smoke 单列 |
| S3 | 第2周前半 | R08、R12、R14、R15 | 独立 supportlab、F00–F04、只读诊断 MCP；客户端真实发现/调用，故障可复位 |
| S4 | 第2周后半至第3周前半 | R06、R07、R11、R15 | 持久化会话、澄清、观察驱动的工具循环、预算；真实模型完成知识问答和故障诊断最小链路 |
| S5 | 第3周后半至第4周 | R09、R10、R13、R14 | 真实增量输出、事务事件、重连与worker恢复、完整工作台；v2 工作台离线切片已替换默认入口，真实浏览器闭环仍待验收 |
| S6 | 第5–6周 | R16及全流程 | 60题人审与冻结、解析/检索/诊断实验、部署复现、五分钟演示与据实简历 |

4周是核心闭环目标，5–6周用于质量验证与材料。预计每天2–3小时；阶段完成以验收证据为准。发生工期变化时先压缩可选增强，不虚报完成或删除核心恢复测试。

## 3. 各阶段先写的关键用例

以下编号是测试设计与验收映射。实现时将其变为可执行测试并在测试名/注释保留编号，不能将本表当已运行测试结果。

### S1：示例资料与文档解析

现有测试入口：`tests/support_agent/test_s1_ingestion.py` 及同目录 S1 解析、分块、持久化、API 等测试；现有文件不代表表中每项真实门禁均已完成。

| 测试ID | 先验证的场景与预期失败 | 最小实现后的验收 |
|---|---|---|
| TC-S1-01 | 给定固定 manifest，导入两次；若来源/可检索构建重复则失败 | 保留来源、hash、版本与类型，重复导入复用相同构建 |
| TC-S1-02 | 给定 Markdown/HTML 含标题、表格、代码，若结构或代码换行丢失则失败 | 输出标题路径、结构块、代码与稳定来源位置 |
| TC-S1-03 | 给定真实文本/扫描/多栏 PDF，若丢页、阅读顺序或OCR来源不可核对则失败 | 执行真正 Docling/OCR；每页有结果或明确失败；能回到原页 |
| TC-S1-04 | 给定含配置表、超长代码及emoji的资料，若切块丢表头/代码边界/定位错位则失败 | 分块能还原关键字段关系，Unicode定位准确，保留配置与计数方式 |
| TC-S1-05 | 给定空、加密、损坏、超限文件及解析超时，若静默成功或覆盖旧版本则失败 | 错误码/失败页/partial明确，失败可重试，不启用残缺索引 |
| TC-S1-06 | 用户B访问用户A原文件、artifact、chunk或导入任务，若可读取则失败 | 各对象验归属；非法公开URL与越界重定向拒绝 |

S1用例分为轻量适配契约测试和真实解析器集成测试；fake结构不能代替真正OCR验收。为20页样本保存页级预期，公开样本与自建扫描变体分别统计，不能只拿简单PDF证明复杂版面全部成功。

### S2：向量化、检索与引用

现有测试入口：`tests/support_agent/test_s2_retrieval.py`；真实供应商和检索质量另外验收。

| 测试ID | 先验证的场景与预期失败 | 最小实现后的验收 |
|---|---|---|
| TC-S2-01 | embedding返回乱序/缺向量/错误维度/NaN及429，若错配或静默写入则失败 | 按输入映射并严格校验；有限重试、错误和unknown用量可见 |
| TC-S2-02 | 索引一半失败或相同任务重复投递，若半成品可检索/产生重复项则失败 | 完整构建后原子切换；失败保留旧active；重复投递幂等 |
| TC-S2-03 | 同源更新、重解析、换embedding profile和软删除，若旧向量混查/引用失效则失败 | 保存不可变版本；索引空间隔离；删除排除新召回，历史仍可复核 |
| TC-S2-04 | 固定中文和错误码问题及预期片段，若分词丢标识符、RRF合并错误或解析后全文索引不可用则失败 | 解析后先达到 `keyword_ready`；三方案可重复，排序/分数/profile可记录；真实PG执行 |
| TC-S2-05 | 构造跨用户、错误组件版本和已删来源，若进入候选则失败 | 过滤在召回层生效，父上下文同artifact，不扩大合法引用 |
| TC-S2-06 | 引用不存在、错版本、原文不符或位置越界，若成为已核验证据则失败 | 程序拒绝无效引用；OCR证据打开原页；正确引用可导出 |

额外真实验收：实际调用选定embedding和reranker，记录模型、维度、响应、用量和召回结果；缺key标待验，不由模拟HTTP替代。初始参数不是最优声明，质量指标留到冻结后计算。

### S3：隔离故障环境与只读 MCP

现有测试入口：`tests/support_agent/test_s3_diagnostic_mcp.py`、`tests/support_agent/test_s3_supportlab.py`；B03 正式 worker 集成另见 `tests/support_agent/test_s4_worker_integration.py`。真实环境探针和模型质量仍需单独验收。

| 测试ID | 先验证的场景与预期失败 | 最小实现后的验收 |
|---|---|---|
| TC-S3-01 | F00提交任务；若无法完成或诊断数据取自Agent自身则失败 | 独立任务服务正常执行，PG/Redis/日志路径与Agent隔离 |
| TC-S3-02 | MCP客户端真实握手/发现/调用；若只调用本地函数或schema不匹配则失败 | 六个只读工具可经协议调用，返回环境、时间和结构化状态 |
| TC-S3-03 | 非本人环境、任意URL/SQL、越界时间窗和日志超限，若执行则失败 | 双侧作用域验证、白名单和输出截断；凭据/敏感字段脱敏 |
| TC-S3-04 | 工具超时、MCP断连与一次重连后仍失败，若无限重试/假健康则失败 | 返回结构化失败，重试计入预算，其他能力可继续 |
| TC-S3-05 | 依次注入F01–F04并reset，若Agent基础设施受影响或无法复位则失败 | 每次有setup/verify/reset证据，F00在复位后通过 |
| TC-S3-06 | 检查Agent可读资料/工具结果，若暴露fault_id/oracle/脚本答案则失败 | 标准答案只在控制端；工具仅返回真实观察 |

协议契约可用fake覆盖错误分支，另有真实MCP进程/容器测试。领域MCP就是首版正式工具，不再沿用“必须官方GitHub MCP才算完成”的旧方向约束。

### S4：多轮对话与 ReAct

现有测试入口：`tests/support_agent/test_s4_react_agent.py`、`tests/support_agent/test_s4_graph.py` 与 `tests/support_agent/test_s4_graph_persistence.py`。B02已接通正式图/PG重放，B03正式MCP协议和观察反馈已验；真实模型、真实环境探针和完整心跳恢复仍另验。

| 测试ID | 先验证的场景与预期失败 | 最小实现后的验收 |
|---|---|---|
| TC-S4-01 | 问题缺服务/环境/时间及普通文档问题，若乱选环境、强制全套追问或追问后不能再发消息则失败 | 需要诊断时追问并保存助手消息，结束本轮并释放活动限制；知识问题直接检索 |
| TC-S4-02 | 连续“它现在怎样”、切换环境、观察过期，若正式 worker 只加载当前 run 或跨环境串数据则失败 | 下一轮实际加载会话历史与显式上下文，动态状态重新查询，历史证据带日期 |
| TC-S4-03 | 相同初问搭配不同工具观察，若下一动作始终写死或未接收观察则失败 | 决策模型读入观察，允许不同有效路径，以必要证据和结束条件断言 |
| TC-S4-04 | 无效工具名、schema、越权动作、注入指令和预算耗尽，若越界执行则失败 | 程序限制工具与次数；校验修正有界；超时输出阶段成果 |
| TC-S4-05 | 重复client_message_id、同会话并发和不同会话，若重复run/串上下文则失败 | 同消息返回原run；同会话新并发409；不同会话隔离 |
| TC-S4-06 | 证据不足、冲突、工具不可用与无故障，若捏造根因/声称已修复则失败 | 输出事实、假设、缺口、建议及双类引用，不夸大确定性 |
| TC-S4-07 | 已保存条件后分别省略字段、更新、null清除、传空字符串/未知字段、重试同一消息，若丢条件/静默忽略/重复更新则失败 | 按架构 5.1–5.2 合并；非空补丁校验 revision；条件、消息和 run 原子接受 |
| TC-S4-08 | A环境切B、同环境换服务、清除/重复设置环境、模型指定其他环境，若旧作用域残留或工具越权则失败 | 环境变化清服务/版本/时间；服务变化清版本；显式重设合法值可保留；程序再次检查授权与快照 |
| TC-S4-09 | 完整请求长度恰好12000/超1、必要输入超限、长工具/13条消息/多轮循环及计数资源损坏，若超预算或暗截问题则失败 | 每次模型请求受总预算约束；保留问题和确认条件；提取摘要有来源；无资源/无法容纳时不调用模型 |
| TC-S4-10 | 旧库增量迁移、条件更新后恢复旧run、并发/回滚/权限撤销，若丢旧数据、读取新条件/未来轮次或产生半更新则失败 | 新字段兼容旧数据；每run绑定条件与消息边界；过期版本409；回滚无写入；撤权后拒绝工具调用 |

真实模型门禁：至少完成一例文档问答、一个三轮澄清/追问会话、F00和F01–F04各一次真实诊断。按必要证据与结论评审，不要求唯一工具顺序。离线确定性假模型用于动作分支验证，不能作为这项门禁结果。

TC-S4-07–10 是 2.2 新增的四组测试设计。`tests/support_agent/test_s4_context.py` 已包含 43 项迁移、schema、API/PG、并发、权限与正式 worker 契约；`tests/support_agent/test_s4_context_budget.py` 已有 21 项 decide 总预算与摘要测试。B9 条件界面新增 19 项组件用例，并通过独立浏览器四轮确认、修改、清除和刷新验证。B03已验工具调用前作用域绑定；compose 预算、完整执行恢复及真实模型仍待完成，详细顺序见第 7.2–7.5 节。

### S5：真实流式、可靠执行与工作台

现有测试入口：`tests/support_agent/test_s5_runtime.py`、`test_s5_streaming.py`、`test_s5_stream_runtime.py`、`test_s5_reports.py`；前端为 `web/tests/support-stream.test.ts` 与 `web/tests/support-workbench.test.tsx`。后续按缺口新增用例，不由已有测试数量推断完整覆盖。

| 测试ID | 先验证的场景与预期失败 | 最小实现后的验收 |
|---|---|---|
| TC-S5-01 | 供应商多段delta、拆分UTF-8和多行SSE，若前端等完整答案后假流式则失败 | 消费真实增量；正确分帧，分别记录首token及首可见片段时间 |
| TC-S5-02 | 持久化失败、最终flush和引用校验修订，若展示未保存内容/丢尾段则失败 | delta与草稿同事务；最终正文替换草稿；失败显示partial |
| TC-S5-03 | 断网、刷新、重复事件、snapshot/SSE竞态，正文结束后断线且运行终态尚未送达，若遗漏事件或保留活动状态则失败 | 按run+seq续传去重；快照游标一致；消息结束后仍消费运行终态；服务端排空同一读取批次的终态事件再关闭 |
| TC-S5-04 | 消息事务与投递之间崩溃、重复投递、调用后checkpoint前崩溃，若丢任务/重复发布则失败 | outbox重投、逻辑调用复用；只读调用可能重做但最终结果幂等 |
| TC-S5-05 | worker被终止、租约到期旧worker返回、恢复预算耗尽，若旧执行覆盖/无限恢复则失败 | 心跳与fencing有效，恢复次数/累计预算受限，已完成步骤可复用 |
| TC-S5-06 | 取消中远程调用返回、模型流中断后重试，若继续执行或跨attempt拼答案则失败 | 拒绝取消后的写入；partial保留；新尝试独立关联 |
| TC-S5-07 | SSE/快照/报告/环境跨用户、401/404/409、恢复无新游标及会话切换，若越权、无限重连或旧回调覆盖新会话则失败 | 各入口验归属；401/404停止；409有界读新快照，失败提示重试；旧请求取消或拒绝应用，不把token放URL |
| TC-S5-08 | 浏览器完整闭环及390px，若无法定位PDF/导出、工具默认展开或正文被侧栏挤成窄列则失败 | 导入、预览、问答、追问、诊断、引用、断线恢复和导出可用；390px时正文及输入区可用宽度至少300px，主要发送/取消操作高度至少44px且在视口内，不能只断言无横向滚动 |

实际演练要区分Agent worker故障与演示worker故障。先用可控增量供应商做确定性恢复测试，再用真实模型验证端到端；恢复前后的已保存内容和最终状态必须能对账。

### S6：评测、部署与面试材料

现有测试入口：`tests/support_agent/test_s6_evaluation.py`、`tests/support_agent/test_s6_deployment.py`；候选题、人审与实际实验分别记录。

| 测试ID | 先验证的场景与预期失败 | 最小实现后的验收 |
|---|---|---|
| TC-S6-01 | 未人审、缺参考证据、同义家族跨集或未冻结，若能跑正式保留评测则失败 | 人审门禁、家族隔离、快照/config校验有效 |
| TC-S6-02 | 失败/无答案题、缺用量与空人审标签，若被剔除或填满分/零成本则失败 | 正确分母、N/A/unknown，计算定义可核查 |
| TC-S6-03 | 不同模型/快照/故障起始状态混用，若仍生成可比结论则失败 | 比较前检查一致性并记录偏差；解析、检索、诊断结果独立 |
| TC-S6-04 | 干净演示目录部署、资料包导入与故障复位，若依赖旧私有资料/清旧卷则失败 | 按说明可复现，配置缺失明确，备份与回滚路径可演练 |

## 4. 需求—测试—阶段映射

| 需求 | 主要测试 | 阶段 |
|---|---|---|
| R01 示例包 | TC-S1-01、TC-S6-04 | S1、S6 |
| R02 解析 | TC-S1-02、TC-S1-03、TC-S1-05 | S1 |
| R03 预览与分块 | TC-S1-04、TC-S2-06、TC-S5-08 | S1、S2、S5 |
| R04 向量与版本 | TC-S2-01、TC-S2-02、TC-S2-03 | S2 |
| R05 混合检索 | TC-S2-04、TC-S2-05 | S2 |
| R06 多轮对话 | TC-S4-01、TC-S4-02、TC-S4-05、TC-S4-07、TC-S4-08、TC-S4-09、TC-S4-10 | S4 |
| R07 ReAct | TC-S4-03、TC-S4-04、TC-S4-06 | S4 |
| R08 MCP | TC-S3-02、TC-S3-03、TC-S3-04 | S3 |
| R09 流式 | TC-S5-01、TC-S5-02、TC-S5-06 | S5 |
| R10 恢复 | TC-S4-10、TC-S5-03、TC-S5-04、TC-S5-05、TC-S5-06 | S4、S5 |
| R11 证据结果 | TC-S2-06、TC-S4-06、TC-S5-02 | S2、S4、S5 |
| R12 故障环境 | TC-S3-01、TC-S3-05、TC-S3-06 | S3 |
| R13 工作台导出 | TC-S5-08 | S5 |
| R14 隔离与边界 | TC-S1-06、TC-S2-05、TC-S3-03、TC-S4-04、TC-S4-08、TC-S4-10、TC-S5-07 | 持续 |
| R15 观测与预算 | TC-S2-01、TC-S3-04、TC-S4-04、TC-S4-09、TC-S5-01、TC-S5-05、TC-S6-02 | 持续 |
| R16 实验交付 | TC-S6-01、TC-S6-02、TC-S6-03、TC-S6-04 | S6 |

## 5. 验收命令与结果存放

下表分别列出现有可执行测试和阶段真实门禁，命令存在不表示验收已经完成。S1 的解析、分块、tokenizer、持久化导入和示例包 API 已有实现；示例包入口为 `POST /api/v2/sample-pack/import`，不是尚不存在的导入 CLI。真实模型 smoke 入口尚待实现，不能使用旧研究 demo 的命令替代。

命令在 research-agent 下运行，前端命令在 web 下运行。先按部署说明准备环境与 parsing 可选依赖，之后可使用 `uv run --no-sync`，避免默认同步移除解析依赖。测试只连独立 research_test；其 fixture 会重建该库的表，不能与独立浏览器验收夹具并发。真实故障命令只操作 supportlab。

| 阶段 | 现有确定性测试入口 | 另外需要的真实验收 |
|---|---|---|
| S1 | `uv run --no-sync pytest tests/support_agent -k s1` | 真实 PDF/OCR、页级核对；从工作台调用示例包导入 API |
| S2 | `uv run --no-sync pytest tests/support_agent/test_s2_retrieval.py` | 实际 embedding/rerank、冻结资料上的三种检索实验 |
| S3 | `uv run --no-sync pytest tests/support_agent/test_s3_diagnostic_mcp.py tests/support_agent/test_s3_supportlab.py` | 启动 `lab/compose.yaml`；真实 MCP 发现/调用；F00–F04 分别 setup/verify/reset，不能把 `verify --scenario all` 当成依次注入全部故障 |
| S4 | `uv run --no-sync pytest tests/support_agent/test_s4_react_agent.py` | 正式 worker 多轮、LangGraph checkpoint、模型驱动检索与 MCP，详见第 7.2 节 |
| B01-B 后端 | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s4_context.py tests/support_agent/test_s5_runtime.py -q --tb=short` | 真实 PG 迁移/事务及正式 worker 直接函数已用脚本 provider 验收；预算及 B9 界面见下两行，真实模型与 broker 派发待验 |
| B01-B7/B8 | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s4_context_budget.py -q --tb=short` | 固定本地资源：`uv run --no-sync python -X utf8 tests/live/support_context_budget_check.py --output artifacts/support-agent/S4/B01-B8-tokenizer-live.json`；真实模型与 compose 另验，不隐式联网下载资源 |
| B01-B9 | `npm test -- tests/support-workbench.test.tsx -t "直接对话"`（web 下） | 工作台已移除诊断条件表单。`scripts/verify_support_context_browser.cjs` 对应旧版表单验收。 |
| B02 | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s4_graph.py tests/support_agent/test_s4_graph_persistence.py -q --tb=short` | 已含真实PG/正式worker；实际退出演练加 `-k process_exit -s`。provider/工具/计数器为夹具；未验真实MCP/模型/broker派发 |
| B03 | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s3_diagnostic_mcp.py tests/support_agent/test_s3_supportlab.py tests/support_agent/test_s4_worker_integration.py -q --tb=short` | 真实HTTP MCP进程由测试启动并清理；仅隔离research_test。协议、断流、401、超时及真实MCP观察提交后进程退出恢复已验；模型/探针/计数器为夹具。追加 `-k formal -s` 输出分支和断流摘要；`-k process_exit -s` 输出组合恢复摘要 |
| B04-A | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_compose_budget.py tests/support_agent/test_s5_provider_stream.py tests/support_agent/test_s5_stream_runtime.py -q --tb=short` | 真实锁定SDK解析受控HTTP SSE、真实research_test保存边界已验；本地tokenizer4场景另见 `artifacts/support-agent/S5/B04-A-tokenizer-live.json`，未调用真实百炼；正式图集成后来由B04-B完成 |
| B04-B | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_graph_stream.py tests/support_agent/test_s5_evidence_catalog.py tests/support_agent/test_s4_graph_persistence.py tests/support_agent/test_s5_runtime.py tests/support_agent/test_s4_react_agent.py tests/support_agent/test_s5_reports.py -q --tb=short` | 81项目标回归通过；真实PG/图/运行器、文档和报告已验，供应商为显式脚本；HTTP/SSE组合与真实模型归B04-C |
| B04-C | `uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_worker_stream_http.py tests/support_agent/test_s5_stream_runtime.py tests/support_agent/test_s5_graph_stream.py tests/support_agent/test_s5_provider_stream.py -q --tb=short -s` | 首次51项目标通过后补1项正式状态失败回归；最终全量458项含全部52项目标。模型HTTP和MCP探针为夹具，真实百炼预检缺凭据 |
| S5 | `uv run --no-sync pytest tests/support_agent -k s5`；`npm test`；`npm run build` | 真实供应商增量、重连、进程恢复与浏览器核心闭环；已有合成传输证据见文末 |
| S6 | `uv run --no-sync pytest tests/support_agent/test_s6_evaluation.py tests/support_agent/test_s6_deployment.py` | 60 题人审/freeze、真实实验、干净部署、演示与简历 |
| 回归 | `uv run --no-sync pytest`；`uv run --no-sync ruff check src tests`；`npm test`；`npm run build` | 数据库迁移另在独立 research_test 上执行 upgrade/check，并记录连接目标，不在演示库上试运行破坏性测试 |

现有 CLI 可通过 `uv run --no-sync python -m techresearch.cli --help` 核对。`support-evaluate` 默认仅预检；正式 holdout 需要已人审题集、`--freeze` 和 `--actual`，调用模型还需显式 `--execute`、账户及真实配置。没有生成 freeze 时，不把一个示例路径写成可以直接完成评测的命令。

真实供应商验收使用显式命令和账户配置；缺凭据退出非零并记录blocked_configuration。离线suite不隐式消耗API额度。真实MCP/解析器/PG/Redis集成需清楚标注环境；缺环境不能标通过。

新的证据保存于artifacts/support-agent/Sn/，每个切片包含red输出、green输出、相关回归和acceptance.json。每条记录至少包含需求/测试ID、命令、日期、程序/配置版本、前置状态、预期失败、实际结果、供应商/工具类别、遗留问题、证据路径。不要只留下“全部通过”一句话。

新数据存于data/support-agent/，包含manifest、原始来源清单、解析样本、候选题、人审记录及freeze。现有data/evaluation的旧选型题集仅作为历史，不自动迁移为新领域gold。

## 6. 实验协议与人审

最终60题按问题家族分30开发/30保留；两边各含12道文档问答、12道故障诊断、6道不足/冲突/无答案。开发候选可以自动准备；真实审核者填写reviewer、reviewed_at、必答点和参考证据。运行候选探索与正式评测明确区分，程序不能自动替人签审核。

同文档的布局变体/扫描变体按family分组，20页解析样本目标10开发/10保留；同源变体不能跨集。正式实验前冻结资料hash、样本选择、解析器/模型/提示/工具schema、分块检索参数、程序版本及故障场景配置。保留集不用于继续调参；发现问题修正规格后重新冻结，保留先前结果。

问答family按参考证据与问题语义归组；诊断family按独立的症状、配置与观察包归组。同一观察包的改写/换时间戳不能跨集，故障大类可包含多个独立family。若当前仅有四个演示故障，题目数量不足以形成独立保留集时先补充真实可复现变体，不能复制措辞凑数。

| 实验 | 比较方案 | 一致条件与指标 |
|---|---|---|
| 解析 | pypdf基础与Docling主流水线；MinerU可选 | 相同公开/自建页，分别报告文字、顺序、表格字段、定位与耗时；不把无OCR基线当公平OCR模型排名 |
| 检索 | vector、hybrid、hybrid_rerank | 相同模型/profile/资料/问题；Recall@10、MRR、必答点和引用支持；无可检索证据题记N/A |
| 诊断 | 固定检查流程与ReAct；去RAG为可选消融 | 相同模型、工具权限、预算和场景起点；必要证据、根因类别、误报、建议、完成率、耗时/token |

诊断可重复对照使用固定观察回放包并明确标记离线实验，两方案可访问相同工具信息；另做真实MCP和故障环境验收，不能混报。模型自动评分为辅助；程序检查引用存在与位置，人核对语义支持。失败任务留在分母，供应商未给用量标unknown。简历中的提升、时延和成功率仅引用真实报告，未提升也如实解释。

指标计算口径在实验前固定：

| 指标 | 计算与边界 |
|---|---|
| Recall@10 | 每题前 10 个去重结果命中的 gold chunk 数 / 该题 gold chunk 总数，再对有 gold 的题取宏平均；无可检索答案题单列，检索失败记 0 |
| MRR | 有 gold 的每题取第一个相关结果排名的倒数；无命中或检索失败记 0，再求平均；同时记录检索截断深度 |
| 必答点覆盖率 | 人审支持的已覆盖必答点 / 预先标注的必答点；缺证据题的必答点可以是“说明不足”；可回答但失败的题记 0 |
| 引用支持率 | 人审确认引用足以支持对应陈述的陈述—引用对 / 所有待评引用对；程序位置合法不等于语义支持；没有引用时报 N/A，并另报应引用而未引用的陈述数 |
| 任务完成率 | 满足事先定义完成条件的任务数 / 全部已发起评测任务数；失败、超时、取消均保留，证据不足时正确说明缺口也可满足对应题的完成条件 |
| 耗时与成本 | 记录首 token、首持久化可见片段、总时长的原始值与分位数及样本数；成功/失败分开报告；实际 token/价格缺失记 unknown，不填零 |

本轮不预填质量提升或成功率；性能与质量目标在开发集建立基线后、运行保留集之前冻结，不能看完保留集结果再改通过标准。

## 7. 当前状态与完成门禁

### 7.1 最新检查与历史记录

2026-11-24最新：L3c2当前代码完整后端2262 passed/11平台skip/239.79秒、5既有Alembic提示，相关479 passed/10平台skip/28.35秒及Ruff通过。真实prepare CLI与固定Docker只读投影通过；新绑定/挂载guard仍为合成Docker事实的确定性验收。L3b真实故障与L3c1 Linux文件事实保持。F04/v2及真实新绑定、正式质量、人审和最终部署待验；见第7.14–7.16节。以下命令/S0–S6表为历史时点，最新事实以上述切片及顶部为准。

| 检查 | 实际结果 | 解释 |
|---|---|---|
| `uv run --no-sync python -X utf8 -m pytest -q --tb=short` | 1159 passed | F1新增55项，最终全量209.29秒，5条同类既有Alembic提示；默认pytest隔离真实凭据，实际模型另走显式验收 |
| F1扫描及独立入口 | 292相关、53组合passed；最终CLI两项回归由1159覆盖 | 每例独立research_test schema、默认15秒入口、预算终态/重投意图、事务与取消收敛；不当真实broker故障验收 |
| E2b正式恢复与相关回归 | 259 passed | 含69项resume服务/API、证明领取、预算/取消、图/报告与当前attempt错误；官方PG saver和脚本worker续跑，不算真实模型或broker |
| E2a结构与相关回归 | 301 passed | 授权/真实旧链、此前恢复结构/调用账本、领取与retry；最后8项来源保护及唯一约束回归由1035项全量覆盖 |
| E1专项/相关回归 | 56、157 passed | retry新run、接受时条件/预算、并发与回滚、锁等待、响应丢失重放、正式worker独立回答；157项时点尚未追加最后1项响应丢失回归，由966项全量覆盖 |
| D3目标/相关回归 | 150、32、45、57分别通过 | 分别为初始图/worker、故障边界/缺配置、客户端、目录去重相关；完整最终状态由910项覆盖，日志保留各时点 |
| D3真实模型与正式worker | passed，最终run completed | 四类真实适配、6块真实索引、vector/hybrid/hybrid_rerank、实际HTTP MCP及5条引用报告通过；探针为脚本，语义/质量/浏览器/生产故障未验 |
| B05-D2b服务及相关回归 | 183 passed | 调用预占/完成、claim未知历史、租约/心跳/累计时间；D3正式预算集成仍待做 |
| B05-D2a结构及相关回归 | 207 passed | 含65项调用账本、旧链迁移、租约与累计时间；只验结构及兼容，不代表原子预占或正式调用已生效 |
| B05-D1目标及相关回归 | 210 passed；报告/快照37 passed | 210项属于补齐超时原因前的相关回归，37项和最终全量覆盖最后23项时间预算测试及原因导出；不以数量代替D2/D3仍待完成的调用保护 |
| `npm test` | B9最近42 passed，本轮未重跑 | 本轮未修改前端；19项条件UI及既有SSE/引用/资料/报告覆盖属于B9历史证据 |
| `tests/live/support_context_budget_check.py --output …` | B7/B8历史5场景passed，本轮未重跑 | 使用真实固定本地 Qwen tokenizer；混合中英文/emoji、历史及6条观察的完整请求最大11848 sizing tokens，非计费 token；未调用模型 |
| `npm run build` | B9最近passed，本轮未重跑 | B9移动CSS修复后构建；已有包体积提示；本轮后端图变更不重新构建前端 |
| B9 独立浏览器 | 历史passed，本轮未重跑 | 产品API/PG/正式worker四轮，8条持久化消息；390px字段358×44，无横向溢出；脚本provider，非真实模型 |
| `uv run ruff check src tests` | passed | Python 静态检查通过 |
| `support-deployment-check` | 历史 `status=ready`，本轮未重跑 | 完整部署及本轮新迁移的演示库应用仍待验 |
| `support-evaluate --split dev` | 历史按预期拒绝，本轮未重跑 | 候选题尚未人工审核；这是门禁结果，不是质量实验 |

确认条件后端的红绿及边界保留于 [acceptance-B01-B-backend.json](../artifacts/support-agent/S4/acceptance-B01-B-backend.json)；B7/B8历史预算/摘要证据见 [acceptance-B01-B7-B8.json](../artifacts/support-agent/S4/acceptance-B01-B7-B8.json)。B01-A 浏览器多轮与手机宽度仍见 `artifacts/support-agent/S4/acceptance-B01-A.json`；B9界面及浏览器证据见 [acceptance-B01-B9.json](../artifacts/support-agent/S4/acceptance-B01-B9.json)。此前 HTTP 断流/报告独立证据仍见 `artifacts/support-agent/S5/acceptance-terminal-tail.json`。两次浏览器内容及本轮 provider 均明确标记为测试夹具。真实模型、向量/重排质量、完整心跳/累计预算恢复、浏览器 409、人审与正式实验仍待验；B02 的跨 attempt 图状态接续已有下述证据。

| 阶段 | 离线/确定性 | 真实基础设施与工具 | 真实模型 | 浏览器/人工 | 总状态 |
|---|---|---|---|---|---|
| S0 | 2.0/2.1/2.2 保留历史记录；2.3 同步40项测试设计、预算边界与真实实施状态，文档检查独立留证 | 不适用 | 不适用 | 不适用 | 三份规格基线完成；设计数不充当运行测试数 |
| S1 | 111项新测试通过，含 A–D 切片 | 20页原生 + 1页扫描真实解析；15条官方来源 HTTP 200；research_test 迁移通过 | embedding 已在 S2 离线切片实现；真实模型待验 | 自建 fixture 可视检查；未做人审 gold | A–D 切片完成，示例资料包已导入；keyword 检索闭环已可用，向量检索待完成 |
| S2 | 5项离线检索契约通过，含错误维度/NaN不发布、索引原子写入、过滤与引用 | Alembic e9a2b3c4d5f6 已在 research_test upgrade/check 通过；D3已用真实百炼完成单资料索引和三方案检索入口 | embedding/rerank与三方案真实smoke通过，正式检索指标未验 | 未做浏览器/人工引用支持审查 | embedding/profile 与离线检索已实现最小切片，完整 S2 待真实模型与质量评测 |
| S3 | 初始13项与B03新增19项S3协议/凭据用例通过；正式绑定另有45项 | 历史独立supportlab六服务、F01和MCP证据保留；B03独立真实HTTP进程已验，探针是夹具，新凭据配置未部署至演示容器 | D3真实模型驱动HTTP MCP脚本探针已验，真实环境质量待验 | 完整故障逐项人工诊断仍待验 | 协议和正式运行绑定已接通；真实环境探针/模型及新版supportlab部署待验 |
| S4 | B01条件/预算/界面及B02图相关35项通过；正式worker使用PG checkpoint、接受时快照与合法历史；B04-B已增加正式compose与引用校验 | B03正式worker MCP协议/作用域和真实HTTP断流/超时已验，模型/探针为夹具；新迁移仅在research_test验证；实际测试进程退出后正式worker接续完成；B9本地tokenizer证据保留 | D3真实模型正式worker/检索/MCP/引用组合通过；质量未验 | B9浏览器四轮为历史记录，本轮未重跑 | B04-B图/PG增量及引用切片已验；完整心跳恢复与真实诊断仍待完成 |
| S5 | 事件、SSE、运行器、outbox、流式与报告导出契约通过；前端42项Vitest通过，条件界面及移动修复后构建通过 | PostgreSQL 顺序日志、run outbox、Celery 派发、attempt fencing、持久化 delta、资料证据预览、keyword 检索、报告版本和原始 PDF 预览切片已通过；真实 Redis/worker/beat 重启后的缺凭据失败状态已验；独立测试服务真实 HTTP 断流后从 seq=4 补到终态 seq=6 已验 | 真实百炼流到PG与报告已验；真实浏览器流未验 | 认证、资料预览、keyword 检索、引用抽屉、示例包、失败恢复与导出已验；合成回复的断流续传、多轮刷新和390px操作已验；自动409恢复仅组件通过；真实模型流、完整心跳/累计预算恢复、向量/混合质量等仍待验 | 可靠运行与工作台持续实施；S5整体未完成 |
| S6 | 14项 SupportAgent 评测/部署契约测试通过；60题候选 JSONL、`support-evaluate` 预检/显式执行入口、比较条件和干净目录检查可运行 | Compose 配置校验通过；完整干净环境演练未完成 | 正式实验未运行；模型已配置并通过D3组合，仍需冻结/人审 | 60题候选未人审，视频未录 | 评测与部署门禁切片完成，S6 整体未完成 |

上表保留历史局部测试结果；对当前正式执行路径的缺口，以架构第 1.1 节与下表为准。已有组件通过，不推导为该能力在产品中完整可用。

旧版35项后端/3项前端等结果仅是历史基线，详见[旧验收记录](archive/techresearch-v1-before-support-agent/docs/ACCEPTANCE.md)。不得复制到本表冒充新项目已验收。

B02证据见 [acceptance-B02.json](../artifacts/support-agent/S4/acceptance-B02.json)，B02时点规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B02.json`。真实迁移链与ORM无差异；实际测试进程退出79后正式worker attempt 2完成，工具一次、观察一条。B9的282项后端/42项前端只属于此前验收时点。

S0 初版文档检查见 [spec-validation.json](../artifacts/support-agent/S0/spec-validation.json)，其 36 项是当时的设计。2.2 的40项设计检查见 [spec-validation-2.2.json](../artifacts/support-agent/S0/spec-validation-2.2.json)，是历史记录；2.3初次文档检查保留于 `artifacts/support-agent/S0/spec-validation-2.3.json`；B9后检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B9.json`，B9当时的源码/规格hash、282项后端及42项前端回归见B9验收记录；B02/B03时点hash均保留；B04-A/B时点hash保留，当前hash见B04-C记录及 `artifacts/support-agent/S0/spec-validation-2.3-after-B04-C.json`。

阶段完成须同时满足：对应需求用例有效、实际红绿与回归证据、必要真实工具/模型验收、用户可观察流程以及遗留问题记录。配置缺失允许推进不依赖它的工作，依赖该配置的门禁保留待验状态。

### 7.2 从现有代码继续开发的顺序

下表保留从2.3基线推进的切片设计；B01–B06的实际证据按后续各节记录。当前B06已完成组件与原生HTTP恢复验收，下一为B07当前资料/评测链路与真实交付；不能把D3模型组合或B06传输结果当正式质量指标。每个切片仍执行第1节的先红后绿流程。

| 顺序 / 阶段 | 先写并运行的测试 | 最小交付及完成标准 |
|---|---|---|
| B01 / S4：持久化多轮 | 扩展 `test_s5_runtime.py` 与 `test_s4_react_agent.py`，按 TC-S4-01/02/05 验证追问入库、下一轮可提交、历史真正进入下一次决策；测用户及环境隔离 | 正式 worker 从会话加载历史和已确认条件；三轮澄清/追问可贯通；不是仅给引擎手传 messages |
| B02 / S4–S5：LangGraph | `tests/support_agent/test_s4_graph.py` 与 `tests/support_agent/test_s4_graph_persistence.py` 新增35项，覆盖TC-S4-03/04、TC-S5-04/05 | 正式显式图、PG checkpoint、操作重放与fencing已验；实际测试进程退出79后正式worker attempt 2完成；完整心跳与真实模型仍单列待验 |
| B03 / S3–S4：worker 接 MCP | 扩展 `test_s3_diagnostic_mcp.py`，新增 `tests/support_agent/test_s4_worker_integration.py`，按 TC-S3-02/03/04、TC-S4-03 验证正式构造路径、授权、真实握手与观察反馈 | 已移除空工具注入；逐次授权和真实HTTP协议/断流/超时已验；未配置连接时没有诊断工具；模型/探针为夹具，整体质量仍待验 |
| B04 / S5：最终回答真实流式 | 扩展 `test_s5_stream_runtime.py` 及 worker 集成测试，按 TC-S5-01/02/06 验证结束前已有 delta、最后 flush、写库失败、中断、取消与引用校验 | compose 节点直接消费供应商增量并接通持久化 SSE；不把完整答案拆字发送 |
| B05 / S5：执行恢复 | 扩展 `test_s5_runtime.py`，按 TC-S5-04/05/06 验证长调用续租、worker 被终止、逻辑步骤复用、累计预算和 attempt 隔离 | 正式图、工具、模型路径共同受租约和预算约束；partial/恢复行为可对账，不跨尝试拼接正文 |
| B06 / S5：浏览器恢复边界 | 扩展 `web/tests/support-stream.test.ts` 与 `support-workbench.test.tsx`，按 TC-S5-03/07/08 先验证 404 停止、409 无有效新游标、旧会话迟到回调及追问结束；再做真实 HTTP 演练 | 无无限重连、无旧消息覆盖；409 恢复前不手动刷新；合成传输验收与真实模型验收分别记录 |
| B07 / S2、S4–S6：真实交付 | 配置后先核对真实供应商与 MCP 测试前置条件；完成三轮会话、F00–F04、真实增量、检索实验和完整部署验收 | 人审 60 题、freeze 后运行正式比较，产出真实结果、五分钟演示和据实简历；缺凭据或人审时保持待验 |

B01 → B02 → B03 → B04 → B05 是主集成依赖；B06 的确定性用例可以在等待外部配置时推进。真实 embedding/rerank 的验证不必等所有 UI 工作完成；B07 的正式端到端结论必须等相关依赖验收完成。发现实现与规格冲突时，先更新三份文档及测试设计，再写代码。

B01-A 本轮先行用例：在 `test_s5_runtime.py` 验证追问与回答落入助手消息、追问后新 run/重复提交、结束后迟到事件拒绝、三轮历史、真实 worker 构造路径、最近 12 条边界、过去 run 不读取未来轮次、跨用户/会话拒绝及发布事务回滚；在 S4 引擎测试中验证新轮观察隔离；SSE 的 awaiting_input 排空与工作台结束订阅单独覆盖。这是B01-A当时的范围；条件后端、预算与B9界面后来已完成各自切片，真实模型门禁仍待验，不能据局部测试关闭完整B01。

B01-A 基础消息、B01-B条件/预算和B9界面/浏览器已留证。真实模型多轮及诊断仍未验，不关闭完整R06；B02图状态/PG重放、B03协议及正式路径、B04-A回答预算/适配器/独立保存边界已验。B04-B正式图与B04-C实际HTTP/SSE组合已通过测试，下一步B05先写完整执行恢复测试；在相关配置就绪后另验真实模型诊断和浏览器。

### 7.3 B01-B 条件、decide预算与界面已验，真实模型待验

契约来源：PRD第5.5节、架构第5.1–5.3节；映射TC-S4-07–10。B1–B5、B7/B8及B9界面已有证据；B6的保存/worker入场授权与B03的调用前绑定均已验；compose预算已由B04-A/B验证，真实模型仍待验。

| 顺序 | 先写的 Given / When / Then | 测试入口及最小交付 |
|---|---|---|
| B01-B1：迁移兼容 | Given 已有会话/消息/报告；When 对独立测试库执行增量迁移；Then 旧数据不变、旧条件为空/版本0，新字段可持久化 | `test_s4_context.py` 已验真实旧链迁移；不能用 drop/recreate 证明兼容 |
| B01-B2：条件合并 | Given 已确认环境/服务/时间；When 分别省略、覆盖、null、空白、非法字段；Then 精确匹配架构 5.1，非法输入无写入 | 同一文件已验 API schema、合并和保存；正文不变也核对条件 |
| B01-B3：作用域 | Given A环境的服务/版本/时间；When 改B、保持A、清环境、同环境换服务；Then 仅按规则清理，显式新值验证最终归属 | 同一文件已验最终状态；引擎测试另覆盖新轮观察隔离 |
| B01-B4：原子性与冲突 | Given 同一客户端键/不同请求、活动run、并发标签页和事务发布失败；Then 原请求幂等、冲突409、过期revision拒绝，条件/消息/run/outbox不半提交 | `test_s5_runtime.py` 与上下文文件已有真实 PG 事务/冲突测试 |
| B01-B5：运行快照 | Given run A接受后改会话条件；When 执行/恢复A；Then 仍读取A快照且无未来消息；撤权后不能继续调用工具 | 扩展运行器及引擎测试；正式 worker 从 run 加载，不能在测试中手传条件掩盖集成缺口 |
| B01-B6：权限边界 | Given 本人/他人环境，或文档/模型要求改目标和上限；When 保存/调用；Then 越权不可读、未确认条件不写入、工具参数不能突破授权 | 上下文文件已验保存及 worker 入场授权；真实 MCP 调用前绑定已在 B03 验收 |
| B01-B7：总预算 | Given 含system/tool schema/当前问题/历史/证据的完整请求；When 恰好12000、超1、12/13条、循环观察增长；Then 每次请求不超限、当前问题不重复/不裁剪 | `test_s4_context_budget.py` 已覆盖 decide；真实本地 tokenizer 5场景另验；compose 待 B04 |
| B01-B8：摘要与失败 | Given 长中英文/emoji/日志和跨环境历史；When 压缩或必要输入超限/计数资源损坏；Then 摘要有出处、不伪造确认/引用，失败前没有provider调用 | 同一预算文件共21项通过；context.built 先提交，观察保留受限原始记录；worker 资源失败码和来源编码可核对 |
| B01-B9：工作台和正式路径 | Given 已确认条件并完成追问；When 刷新、修改/清除、发送三轮；Then UI与快照一致、正式worker请求真正使用run条件和长度预算 | 新增19项组件用例，先红后实现；独立API/PG/正式worker/浏览器完成四轮；真实模型与broker另验 |

B01-B7/B8目标命令已执行82项通过，B9新增19项后前端全量42项通过。以下命令用于已有后端切片回归；B02图状态/重放及B04-A独立回答预算已验，B04-B已完成正式compose接图，真实模型仍另验：

```powershell
uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s4_context.py tests/support_agent/test_s4_context_budget.py tests/support_agent/test_s5_runtime.py tests/support_agent/test_s4_react_agent.py -q --tb=short
```

B01-B 完成必须有各子项业务红/绿与相关回归、research_test 增量迁移、真实本地 tokenizer、正式 worker 条件传递和浏览器确认/清除/刷新证据。真实 qwen-plus 多轮效果仍单独待验；缺凭据不阻止其他子项推进。不能仅凭这张用例表或单次全量测试通过关闭 B01-B。

环境权限的测试 fixture 使用服务端 SUPPORT_ENVIRONMENTS 登记目录；同时验证空目录拒绝诊断、重复登记被配置校验拒绝、列表不泄露其他用户的环境。目录只有授权元数据，不能作为真实 MCP 已接通的证据。

B01-B7/B8 进一步先测：适配器实际追加的 JSON schema 也计入预算；当前问题只发送一次；多次工具循环每次重新计数；旧消息摘要可回到真实消息/环境/时间与区间；context.built 先落库再允许 provider 调用；原始有界观察落库而压缩不改变原记录。纯计数/压缩分支显式注入测试计数器；固定本地 Qwen tokenizer 另做离线真实资源验收。正式 worker 不再只把最近 12 条读出来后假称已总结更早历史。

边界补验先覆盖空历史及包含当前条的12/13条窗口；被总预算移出最近窗口的消息也可按真实ID提取摘要，无ID不伪造。观察摘录标注日志字符串/规范JSON编码并能按区间还原；正式worker在缺失/损坏tokenizer时保存可识别的失败码且不调用模型。补验同样先记录实际业务断言失败，再实现缺失行为。

B01-B9 先行测试细化（TC-S4-07/08/10、TC-S5-08）：在现有工作台测试中先验证已保存/待发送分离、只改一字段、环境依赖清理、显式全部清除、时间窗缺边界/相等/超1小时、活动run禁止提交、422保留正文、网络失败按原键重试、409刷新后重新确认、空环境目录仍可文档问答、取消编辑，以及旧run条件和跨会话迟到快照隔离。再实现内联编辑器与消息原子提交，最后用独立research_test/产品API/正式worker/真实浏览器验证确认、修改、清除、刷新、三轮和390px布局；provider明确为测试夹具，真实模型另验。普通pytest与该浏览器夹具不得并行。

### 7.4 B02 先行测试与实施顺序

本切片对应 PRD 5.6、架构 5.4–5.5。B02-A/B/C 已通过35项图用例及317项全量后端；正式worker使用PG checkpoint，实际进程退出/重放已留证。完整TC-S5-04/05还要求B05的心跳、累计预算和自动恢复；真实模型仍待验。

| 小功能 | 实现前写下的 Given / When / Then | 入口和门禁 |
|---|---|---|
| B02-A 显式图 | 给定同一问题和不同观察；在观察保存节点后暂停；恢复后下一模型请求收到该观察；clarify/finish、非法工具、取消和上限正确分支，另一个任务没有旧观察 | `tests/support_agent/test_s4_graph.py` 已有14项；先记录缺失接口，再建立最小可调用契约取得实际节点/恢复断言失败；实现后回归既有 ReAct/预算/运行器 |
| B02-B 持久化重放 | 真实 PG 已保存观察但 checkpoint 尚未提交；关闭连接重建运行；Then 复用观察/事件且不重复外部逻辑调用；未保存请求允许重做 | `tests/support_agent/test_s4_graph_persistence.py` 已有21项，先红后加入operation和官方PG saver；不能用内存 checkpoint 替代 |
| B02-C fencing 与正式路径 | 新 attempt 已接手或用户取消；旧节点/旧 saver 返回；Then 观察、pending writes、checkpoint 及恢复指针均拒绝；跨用户/run/thread 和输入指纹冲突明确失败 | 持锁到持久化提交，失败回滚；正式 worker 使用图和 PG checkpoint；真实 MCP、compose 流式与完整心跳仍分别归 B03–B05 |

每个小功能独立保留实际红绿。仅有图节点名称、内存恢复、旧研究图测试或未运行的故障脚本，均不能关闭 B02。对测试接口/夹具问题单独分类，不当作业务缺陷。

### 7.5 B03 先行测试顺序（切片已验，真实模型/探针待验）

对应 PRD 5.7、架构 6.1，保持现有40组需求测试设计编号。

| 切片 | Given / When / Then 与先行测试 | 验收边界 |
|---|---|---|
| B03-A 协议与凭据 | 对真实/模拟 MCP 的结构化结果、JSON文本、坏结果、缺工具/错参数schema、额外写工具以及错误/超时先写断言；独立MCP凭据不能调用控制端，控制凭据不能访问MCP | 扩展S3用例，先有效业务红再实现；真实协议不等于真实环境探针或模型质量 |
| B03-B 运行作用域 | 本人环境、他人环境、未确认服务/时间、越界参数、权限撤销、取消/旧attempt、一次重连与剩余1次工具预算；Then 网络前拒绝越权，每次尝试检查状态，失败观察有时间且无凭据 | 新增 `tests/support_agent/test_s4_worker_integration.py`，先测试最小可导入契约，再实现运行绑定和图计数 |
| B03-C 正式 worker | 正式任务函数接收已保存条件；不同MCP观察进入下一模型请求并允许不同动作；不配置环境的知识问答不连接；成功/失败均关闭连接，恢复观察不重复查询 | 实际HTTP MCP进程、真实PG/图/正式worker，provider明确为夹具；真实模型与broker派发仍单列待验 |

B03新增64项（S3协议/凭据19项、运行绑定与正式路径45项），全量后端381项通过。独立真实HTTP进程验证不同观察、401、真实chunked断流/一次重连及超时清理；SDK上下文在拥有它的节点任务内关闭。组合回归还验证真实MCP观察提交后正式worker子进程os._exit(78)，attempt 2复用原观察/事件完成，MCP握手与查询各一次；对应TC-S5-04/05的局部证据，完整B05门禁保持待验。模型、探针、计数器是测试夹具，不能记为真实模型或真实环境质量。证据、命令及hash见 [acceptance-B03.json](../artifacts/support-agent/S4/acceptance-B03.json)，本轮规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B03.json`。本轮未改前端、未重跑浏览器/构建，未升级演示容器/数据库。下一步B04先写compose总预算、供应商增量及持久化边界测试。

### 7.6 B04 先行测试顺序（A/B/C确定性切片已验，真实模型/浏览器待验）

契约来源：PRD 5.8、架构 5.3、7.3–7.3.1；映射 TC-S4-09、TC-S5-01/02/06/07，沿用40组测试设计编号。

| 小功能 | 先写的 Given / When / Then | 完成门禁 |
|---|---|---|
| B04-A1 compose预算 | 完整问题/确认条件/长历史/观察，纯文本回答请求长度恰好12000、超1与必要输入超限；Then 与适配器实际消息一致、无动作schema、来源区间可还原，不暗截问题 | 新增 `tests/support_agent/test_s5_compose_budget.py`，取得业务失败后共用构建算法；独立真实tokenizer与真实模型另验 |
| B04-A2 增量适配器 | 供应商SSE在结束前暂停、usage-only、空流、length、错误和取消；Then 结束前已消费首段、用量不进入正文、不拼接自动重试、流和审计均正确关闭 | 新增 `tests/support_agent/test_s5_provider_stream.py`，离线真实SDK/HTTP协议解析与显式夹具分别记录；缺真实凭据不算真实模型通过 |
| B04-A3 独立保存边界 | 第二次delta提交失败、终态事务失败、无正文、错误助手消息、长Unicode片段；Then 不补写未提交正文、消息与run终态共同回滚、消息归属在空流路径也验证、批次不超过64字符且同任务关闭流 | 扩展 `tests/support_agent/test_s5_stream_runtime.py`，先取得真实业务失败再实现；独立运行器通过仍不关闭正式图门禁 |
| B04-B 图与持久化 | finish进入compose_stream并先提交预算审计；最后flush、写库失败、中断、无效引用、取消/旧attempt；Then 只发布已保存正文，partial和证据状态可核对 | 先扩展流式及正式图测试再实现；兼容checkpoint版本并明确拒绝不兼容状态，不用旧完整答案冒充供应商增量 |
| B04-C 正式路径 | 正式worker/真实PG/MCP/HTTP与持久化SSE；模型流未结束时读取已保存片段，最终状态与消息一致 | 回归、真实HTTP、真实百炼、浏览器各自记录，未验收的门禁保持待验 |

A1/A2/A3 是前提切片，不能据其关闭 B04 或 R09。B04-A新增31项通过，目标79项与全量412项通过、Ruff通过；独立真实本地tokenizer4场景最大11830 sizing tokens。真实SDK仅连接受控HTTP transport，真实模型未验；未修改前端/正式worker/图，未迁移或部署。业务红绿、回归、命令及当前hash见 [acceptance-B04-A.json](../artifacts/support-agent/S5/acceptance-B04-A.json)，新规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B04-A.json`。B05 的心跳、累计时间/调用预算和跨attempt恢复仍单列实施；历史验收/hash不覆盖。

#### 7.6.1 B04-B 小功能顺序（切片已验，保留先行测试顺序）

先在 `tests/support_agent/test_s5_graph_stream.py` 验证正式PG/运行器图：结束前首片入库、追问不compose、finish旧answer不发布、审计先提交、无效/缺失/裁掉引用、供应商中断、写库失败与取消。再在 `tests/support_agent/test_s5_evidence_catalog.py` 验证真实导入资料的owner/version/quote/range/artifact hash，工具采样和目录预算。随后补PG checkpoint重放：已生成未checkpoint不重生成、半流新attempt独立消息、旧版本明确拒绝、迟到写入拒绝。先取得各小功能有效业务红，再实现相应最小功能与回归；旧脚本provider只在测试中补显式stream契约，不在产品增加规则回退。

补充边界先测：新attempt即使不走流式而转澄清，也不能覆盖旧草稿；同attempt已有非空草稿时拒绝接长；引用在刷新快照及导出后仍与最终核验一致；直接持久化图不传运行器回调时，证据复核事件也必须保存。证据复核每次实际执行，不能用旧的成功记录跳过新原文校验；相同结果事件幂等。

#### 7.6.2 B04-C 小功能顺序（确定性HTTP已验，保留先行顺序）

先新增 `tests/support_agent/test_s5_worker_stream_http.py`：真实TCP供应商、正式Bailian/SDK、正式worker、PG、实际HTTP MCP和产品API/SSE，验证结束前首片、断开后后台继续、Last-Event-ID重连排空、引用快照/导出，以及真实供应商HTTP中断的partial和单次请求。已有正确行为记组合回归，不伪造业务红。

再先测上游在首片后挂起时HTTP取消/新attempt接手，旧worker应在3秒内停止且关闭供应商、不写尾段；异常路径清理监视任务、数据库检查失败停止生成、外部CancelledError原样传播。观察到有效业务失败后才实现状态监视，并回归B04-A/B保存边界。真实百炼与浏览器仍各自验收；缺凭据不阻止确定性恢复测试。

### 7.7 B05 先行用例与小功能顺序

契约来源：PRD 5.11、架构 7.2/7.3.4 和第 8 节；映射 TC-S5-02/04/05/06/07。默认最多两个 attempt 指包含首次执行的总数，不是首次之后再恢复两次。继续使用 300 秒累计活动时间和首次启动后 900 秒墙钟两个上限，不以每次重置超时替代。

| 小功能 | 实现前的 Given / When / Then | 交付与入口 |
|---|---|---|
| B05-A：异常终态草稿 | Given 已提交正文、空草稿、已发布消息及其他用户数据；When 取消/失败/超时、重复/并发取消、旧 attempt 或事务失败；Then streaming 原子变 partial，先消息后 run 终态，正文不补写、引用不伪造、无越权和半提交 | 先新增 `tests/support_agent/test_s5_terminal_drafts.py`，再改 events；回归真实 HTTP worker/SSE、snapshot 和报告，已有正确行为只记回归 |
| B05-B：增量租约结构 | Given 真实旧表及数据；When 增量迁移；Then 旧记录/消息/报告保留，run_attempts、token/until、时间和预算字段有明确兼容初值 | 迁移兼容测试先于新 ORM/业务，不能靠 drop/recreate 验迁移 |
| B05-C：心跳与 fencing | Given 长模型/工具等待；When 多次续租、过期、撤权或新执行者接手；Then 15 秒心跳与 60 秒租约独立生效，业务/图/checkpoint/调用前均验 token/attempt/到期，旧执行者不能写 | 扩展运行器/checkpoint/MCP 测试；远程调用不持锁；心跳任务退出清理 |
| B05-D：跨恢复预算 | Given checkpoint 前崩溃、调用重连及已保存逻辑操作；When 接手或达到边界；Then 12 次决策、20 次实际工具尝试、300 秒活动及900秒墙钟不重置，重放已保存操作不重复收费，未保存尝试预占仍保留 | 实际尝试先登记；覆盖恰好上限/超一、并发预占、空余预算和进程退出窗口 |
| B05-E：恢复 API | Given 终态与剩余预算、撤权/跨用户及双击；When resume/retry；Then resume 仅允许 failed/partial/timed_out，沿用快照与预算；retry 新建 parent_run_id 且 client_request_id 幂等，活动会话互斥 | API/事务/并发测试先行，awaiting_input 仍走新消息；cancelled 不可 resume |
| B05-F：扫描与实际进程故障 | Given 已投递而 worker 被终止；When 15 秒过期扫描与重复派发；Then 仅有效执行者接续，达到尝试或预算上限保存明确终态，已提交观察可对账 | 实际 worker 子进程退出及 PG/Redis/broker 链路独立留证；脚本 provider 不当真实模型质量 |

B05-A 的补充边界：旧 attempt 有非空草稿，新 attempt 的空草稿被取消时，报告必须为空而非套用旧正文；先补可执行测试，看到报告正文错误的业务红再修报告选择逻辑。其他已正确行为记回归。

B05-A 已创建29项测试并完成目标及全量回归；复现命令：

```powershell
uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_terminal_drafts.py -q --tb=short
```

每个子项保存各自红、绿和回归日志到 `artifacts/support-agent/S5/`，再更新本节状态；B05-C1/C2/C3确定性门禁已验证，D–F仍待完成。A/B/C通过不能关闭B05或整体R10。真实模型、B06浏览器及B07人审/实验继续分别留门禁。

B05-A 实际记录：最初28项中17项因草稿仍为streaming/缺message.partial失败，11项原本正确记回归；实现后28项通过，相关93项回归通过。补充空替代草稿报告用例先取得1项业务红，再修报告选择最新助手消息而非最新非空消息，相关32项通过。初次全量486项为补充报告用例之前的记录；最终全量487项、88.68秒和Ruff通过，两个既有Alembic提示。实际TCP worker的取消/状态失败回归已核对新增partial事件；未调用真实百炼、未跑浏览器/前端构建、未改迁移或演示库。红绿、范围和hash见 [acceptance-B05-A.json](../artifacts/support-agent/S5/acceptance-B05-A.json)；规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-A.json`。

#### 7.7.1 B05-B 增量数据的先行测试

对应 PRD 5.11、架构 7.2.1 与 TC-S5-04/05/06/07。先新增 `tests/support_agent/test_s5_recovery_schema.py`：真实 d5 结构写入 queued/running/各终态、消息、事件、报告、outbox 与图操作，记录旧列，增量升级后逐项比较；旧预算必须 legacy_unknown 且无补造时间/attempt，新普通运行通过服务端默认值取得 tracked 和预算快照。同步检查生产 ORM 与迁移结构。

按两步先红后绿：B05-B1 先验证结构、旧数据保留与默认值，再实现最小迁移/ORM；B05-B2 在 ORM 新表与真实迁移两种结构中验证非法预算/时间/状态、半个租约、重复 attempt/token、重试键去重与 NULL/跨会话边界，观察实际约束缺失失败后实现数据库约束。初始缺字段导致后续测试无法继续时，不把它当作这些约束已经分别取得业务红；已有正确的主键/外键行为记回归。

追加完整迁移链/ORM的默认值比较与BigInteger超32位、超限事实保存边界：新对比先失败于旧 index_status/indexed_chunk_count 的 ORM server_default 缺失，再补与既有迁移一致的默认值。其余正确行为记回归，不将旧迁移改写成新设计。

```powershell
uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_recovery_schema.py -q --tb=short
```

升级只使用 research_test 的独立临时 schema/事务；所有旧记录比较与迁移/ORM一致性通过后再跑相关及全量回归。B05-B 不开启心跳、预算执行、恢复API或演示库迁移，后续正式路径由 B05-C–F 各自先测后实现。

B05-B 实际记录：B1先取得6项恢复字段业务红及2项回收索引业务红；补最小结构后40项中30项因非法数据未拒绝而失败、10项通过。再将各预算上下界和self-parent独立参数化，36项目标均取得有效业务红；这些与前次有重叠，不相加冒充新增用例数。补数据库约束后62项通过；追加元数据/默认值和BigInteger回归时1 failed/64 passed，定位旧ORM两处server_default遗漏，再修正默认值。最终新增65项，相关171项通过；全量552项、90.62秒、Ruff（含新迁移）通过。3条相同既有Alembic配置提示保留。旧15条记录/8种run状态保留，未做全局alembic升级、未部署演示库或容器；真实模型、浏览器、心跳/累计预算执行仍待验。记录与hash见 [acceptance-B05-B.json](../artifacts/support-agent/S5/acceptance-B05-B.json)，规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-B.json`。

#### 7.7.2 B05-C 的先行测试与依赖

PRD 5.11、架构7.2.2，对应TC-S5-04/05/06/07。C1先新增 `tests/support_agent/test_s5_leases.py`：验证首次领取真实token/start/审计、重复领取、updated_at不影响租约、精确到期、过期接手的新token/旧审计结算、两次上限、旧queued的严格初次接纳及未知历史失败；再验证续期owner/token/attempt/到期/状态、相同时刻不重复结算和保留首启时间。缺新方法时先留最小可调用契约，取得目标行为断言失败后实现。新结构的存在性不能代替续期或fencing的业务红。

C2先测事件/草稿/终态/journal/checkpoint/MCP全部拒绝错误或过期token，覆盖完整正文及pending writes的回滚，更新正式调用者显式传token；旧测试只将人为调旧updated_at改为明确合成过期租约，不能保留产品updated_at回退。C3再先测长模型/工具等待持续续租、撤权/租约失败停止、外部取消、心跳清理和实际HTTP worker组合。C1通过时仍注明C2/C3未完，正式部署等统一切换完成。

C2新增 `tests/support_agent/test_s5_lease_fencing.py`：各存储边界分别测缺/错/过期/旧attempt凭证，逐项比较拒绝前后的消息、事件、审计、操作和checkpoint；另外测全部run终态关闭审计、消息终态不提前关闭、queued/过期/未知历史取消、重复取消及插入失败回滚。接口缺少token参数时只先加可调用空契约，再取得实际业务断言失败。正式worker/流式/journal/MCP传递同一claim凭证，真实崩溃子进程从父测试显式接收捕获token，不能自行读当前token。

C2补充用例先验证新attempt指定旧草稿、同attempt重复发布已完成消息，以及unknown历史claim失败时已有审计的结束状态；拒绝前后的正文、引用、审计、游标和token必须一致或原子转为明确失败，不能只断言抛异常。

C2完整回归必须保留B04已提交compose结果、checkpoint前故障后原消息复用的验收。新增用例先测已提交completed/partial结果的合法复用，以及正文改写、错message_id、错attempt、未结束streaming结果、已发布消息的拒绝；不以放宽任意旧草稿发布或修改原恢复断言解决回归失败。

```powershell
uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_leases.py -q --tb=short
```

C1/C2/C3分别保存业务红、绿、相关回归；继续串行运行research_test suite，演示库不随切片升级。B05-D调用预占、累计预算上限阻断、B05-E恢复API、B05-F扫描与broker故障另验。

C1补充核对数据库锁后时钟、微秒用量向上取整、续期后的精确到期接手、旧token/缺token、审计不一致和失败事件插入时的事务回滚。若当前行为已正确，新增用例记回归覆盖；若发现缺陷，保留实际失败后再修。旧失联用例使用明确的测试专用过期租约夹具，保留run/attempt时间关系，不将平移时间的夹具当作真实等待或进程故障质量证据。

C1领取的先行结果见 [B05-C1-claim-red.txt](../artifacts/support-agent/S5/B05-C1-claim-red.txt)。最初40项用例中，先运行领取组28项得到25失败/3通过，当时其余12项续租用例未运行；实现领取后28项通过，再为续租取得独立业务红。领取组实际命令如下：

```powershell
uv run --no-sync python -X utf8 -m pytest tests/support_agent/test_s5_leases.py -k 'first_claim or old_business_timestamp or exact_expiry or takeover_retains or exhausted_attempt or concurrent_claims or started_history or virgin_legacy or legacy_queue or lease_duration' -q --tb=short
```

3项原正确行为是到期前1微秒不接手、时长0和-1拒绝。领取改为独立token、数据库锁后时钟和attempt审计后，28项通过。续租补空契约运行12项，11项因缺少延期/计时或未拒绝非法领取而失败，已有“不缩短”行为记回归；实现后最初40项全部通过。

再追加14项边界：数据库时间、微秒取整、续期后的到期、缺/空/非ASCII凭证、审计不一致及失败事件回滚。1项先失败于compare_digest不能比较非ASCII字符串，修为先明确拒绝；其余13项记回归。最终新增54项，相关187项通过；全量606项、92.43秒、Ruff通过，3条相同既有Alembic提示保留。旧8处updated_at失联夹具替换为合成租约平移，实际退出79/78及HTTP挂起/取消测试均保持原断言。

首次本机Docker引擎未运行，测试连接超时产生28项setup error，单独保存在B05-C1-environment-unavailable.txt，不计业务红。启动Docker Desktop及已有techresearch-postgres-1后才进行上述验证；Docker自行恢复既有restart策略的服务，无镜像重建、全局迁移或部署。未改前端/演示库结构，真实百炼/浏览器/人工评测未验。

完整命令、结果及hash见 [acceptance-B05-C1.json](../artifacts/support-agent/S5/acceptance-B05-C1.json)；规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-C1.json`。历史记录不覆盖。C2写入校验、C3独立心跳及B05-D–F保持待做；本切片不能关闭完整B05-C。

C2实际记录：先更新本节及PRD/架构，给token参数补可调用空契约；最初63项得到48业务失败/15原正确，再统一ORM/官方saver/journal/MCP/流式和正式worker调用者。旧测试显式领取并传捕获token；真实退出79子进程由父测试环境变量传token，不读当前数据库凭证。首轮341项相关回归通过后补9项终态边界，4失败/5原正确，再修旧草稿/已发布消息拒写及未知历史审计结束。

追加持久化非ASCII token和真实行锁等待时钟3项，首次有1个夹具唯一键冲突，单列保留，不计业务红；将每例坏token设为独立值后得到2业务失败/1原正确，再修凭证比较前校验。129项租约目标通过。首次全量1 failed/680 passed，发现旧compose完整结果在checkpoint故障后应复用原消息，却被当前草稿限制拒绝。保持原B04断言，补7项结果重放测试得到2失败/5原正确，再按持久化生成记录、原消息/attempt/正文完全匹配允许不可变结果发布，所有任意旧草稿和已发布消息仍拒绝。

最终新增82项，重点156项通过（22.10秒）；后端全量688项、106.73秒及Ruff通过，3条相同既有Alembic提示保留。真实PG、官方saver、实际TCP供应商SDK/HTTP MCP、正式worker和退出79/78回归均包含在全量中；模型/探针仍为夹具。未跑真实百炼、前端/浏览器/人工评测，未做新迁移、演示库升级或部署。证据见 [acceptance-B05-C2.json](../artifacts/support-agent/S5/acceptance-B05-C2.json)，规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-C2.json`。下一C3先测15秒独立心跳与60秒租约、长等待/撤权/取消/失联及任务清理，再实现；B05-D–F与B06/B07保持未完成。

C3先新增 `tests/support_agent/test_s5_heartbeat.py`：无业务事件的长等待跨过原租约仍有心跳、取消/过期/接手/撤权及时停止、错凭证在engine前拒绝、安全状态/续租错误、engine吞取消不能成功、正常/异常/外部取消均清理、非法间隔及阻塞中的数据库调用收敛。缩短租约与间隔须显式注入，仅用于确定性测试。先给构造参数最小契约，取得有效行为失败再实现守卫；随后接正式worker目录loader及实际TCP/SDK/MCP长等待组合，不能只测替身engine就关闭C3。

C3实际记录：首23项22业务失败/1原正确（外部取消原样传播）。实现独立guard、数据库锁后续租、当前加载目录核验及线程调用shield/等待后23项通过。首次183项相关回归2失败/181通过：终态事务回滚后被补写run.failed、首次ContextError类型变更，保留原断言分别修正。补8项边界1失败/7原正确，暴露安全失败写入在行锁后阻塞事件循环；改为后台调用及2秒局部超时，87项相关回归通过。

真实TCP组合新增3项回归通过：正式worker在无新供应商片段时跨原租约持续续租；真实MCP探针等待1.15秒跨原1秒租约；供应商等待期间当前加载目录撤权后关闭连接并保存partial/run.failed。间隔与探针是显式测试配置，生产默认仍15秒/60秒；供应商与探针不当真实模型/环境质量。首次全量722项通过后，补取消flag与接手竞态1项先红，修为显式旧claim的run.cancelled写入，不能取消新执行者。

最终新增35项，其中24项有独立业务红、11项新增回归；重点66项通过（35.89秒），全量723项（119.01秒）、Ruff通过，3条相同既有Alembic提示保留。无新迁移/全局升级/演示库部署、前端/浏览器/真实模型/人审未验。证据见 [acceptance-B05-C3.json](../artifacts/support-agent/S5/acceptance-B05-C3.json)，规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-C3.json`。B05-C确定性后端切片完成，下一B05-D先测跨attempt预算、预占崩溃窗口与上限阻断；整体目标仍未完成。

### 7.7.3 B05-D 的小功能顺序

D1先新增 `tests/support_agent/test_s5_time_budget.py`：累计活动/墙钟的恰好上限和上下边界，未耗尽检查无副作用，renew耗尽先保存再抛，live/expired claim不再开新尝试，接手后的累计量不重复结算，错误/缺失/过期凭证拒绝，超限事实不截断，终态插入失败回滚。再测实际等待跨过缩短的时间上限时停止并保留已存草稿；明确只通过时间门禁。

D2先规定调用预占身份、幂等/重试与未知发送结果的审计，再写增量迁移/旧数据保留、原子并发预占、恰好最后一次/超一与崩溃保留的测试，之后实现。D3再先测正式decide/compose/MCP尝试、已提交逻辑结果重放不重复消耗、未提交只读重试保留先前预占及实际进程故障。D1/D2局部通过不关闭B05-D，默认12次决策、20次工具尝试与300/900秒均保留。

D1实际记录：最初20项18业务失败/2原正确，实现锁后时间计算、claim/renew/enforce入口与guard检查后20项通过。追加阻塞工作返回的1项先失败，再在发布前检查预算；相关210项通过。追加刷新/报告预算原因2项先失败于snapshot缺error，补run.timed_out的安全type/message/code及快照/报告恢复，37项通过。最终新增23项（21业务红/2新增回归），全量746项、114.76秒、Ruff通过，3条相同既有Alembic提示保留。

D1无新迁移、未升级演示库或部署，未改前端/跑浏览器；真实百炼、人工与质量实验未验。用户新增要求是需要真实模型或遇到其他问题时告知、不能乱猜；已进行只输出布尔状态和模型名的本地配置检查，观察到DASHSCOPE_API_KEY未配置，并告知需在项目.env配置后通知。当前后端验证不调用真实模型，也不因缺key停下可独立推进的工作。证据见 [acceptance-B05-D1.json](../artifacts/support-agent/S5/acceptance-B05-D1.json)，规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-D1.json`。下一D2先测试预占与旧数据兼容；D3/E/F/B06/B07继续待完成，goal保持active。

#### 7.7.4 B05-D2a 先行用例：调用账本与真实旧链

映射R07/R10/R14/R15、TC-S5-04/06/07。先新增`tests/support_agent/test_s5_call_schema.py`，不先新增业务模块：

| Given / When | Then |
|---|---|
| 真实e6旧链，queued/running/completed记录，非零计数、租约审计、正文/事件/报告/恢复指针；增量升级 | 所有旧列/行逐项一致，call_budget_state明确legacy_unknown，零调用记录，不补造发送事实；新run默认tracked |
| ORM库与增量迁移库分别插入调用，包含同逻辑操作的新尝试 | 正常记录可保存；同run调用身份唯一，跨run可复用；compose每attempt最多一次，其他类别不受该唯一索引误伤 |
| 空/超长/非法身份，坏指纹、类别、状态、时间、其他run的attempt | 数据库约束拒绝，无半提交；结果未保存的reserved可长期保留，不能自动视作未发送 |
| 迁移后对照Base.metadata | 字段、默认值、索引和外键一致；只在research_test临时schema真实旧链升级，不做全局迁移 |

先运行并保存缺少调用账本/调用历史字段的有效业务红，再实现增量迁移与ORM，目标/迁移相关/全量回归之后留证。D2a不改正式worker、图或MCP；D2b原子预占、并发最后一额/崩溃保留/旧claim拒绝，D3真实调用与进程窗口继续待做。

D2a实际记录：首55项均因缺少账本结构取得业务红；最小结构后曾因新迁移版本号与既有版本重复产生54项setup error、1项通过，保留`B05-D2a-revision-collision.txt`，不计业务红。更换为唯一7a9c2e4f6b81后取得36项约束业务失败/19通过，再实现约束，首55项通过。追加10项边界回归（失败/成功compose仍占该attempt额度、换行身份/指纹、恰好100字符），共65项。metadata对比过滤保留列/索引/外键/默认值的完整比较，不仅检查表名。

相关207项通过（11.83秒），全量811项（138.75秒）、Ruff通过；4条既有Alembic同类提示保留。新迁移只在research_test临时schema执行真实旧链，演示库/卷/部署未变，正式worker/图/MCP和前端未改。重新只读检查模型配置仍无key，未调用真实模型。证据见 [acceptance-B05-D2a.json](../artifacts/support-agent/S5/acceptance-B05-D2a.json)，规格检查见`artifacts/support-agent/S0/spec-validation-2.3-after-B05-D2a.json`。

D2b下一步先规格并新增原子预占测试：显式claim、锁后时间、unknown拒绝、初始queued唯一可证明升级；同调用身份冲突/重复、并发最后一额、事务失败回滚、接手保留旧reserved、失效完成拒绝和真实进程退出后记录仍在。先取得业务红，再实现服务，之后D3正式调用集成。D2a不关闭D2/D3/B05或整体goal。

#### 7.7.5 B05-D2b 先行用例：原子预占与完成记录

映射R07/R10/R14/R15、TC-S5-04/06/07。先新增`tests/support_agent/test_s5_call_budget.py`，最小可导入契约后取得业务红，再实现：

| Given / When | Then |
|---|---|
| 四类调用和低额度；预占、重复身份、失败后新身份、最后一额/超一 | 类别计数正确、同身份不重复授权、失败不退额，额度拒绝无副作用；已获准调用仍能完成 |
| 多线程同时争抢最后一额/相同身份/compose | 数据库原子只授权一次；其他返回旧身份或明确额度拒绝；无重复记录/超额 |
| 错owner/缺错token/错attempt/到期/终态；旧attempt完成或新attempt借旧记录 | 拒绝且计数/调用/事件/消息不变；接手后旧reserved和累计额度保留 |
| 真实锁等待跨租约/时间预算，已知时间但未知调用历史 | 锁后时间生效；时间超限原子保存后抛；unknown保存明确失败，保留正文及已知时间；初始queued完整证明外不得升级 |
| 写入故障或完成故障、局部锁超时、实际进程预占提交后退出 | 原子回滚无半条记录；安全存储错误；已提交reserved及额度在新进程仍在，后续重试新身份继续累计 |

有效业务红、绿、相关回归和源码/日志hash保存S5；DB suite与子进程串行，不连接演示库。D2b尚不连接正式图/供应商/MCP，D3再先测实际调用前预占、已完成逻辑重放、透明重试和进程退出窗口。

D2b实际记录：最小可调用契约下47项业务失败；实现reserve及claim未知历史保护后23失败/24通过，再实现finish。首次新用例1失败/46通过来自同名会话复用的夹具冲突，不计业务红；将夹具改为独立会话，保留原越权断言。补13项边界后60通过，再补runtime不重写已保存失败1项回归，共61项。Ruff的1项导入排序修正单独记录，不当业务红。

相关183项通过（26.86秒），全量872项（143.18秒）、Ruff通过，4条同类既有Alembic提示。覆盖实际PG并发最后一额/同身份/compose、锁等待时钟与50ms局部超时、零工具预算、检索与MCP共享计数、完成时间倒退、unknown收尾回滚、真实子进程提交后退出77与attempt2接手保留旧reserved。退出后的租约到期使用明确合成夹具，不伪称真实失联时长；子进程使用父进程捕获token，不读当前凭证。无真实模型/网络工具调用、无新迁移/演示库/卷/部署/前端变更。重新配置检查key仍未配，真实验收待完成。证据见 [acceptance-B05-D2b.json](../artifacts/support-agent/S5/acceptance-B05-D2b.json)，规格检查见`artifacts/support-agent/S0/spec-validation-2.3-after-B05-D2b.json`。

D3下一步先测试正式decide/compose/retrieve与每次MCP重连的调用前预占；已提交逻辑结果重放不消耗新额度，未提交重试新身份保留旧额度；拒绝新增后的编排终态保留partial，存储失败安全停止并清理。已检查当前generate的max_retries=1及finish_run用payload覆盖tool_calls两处缺口，须各自先有失败用例，再关闭隐藏重试并保护数据库累计事实；没有真实模型凭据也可先用明确测试供应商/真实TCP与PG验证调用次数。完成D3前不关闭B05-D，E/F/B06/B07与整体goal继续未完成。

#### 7.7.6 B05-D3 先行用例：正式预算与发送

映射R07/R08/R09/R10/R15、TC-S4-03/04、TC-S5-01/02/04/05/06。新增`tests/support_agent/test_s5_dispatch_budget.py`，先通过现有正式入口取得有效业务红，再改代码：

| Given / When | Then |
|---|---|
| 正式图调用decide、retrieve、compose，回调检查数据库 | 发送前已有reserved与准确类别计数，返回后完成审计；真实TCP/正式worker/MCP组合也能对账 |
| 历史额度耗尽或compose已预占；运行正式图 | 不触发多余模型/检索/工具发送，保存阶段正文及明确预算终态 |
| 供应商一次503、旧SDK隐藏重试；或图payload带0/超大工具数 | 实际HTTP仅一次；发布只保留数据库累计量 |
| MCP调用断流后重连、握手失败、握手期间撤权、工具额度0 | 每次实际tools/call先占额；握手不计工具发送；无额度或撤权不发工具请求，连接均关闭 |
| journal提交后checkpoint前故障与接手；取消发生在预占后/生成中 | 复用已存结果不重新占额，未提交重试保留旧占额；取消清理且迟到结果不能保存；unknown发送不伪称完成 |

先分别保留目标失败，再实现dispatch/正式图/Scoped MCP/供应商/发布边界；相关回归保持原故障断言，计量定义变化须据新规格明确更新而非弱化断言。真实百炼缺key时保持待验，不能以实际TCP供应商夹具代替质量结论。

D3在恢复配置后新增`tests/support_agent/test_s5_dispatch_boundaries.py`：作用域数据库私有IO/SQL错误先业务红；外部取消与本人取消长模型等待、普通供应商错误、完成审计写入失败、quota终态写入失败、实际子进程在工具已执行但结果未提交时退出76并接手，各自核对账本状态、累计计数、正文与事件。已有正确行为记新增回归。进程故障的工具与模型仍是明确夹具；退出是真实进程行为，不据此宣称真实诊断质量。

配置隔离门禁：默认pytest在独立测试进程中以autouse fixture清空模型/搜索/GitHub/观测凭据并清理settings缓存；显式测试构造器的fixture key仍可覆盖，真实验收只走tests/live的显式入口。缺配置用例同时明确_env_file=None及空模型key，避免部署.env使503用例变成已配置状态；不得修改用户.env。D3首次全量实际1失败/888通过，缺模型用例读取了新配置；保留原503断言修复测试隔离，不将此误记为产品模型故障或业务红。

真实D3组合验收使用显式`tests/live/support_bailian_agent_check.py --execute --output-dir ...`：只允许research_test，不清表或升级演示库；新测试账户导入明确的自建公开演示手册，真实embedding启用后实际对比三种检索入口，真实模型经正式worker任务函数驱动文档检索与有认证的真实HTTP MCP，导出报告并对账调用预占、计数和实际协议请求。MCP进程是产品协议实现，探针是明确的脚本演示数据，不能当真实基础设施诊断质量或broker投递证明。运行不与pytest数据库夹具并发；固定本地真实tokenizer，不提供模型替身或规则答案，失败保存实际结果并停止。

D3真实退出异常新增`tests/support_agent/test_s5_provider_client.py`：正常、构造/调用/解析失败、外部取消都关闭本次owned客户端；显式注入的客户端被原样使用且不由适配器关闭。SDK为明确替身，仅检查资源生命周期；之后重跑实际百炼正式worker并检查退出日志，无未取异常/跨循环关闭错误后才封存D3。

D3目录去重修正先扩展`test_s5_evidence_catalog.py`：同一真实片段重复2/9次只保留1个名额和最新有效观察；相同身份但伪造provenance仍被核验拒绝；不同范围与多次运行采样不误合并；组件层验证8/9条不同证据的上限。先观察重复计数/假超限业务红，再实现；最后在冻结的真实成功run已存观察上离线核对目录数量与缺口，无需为目录修正额外调用模型。

D3真实happy-path验收在模型使用圆括号引用时实际失败：正式run为partial，gaps=回答未引用已提供的证据。保留该验收结果作为格式问题的实际红；仅强化compose系统提示的ASCII方括号协议和格式示例，既有引用验证器与completed断言不变，再跑回归与真实完整链路。

D3最终记录：38项新增、27项业务红/11项新增回归。首17项先红后绿；补8项2红6原正确，修握手作用域的IO/SQL错误安全边界；真实退出暴露SDK客户端未显式关闭，先6红再修；真实重复检索暴露假目录超限，先2红5回归再按已核验身份去重并关联最新观察。真实模型圆括号引用使completed验收失败，保留原严格校验后强化格式提示。最终全量910项、160.24秒及Ruff通过。第一次全量1失败/888通过是缺凭据用例读取部署.env；隔离凭据后保留原503断言，903/910中间记录也均保留。

真实验收曾按用户要求因缺key、qwen-plus与rerank免费额度保护暂停；配置后四类适配通过。完整链路的前序尝试分别出现连接错误、结构化错误、SDK退出错误、目录/格式partial，均保留原JSON/日志，不作事后覆盖或成功率分母筛选。最终`B05-D3-real-agent-citation-contract/acceptance.json`为passed、run completed，3次决策、1次检索、1次真实tools/call及1次compose，报告5条引用，退出日志正常。这是调试门禁，非冻结质量实验；脚本探针、直接调用Celery任务函数、独立research_test与真实模型的边界均在记录声明。

证据见 [acceptance-B05-D3.json](../artifacts/support-agent/S5/acceptance-B05-D3.json)，规格检查见`artifacts/support-agent/S0/spec-validation-2.3-after-B05-D3.json`，可查看 [真实报告](../artifacts/support-agent/S5/B05-D3-real-agent-citation-contract/report.md)。新迁移未加、演示库/卷/前端未改，未部署。下一E先规格并测试同run恢复沿用已消耗预算/上下文/剩余attempt、关联retry新run的幂等与并发、取消/等待补充/越权拒绝，再实现；F扫描和broker、B06浏览器、B07人审/实验/部署仍待完成。

#### 7.7.7 B05-E1 先行用例：显式retry（后端切片已验）

对应PRD5.13、架构7.2.7、R10/R14/R15、TC-S5-04/05/06/07。先新增`tests/support_agent/test_s5_retry.py`，仅缺模块的收集失败单列；补最小可调用契约后取得目标业务红再实现。用例覆盖：六种终态；queued/running拒绝；同键/规范化UUID重放、换parent冲突、跨会话键隔离；历史未知仅新run重试；原问题/条件/预算快照保留和撤权；旧记录/报告不可变、新图/计数为空；独立草稿和正式worker输入；outbox原子提交及故障回滚；并发同键只一新run、不同键/普通消息竞争仅一活动run；401/404/409/422/503与私密错误脱敏。已正确的边界只记回归。

完成E1后先跑目标、相关回归、全量与Ruff并封存，再进入E2。E2先明确durable恢复请求、未完成步骤和已结束图、剩余attempt/累计预算、取消排队恢复及旧worker fencing，不能直接复用初次queued判定。F实际broker/扫描、B06浏览器、B07人审实验及部署保持待验。

E1实际记录：模块缺失收集错误单列；最小可调用契约后43项业务红、1项原正确回归（9.90秒）。首实现43通过、1失败（12.18秒）是报告create多返回created=True的夹具比较错误，改为比较持久化get结果，不算新增业务红。追加11边界首次4失败/7通过（7.77秒）：其中3项空白/超长历史问题为业务红，1项发送数包含其他测试outbox为隔离问题；补历史输入校验，并先通过既有派发器排空其他有限夹具后再精确检查本例。最后追加提交后响应丢失1项原正确回归。合计56项、46业务红/10新增回归。专项56通过（14.80秒）、相关157通过（36.28秒）、最终全量966通过（177.26秒，4条既有Alembic提示）与Ruff通过。

真实research_test验证2秒事务锁等待、安全503、四类插入回滚、提交前/读存储失败、提交已成功但响应丢失、并发同键/不同键/普通新消息。正式worker与官方PG saver完成独立retry回答，供应商为明确脚本。发送器故障/恢复也是夹具，不能当真实Redis/broker或浏览器验收。原parent/messages/events/reports保留；没有新增迁移、演示库升级/部署或前端改动。本轮未调用模型，D3实际百炼证据仍完整保留。见 [acceptance-B05-E1.json](../artifacts/support-agent/S5/acceptance-B05-E1.json) 与 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-E1.json`。下一E2先落实恢复授权、预算与图终态契约和可执行测试；F/B06/B07继续待做。

#### 7.7.8 B05-E2a 先行用例：恢复授权结构（结构切片已验）

对应PRD5.14、架构7.2.8、R10/R14/R15、TC-S5-04/05/06/07。先新增`tests/support_agent/test_s5_resume_schema.py`，不先修改ORM或迁移。验证真实7a旧链含不同状态run、关闭审计、调用账本、消息/事件/报告、outbox和图操作；升级后所有旧列逐项相同，新授权表为空，无伪造future attempt。ORM与迁移结构一致；实际PG同时验证同run同键/同目标唯一、不同run键隔离、不可借用其他run审计/事件、from/target次数、source_status、UUID/指纹、原终态/新排队连续seq和accepted_at非空。缺结构和约束须取得实际业务红；环境/收集失败单列。完成后跑目标、相关迁移/领取/调用回归、全量及Ruff。

E2b随后先写可执行服务/API/领取测试：原上下文与全部累计预算、幂等请求/会话互斥、旧审计与事件证明、图未完成/已结束/缺失/不兼容、重放操作、独立草稿、排队取消和墙钟耗尽、旧attempt拒写、快照错误只属于当前attempt、SQL/IO及提交不确定性。E2a不可将resume接口或完整R10标完成，F/B06/B07仍待做。

E2a实际记录：先61项缺授权结构业务红（2.59秒），没有收集或环境失败；补最小表后49项约束红/12项通过（3.64秒），再实现三条复合外键、请求/目标唯一、次数/状态/序号/UUID/指纹边界及真实DB时间默认值，相关301项通过（24.20秒，3条同类Alembic提示）。随后8项原审计/来源事件删除保护和独立唯一约束检查原已正确，记新增回归；合计69项（61有结构业务红/8新增回归），最终全量1035项（177.37秒，5条同类既有Alembic提示）及Ruff通过。初次Ruff有1项未用timedelta导入，已修，不算业务红。

增量8b2d4f6a9c03只在research_test临时schema沿真实7a旧链验证；8种旧run及所有旧表逐列不变，原未知调用量/预占/正文/报告/指针和审计原样保留，授权表为空，不新增未来attempt。E2a只新增ORM/迁移/测试/规格，无API/runtime/worker行为改动、无全局upgrade/演示库/卷/部署/前端变更，也无模型、broker或浏览器验收。证据见 [acceptance-B05-E2a.json](../artifacts/support-agent/S5/acceptance-B05-E2a.json) 与 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-E2a.json`。下一E2b必须先测恢复入口、领取证明、累计预算、图可继续性、取消和当前attempt错误；整体R10与F/B06/B07仍未完成。

#### 7.7.9 B05-E2b 先行用例：resume服务、claim与正式图（后端切片已验）

PRD5.14、架构7.2.9，R10/R14/R15与TC-S5-04/05/06/07。先新增`tests/support_agent/test_s5_resume.py`；补最小可调用resume契约后取得业务红再实现。验证3可恢复/5不可恢复状态，UUID/严格attempt/extra，当前归属/环境撤权，未知或不一致审计/账本/终态，剩余attempt/活动/墙钟与调用精确边界；原条件/用量/指针不变，授权+排队+outbox同事务，双击/同键冲突/并发普通消息和retry。验证正式claim只消费有效授权一次，排队取消/超时/撤权、旧claim拒写，snapshot/报告错误与正文归属，存储/事件/outbox故障及提交后响应丢失。

正式图测试使用官方PG saver和产品八节点图创建真实未完成/已结束状态，不能用假指针或mock图检查冒充成功；分别验证before-graph失败、decide异常、已提交观察重放、流中断的新attempt独立草稿、结束图明确retry、缺失/坏版本/thread拒绝。供应商为明确脚本夹具，无隐式真实API；实际模型/HTTP MCP、broker与浏览器仍单列。先目标和相关回归，再全量与Ruff；保存红绿，已有正确边界只记回归。

E2b实际记录：最小可调用resume入口后53项业务红/2项已有并发回归（13.61秒），首实现55通过（16.58秒）。另12边界首4失败/8过（7.67秒），其中2为图/作用域耗时后未重查预算的业务红，2为夹具问题：question在锁定saver版本内联存储而非blob、改接受时预算破坏恢复输入指纹；分别改为实际messages blob和建图前配置预算。复跑4失败/8过（7.91秒）含新增的真实解码泄漏红，另一项是额度收尾已有契约抛RunBudgetExceeded而非预占异常，修正测试预期不改产品。补三处业务后相关257通过（52.13秒）。首全量1102（191.92秒）通过后，核对关闭审计状态与原终态不一致补2项先红（4.14秒），再实现交叉校验；最终相关259（51.99秒）、全量1104（200.47秒、5条同类既有Alembic提示）及Ruff通过。合计新增69项，58有有效业务红、11新增回归。初次Ruff34项导入/单行格式和后续2项边界导入已修，不算业务红；记录保留全部时点。

实际PG验证授权原子接受/事件与outbox回滚、提交成功响应丢失重放、会话/claim并发、指纹及来源篡改、排队取消/墙钟、撤权和旧claim journal/checkpoint拒绝。正式图/官方saver/worker验证decide失败、观察已提交后失败、compose中途合成进程丢失的续跑，后者新正文独立并关联superseded，不把合成BaseException称为真实进程故障。已结束图、坏版本/thread/部分指针/缺记录、真实blob解码错误均明确拒绝；默认pytest没有实际模型请求。没有新迁移、全局upgrade/演示库/卷/部署/前端改动。见 [acceptance-B05-E2b.json](../artifacts/support-agent/S5/acceptance-B05-E2b.json) 与 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-E2b.json`。下一F先扫描/投递边界测试，再验真实broker/worker被终止与接续；B06浏览器控制与B07人审/实验/部署继续待做，不能关闭整体R10或goal。

#### 7.7.10 B05-F1 先行用例：扫描与outbox修复（组件及入口已验）

对应PRD5.15、架构7.2.10、R10/R14/R15、TC-S5-04/05/06/07。先写`test_s5_recovery_scan.py`，最小可调用扫描入口后取得有效红。真实PG验证stale发布精确边界、过期/活租约与updated_at无关、终态跳过、pending不重复、丢失outbox修复、resume queued、预算/attempt耗尽无worker也保存partial、未知时间/调用及不一致审计拒绝；扫描不产生新token/attempt。验证并发、run/outbox锁跳过、batch上限和pending/近期发布不饿死候选、事务/插入/终态写失败原子回滚及私密错误脱敏、15秒beat实际绑定。先目标/相关再全量和Ruff。

F2随后先测试派发与提交不确定性、已结束/活租约过滤、重复发布与新消费竞争，再搭建隔离Redis/queue和真实worker子进程，用产品派发/扫描/claim/官方checkpoint完成被终止/重启/接续与上限终态。真实模型若需要配置单独提示；脚本供应商不当模型质量。当前broker PING超时不妨碍F1；F2不能用Mock sender代替真实协议验收。

F1独立触发补测：先写`test_s5_recovery_monitor.py`，明确Celery beat依赖broker，不能作为唯一监控进程。用例覆盖真实PG单轮不调用发送器、循环默认15秒/间隔校验、停止前不新增扫描、安全错误后下一轮继续且不泄露细节、取消在途线程必须等待收敛、CLI --once的安全退出与间隔错误。补最小契约后业务红再实现；真实独立进程和部署由F2另验。

F1实际记录：缺scanning模块收集错误单列，最小可调用契约后28业务红/9已有回归（10.65秒）；首37通过（11.21秒）。追加6边界先2无效时钟业务红/4回归（2.40秒），修复空扫描也验证时钟，相关292通过（54.04秒）；初全量1147（212.92秒）通过。随后核对Celery beat依赖broker，补独立monitor入口：缺模块收集错误单列，最小契约后9业务红/1原正确停止回归（2.37秒），实现后扫描/监控53通过（12.06秒）；最后两项CLI单轮和非法参数边界原已正确记回归，由最终全量1159（209.29秒、5条同类既有Alembic提示）覆盖。合计55新增、39有效业务红/16新增回归；Ruff通过，初11项导入/单行格式已修，不算业务红。

真实research_test验证schema隔离、候选冷却/租约精确边界、pending不饿死、批次失败原子回滚、回应丢失不重复、锁跳过/并发/预算终态与旧审计保留；最终临时scan_case schema剩余0。独立monitor不经过broker，默认15秒、单轮CLI、已知错误继续和取消线程收敛已验；没有启动常驻进程、真实Redis/worker故障或模型调用，没有新迁移/全局upgrade/演示库/卷/部署/前端变更。早期配置broker PING超时的布尔与类型记录保存，未判定原因。见 [acceptance-B05-F1.json](../artifacts/support-agent/S5/acceptance-B05-F1.json) 与 `artifacts/support-agent/S0/spec-validation-2.3-after-B05-F1.json`。下一F2先测派发/提交不确定性和DB发布时间，再接独立monitor实际进程、隔离Redis与worker终止/接续；B06/B07仍待做，整体goal未完成。

#### 7.7.11 B05-F2a 先行用例：publisher与有界连接（组件与配置已验）

PRD5.16、架构7.2.11，R10/R14/R15及TC-S5-04/05/06/07。先写test_s5_publication.py，复用research_test每例专属schema；最小可调用契约后取得业务红。覆盖pending/已发布、六种终态/健康及精确过期/未知租约，过滤在批次上限之前，锁后被领取/取消，outbox并发与skip locked；发布时间为发送后DB clock，宿主now失效不影响。发送前/后错误、broker已发而commit失败、批次回滚、重复consumer只一个claim、安全异常及无假终态；发送器2秒参数/retry=False/连接释放与recovery Compose不依赖Redis的静态契约。旧fake发送器若不接受新增connection/retry参数，更新夹具并保留原断言，不计新增业务红。

F2b随后搭建独立Redis和worker/monitor/beat子进程，必须实际经broker，不用eager或直接worker.run冒充；默认60秒真实lease到期分片观察，不把短暂观测超时当进程死亡。子进程和容器只清理本轮创建的ID；数据库仅research_test专属schema，无演示库迁移/清卷。真实模型仍依赖配置门禁，脚本模式只在tests/live，不进入产品fallback。

F2a环境恢复前记录：新增25项，其中publication24项首次17红7过/7.71秒，最小实现后24过/9.19秒；新增deployment1项及修改既有部署契约1项先2红1过/0.48秒，修校验器后静态组合14过2排除/1.12秒。缺模块收集与Ruff导入问题另列，不计业务红。两处旧mock保留原幂等/唯一性断言，另核对retry=False与显式connection。相关回归命令覆盖publication/runtime/retry/resume/scan/monitor/deployment，实际14过192环境setup错误/12.39秒，日志B05-F2a-related-first.txt；psycopg连接超时，55433无监听、Docker Engine管道不存在，尝试启动后Docker日志明确sailor-ingest.sock重命名失败并退出。该时点未跑当前全量，F1的1159项不能代用。

恢复顺序：用户恢复Docker后只检查并使用research_test，串行重跑上述相关用例及必要边界、全量；若通过再生成F2a acceptance与S0/hash记录，然后开始F2b。不得全局迁移演示库、重置Docker或清卷。待验工作快照见artifacts/support-agent/S5/B05-F2a-work-in-progress-environment.json，保留全部既有证据原件。

恢复后复查发现发送器的retry=False只覆盖publish层，连接层仍可能经Connection.default_channel退避重连。新增独立test_s5_publication_connection.py，真实Kombu路径仅注入建立连接失败和sleep计数，不触网/DB；要求一次连接尝试、零退避，先看到业务红再显式max_retries=0。原PG相关220项已通过；正在运行的首次全量属于此补充修复之前的时点，修复后必须再跑目标与全量，不能借用它封存。

F2a最终记录：Docker恢复后，原55433落入Windows保留范围55350–55449，原容器启动失败；新建本轮独立PG于15434，仅research_test，未修改演示卷或网络。相关220过/50.54秒；补测前全量1184过/191.78秒。真实Kombu用例实际连接2次而非1次，1业务红/3.13秒后显式max_retries=0；目标25过/6.84秒，最终全量1185过/191.32秒/5条同类既有Alembic提示，Ruff与Compose静态配置通过。新增总26项=19有效业务红+7新增回归，另1项修改既有部署契约的红单列。实际Redis/进程/模型/浏览器/人审/部署均未用本轮组件结果代验；见 [acceptance-B05-F2a.json](../artifacts/support-agent/S5/acceptance-B05-F2a.json)。

#### 7.7.12 B05-F2b 实际故障的先行场景（真实组合已验）

对应PRD5.17、架构7.2.12及TC-S5-04/05/06/07。F2a全量和封存后再实施，不并行运行pytest与live。先写tests/live/support_broker_fault_check.py的可执行断言和资源隔离，再补worker夹具；验收入口要求--execute，输出目录必须新建，凭据清空，数据库严格research_test。已有正确行为记真实组合回归；基础设施/启动错误不当业务红。

| 场景 | Given / When | Then与必须保存的事实 |
|---|---|---|
| F2b-01 发送不确定性 | producer真实发布后、PG提交前挂起并被实际kill，再正式重投 | Redis中两条同outbox/task身份消息，原pending未丢；保存producer PID/退出码、队列元数据和DB快照 |
| F2b-02 健康重复消费 | 首worker在检索后下一决策异步挂起；其他worker消费重复消息 | not_claimed，只有一个attempt/检索；正式task_postrun证明消费在独立PID |
| F2b-03 到期接续 | 实际kill worker，默认60秒租约、15秒monitor和beat派发 | 到期前无attempt2；到期后唯一接续完成，观察编号/原文复用、检索1次，决策3次且旧reserved仍在 |
| F2b-04 跨attempt调用预算 | 同样崩溃，但max_decisions=2 | 恢复在新provider调用前保存decision_budget_exceeded，原2次尝试保留，不新增第3次 |
| F2b-05 broker离线预算终止 | 实际保存首片草稿，kill执行worker、停止本轮Redis；监控保持运行 | 真实租约到期后墙钟/活动/attempt限额分别保存明确终态及partial正文，attempt不增加；再次扫描不重复终态 |

驱动等待按短周期输出阶段进度并检查已有Popen句柄，不因观测超时重启进程。先冻结证据，再只清理本轮owner label容器、私有schema及进程。故障脚本不算真实模型质量；B06浏览器与B07人审/冻结实验/部署仍单列。

实际记录：先写support_broker_fault_check.py可执行场景及断言，再补worker夹具。首轮真实发送/重复消费/A-B到期接续通过，离线阶段StopIteration来自Windows venv启动器的Popen PID与os.getpid不同，属于夹具错误、不算产品业务红，原件与执行源码已冻结。依据本机CPython multiprocessing代码的基础解释器+__PYVENV_LAUNCHER__模式，先真实子进程探针验证同PID/venv和依赖可用，再修driver并硬性PID握手。第二轮完整通过F2b-01–05：A completed/attempt2/decide3（含旧reserved）/retrieve1，B timed_out/attempt2/decide2/retrieve1；两者旧事件/消息/操作/checkpoint/writes/blobs/calls原行保留。实际kill C/D/E stream worker与control/beat、停止独立Redis后，仅monitor保存三类预算终态及partial正文，下一扫描不重复。全部等待默认60秒真实lease和15秒monitor，没有合成时间。第二轮12个自有PID实际退出、Redis已移除、私有schema剩余0；源码hash与执行前记录匹配，Ruff通过。无产品代码/新迁移/演示库/新模型/浏览器变化，普通后端最新1185绿保留F2a时点，真实组合单列，见 [acceptance-B05-F2b.json](../artifacts/support-agent/S5/acceptance-B05-F2b.json)。

### 7.8 B06 工作台恢复：四片测试先行（组件及原生HTTP已验）

前置：B05-F2b真实传输及进程故障验收通过后，才开始B06业务实现。对应PRD5.18、架构7.3.5、R09/R10/R13/R14及TC-S5-03/06/07/08。每片均先写可执行测试、确认实际业务红，再实现、相关回归并保存独立验收记录；不得将缺文件、服务未启动或凭据缺失计为业务红。当前A/B/C/D已分别验收，最终前端119项和原生HTTP三段通过；下表保留原先行顺序，具体红绿及夹具修正见本节最新记录。

| 切片 | Given / When / Then先行用例 | 文件与交付 |
|---|---|---|
| B06-A：SSE停止与有界恢复 | Given订阅已建立，When返回401/404，Then一次请求后停止；Given连续409，When两次snapshot恢复后再409，Then第三次停止且有安全提示；Given重复事件/心跳/连接建立，Then额度不重置；Given实际新seq事件，Then后续409重新获得两次恢复额度。另测回调失败、目标run缺失、void/NaN/负数/非整数游标立即停、有效游标回退可继续，以及stop期间迟到响应和同批余下帧不再回调 | 扩展`web/tests/support-stream.test.ts`，再修`web/src/support-stream.ts`及工作台适配；409计数跨物理订阅重建保持 |
| B06-B：消息与attempt隔离 | Given同run旧partial消息，When收到superseded和新message_id的delta/finalized，Then旧正文保留、新正文独立且引用不串。Given替代事件使用与旧消息相同revision，Then关系仍建立。Given重复/旧revision或旧attempt终态，Then不覆盖当前消息、不停止新attempt。Given消息结束后断线，Then补读run终态；awaiting_input后可发下一轮 | 新增`web/tests/support-workbench-recovery.test.tsx`并保留原组件回归；按message_id/revision投影，处理run.started及替代关系 |
| B06-C：一致快照与epoch错误归属 | Given已有正文，When在snapshot的messages和runs查询之间提交delta，Then返回同一读视图中的正文/revision/游标，随后订阅补齐而不漏字。GivenA→B→A及同会话刷新，When旧fetch成功/失败、旧reader回调或旧请求finally迟到，Then不改变当前正文、错误、busy或新订阅。Given失败父run和成功retry子run，Then不把父run错误显示为当前失败 | 先新增`tests/support_agent/test_s5_snapshot_consistency.py`取得真实PG业务红，再修快照一致读；前端继续扩展`web/tests/support-workbench-recovery.test.tsx`，落实epoch、实例身份和当前run错误归属 |
| B06-D：恢复控制与报告版本 | Given终态run，Whenretry，Then请求仅含UUID并展示关联新run。Given可尝试恢复的failed/partial/timed_out，Whenresume，Then发送UUID和严格整数expected_attempt，按实际授权响应/快照游标继续，不提前增加attempt。Given双击、网络中断或503，Then不产生新身份，复用原请求；Given409，Then刷新提示而不自动转retry；Given活动run，Then阻止同会话并发。Given同run两次attempt各下载报告，Then键不同、原报告不变；同attempt重复下载复用，timed_out可导出保存正文 | 扩展`web/tests/support-workbench-recovery.test.tsx`，接通v2 retry/resume及attempt报告键；错误和异步结果均受B06-C作用域保护 |

待执行验收命令：在`web`目录运行`npm test -- tests/support-stream.test.ts`，以及`npm test -- tests/support-workbench-recovery.test.tsx tests/support-workbench.test.tsx`；项目目录运行`uv run python -X utf8 -m pytest tests/support_agent/test_s5_snapshot_consistency.py -q --tb=short`。上述未来测试文件使用普通代码路径标注，尚未创建不表示测试已存在或已运行。各片通过后运行完整前端测试与`npm run build`；后端快照修改另跑相关及全量PG回归，pytest与live验收不得并行。

真实HTTP浏览器验收在四片完成后执行；为落实测试先行，可并行先写可执行浏览器断言及仅在tests/live的隔离夹具，不启动或提前记通过。验证不手动刷新完成有界409恢复、404明确停止、retry/resume接受及重连、旧终态不截断新执行、替代消息不串正文、A→B→A迟到错误隔离，以及恢复后报告和timed_out正文导出。保存控制请求、SSE游标、页面结果和下载证据。

供应商或演示数据为夹具时必须明确标记。组件、PG、真实HTTP浏览器和真实百炼分别记录，不能以测试数量替代验收；B06通过也不等于B07人审、冻结实验或整体交付完成。本节不授权提前部署、改演示库或进行视觉风格重构。

B06-C原生浏览器补充先行边界：仅epoch忽略旧回包仍可能让同URL新快照排队等待旧HTTP缓存事务。先在组件夹具中复现默认缓存下的新A等待旧A，再为私有v2 API设置no-store并重跑相关/全量与构建。原生探针必须同时保留默认与no-store的实际响应顺序，不把夹具门闩并发占用错误当产品红；最终A→B→A要求新正文在释放旧错误前可见。

B06-C1（后端一致快照）实际记录：先新增test_s5_snapshot_consistency.py，核心单项真实PG交错提交先1红4排除/1.66秒；全文件旧实现2红3过/1.86秒。两项业务红分别是旧正文搭配新last_seq导致重连漏尾段，以及run读取后新final引用混入旧正文。然后只在snapshot首次查询前设REPEATABLE READ，不加行锁。目标5过/1.60秒、相关248过/51.17秒/1既有Alembic提示，最终全量1190过/205.42秒/5同类既有提示，Ruff通过。新增5项=2有效业务红+3回归；writer真实独立backend提交、不阻塞、owner隔离和后续新请求可见性已验，不宣称强制同一物理池连接复用。当前C1无新迁移/模型/live/浏览器/部署，C前端及整个B06未完，见 [acceptance-B06-C1.json](../artifacts/support-agent/S5/acceptance-B06-C1.json)。

B06-A复查补充两个待验证边界：有效CRLF事件（含CR/LF跨read）应在持续连接中交付，不能被当作同一JSON而漏帧；当前SSE401须提供真实可操作的登录入口，404不得清理登录。先用有限响应/ReadableStream及组件用例确认业务红再修，避免无限循环的夹具超时冒充业务红。初始目标31项及Web69项通过只作为补充前时点保留，不能覆盖新结果。 架构7.4既有1/2/4/8/15秒加抖动契约也须用可观察等待序列验证，当前250ms起步且无抖动不能记已满足；基础值±20%、15秒封顶，新业务事件后复位，stop取消默认等待。先测实际差距再修，等待夹具使用有限失败序列，不做真实长睡眠。

B06-A最终组件记录：新增36项=34有效业务红+2新增回归，保留原4类测试。类与工作台目标40项通过；CRLF/UTF8跨read的2项、401回登录1项与基础1/2/4/8/15秒抖动/stop清timer6项均先失败再修。早期无限404夹具、中断/collection慢、浮点精确比较和ByRoleOptions类型问题单列不计业务红。首次统一Web90出现2项旧尾部用例超时：默认1秒短于新协议1.2秒合法首重连，改用固定最大抖动并给3秒窗口，正文唯一/两次订阅/after_seq/终态/报告断言均保留；目标2过/10.57秒，不计新业务红。最终前端全量90过/77.65秒，构建过/6.50秒（既有大包提示）；其中12项B纯投影核心尚未接线，不计B完成。已冻结接线前UI源码；浏览器/epoch/恢复控制仍待验，见 [acceptance-B06-A.json](../artifacts/support-agent/S5/acceptance-B06-A.json)。


B06-BCD实际记录：B纯模块12项先有8契约红、4新增回归（不是旧工作台回归证明）；之后BC组件原12项先9业务红/3回归，另2项旧send为新增回归。追加旧create/import先2业务红，再按epoch约束成功/错误/finally。原生缓存等待先由真实Chromium证明default模式释放旧响应前无200、no-store可先200，再加组件1业务红并修请求。BC最终17项=12业务红/5新增回归。D新增12项首次有效红为9项缺控件、3项报告键/超时导出；九项深层协议断言当时尚未执行，不能算九种独立协议故障，最终均由绿测试覆盖。合计A之后新增29组件项，最终119项全量（maxWorkers=2）85.88秒及构建6.28秒通过，机械检查0发现。保留旧断言，只补真实message_id/revision、报告新键、标签查询及复杂交互合理等待。所有夹具matchMedia/类型、5秒总超时和旧1秒等待问题均不计新业务红。

原生HTTP真实过程：第一轮core在消息finalized后过早断言运行终态，记录显示随后从seq18补收seq19终态；改等待条件。第二轮core/transport通过，epoch门闩并发错误由两个实际GET都503复现，先原子占用再await，探针变为200/503。第三轮门闩修好后epoch仍实际失败；原生缓存探针定位default等待和no-store独立返回，属于产品缺口，随后先补组件红再修。第四轮使用新构建、新账户/私有schema完整通过core/transport/epoch：已接受响应截断后同UUID重发；resume同run/attempt2、旧正文保留、新引用定位；finalized断流后游标续传终态；retry新run独立预算、父错误不污染；实际attempt报告不变、九份下载正文核对；timed_out导出；390px宽358无溢出；连续409两次恢复后停止、404保留登录；新A在旧503释放前已显示。四轮旧证据均保留并逐轮清理，第四轮cleanup无错误、私有schema已删；保留独立PG15434供后续。模型/向量脚本、正式worker task直接入口，不能宣传新增模型质量、真实broker或干净部署。见 [BCD验收](../artifacts/support-agent/S5/acceptance-B06-BCD.json)。

### 7.9 B07 当前资料、评审与实验入口（待实施）

只读盘点确认现有support-evaluate --execute成功分支仍用旧SourceVersion/Library/ResearchGraph，方案也不是当前规定的完整对照；既有测试仅证明未人审拒绝执行。60候选有30种不同题干、0已审核/0真实gold；split前缀不能隔离重复问题。官方来源manifest的15项snapshot_path为空，旧data/catalog资料不能直接算新Support资料已导入。原有S6预检切片保留历史效力，不能据此运行正式实验。

下一B07-A先写当前Support资料快照与评审包用例：拒绝旧Source栈、越权/缺失版本、原文hash/定位不符、虚构gold、同题跨集合及导出擅自签署；再实现SupportSourceVersion/artifact/chunk清单与明确未审核的材料。准备可审阅结果后才请用户人工核对语义、必答点和family，不代签。B07-B再先测当前实验成功路径与相同显式版本集的vector/hybrid/hybrid_rerank；固定诊断流程/ReAct和观察包另片处理，随后补完整冻结配置及真实执行。资料收集、真实模型/工具和人审仍各自记录；需要凭据时只核对配置状态并明确提示，不猜测，不在聊天索取key。部署、五分钟视频和据实简历仍待交付，整体goal未完成。


B07-A先行切片细化（A1–A3组件已验，实料/人审未完成）：A1新增test_s6_dataset_integrity.py，先复现跨family/同集合机械同题、生成器重复题和split伪family，再修validate_support_cases与未审核候选生成；不覆盖旧候选文件。A2新增test_s6_review_packet.py并补最小可调用契约后取得真实PG/文件业务红，覆盖完整版本集/旧表ID/越权删除/历史版本、原始与parsed/body/hash/路径/区间、gold及未审核字段、稳定指纹/一致读和不可覆盖原子导出。A3新增test_s6_review_cli.py，先验证正式命令解析和成功入口只调用当前Support服务，坏输入在写出前停止；随后接薄CLI。所有pytest由主代理串行运行，live均已结束，DB显式15434/research_test。A1纯单测通过不代表A2或人审/正式实验完成。


B07真实诊断前置差距（2026-11-24只读核对）：当前supportlab_worker.py仅Event等待，supportlab_app.LabState按scenario返回服务/队列/worker/数据库/下游字典。它可用于MCP协议和受控状态演练，不能作为真实Celery任务消费、任务完成或结果落库的质量证据。保持原PRD4.1目标不缩减：正式F00–F04评测前必须实现真实HTTP提交→隔离Redis→真实Celery worker→隔离PostgreSQL结果及可控下游，并从实际连接/执行/持久化状态采样；故障setup/verify/reset不能只读场景标记自证。


B07-A1–A3组件实际记录（2026-11-24）：先写数据完整性、真实PG/资料文件评审和CLI用例，再分段取得有效失败、实现与回归。当前新增118项：A1题集47、A2快照与评审62、A3命令9；相关130项通过/9.21秒，含旧retry的相关186项通过/21.34秒；最终后端全量1308项通过/216.97秒及Ruff通过，保留5条既有Alembic提示。第一次全量1307过/1失败是旧共享outbox测试把全局发送数当本例数；明确加入另一用户任务复现2≠1后按run/outbox核对，本例与另一任务各一次、再次调度不重复，生产派发器未改。见 [评审组件验收](../artifacts/support-agent/S6/acceptance-B07-A1-A3.json)。本轮未调用真实模型、网络来源或启动新服务，没有新迁移、演示库升级或部署；前端119为B06时点，不用本轮结果代替。

新未审核候选位于data/support-agent/evaluation/candidates-v2.jsonl：60种不同题干、dev/holdout各30，F00–F04原因家族不跨集合，全部human_reviewed=false、无gold、观察包required。旧candidates.jsonl字节未覆盖。support-review可从明确且可访问的Support版本导出snapshot.json、cases.jsonl、review.md和最后提交的manifest；校验真实文件hash、中文/emoji原文位置、gold归属及内嵌/外部绑定一致性，不自动签署。导出的路径正确不等于语义支持或正式gold。

当前仍缺可交真人核对的完整实料：15篇官方资料未全部导入当前Support表，候选来源别名尚需明确绑定，五份runbook和能力政策需依真实系统补齐；supportlab的实际Celery任务链路及API/MCP跨进程采样尚未实现。A1–A3组件通过不能关闭整个B07-A或B07。下一先按manifest导入当前资料/输出别名映射，再补真实supportlab与观察包，之后准备60题人审、改当前实验成功分支和完整freeze；不将runbook文字或模拟状态当运行证据。

### 7.10 B07-A4 先行测试和交付顺序

先补5.19与架构7.3.6，再按下表逐片取得可调用业务失败、实现及回归。所有DB测试显式research_test15434，串行且不与live并行；不调用模型、不操作演示库。原始红绿、网络失败和环境问题均保留。

| 小功能 | 先行测试 | 验收成果 |
| --- | --- | --- |
| A4a真实导入服务 | 全清单预检、历史fetched不跳过网络、原始/解析/分块入当前Support、重复获取、URL/bytes变化、失败重试、逐来源部分失败、安全错误、输出不覆盖、精确域名白名单 | 当前表明确映射；索引keyword_ready且无向量；不修改原manifest或已有artifact |
| A4b明确候选绑定 | 缺alias、重复/坏指纹、owner/URI/hash/版本不符、历史版本、缺全部来源时拒绝、显式分类范围留存、gold与审核不得丢失、导出仍含选择范围 | 未审核评审包含snapshot、题集、范围与别名映射；无自动gold |
| A4c薄CLI | 参数必需、坏文件先于DB、调用当前服务、partial非零且保存记录、写入IO安全错误、真实PG命令 | 两个命令可复现；明确选择文档题而非假装60题齐备 |
| A4d独立真实获取验收 | 先写验收脚本断言、仅research_test新私有schema、真实网络与真实tokenizer、实际hash/版本重复导入复核、跨进程CLI导出和缺来源拒绝 | 新不可覆盖记录、15来源成功或逐项真实失败、文档题评审包；私有schema保留至评审/实验完毕，普通测试不影响 |

A4不关闭真实supportlab、人审、当前实验执行分支、完整freeze或质量评测门禁。下一真实环境按L1任务链路→L2真实只读探针→L3主机owned控制→L4 F00–F04组合验收推进；仍需每片先行测试。当前worker只等待Event和scenario字典不能继续计真实诊断证据。

A4实际记录（2026-11-24）：新增108项（导入28、绑定51、导出11、CLI18）；初轮导入25失败/1通过、绑定49失败与随后别名2失败，部分成功路径只到stub返回值断言，不能全算独立深层业务红。实现后导入/CLI42通过，绑定50通过/1导出失败；导出9直接失败先红后修。CLI追加1编码失败/1真实PG回归后修。首全量1412通过/222.61秒后，复核补4直接业务红（同URI换别名/新版本使旧快照标题漂移、缺category、非法版本标识类型），修后相关179通过/18.33秒，最终全量1416通过/224.47秒与Ruff通过，保留5条既有Alembic提示。初CLI入口错误只记入口证据，控制台GBK打印失败不计业务红，原始字节日志保留。

真实验收先冻结14个断言函数再写fixture，AST核对未改变。独立research_test15434私有schema实际获取15篇/1708872字节，全部ready，2篇hash与旧清单不同；使用真实固定Qwen tokenizer逐chunk核对位置与长度。明确标注的本地同字节重放保留版本/job/artifact/chunk及快照不变，不把它当再次联网。三个独立CLI进程退出码依次2/0/2：全60题缺6来源拒绝、doc_qa明确选24/排36并绑定11版本导出、同输出拒绝覆盖；均已退出。当前snapshot仅keyword_ready，无向量或gold，人审未签。原manifest/候选/tokenizer字节未变，778份历史证据及11归档原件校验保留。

证据：[A4汇总](../artifacts/support-agent/S6/acceptance-B07-A4.json)、[真实获取及CLI](../artifacts/support-agent/S6/B07-A4-official-first/acceptance.json)、[未审核文档题评审](../artifacts/support-agent/S6/B07-A4-official-first/doc-review-24/review.md)。私有schema b07a4_cd33730f1e884b8ab6e8539aef0bb39c及ownership.json保留供下一评审/实验；连接已关闭。普通测试与live仍不得并行，无新迁移、演示库/部署/前端或模型调用。

```powershell
uv run --no-sync python -m techresearch.cli support-import-corpus --help
uv run --no-sync python -m techresearch.cli support-bind-candidates --help
uv run --no-sync python -X utf8 tests/live/support_corpus_import_check.py
```

最后命令默认dry-run。显式执行需指定独立research_test15434 URL和全新输出目录；旧输出/资料不可覆盖。下一L1先写实际任务入队/消费/结果测试，再接真实API→Redis→Celery→下游HTTP→PG；不能直接开展模型故障质量实验。

### 7.11 B07-L1 真任务闭环的先行测试

按PRD5.20/架构6.2先规格再测试；保留A4私有资料schema与所有历史证据。普通pytest仍串行使用research_test15434；Lab表测试用本轮新私有schema/LabBase，不能把Lab表混入Agent Base或生产库。

| 小功能 | 先行边界测试 | 交付和验收 |
| --- | --- | --- |
| L1a admission与结果 | 并发同身份/文本冲突、独立表/无隐式DDL、字段/状态约束、重复start/终态、错误worker、publication不能回写状态或降级 | 真实PG事务与可读结果；失败/运行中不冒充成功 |
| L1b publisher与执行器 | 固定消息名/队列/task_id、有界连接且无重试/eager、调用先start/真实HTTP适配、重复不调用、超时/无效响应、结果写失败、安全异常和实际worker身份 | 真实Celery构造/正式task入口；适配器测试不算broker消费 |
| L1c API/下游/配置日志 | 202前确认publish、503保留身份/unknown、发送后提交失败、并发完成竞态、冲突/参数/404/PG失联、真实下游响应/有界超时、严格配置与日志字段 | ASGI契约+真实TCP下游；无任意URL/SQL/控制路由 |
| L1d 真实组合验收 | 先写可执行断言，再创建owned独立Redis/PG/队列/HTTP进程/真Celery进程；停worker后POST确认队列/PG未完成，再启原worker确认相同任务下游及PGcompleted，重复消息不改结果 | 证明真实broker投递、消费及结果；保留PID/容器identity/日志，结束只清本轮资源 |

每片先保存可调用业务红，再实现、目标/相关回归；最后全量与Ruff。L1d与任何DB suite不得并行。配置缺失/服务未启动不能计业务红；ScriptedProvider、fake publisher或直接execute不能替代真实broker/worker证据。L1不关闭L2真实跨进程MCP、L3主机故障控制、L4五场景、人审或质量实验；旧scenario协议夹具不得计真实业务观察。

L1实际记录（2026-11-24）：新增196项（独立PG存储81、Celery37、配置/日志35、API20、下游23）。先行四文件144失败/7通过/1 teardown夹具错误；局部monkeypatch作用域修正后取得独立no-DDL业务红，夹具错误不计业务红。执行器中性入口先34失败/1通过；实现后storage6失败/73通过，安全handle_error只输出constraint/sqlstate定位autoflush execution_fields23514，先取DB时间后统一赋值，未放松检查。根模块72通过后补3个配置/日志直接失败再修；Celery全局shared_task前后串入2直接失败再修。首组件191通过/11.61秒。

复核真实TCP补慢速持续字节/深JSON/close错误：先2失败/1回归（2000层数组未触发本测试进程深度上限），改成64KiB内6000层对象后实际RecursionError红，再统一分类；原始首轮日志保留。慢速响应实测3.375秒超过配置50ms，改为拥有连接的asyncio.timeout总预算；close返回False。另2个真实PG publication竞态组合已正确，记新增回归而不冒称先红。最终相关196通过/12.77秒；完整后端1612通过/232.99秒，5条既有Alembic提示和Ruff通过。

真实L1d先冻结14断言与5辅助函数、核对AST后实现driver。固定镜像及image内uv.lock/pyproject与本地一致；仅挂载src只读和日志目录读写，actual inspect证实Linux prefork、真实worker PID/子进程和唯一supportlab.execute。五个本轮容器+网络验证正常HTTP→Redis→worker→下游→独立supportlab PG；停原worker后消息包task/id/args/路由和PGaccepted保持至少1秒，再启相同完整ID消费同task；实际重复投递received/skipped且结果/下游次数不变；同request重放/409；停真实Redis后503/unknown、恢复原Redis/worker再原身份完成。全部五组通过，53份实际文件checksum复核，6资源经identity检查移除并确认不存在。无Agent数据库/资料访问、无模型/MCP/前端/人审或新Agent迁移。初fixture遗留的单个Lab私有schema按原traceback精确行ID+hash确认后清理；A4私有schema保留。

证据：[L1汇总](../artifacts/support-agent/S6/acceptance-B07-L1.json)、[实际任务链路](../artifacts/support-agent/S6/B07-L1-live-first/acceptance.json)、[资源清理](../artifacts/support-agent/S6/B07-L1-live-first/cleanup.json)。验证命令：

```powershell
uv run --no-sync python -X utf8 tests/live/supportlab_task_check.py
uv run --no-sync python -X utf8 tests/live/supportlab_task_check.py --execute --broker-offline --output artifacts/support-agent/S6/<全新目录>
```

默认命令只读断言、不建资源；执行要求本地具有指定immutable镜像，依赖hash不匹配会在业务验收前明确阻断。旧lab/compose.yaml仍未接新API工厂/配置，supportlab_app场景观察与控制HTTP尚未替换；不要将旧入口部署为L1真实验收结果。下一L2先写真实MCP探针、异常脱敏、跨进程实际采样/日志边界测试，再改正式入口与Compose；L3负责仅主机owned故障控制，MCP不带写权限。

### 7.12 B07-L2 先行测试与实际MCP

先PRD5.21/架构6.3，再按小功能测试→有效红→实现→相关回归。保留L1冻结断言、53实际checksum、所有历史产物与A4资料schema；普通DB仍仅显式research_test15434，与live串行。

| 小功能 | 先行边界 | 验收 |
| --- | --- | --- |
| L2a Registry | 同步回调未执行、异步取消/超时、DSN异常/未知code、元数据伪造、坏JSON/NaN/深度、日志limit/truncated/完整64KiB | 6工具协议回归；原始错误和无限/阻塞回调不能进入模型 |
| L2b 实际探针 | HTTP真实小响应/慢流/redirect、Redis显式零重试/close、Celery子进程截止/取消spawn清理/字段过滤、PG先close再cancel、日志真实文件边界/时间/坏行/尾截断 | 适配器单测与真实网络/进程分列，不把scripted probes计真实环境 |
| L2c 工厂/配置/部署 | 拒绝writer/control凭据、token/Host/路由、独立lifespan/并发、bootstrap角色权限SQL、旧场景不在产品/旧CLI移除、Compose角色DSN/只读mount与真实命令 | SDK TestClient与静态配置；默认无oracle/control路径 |
| L2d 实际组合 | 先冻结新断言再扩展L1自有容器：只读PG角色、独立MCP进程六工具；同连接观察worker停和真实queue；MCP重启仍观察故障；恢复worker后真实完成 | 七资源含MCP均按完整ID/labels清理；Linux真实PG/Redis/worker/HTTP/MCP，模型仍单列 |

L2d不得修改L1封存证明或把新源码hash冒充原L1时点。可复用L1 owned fixture，用独立断言证明MCP额外角色/权限/源文件及只读mount。补CLI/部署说明后全量与Ruff，静态Compose门禁不等于完整干净部署或F00–F04。下一L3主机控制、L4五故障/恢复观察包，然后runbook/policy、人工评审与当前产品实验；整体goal保持未完成。

L2实际记录（2026-11-24）：Registry/探针首轮122失败/13通过/1平台跳过；部分为缺接口或中性契约，不全部计独立业务红。工厂/配置/部署先34失败/1通过，bootstrap/下游/移除旧CLI另有先行日志；实现后SDK回包格式测试曾错误假定structuredContent，按正式Client解码TextContent修夹具，原日志保留。Windows真实慢流夹具实测49字节仅0.016秒，不足以验证总预算，调整实际发字节跨度并保留测量，不算产品漏洞。PG ConnectionTimeout与清理取消4项先红再修；原始SDK bool/string/float limit和额外url/sql/path共6项直接失败再修。追加日志半行/含换行字节/HTTP关闭覆盖取消先3失败2回归，再修。部署缺bootstrap测试先失败，添加服务名后仍失败，定位原字符串匹配把depends_on当服务定义，改为实际两空格服务行。最后组件196通过/1平台跳过/10.24秒，完整后端1808通过/1平台跳过/235.64秒，5条既有Alembic提示及Ruff通过。平台skip是Windows原生symlink权限，Linux实际边界另验。

实际L2d先冻结14断言+6辅助函数，20函数AST和契约常量保持；新增夹具审查修正MCP重启随机端口重新读取，并同步先行测试确定的partial-tail截断期望。首次执行即通过：明确bootstrap CLI设置独立PG只读role；六SDK工具与实际queue/日志/数据库权限/下游HTTP核对；同连接看到停worker无响应及真实队列；重启同MCP容器的新进程/新连接仍见故障；恢复原worker后原task完成。实际鉴权/Host/路由和11种服务器越界拒绝通过。Linux合成文件单独验O_NOFOLLOW、symlink/FIFO/目录/尾限额；不冒充资料或模型质量。85文件checksum复核，六容器+网络按完整ID/owner/project/role清理并逐一确认不存在。无模型、前端、Agent迁移或演示卷修改，976份历史证据及11归档原件保留。

证据：[L2汇总](../artifacts/support-agent/S6/acceptance-B07-L2.json)、[实际MCP](../artifacts/support-agent/S6/B07-L2-live-first/acceptance.json)、[资源清理](../artifacts/support-agent/S6/B07-L2-live-first/cleanup.json)。默认命令不建资源，显式执行只接受全新输出目录：

```powershell
uv run --no-sync python -X utf8 tests/live/supportlab_mcp_check.py
uv run --no-sync python -X utf8 tests/live/supportlab_mcp_check.py --execute --output artifacts/support-agent/S6/<全新目录>
```

下一L3先更新规格/写manifest与exact-ID归属、daemon/网络、并发/unknown结果的边界用例，再加主机有限setup/reset；F04当前仅工厂delay参数，须单独设计真实operator延迟机制，不能假设docker restart改变环境。F02恢复须核对broker断开后worker是否退出，F03保留原任务实际失败状态，复位后要求全新任务成功。L4、runbook/policy、人审与当前Support实验成功分支、完整部署/演示/简历继续待做，不以L2通过关闭整体目标。

### 7.13 B07-L3 主机控制的先行测试

依PRD5.22/架构6.4先做L3a登记/check，再L3b有限动作与恢复、L3c真实延迟配置，最后L4实际五场景。禁止并行普通pytest与live；保留L1/L2冻结断言和A4资料。本段未实施部分不代表现有命令。

| 小功能 | 先行可执行边界 | 验收范围 |
| --- | --- | --- |
| L3a1 manifest/guard/store | 完整/短/重复ID、六角色/类型/额外字段、坏UTF8/重复键/NaN/大小、日期、daemon/image/标签/网络变化、stopped无IP、陌生成员；独占发布/错误清理/路径链接/普通文件 | fake inspect仅作纯合同；manifest无凭据，失败不发布；本机symlink权限skip须另验Linux实际ManifestStore文件边界，不能拿L2探针文件测试替代 |
| L3a2 Docker/CLI | 固定白名单argv、坏/过量stdout/stderr、真实子进程超时/取消回收；采样前后daemon不一致、缺资源、check重读；CLI真实参数解析/安全错误/不调用模型PG | 实际owned七资源读取/注册/check；拒绝篡改清单且无Docker变更 |
| L3b 有限setup/reset | 固定动作表/零写权限越界、跨进程锁、intent先写、重复/冲突故障、命令超时unknown、结果提交失败、reset中途失败、Redis后worker退出 | 原ID操作、实际后置状态与可继续复位；不提供删除/清卷 |
| L3c F04 | 真实operator配置原子更新、有界值/坏文件、/work与/probe实际等待、超时/取消、MCP/Agent无控制mount | 保持原容器ID，setup现象与reset新任务实际验证 |

每小片先保存有效红，再最小实现/相关回归；L3a通过不能关闭L3b/c或L4。F03保留原失败任务事实，不能伪改completed；L4复位后新request_id成功。需要真实模型时单独预检并告知，当前资源控制不需要百炼。

L3a实际记录（2026-11-24）：先补三规格，再写四测试文件；首次2个模块导入收集错误不计业务红。补中性可导入契约后176失败/7通过/2平台skip，其中级联None/模型stub不全部计独立业务红；严格解析、身份不匹配未拒绝、发布未发生、CLI解析和子进程回收等有实际失败断言。实现manifest/guard/store/CLI后123通过2skip；完整组件185通过2skip。追加文件close异常泄漏1直接失败再安全分类，daemon空格1失败8回归再统一ASCII限制。最终相关186通过2skip/3.53秒；完整后端1993通过3平台skip/228.51秒，5既有Alembic提示和Ruff通过。真实Python子进程覆盖输出超量即时kill、总deadline、外部/生成窗口取消及wait，明确不冒充真实Docker。

实际主机driver先冻结10断言+3helpers，13函数AST/常量与L2/L1证明保持。首次执行通过5个独立CLI进程，完整ID/image/daemon/网络与直接Docker读一致；driver停启同worker后新CLI实际exited/running观察，manifest字节保持；复制根中的合法篡改image被exit2拒绝且原实例状态不变。各只读调用前后State.StartedAt/状态/ID不变；前后两条新任务实际完成。85文件checksum核对、七资源按完整ID/owner/project/role清理并确认不存在。无模型、前端、Agent迁移或演示卷变化。Linux清单文件边界另验，不把L2 probe IO当作ManifestStore覆盖。

Linux文件门禁另先冻结4断言+2helpers。执行前只读image metadata发现基础镜像自带40hex GPG_KEY指纹，原泛KEY禁止会误拒绝；保留原快照、环境名/指纹格式事实（不存值）和修订记录，将该一函数改为实际九个环境名精确允许列表，其他五AST不变，冻结v2后才执行。单owned容器network=none、readonly rootfs/src、16MiB tmpfs；9项实际ManifestStore文件行为通过，outside不变、临时根移除、实际两模块hash相符。10文件checksum核对，该容器已按完整ID/labels清理确认absence。两本机store symlink skip有Linux对应证据，既有probe symlink skip保留L2证据；不宣称已证明Windows对同权限管理员并发改名的原子防御。

证据：[L3a汇总](../artifacts/support-agent/S6/acceptance-B07-L3a.json)、[实际CLI](../artifacts/support-agent/S6/B07-L3a-live-first/acceptance.json)。默认dry-run不建资源：

```powershell
uv run --no-sync python -X utf8 tests/live/supportlab_host_check.py
uv run --no-sync python -X utf8 tests/live/supportlab_host_check.py --execute --output artifacts/support-agent/S6/<全新目录>
uv run --no-sync python -X utf8 tests/live/supportlab_manifest_file_check.py
uv run --no-sync python -X utf8 tests/live/supportlab_manifest_file_check.py --execute --output artifacts/support-agent/S6/<另一个全新目录>
```

下一L3b先补有限setup/reset的动作表、跨进程锁与intent/unknown持久化契约和用例，再实现原ID操作；L3c单独做真实延迟配置。当前CLI只提供register/check，不能以driver内部stop/start代替产品控制功能。

### 7.14 B07-L3b 固定操作与unknown的先行测试

F02采样修正先行用例（R12/TC-S3-02）：已保存真实透明读取证据`B07-L3b-sampling-first/ordered-sampling-report.json`，worker先读running、随后网络已移除worker，原verify_manifest成员包含关系断言拒绝。先测试post-stop此竞态经一次完整重读返回exited且物理stop仅一次；controller verify同样重读且不写事件；永久owner/image/network不符两轮后仍拒绝且零变更；读取失败/daemon变化/取消不重试；二次仍不一致保持unknown。有效红后实现共享只读重采样，再相关回归和全新真实主驱动验收，旧失败原件不覆盖。

先PRD5.23/架构6.5，再分别测试journal/OS锁、有限变更适配器、controller和CLI，保存有效失败后实现。所有普通pytest仍显式research_test15434且与live串行；保留L3a全部历史产物与原断言。

| 小功能 | 先行边界 | 实际门禁 |
| --- | --- | --- |
| journal与锁 | 严格事件/plan/观察/manifest、序号缺口/prev hash/损坏尾部、非法迁移、intent顺序、fsync/发布失败、过期锁token；两个真实进程互斥/退出释放/锁文件inode保持 | Windows实际锁另配Linux文件/锁门禁，假内存journal不替代 |
| 固定启停 | 任意role/ID/verb拒绝且零发送，归属改变拒绝，固定argv，目标已满足不发送，变更超时/超量/取消客户端回收，实际后置状态不符 | 新owned资源实际start/stop，15秒预算不小于8秒grace；不声称超时取消daemon |
| 状态机 | intent提交前零发送；每步重验；同请求重放/冲突、同场景重复/跨场景拒绝、F02 worker自行退出、unknown新reset、崩溃/取消/保存失败、原unknown记录保持 | 真实CLI依次F00–F03 setup/verify/reset、原ID与新任务，控制事实不当模型质量 |
| CLI | parser必填稳定request_id、F04/自由命令拒绝、只读verify实际false、安全错误和默认Proactor、不调用模型/PG | 真实独立进程，记录完整资源及清理；L4诊断门禁仍另做 |

reset的idle表示容器目标状态匹配，服务readiness明确not_checked；实际新任务需等待并验证真实服务就绪，不能偷换成Running成功率。需要更强就绪检查时先复现实际失败再修规格/测试，不能编造已恢复证据。L3c、L4、人审/实验/部署交付继续保留。

L3b进行中记录（未验收完成）：中性契约完整运行114失败/7通过，首轮root子进程等待夹具在stub返回时未退出而中断，修夹具后重跑，原中断不计业务红。核心121通过后root追加intent事实遗漏/idle漂移空复位两项直接红再修；相关192通过，再追加旧请求重放必须符合当前状态一项直接红再修，相关193通过。完整后端2117通过/3平台skip/238.49秒，5既有Alembic提示与Ruff通过。之后实际发现Docker29.8把旧--time弃用提示写stdout，root先只读help核实，再2失败/1回归后改--timeout8；相关193通过，该单字符串修正后最终完整回归仍待本片收尾。

真实first中F00/OS锁通过，F01实际worker停后严格ack拒绝并保留unknown，全部本轮资源/PG匿名卷已清。second中F00/F01的setup/verify/reset和新业务任务均过，F02停Redis后身份/拓扑校验拒绝、unknown保留，资源也已清；当时未确定guard根因，两次原始目录`B07-L3b-live-first/second`保留。Linux独立`B07-L3b-linux-journal-first`已通过真实fcntl进程互斥/退出释放、永久锁inode、4事件原始hash链、坏尾拒绝/旧bytes、lock symlink/outside和临时根移除；单无网络只读容器已清，14文件checksum复核。该IO结果不代替F02/F03主门禁。

后续透明实际采样`B07-L3b-sampling-first`直接证实：order31 worker仍running，order35网络已没有worker，原verify_manifest的running子集断言拒绝。先新增13项测试并保存9失败/4已有正确；其中5项永久身份不符的红仅是重读次数契约，不表示原身份拒绝失效。实现故障层最多一次完整只读重采样，原verify_manifest/register/check和物理变更不重试；相关206通过/17.69秒。最终当前代码完整后端2130通过/3平台skip/259.89秒，Ruff通过，前端未改未重跑。

真实third已通过：四场景setup/replay/verify/reset/reset-replay、26次独立CLI、同完整容器ID、每次reset后全新业务任务，以及真实OS锁冲突/退出释放、实际stop后exit78/unknown旧请求拒绝/新reset、旧journal原始bytes和manifest保持。F03使用持久匿名卷且reset后无重新bootstrap。七资源及卷均按归属清理并核对absence；third182文件、first106、second124、采样95及Linux14文件checksum均复核。见[L3b汇总](../artifacts/support-agent/S6/acceptance-B07-L3b.json)和[真实故障验收](../artifacts/support-agent/S6/B07-L3b-live-third/acceptance.json)。该切片仅关闭固定控制/恢复门禁；L3c/F04、L4模型诊断/观察包、人审60/gold、当前Support正式实验、干净部署及视频简历继续待做。

### 7.15 B07-L3c真实F04的分片与先行测试

先PRD5.24/架构6.6，再L3c1→L3c2→L3c3实施。映射R12/R14/R15及TC-S3-02/04、TC-S5-05；普通pytest和实际live串行，保留L3b原件及旧驱动/冻结断言。

| 小片 | 先行可执行用例 | 实现与验收 |
|---|---|---|
| L3c1文件/下游 | 独占初始化、同进程0→5000→0、坏JSON/重复字段/错实例/1024边界、链接/目录/FIFO、替换前失败旧内容保持/替换后失败不猜结果、资源清理；两路由重读、503不fallback、健康语义、取消/已开始等待不被reset追溯改变、环境配置及日志 | DelayFile及factory正式接入；相关回归；文件/确定性传输不当真实5秒故障通过 |
| L3c2绑定 | 原CID/manifest/目录identity/RO目录mount，RW/单文件/错实例/额外挂载拒绝；绑定不覆盖、锁内写 | 私有binding及固定Mount读取，manifest/v1公开检查不变 |
| L3c3控制/真实 | v1/v2混合raw链、binding漂移、intent写失败、替换后退出unknown、未知请求不重发、新reset清零；delay5000时F00 false | 固定F04/清零CLI及v2事件，独立真实驱动先冻结断言，再验约5秒HTTP、真实worker保存downstream_timeout、原ID复位后新任务和资源清理 |

L3c1记录：先新增58个参数化用例，最小可调用空契约后50失败/2已有正确/6skip；其中部分文件用例因未初始化级联失败，不全部计独立业务红。初hardlink夹具把缺文件误判环境不支持，已移出skip保护，后续真实hardlink通过，5项真实平台skip单列。实现后root追加fdopen失败/close也报错两例，实际1失败/78通过/5skip，修复两项清理独立尝试后79通过/5skip。路径NUL/非法Unicode再2直接红（Windows原行为错误分类为missing，不虚称本机已复现500），拒绝后最终相关81通过/5skip/7.59秒。全量2187通过/8平台skip/260.51秒，5既有Alembic提示；Ruff通过，前端未改未重跑。

Linux实际`B07-L3c1-linux-files-first`首次通过：2断言+2helper及常量先冻结，4AST与父驱动保持。单无网rootfs/src只读、16MiB tmpfs容器验证16项文件事实和6类实际fd关闭/进程fd数，含本机跳过的symlink/FIFO/替换后目录fsync错误。初始化/同reader0→5000→0、字节边界、替换前旧bytes/替换后新值、outside hash/mtime、临时目录清理均过；容器完整ID按归属清理并确认absence，12文件checksum已核对。冻结前已纠正fd可正常复用数值这一约束，冻结原件不改。见[L3c1汇总](../artifacts/support-agent/S6/acceptance-B07-L3c1.json)。ASGI等待为受控边界，不计实际5秒HTTP/worker/F04或模型质量通过；绑定、v2控制与部署挂载仍待L3c2/3。

### 7.16 B07-L3c2目录绑定的先行测试

映射R12/R14/R15、TC-S3-02/04与TC-S5-05。先PRD5.25/ARCH6.7，再可执行测试及有效红：绑定严格字段/UTC/精确整数/原始hash与16384字节/重复键、独占存取/坏尾/链接/资源清理；固定Mounts argv/完整ID/输出白名单/取消；正常bind/check、RW/单文件/错source/目录identity/源别名和目标父子遮蔽、其他已登记服务共享配置或control目录、manifest切换/未知journal/锁冲突与文件写失败；prepare不覆盖/目录隔离和CLI参数、无模型/DB/自由命令。先中性可调用契约留证，不把级联fixture失败全算独立业务红。

实现后相关及必要全量回归、Ruff、文档检查与源码留证；当前片不提供故障变更。已有真实inspection只证明当前DockerDesktop的原生WindowsSource表达，不泛化到其它翻译规则。新绑定的真实整体挂载/5秒HTTP/worker/reset留到L3c3新驱动验收，不把本片确定性Docker响应当真实Docker通过。旧manifest/v1记录和所有冻结驱动保持。

L3c2实施记录：先78项中的初45项store/CLI空契约运行36失败/6已有正确/3平台skip，部分文件为stub级联，不全计独立红；store/CLI实现后加host空契约实际31失败/42通过/3skip。host实现后73通过/3skip，相关477通过/10skip。独立复核定位最后一次await内部manifest变化仍可保存/返回旧绑定；先bind/check两项直接红，再采样前后均重读manifest，最终相关479通过/10skip/28.35秒、全量2262通过/11skip/239.79秒，5既有Alembic提示。Ruff两项import格式/unused修正不计业务红。新增共78个展开用例，v1事件未增码或重写。

真实`B07-L3c2-cli-prepare-first`通过两个独立CLI进程：首次仅创建delay0，另由本轮未挂载fixture设5000后重复prepare exit2且原bytes保持，private-control未创建。固定挂载读取在保留test PG容器做实际只读采样，前后投影状态相同，未新建Docker资源；CLI两断言先冻结且AST保持，4模块当前hash与6证据checksum核对。另保留早先只读投影原件。此证据不包含新Lab bind/check、Linux绑定文件边界、F04、模型或部署；这些继续在L3c3/后续门禁验证。见[L3c2汇总](../artifacts/support-agent/S6/acceptance-B07-L3c2.json)。

### 7.17 B07-L3c3版本化控制与真实F04

映射R12/R14/R15、TC-S3-02/04与TC-S5-05。按PRD5.26/ARCH6.8先行：a) v2类型/计划/目标、mixed raw链与锁内capability；b) 共享锁内绑定观察与正式Controller bound流程；c) CLI/Compose及真实新绑定/F04/复位，补Linux绑定文件门禁。每片可调用中性契约先跑实际红，不全把stub级联计独立缺陷；相关回归后继续整体闭环，不因某片通过关闭完整F04。

关键用例：旧v1 bytes/mtime与行为保持；v2精确值/归属/hash/5步；版本降级/请求中途切换/缺或漂移binding拒绝；锁释放/跨root或manifest/重入；delay5000时F00–F03 false；idle仅delay漂移可清0、容器漂移拒绝；intent失败零写、替换后保存/观察失败unknown、同ID不重发、新reset/旧bytes不改；容器返回v1观察不得直接写v2；取消和最终采样manifest变化。CLI无binding F04拒绝，目录只挂下游且不自动创建。实际新驱动先冻结断言，再真实约5秒HTTP、真实worker2秒预算失败/原failed保持、reset新任务及精确自有资源/卷清理。pytest与actual live串行，旧证据/演示库/卷保持。

#### 7.17.1 L3c3实际红绿与真实验收（2026-11-24）

先规格，再四个新测试文件共86项。wiring首次fixture导入错误单列，不计业务红；修正后10项业务失败。journal/observe中性可调用契约49失败/2通过，含stub级联，不全算独立缺陷；新旧journal先88通过。observe/controller接线阶段22失败/29通过，完成每操作独立bound上下文后相关148通过/18.83秒。完整后端2348通过/11平台跳过/255.42秒，5条既有Alembic提示保留，Ruff通过。所有pytest显式使用research_test15434，且与实际验收串行。pyyaml改为显式直接依赖，锁定209包的name/version集合未变。

Linux `B07-L3c3-linux-files-first`实际通过12组文件边界，包括路径拒绝、独立清理、非canonical v1原bytes/mtime保留、混合raw链、上限、降级与binding漂移；16项checksum复核一致，临时容器已清理。它只证明Linux文件IO，不冒充新应用部署。

主实际`B07-L3c3-live-first`首次通过独立prepare→六服务→v1前缀→真实bind/check→F00–F04的setup/replay/verify/reset/replay，每次复位另有新任务完成。F04通过原下游容器内真实loopback HTTP分别测/probe和/work；worker真实发布/消费后保存failed/downstream_timeout，reset后旧failed保持且新任务成功。实际DelayFile更新后进程exit78，原请求拒绝重发，新reset关闭unknown并清零；旧journal原bytes、manifest/binding及原完整资源ID保持。七资源和PG匿名卷按归属清理并核对absence；240项checksum复核一致，冻结19函数AST/常量与原父driver保持。新应用镜像以完整不可变ID记录，旧镜像保留。

见[L3c3汇总](../artifacts/support-agent/S6/acceptance-B07-L3c3.json)与[真实五场景收据](../artifacts/support-agent/S6/B07-L3c3-live-first/acceptance.json)。本片没有模型调用、Agent数据库访问或浏览器验收；Compose只通过配置检查，未完成用户Compose整体干净部署。下一L4先补单个F00真实观察包的规格和测试，再按场景扩展，不把控制收据当Agent观察，也不把同一个普通F00包绑定到所有F00题。随后继续runbook/policy、人审60题/gold、当前Support实验执行分支、正式模型和部署/视频/简历；整体目标仍未完成。

### 7.18 B07-L4a：首个真实诊断观察包

映射R08/R11/R14/R16及TC-S3-02/03/06、TC-S4-06、TC-S6-01。先PRD5.27/ARCH6.9，再可执行测试的有效业务红：真实图形态往返/原result保持；错误观察保留；重复ID、环境/任务不符、未知工具/参数、时间不符、hash损坏、控制答案/凭据字段、非严格JSON/大小边界、已存在导出目录与半成品拒绝。对有效输入的最小可导入契约运行目标断言失败，不能把缺模块当业务红。

实现纯构建/校验与固定文件导出后跑目标和相关回归。再新actual driver，先冻结纯断言，复用新独立Lab资源，采样真实MCP六工具与新任务HTTP/PG/结构日志；公开包从SDK实际结果构建，私有控制收据不导入。证明环境/时点/同任务及必要生命周期关联、包可重载、公开无本轮凭据或控制答案，最后精确资源/卷清理；不改旧冻结driver，不与pytest并行。

首包只支持普通健康抽样（候选dev-diag-03的证据准备），本片不自动绑定题目、不人工签署，不称模型诊断完成。后续扩展五场景及恢复/变体观察包、runbook/policy，再准备真实人审、当前Support实验分支和模型/浏览器/部署交付；整体目标保持未完成。

#### 7.18.1 L4a实际红绿与真实验收（2026-11-24）

先三规格与可导入中性契约，目标84失败/1通过；包含导出级联，不全算独立业务红。首实现85通过/0.82秒。root再补status为list/dict及父目录被文件占用，实际3失败/88通过；审查补7类实际SUPPORTLAB凭据字段，实际10失败/88通过，再修类型检查、错误分类和凭据字段拒绝。重复JSON字段/目录冒充数据文件为新增回归，未伪造先红。最终新增98项，相关190通过/8.67秒，完整后端2446通过/11平台跳过/254.06秒，5条既有Alembic提示；Ruff通过。Ruff首次测试lambda变量绑定提示已修，不计业务红。

新actual driver先冻结7断言+4helper，再补夹具，保留11函数AST/旧常量/旧driver链。`B07-L4a-live-first`首次通过：独立新六容器/网络和真实绑定、单个新任务完成、同一DiagnosticMCPClient连接的六工具原结果、同任务六个worker生命周期事件与HTTP/PG/direct logs交叉核对。包含6观察/1任务，5473字节，产品API实际build/validate/export/load均通过；公开两个文件不含本轮凭据、完整资源ID、绑定hash或私有目录。7资源及本轮PG匿名卷按归属清理并确认absence。Lab沿用不可变7034e044...镜像及原应用/锁证明，新观察包模块仅在宿主执行并记录source hash；不把旧镜像称为包含新host模块的部署。

见[L4a汇总](../artifacts/support-agent/S6/acceptance-B07-L4a.json)、[公开观察包](../artifacts/support-agent/S6/B07-L4a-live-first/public-package/package.json)与[实际收据](../artifacts/support-agent/S6/B07-L4a-live-first/acceptance.json)。该包是历史正常采样，不代表已清理环境的当前状态；未调用模型、未访问Agent数据库、未绑定候选或改gold/人审、未重跑前端/浏览器。下一先补其余故障及必要恢复/变体包，再runbook/policy与明确绑定，人审、当前Support实验分支、全量向量索引、真实模型/浏览器和部署交付继续待完成。

### 7.19 B07-L4b：四故障及恢复观察包

映射R08/R11/R12/R14/R16及TC-S3-02/04/05/06、TC-S4-06、TC-S6-01。先PRD5.28/ARCH6.10，再新实际驱动的纯断言：7条实际SDK观察/六工具及两个日志不覆盖、公开包原结果/时间/归属/任务/hash、F01积压/无响应、F02投递未知/连接错误、F03仅连通与503、F04两种不同预算的超时、原任务/旧失败保持、新任务与全工具恢复、8包私有索引及精确清理。先冻结函数AST/常量后才补资源夹具；沿用已通过的L4a产品实现，若无产品改动不重复全量pytest或伪造功能红。实际缺陷须先复现测试再修，所有首次失败证据保留。

执行时单独新建自有Lab，保持真实SDK连接、原资源/持久卷，顺序F01→reset→F02→reset→F03→reset→F04→reset，故障及恢复各导出一个包，8个公开UUID目录。恢复窗口先于reset，F02原请求显式重试，F03不bootstrap，F04保留独立after快照。完整冻结链、当前host模块与镜像Lab代码分别留证，所有调用和工具错误实际记录；pytest与actual串行。

通过只关闭这些最小故障/恢复样本，不声称覆盖全部24诊断题的独立变体或模型决策。后续补问题所需变体、runbook/policy/题目绑定、真实人审、当前Support评测执行分支和全量向量索引，再正式模型/浏览器/部署/视频简历；整体目标未完成。

#### 7.19.1 L4b实际验收（2026-11-24）

先三规格，再12个断言和5个helper冻结，17函数AST/原常量保持后才补夹具；root dryrun和Ruff通过。复用L4a未改的产品模块，没有新产品缺陷或业务红；不重复全量pytest，引用L4a2446通过/11skip基线。新实际驱动`B07-L4b-live-first`首次通过，13独立CLI、同MCP客户端/session的56调用，8个公开UUID目录各7观察，合计50393字节；错误原样保留。305项checksum已复核，源码/冻结证明和原parent driver保持。

| 故障 | 实际观察与恢复事实 |
|---|---|
| worker停止 | PG accepted/published、Redis单条原消息、MCP no_response；reset后同任务完成，新任务完成 |
| Redis停止 | POST503/broker_publish_unknown、PG accepted/unknown；queue为probe_timeout、worker为probe_unavailable；reset后原行保持，原请求显式重试同task/accepted_at完成，新任务完成 |
| PostgreSQL停止 | POST/GET503/storage_unavailable、MCP probe_unavailable；恢复后原完成行不变，被拒request计数0，新任务完成；没有证明计算后写失败、数据丢失或补写 |
| 下游延迟 | 实际HTTP约5.0152秒、worker2007ms保存downstream_timeout，MCP为独立probe_timeout；独立failed_before/failed_after一致，新任务成功 |

所有恢复包先于reset开启窗口，两个日志调用分别与直接文件同窗过滤对应，没有覆盖前条观察。四恢复包全部工具正常；manifest/binding原bytes及MCP StartedAt保持，journal为2v1+52v2原raw链。七资源及本轮PG匿名卷精确清理并核对absence。现场扫描本轮真实凭据与私有标记，secrets按设计未保存，事后不使用dummy凭据复演。

见[L4b汇总](../artifacts/support-agent/S6/acceptance-B07-L4b.json)及[真实收据](../artifacts/support-agent/S6/B07-L4b-live-first/acceptance.json)。公开包是历史采样，不是已清理环境的当前状态；控制索引只供operator审阅，不能导入Agent资料。没有模型调用、Agent数据库访问、候选/gold/人审改变或完整Compose部署。下一先做中性命名的组件手册和只读政策，再按各题证据需求补变体/绑定，不把一对最小样本硬绑全部同类题；正式评测旧栈/完整freeze、全量向量索引、真人审核及模型/浏览器/部署交付继续待做。

### 7.20 B07-L4c：组件手册和本地资料导入

验收预检勘误：首次actual在写库前失败，旧冻结v1的盘符正则把support-manual://中的末尾字母加冒号误判为绝对路径。保留原driver、冻结17函数及first失败原件；新v2只修盘符起始边界，单列真实清单接受的业务红和两种盘符仍拒绝的回归，再冻结v2并以fresh second运行。不得放宽来源URI精确值、其余断言或修改手册来掩盖该夹具问题；这不是产品导入缺陷或成功的实际获取。

映射R01/R02/R03/R11/R14/R16、TC-S1-01/02/04/05/06、TC-S2-03/04/06、TC-S6-01。先PRD5.29/ARCH6.11，再可导入契约和有效业务红：全清单形态/重复/越界/链接/字节hash/源码依据预检；最后一项坏文件仍零DB；真实PG正式解析/chunk/原文Unicode定位；重复/更新/旧版本保持/跨用户隔离；失败逐项安全记录及重试；完整记录不覆盖；CLI预检和明确本地来源。源码手册内容在测试用例明确后编写，不把静态文档存在当入库/向量化完成。

实现后目标/相关及必要全量回归、Ruff。新actual driver先冻结纯断言，再在独占schema以真实WebTools获取原15官方清单，加6项目手册并重复导入；使用实际Qwen tokenizer，不调用模型。核对21 Support版本/原始及解析文件hash/chunk定位、无legacy写入、关键词实际召回、重复不产生artifact和版本、记录及snapshot/源码手册一致。独立CLI至少一轮本地导入，账户/目录/schema归属明确并保留供后续向量化。该actual与pytest串行；旧A4/旧driver/旧清单/全部证据不覆盖，网络失败不得用旧字节或fake获取冒充首次实际成功。

候选绑定、观察包对应、真实模型索引/gold/人审和正式实验仍分片处理；新21资料库keyword_ready不能计向量质量或模型诊断通过。后续先依显式资料与观察证据准备候选评审，再修当前Support实验与freeze完整性、真实模型/浏览器/干净部署和面试交付。

#### 7.20.1 L4c实际验收（2026-11-24）

先三规格和可执行测试，CLI单项parser红、接中性stub后11红1过；合并79红1过3skip含级联，不将全部失败称独立业务红。首实现80过3skip；元数据5红、Unicode单行6红、并发创建source后首标题覆盖1红分别留证并修复。连续中文无embedding召回和向量发布前后词项改变两项实际PG先红，再统一解析/索引分词；最终相关164过3skip，完整后端2540过14skip/261.30秒/5既有Alembic提示，Ruff通过。3项新symlink用例因本机创建权限跳过，Linux链接部署门禁仍待验；其余11skip是既有平台基线。

actual首次因冻结v1盘符正则误识合法URI在写库前失败，保留原driver及冻结；新增1红2过，初修又暴露JSON换行转义影响盘符判断（2红1过），改扫描原始title/正文后3过。第二次仅在只读A4连接前失败：多项libpq options不应通过URL查询编码传递；诊断经关键字连接实际只读，新增1红3过后只修v3夹具，4项契约通过。两次均无新schema和资料获取，不记产品业务缺陷。v1/v2 driver、三个冻结版本及失败原件均保留；最终17函数AST与最终冻结v3一致，父driver不变。4项是全量之后新增的验收脚本测试，单列结果，不冒称重跑全量2544项。

`S6/B07-L4c-corpus-third`真实通过：15次实际WebTools获取均成功；独立CLI首导6手册exit0，服务复导全部行及文件hash/mtime不变；已有输出的第二CLI exit2，记录及DB不变。共21 source/version/job、42 artifact、7596 chunk，全部持久化terms且无embedding/legacy资料或run写入。真实Qwen sizing估算用于分块，不是模型推理。指定worker手册查“队列”得8条且Unicode/版本定位通过，第二个实际注册用户得0条；这一查询不代表全部检索质量。

115项checksum已逐项核对，原输入与host源码保持，A4的source/version/artifact三表及原文件hash/mtime前后相同；public全部base table摘要保持。新独占schema `b07l4c_58547e6bec1d45bba18cafff9d04555f` 和资料文件保留供后续向量化，连接已释放。没有调用模型、代签人审或改候选绑定；旧A4未索引或重写。见[L4c汇总](../artifacts/support-agent/S6/acceptance-B07-L4c.json)及[真实收据](../artifacts/support-agent/S6/B07-L4c-corpus-third/acceptance.json)。

下一步依显式21版本集补真实embedding/rerank及包含词项/分词profile的索引快照，再处理本地/官方候选绑定、人工核对、当前Support正式实验/freeze修复；真实模型五场景诊断、完整浏览器、干净部署、视频和据实简历仍待做。不能拿keyword_ready、候选题或脚本探针替代这些门禁。

#### 7.20.2 L4d：统一向量索引与可复核快照（先红后绿）

需求映射 R04/R05/R11/R14/R16，测试映射 TC-S2-01/02/03/04/05/06、TC-S6-01。先更新三份规格，再针对供应商响应类型、全批预检、旧索引保留、profile 过滤、复用和 digest 写可执行测试，实际观察目标行为失败后才实现。供应商契约必须覆盖：合法乱序重排；重复/缺失/负数/越界/bool/float/string index；非数值、bool、NaN、Inf 向量；rerank 索引与 0–1 分数；成功响应为 list/null；跨批 10+1 输入映射。

索引服务测试必须覆盖：最后一个版本无效时零 provider 调用和零写入；ready 且完整同 profile 时零调用复用；ready 但缺向量、数量错或 ordinal 缺口时不得跳过；远程等待期间 chunk 变化/来源删除时拒绝发布；事务失败保留旧索引；不同 profile 不混合检索；同 profile 改一项向量或 terms 后旧索引快照校验失败；首个失败后后续版本 `not_run`；CLI 输出存在时不覆盖、不调用模型。

实现后先跑目标红绿和相关回归，再串行运行实际 21 版本 embedding/rerank。真实记录模型、维度、分词 profile、批次、usage、调用数、失败版本和保留索引；供应商缺 key、额度或请求失败时记录 `blocked_configuration`/`failed`，不改旧索引、不用 fake 计为实际通过。完整同 profile 重跑应证明 provider 调用增量为零。最后生成新索引快照并独立验证向量、terms、profile digest；Recall@10/MRR 仍要等当前 60 题冻结及人审后统计。

L4d实施记录：供应商初始夹具类型/HTTP JSON编码错误单列，不冒充业务红；修正夹具后17失败/5通过，修复后22通过，相关26通过。首次PG测试因Docker引擎未运行产生9 setup error；整库草稿曾在有效业务红前写入，已保留为未验草稿并恢复已验L4c retrieval和中性整库入口，不追认原实现为TDD。2026-11-29恢复Docker残留runtime端点时仅改名保留两个零字节socket目录，不触数据卷；引擎恢复后发现旧auto_remove测试容器不存在且旧L4c schema不存在。新专属持久卷/非自动删除PG身份见B07-L4d-persistent-postgres.json；旧资料文件与历史收据保留，后续若重建明确标记saved-files replay，不冒充重新联网或原数据库未变。

#### 7.20.3 L4d实际验收（2026-11-29）

供应商有效17红/5过后修复；超大JSON整数及top_n另3红/22过，实际profile/安全调用审计另16红/37过；provider相关79通过。检索复用/profile隔离先2红/7过，整库中性入口32红/1过，修后相关42通过。纯摘要初始只有收集/夹具失败不计严格业务红，补29项边界红/28过再修；活动字典另1红/57过，最终58通过。PG快照中性5红后接同一RR视图，成功收据附snapshot另1红/5过；完整索引相关106通过，包含真实并发向量提交的一致性回归。CLI与完整writer14红/4过后18通过，API实际profile先1红再通过。最终全后端2715通过/14平台跳过/308.45秒/5既有Alembic提示，Ruff通过；前端未改、未重跑B06的119基线。

原临时测试PG容器已不存在且旧schema缺失；其历史auto_remove=true，不能虚构仍保留。新测试容器使用命名持久卷、auto_remove=false。实际驱动先冻结8个纯断言和原常量（SHA0ee43eca1aefc6a0b1e85aeef3cf15f088355cf83a7e858b8362fec071ff82f1），再补恢复及模型夹具；root dry-run/Ruff和四类真实百炼smoke通过。实际 `S6/B07-L4d-index-first` 首次完成，77项checksum和host源码hash逐项复核。

驱动只读核L4c原115项文件，保存文件及元数据恢复到 `b07l4d_c78a9c36fc2f4ca2abc2ad5db44f524e`，21来源/版本、42artifact、7596chunk，保留原owner/source/version/chunk ID；恢复后的资料快照精确等旧7bf2a59e...指纹，才开始计费。没有重新联网或重新解析，未恢复旧job/outbox（均0），旧文件hash/mtime和收据保持。新schema与文件/命名PG卷保留、连接已释放。

真实text-embedding-v4/1024共769批、7596输入全部校验并发布，供应商报告205851索引输入tokens且无未知总量；服务复跑21版本均reused，adapter_calls不增；独立CLI复跑21版本同样reused且adapter_calls=[]。当前索引快照包含实际float32向量、terms、输入身份和活动jieba字典摘要，多次存储重读一致。三方案实际检索各8命中，24条引用仅校验存在/原文位置，第二实际注册用户0命中；另有4个查询embedding及1个rerank，actual总调用774。完整恢复/索引/复用/检索驱动耗时585.22535秒，此值包含恢复和CLI，并非单次检索延迟。

见[L4d汇总](../artifacts/support-agent/S6/acceptance-B07-L4d.json)及[真实收据](../artifacts/support-agent/S6/B07-L4d-index-first/acceptance.json)。没有人审/gold/候选绑定、正式指标、Lab镜像重建、用户.env更改或完整部署。下一以新当前索引快照关联原官方/本地收据，准备明确来源映射的未审核评审包；再补诊断变体、完整freeze及当前Support实验执行器、真实模型五场景/完整浏览器/干净部署和面试材料。整体goal仍active。

#### 7.20.4 L4e：当前索引的未审核评审材料

映射R01/R11/R14/R16、TC-S2-03/05/06、TC-S6-01。先PRD5.31/ARCH6.13，再可导入中性契约和有效业务红：官方+本地分型校验/指纹/归属；已签署或预选gold拒绝且不清除；显式题号未知/重复/空/诊断题拒绝；来源一对多映射不猜标题；跨owner/URI/hash/version/artifact/混profile/旧索引摘要拒绝；同profile改向量/terms拒绝；恢复schema无job仍可准备但明确历史job未在当前DB验证；输入不可变。capture_bundle另先测同一RR视图，不把两个独立事务拼成一致快照。

实现后验证packet内全部新字段通过导出保留，重算指纹仍不能隐藏缺字段、少题、错误别名或当前索引关联；已有目标/并发/中途IO错误不覆盖未知文件，完整manifest最后出现。CLI再先测全输入/输出预检早于DB、无模型构造、显式题号及安全错误。实际仅只读当前L4d schema与21资料，导出36题未审包，独立CLI与文件hash/输入不变留证；24诊断题保持excluded，缺gold/语义签署不能关闭正式评测门禁。此片不调用模型、不构造虚假红或人工签名。

L4e前半实施记录：同RR bundle先1失败/6通过后7通过；新service中性32失败后32通过，未使用映射也须验证当前身份另1失败后修复；writer中性14失败/1链接权限跳过后相关47通过/1跳过。新增异常枚举和重签嵌套原文结构取得9失败/1本来正确的回归，再修；CLI中性路由2失败/21控制通过，最小成功路由后取得10项实际预检失败/13通过，正式预检后service/export/CLI/PG bundle共87通过/1跳过。真实验收driver的输出保护/完整资料目录清单先11失败/3链接权限跳过，释放连接另1失败，修后12通过/3跳过；Ruff与零资源dry-run通过，6个冻结断言及常量保持。全量回归session32247已终态exit0：2808通过/18跳过/336.03秒/5既有Alembic提示；日志S6/B07-L4e-backend-full-first.txt。实际36题service/CLI导出尚未执行，不能计为通过。

逐块见证的先行用例（PRD5.31、ARCH6.13.1）：重签snapshot→index.corpus fingerprint→index→packet后改chunk.id或保正文后缀的embedding_text必须失败；缺失/重复/版本错配的逐块见证必须失败；原样见证能复算旧chunk_digest与terms_digest；同RR并发提交不得混合两个时点。先验证这些业务失败，再实现index_witness，保L4d索引摘要与封存原件不变。完成后再跑相关及最终回归、实际只读36题导出和独立CLI；不能因当前87项通过关闭此缺口。

L4e见证实施结果：packet先11失败，其中5项实际缺口、6项因缺见证级联；core中性39失败/11通过亦含builder阻断，不能算39独立缺陷。builder与同RR接入后，中性validator实际39失败/15通过，分别到达31项纯篡改拒绝与8项packet拒绝断言，再实现严格见证核对，相关141通过/1平台链接跳过。全量session76980已终态exit0：2862通过/18跳过/341.00秒/5既有Alembic提示。之后仅补无效UTF8错误类型映射（1失败/39 deselected→修复），相关session84914已终态142通过/1跳过/60.50秒，Ruff再过；不把新增单项累加成全量2863。完整前后源码hash见B07-L4e-witness-post-full-change.json。

`S6/B07-L4e-current-review-first`首次实际通过，root session72301已终态exit0：21版本/7596chunk、42artifact、当前job/outbox均0；原115+77校验和、整个私有schema表行摘要、实际资料目录树和原候选/收据hash/mtime前后一致。服务与独立CLI各生成36题未审包（24文档+12边界，24诊断明确排除），12个来源别名组，其中政策映射为3份明确本地手册。CLI同进程证明read_only=on、provider key为空并执行真实入口；两份packet精确相同，manifest含见证fp。107项checksum、85项host源码/配置hash、6冻结函数AST及常量保持。连接已释放，原schema/资料/持久PG卷保留；无模型调用、写库、gold或人审签署。见[L4e汇总](../artifacts/support-agent/S6/acceptance-B07-L4e.json)及[实际收据](../artifacts/support-agent/S6/B07-L4e-current-review-first/acceptance.json)。

包内6道题显式保留覆盖备注：PostgreSQL监控当前仅目录/概览、Agent流式终态规范缺资料、两类版本冲突没有双版本证据、分位数缺样本、存储不可达不能推出永久丢失。来源绑定与位置通过不能当语义支持或正式gold；Linux链接权限门禁仍待补，前端未改未重跑B06的119基线。当前整体goal继续active。

后续先补完整Support实验冻结配置与测试，拒绝空actual/缺字段/嵌套变化，再采集当前Support版本与完整索引快照；将旧SourceVersion/Library/ResearchGraph实验替换为当前Support检索与Agent执行器，明确top10检索排名和模型上下文、未知usage和失败分母。CLI仍须拒绝未人审候选；所有Agent子查询强制冻结版本。诊断题另补真实观察变体与包绑定，然后60题真人核对、正式dev/freeze/holdout、独立真实模型五场景、完整浏览器、干净部署及据实面试材料，不能自动签署或虚构效果数字。

#### 7.20.5 L5a：完整检索配置与冻结门禁（已封存；L5b待实现）

R16、TC-S6-01/03，先PRD5.32/ARCH6.14。先写可执行测试并观察业务失败：完整配置成功/深拷贝；空及逐层缺字段/未知字段/NaN/类型漂移；profile与索引/owner/语料/lexical不一致；模型/提示/源码/有效检索参数或预算改动；旧freeze拒绝、完整actual精确匹配、None/{}或部分actual拒绝；选择重复/未知/诊断及holdout无所选题拒绝；候选dev只是candidate_validated而holdout不允许未审。测试夹具只能标明fixture，不签真实题集。现有reviewed_case辅助函数须保持显式空gold，不得用or默认值掩盖边界。

CLI先验证完整输入、无覆盖原件、失败清理与安全错误；正式execute在接新Support执行器前不得进入旧成功路径。目标通过后跑相关和完整回归，验证真实60题仍未审核且正式入口在模型调用前拒绝。此片不运行正式质量实验、不修改用户.env/旧材料。下一L5b采集当前Support实际配置、实现新检索比较执行器及限额，逐项对照本契约，不能把L5a的声明校验当实际配置证明。

L5a已封存：配置中性deepcopy先99失败/2通过；冻结及旧行为迁移先48失败/40通过（包含schema变更与原控制，不是48独立缺陷）；CLI先18失败/12通过，含parser缺参数及中性writer级联。实现完整schema/新wrapper/selection/精确比较、原子输出及旧成功路径拒绝后，相关219通过。旧reviewed_case夹具显式[]被or替换已先观察失败，再修为只有None补默认。新增Python容器归一化和非法split提示4项实际失败后修，相关223通过；发布后临时文件清理失败1红/1本来正确的fsync回归，再独立修冻结发布器，相关225通过/3.98秒，Ruff通过。根进程完整回归已终态3076通过/18跳过，独立CLI实际门禁已通过；此片仍不生成正式模型指标或签署真题。

L5a实际结果（2026-11-29）：配置声明先99项业务红/2项原本通过，freeze迁移先48红/40控制通过，CLI先18红/12控制通过；实现完整schema、版本化freeze、精确canonical比较、selection、原子无覆盖发布和旧execute阻断后，相关225通过/3.98秒，Ruff通过。全量session45321已终态exit0：3076通过/18跳过/343.64秒/5既有Alembic提示。独立 `tests/live/support_freeze_gate_check.py --execute` 运行5个真实 `python -m techresearch.cli` 子进程：dev候选返回candidate_validated且formal_ready/runtime_verified均false；正式execute、support-freeze、holdout候选和已有输出覆盖均安全退出2。子进程无provider/MCP配置，使用不可用数据库哨兵，未连接数据库或模型；60题候选原文件、当前源码/锁文件和mtime/hash前后一致，无有效freeze或签署产生。实际收据见[L5a门禁](../artifacts/support-agent/S6/B07-L5a-freeze-gate-first/acceptance.json)。

L5a交付范围是声明和门禁校验，不是运行时配置证明。下一L5b要在当前Support实际数据库/索引同一视图、Settings和真实适配器代码上采集完整配置，校验源码/锁/提示摘要与生效搜索参数，再先写新检索执行器测试并实现vector/hybrid/hybrid_rerank固定top10、模型上下文、失败分母和usage unknown。执行器必须强制version_ids和index fingerprint，禁止旧Library/ResearchGraph路径。之后才能进行60题真人核对、真实gold、dev/freeze/holdout、诊断变体、五场景模型、完整浏览器、干净部署和面试材料。

#### 7.20.6 L5b：实际配置采集与新Support执行器（进行中）

先行测试覆盖配置采集、当前索引/源码绑定和内存执行器：配置采集先导入失败后13项通过；新执行器三方案、scope/version强制、top10去重、上下文8、失败分母、usage unknown、gold空/N/A及scope drift共11项通过；CLI路由/门禁相关255项通过，Ruff通过。全量session80765终态3106通过/18跳过/338.05秒/5既有Alembic提示。

真实只读配置采集已执行：`support-runtime-config`使用保留的research_test私有schema、21个明确版本和原资料目录，生成[实际配置](../artifacts/support-agent/S6/B07-L5b-runtime-config-first.json)及[收据](../artifacts/support-agent/S6/B07-L5b-runtime-config-first-receipt.json)。结果严格通过support-retrieval-experiment-config-v1，当前index fingerprint与L4d一致，embedding为text-embedding-v4/1024、词项profile为实际jieba，源码摘要覆盖86个src Python文件；没有调用模型、没有导出key、没有生成freeze或正式指标。

下一片先补真实执行器的端到端测试：从当前Support实际bundle精确采集配置，三方案检索显式固定version_ids和limit=10，模型上下文最多8，记录失败分母和unknown usage，输出新实验结果；执行期间索引指纹变化必须失败。正式60题仍未审核，不能直接启动质量实验；需要先完成gold/coverage及诊断观察包。

L5b真实执行器smoke（2026-11-29）：使用实际配置、当前21版本Support索引和新SupportRetrievalExperimentRunner，对一个演示问题顺序执行vector、hybrid、hybrid_rerank。三行均完成真实百炼embedding/qwen-plus回答，hybrid_rerank另调用qwen3-rerank；每行保留10条召回、usage和回答，状态均为partial并显示模型缺口。PG连接显示transaction_read_only=on，未生成gold、人工标签或正式指标。见[smoke收据](../artifacts/support-agent/S6/B07-L5b-executor-smoke-first.json)。这证明新执行器能走真实适配器和冻结索引范围，不证明Recall/MRR、语义引用支持率或正式题集效果。

#### 7.20.7 L5c：人工审核/gold机械校验（进行中）

先行测试覆盖未审核拒绝、人工审核人和时区时间、source/version/artifact/chunk、Unicode正文区间、quote/page/provenance、重复gold、题型规则、诊断题禁止混入和无覆盖发布；实现 `support/review_finalize.py` 后相关19项通过。该模块只验证人工已经填写的声明，不生成审核人、时间或gold；当前真实60题仍未审核，L5e review packet保持unreviewed。全量后端3126通过/18跳过/363.91秒/5既有Alembic提示，Ruff通过。

L5c补强进行中（R16、TC-S6-01/03；先PRD5.33、ARCH6.16）：旧19项测试未覆盖原包信任基准、逐点覆盖和实际冲突证据，不足以关闭审核门禁。先写原包缺失/改题重签/改必答点/改来源/错误schema、决定与逐点缺口缺失、畸形gold安全ValueError、本题来源限制、布尔页码、双版本冲突与资料不足等用例。writer先测输出存在优先、暂存/中途发布失败、并发占用、未知文件保留与原异常不被清理覆盖；CLI先有可调用中性路由，再观察真实业务断言失败，拒绝测试不能仅因argparse缺命令就算通过。

补强后接离线 `support-review-finalize --source --input --output` 并验证无配置/数据库/模型调用，实际未审原件hash保持。相关回归与必要全量结果另留新记录，不修改历史红绿。然后由人工真正填写并复核文档题gold、无法回答题缺口和冲突来源；诊断题另需观察包绑定。通过后才能生成正式freeze和dev/holdout结果，不能把L5c fixture当人工签署。

本轮补强记录：CLI中性路由后5项业务失败；新schema首次14失败/61通过主要受旧包字段门禁影响，不算各项独立验证。仅接新schema与去审核投影后取得41失败/34通过，确实到达原包绑定、改题重签、缺决定/逐点证据、畸形gold、本题来源及writer错误断言；机械契约修后68通过。追加冻结、JSON和writer/CLI用例先64失败/13通过，再140通过/5个writer失败；两个摘要/预检缺口先2失败，writer发布修后新增gold格式/时区28失败/81通过，删除全部新审核字段降级另2失败。各轮重叠用例不能相加为独立缺陷数。

实现独立source基准、逐点缺口、共享严格gold/人工元数据与正式冻结fail-closed；当前source_bindings或gold_bindings存在时也要求新审核声明，不能通过只删除三个新字段退回旧校验。writer使用同文件系统os.link无覆盖发布、原子独占创建、文件身份/正文复核及manifest最后提交；故障注入同步到link/open，原业务断言保留。已发布文件被外部替换时保留外部内容；清理只处理本次仍拥有的文件，次生清理错误不覆盖主异常。review.md包含实际审核决定、逐点证据和缺口。

相关293项通过/228.00秒，Ruff全src/tests通过；日志 `S6/B07-L5c-review-finalize-related-second.txt` 和 `S6/B07-L5c-ruff-final-first.txt`。全后端session74024已终态exit0：3286通过/18跳过/574.25秒/5既有Alembic提示，日志 `S6/B07-L5c-hardening-backend-full-first.txt`。之后只更新文档/验收记录，未再改产品或测试代码。全部新签署是测试临时/内存fixture，真实L4e包和60题原件没有签署；本轮未运行模型、浏览器、前端或正式质量实验。

独立4项CLI门禁实际通过：真实未审包拒绝、缺原始包拒绝、已有目标先于输入读取拒绝、非法UTF8安全拒绝；均为真实 `python -m techresearch.cli` 子进程、exit2。既有目标marker保留，L4e packet/review/manifest和候选题hash/大小/mtime前后一致，原L4e文件仍匹配历史manifest，60题及36题包仍全部未审核。此验收仅验证拒绝及原件保护，不代表真人审核或模型效果。收据见[CLI门禁](../artifacts/support-agent/S6/B07-L5c-offline-cli-gate-first/acceptance.json)，完整本轮记录见[L5c补强验收](../artifacts/support-agent/S6/acceptance-B07-L5c-hardening.json)。当前无活动pytest/live handle，不重复旧进程。

#### 7.20.8 L5d：Support真实实验执行闭环（待实施）

L5b仍为原型：实际Support检索类没有可选index_snapshot_fingerprint属性，不能据smoke认定已执行漂移拒绝；声明中的300秒/3次调用/12000 token尚需实际强制。正式CLI尚有旧模块导入、文本提示配旧JSON schema、收费后才检查输出及旧提示/引用摘要问题。下一先同步规格并写失败测试，再接同一RR视图的索引核对与实际召回、真实适配器/提示/安全usage、预算和引用检查、所有失败行指标分母，以及独立无覆盖结果提交；配置须按修改后的真实代码重新采集，保留旧收据。

优先测试：已有输出/配置及scope漂移在外部调用前拒绝；同profile改向量/terms/输入及核对后并发修改；受控HTTP真实SDK的回答/用量；请求恰好/超过预算、超时与清理；未知/错位置引用降级、失败保留Recall/MRR键；并发占用/发布失败和manifest前变化。正式入口之后仍需验证完整reviewed包来源，旧无新字段兼容题的机械通过不认证真人或资料位置。先一题三方案真实smoke，再由真实人工gold支持正式dev/freeze/holdout；不能用smoke代替质量实验。

##### L5d1：同视图核验检索（进行中）

先PRD5.34/ARCH6.17，映射R05/R11/R14/R16、TC-S2-03/05/06和TC-S6-01/03。先写真实PG用例：三方案SQL、相同profile下向量/词项/输入漂移在查询embedding前拒绝、scope/profile越界、核验后真实另事务提交向量/标题/删除、RR和read_only及连接归还；再写runner强制search_verified、索引内部摘要和双快照关联、失败指标及无回退。新模块先可导入中性契约，观察目标行为失败，再提取capture_in_session/候选SQL并实现核验服务、接入runner。旧runner双参数模型适配暂留并明确未完成，不以其夹具通过代替下一片真实文本/预算/引用验收。

实施记录：中性检索和旧runner先38失败/12.65秒，其中并发测试受空基线阻断，不能当独立并发红。正常核验/召回入口和runner批次接入后32通过、6项真实并发/只读失败；随后调用方READ COMMITTED另1项业务红。共享只读RR与SQL候选提取后59项通过；追加等待embedding时外部修改版本列表1红，取消释放事务原已正确记1回归。冻结scope独立复制后，索引/检索/见证/执行器相关146通过/35.38秒，旧runner夹具迁移保留业务断言，Ruff全src/tests通过。

真实检索验收session7798已终态exit0：新driver `tests/live/support_verified_retrieval_check.py --execute --output <新文件>`在保留私有research_test schema、21版本上运行一题三方案；3次真实text-embedding-v4查询、1次qwen3-rerank，共4实际尝试，未调用chat。各方案非空且最多10条命中，两快照保持冻结索引，连接readonly=on且归还。42个资料文件、ownership/旧配置/候选题/原未审包4输入hash/大小/mtime前后同，实际索引指纹前后同；收据 `S6/B07-L5d1-actual-verified-retrieval-first.json`。driver的120秒/SQL超时只是验收保护，不能替代生产预算；未生成gold、人审、正式指标，也未认证旧配置与当前源码一致。

L5d1全量session39541已终态exit0：3327通过/18跳过/5警告/38488.49秒，日志 `S6/B07-L5d1-backend-full-first.txt`；同视图相关146项先行与真实PG并发边界已通过，Ruff通过。真实检索收据见 `S6/B07-L5d1-actual-verified-retrieval-first.json`。

##### L5d2：纯文本回答、冻结引用与case预算（进行中）

先写 `tests/support_agent/test_s6_answer_adapter.py`、`test_s6_experiment_budget.py` 和runner接入用例；回答模块缺失先取得9项业务红，最小纯文本适配后回答/预算17项通过。新增索引关联、artifact/provenance类型、runner answer service和收费前输出预检后，相关CLI/runner/answer/预算49项通过；Ruff全src/tests通过。

实现 `support/experiment_answer.py`：最终目录只来自当前冻结hits，正文和位置验证通过后才调用stream_text；未知/缺失引用降级，流中断保留partial，usage白名单；`support/experiment_budget.py`在远程调用前预留case×scheme逻辑次数和截止时间；runner默认向量2次、重排3次预留，并把已核验命中/Recall/MRR保留到回答失败行。正式生产statement_timeout、完整上下文裁剪和新版运行配置仍待下一片补齐。

真实回答验收session60696已终态exit0：真实保留research_test schema执行一题vector检索+纯文本回答，1次text-embedding-v4、1次qwen-plus流式调用；回答1091字符、8条引用、无缺口、usage 2693，连接只读，索引/资料树/4份原件hash和mtime不变。收据 `S6/B07-L5d2-answer-live-first.json`；它是单题连通性验收，不是人工语义评测或正式质量指标。受影响回归139项通过/27.70秒，日志 `S6/B07-L5d2-related-final-first.txt`；回答单元17项见 `S6/B07-L5d2-answer-budget-green-second.txt`，Ruff全src/tests通过。

当前无活动pytest/live句柄。下一L5d3先测试并实现完整reviewed packet来源绑定到正式实验、配置v2（stream_text/endpoint/tokenizer/statement_timeout）、真实上下文预算和不可覆盖结果manifest；随后再跑三方案真实回答 smoke。60题仍未人工审核，不能生成正式Recall/MRR、引用支持率或简历效果数字。

L5d3已开始（R16、TC-S6-01/03）：新增 `load_support_reviewed_packet(packet, source)`，正式执行必须同时提供人工reviewed packet和独立原始未审包；先绑定校验、未审包、普通JSONL和源内容篡改测试，相关25项通过。`support-evaluate --execute`在读取题集、Settings、数据库或provider之前拒绝缺少两份packet，并用reviewed cases覆盖旧候选JSONL门禁；当前仍没有真实人审包，因此未执行正式模型评测。

L5d3来源门禁相关回归：93项通过/151.48秒，覆盖L5c review validator、正式 reviewed packet loader、旧评测门禁和CLI执行前预检；Ruff通过。日志 `S6/B07-L5d3-related-final.txt`。该片只完成机械来源绑定，不能说明有真人审核或正式gold。

配置v2切片：先行25项配置红，补齐 `support/experiment_config_v2.py` 后25项通过/0.35秒；Ruff通过。v2严格绑定 `stream_text`、chat `/v1`、embedding `/v1/embeddings`、rerank endpoint、COMPOSE_SYSTEM/citation hash、tokenizer metadata、45000ms statement timeout、12000 input tokens和vector/hybrid/hybrid_rerank=2/2/3逻辑调用上限；拒绝v1、未知字段、密钥、NaN、tuple和默认缺字段。正式 `support-evaluate --execute` 在读取reviewed packet后还必须通过v2配置校验，当前旧L5b v1 actual不能进入正式执行。配置采集和实际v2 runtime receipt仍待接通。

## 8. 替换、工程约定与交付

L5d5当前进度（2026-11-30，PRD5.38/ARCH第9节，R16/TC-S6-02/03）：新`test_s6_result_manifest.py`首轮23失败均来自缺模块ImportError，仅记入口缺失，不能作为23项有效业务红。实现基础validator/writer后23通过；只读复查另加`test_s6_result_manifest_boundaries.py`，实际10项业务断言失败后修复manifest自身hash、known usage缺计数、未知状态、指标越界/单侧N/A、独立题集矩阵漏行、重签无效v2及正常技术正文误拦截。最终33通过/2.04秒，Ruff通过；红/绿原始日志为`S6/B07-L5d5-result-boundaries-red.txt`与`B07-L5d5-result-green.txt`。writer尚未接入正式runner/CLI，形式审核仍不能由bool或fixture替代；此结果不关闭L5d5，也未宣称本次严格TDD全流程完成。

L5d5接线先行顺序：按PRD5.38扩展规格后，先测试正式CLI完整bundle、选定题/actual指纹、失败行unknown、人审题与未审答案标记、已有输出早拒绝/并发占用及writer失败释放；runner先复现errors缺字段，再补安全错误码。validator先测split/日期、独立题集hash、gold排名复算、provider嵌套与聚合、非法类型，再分别实现。相关回归通过后重新只读采集新源码完整配置，独立单题三方案以正式runner和新writer生成非质量评测包；不借此绕过正式CLI的人审门禁或代签60题。真实诊断/浏览器/干净部署按后续交付继续推进。

接线复核待补两项（先规格/测试再修）：旧scheme/ablation参数不可被正式入口静默忽略；manifest已link后的暂存unlink/rmdir失败不能撤回完整包。相应新测试在当前全量进程终态后再运行红，不并行pytest或在全量中途改产品代码；修后做目标和受影响回归，再重新采集新源码配置。

L5d5接线实施结果：配置/选题/失败分母、usage聚合、状态与日期、CLI目录发布和runner errors的先行测试实际27失败/3原正确；另有答案非法终态、质量标记与省略计数绕过的独立红。最小实现后相关222通过/21.67秒。新真实驱动32项契约中19条row业务拒绝先失败，7项输出guard初为空契约NotImplemented，6项脚手架原正确；实现后相关58通过/2.50秒。全量session76137已终态exit0：3617通过/18跳过/5既有Alembic提示/628.98秒，日志`S6/B07-L5d5-backend-full-first.txt`。

全量后两项复核先8业务失败，再改正式参数早拒绝及manifest提交后的尽力清理，相关129通过/21.48秒，Ruff全src/tests/migrations通过。此8项不在前次全量收集范围，不能累加宣称全量3625。红/绿日志`B07-L5d5-postcommit-options-red.txt`/`-green.txt`。`--output`现在为新目录，formal入口通过真实包来源与actual门禁后才运行；题目声明审核与未审答案标记分开。CLI成功路由由受控组件测试覆盖，真实60题未审，未以fixture启动正式质量实验。

当前源码完整配置二次采集session98573终态exit0，`S6/B07-L5d5-current-config-second/config.json`绑定92份源码、21版本及真实tokenizer；26表/42文件/索引与原件保持，采集无模型调用。旧first配置在参数/清理修正后实际被新driver以`declared_source_map_is_stale`拒绝，0模型调用，收据`B07-L5d5-stale-config-rejection-first/receipt.json`，不能覆盖旧配置。

新真实runner→writer验收session95557已终态exit0：`tests/live/support_result_bundle_check.py --execute --config <second/config.json> --output <新S6目录>`生成`S6/B07-L5d5-result-bundle-first/results/result.json`及manifest，receipt独立保存。三行全部completed，正文1175/1083/1027字符、各7引用、逻辑调用2/2/3，真实3 embedding+1 rerank+3 stream_text共7次尝试；重排总usage为unknown。完整当前配置在收费前重新采集精确匹配，执行前后26表/索引、42资料、源码及跟踪原件均同，连接释放；另进程重验结果validator、manifest哈希及实际key未进入输出。无gold的Recall/MRR及human_quality均null，human_reviewed/formal_quality均false。该结果关闭本片接线与真实连通门禁，不能关闭人审、正式指标或完整诊断门禁。

已将`EXPERIMENTS.md`与`INTERVIEW.md`更新为SupportAgent协议和待最终核对的面试稿，旧版本仍在archive；新文档本地链接检查通过。未声称已录视频、已跑正式实验或已完成完整产品部署。下一按下表进入L6a独立诊断前置，不继续重复旧全量或模型smoke。

本次真实单题driver session26816已终态exit0，收据`S6/B07-L5d5-three-scheme-first/receipt.json`：vector/hybrid/hybrid_rerank三行均completed，引用各7/8/8，逻辑调用各2/2/3，实际共3 embedding+1 rerank+3 chat stream。三行index/corpus fingerprint一致，tracked输入与42资料文件前后相同，连接read_only=on；本driver未重新核对全部26表，不扩大不变性声明。rerank无完整计费用量，该方案总usage保持unknown。此为旧L5d4配置下真实回答连通性smoke，不是新增结果模块后的源码冻结或正式质量实验；下一源码稳定后须新路径重采完整配置并测试正式入口/原子结果包接线。60题仍全部未人工审核，未产生正式Recall/MRR或引用支持率。

L5d5之后的真实诊断切片（计划，未实现/未运行）：先准备独立Agent运行schema和新Lab实例，Lab的随机instance与实际注册账户UUID分别验证。复制同账户的四张资料表及42文件到新schema/目录，向量与terms按原值复制、不调用模型重新索引；artifact仅重绑根目录且保持相对路径，实际重算corpus/index必须相同。checkpoint setup只见新schema，原26表、索引与文件用独立只读RR前后核对。

| 次序 | 先写并运行的测试 | 真实验收 |
|---|---|---|
| L6a：诊断运行前置 | 实例标签与账户归属分离；目标schema/目录新建不覆盖；四表关联/向量/词项、42文件及相对路径保持；坏路径/复制失败不得进入模型调用 | 新Lab、新Agent schema、实际MCP配置；原资料保持，零重新embedding |
| L6b：F00三轮 | 缺范围先澄清；补环境后正式worker接真实MCP；第三轮继承确认条件但重新采样；模型请求确实含上一步观察 | 实际qwen决策、检索与stream_text，PG事件/调用账和引用可对账，不规定工具顺序 |
| L6c：F01–F04 | 控制端oracle不进入问题/工具；每场景必要事实与时点；F03不能单凭不可达推出丢失，F04区分排队与执行超时；每次reset有新任务完成 | 新故障窗口内正式Agent自行取证，对照私有控制事实；保留原失败及负结果，不以固定采样驱动替代诊断 |

上述实时验收不代替60题人审、冻结回放对照或正式质量指标；完整浏览器断线恢复与干净部署仍须分别留证。

L6a进行中（2026-11-30，PRD5.39/ARCH9）：实例与账户的纯helper先33失败/1回归，最小实现34通过；真实继承接线先9个实际缺口红/4回归后接独立MCP配置与register/bind，fixture密码长度不符合旧断言的1失败单列修fixture，最终47通过/0.51秒。旧Lab驱动、冻结断言和旧收据未改，当前还没有本片真实Lab验收，不能把纯接线当实际MCP通过。

资料复制预检与prepare契约首轮38失败/38通过（包含Lab34绿和4个既有脚手架回归）；初始PG8项未在实现前运行，不能称严格测试先行已满足。首次PG运行6失败/2通过，主要被缺目标schema与错误schema切换阻挡，不计6种独立业务红；修正后复制/同RR验证到达目标，SQL/文件失败清理另2项失败后补精确清理。复查新增5项真正业务红：实际commit成功但回包丢失、半文件写、保留外部空目录、实际username不符、向量未走INSERT SELECT。再重构为顺序Session共享一个RR事务、明确schema/列INSERT SELECT、源文件hash复核、写前登记身份、仅清自有目录，commit开始后异常保留新资源。最终复制相关36通过/15.37秒，无模型调用。

初次实际准备session80916终态exit0，`S6/B07-L6a-prepare-first`曾复制21版本/7596chunk/42文件并建30表，原现场保留；初driver只成功路径核对源DB，未保存完整失败/文件保护，不能扩大为完整L6a通过。随后prepare执行和Lab接线受控测试实际30失败/4回归，driver补固定身份/计数、所有失败分支的DB/文件/输入/源码复核、独立连接清理、明确PGscope ownership（Lab instance=null）、结果校验以及未知资源状态保留。当前L6a目标测试除新Lab-live空契约红38项外133项通过/17.56秒；下一完成新驱动契约及新的实际prepare/Lab验收。

加强后的真实prepare session91216终态exit0：`S6/B07-L6a-prepare-second`含明确ownership.json，目标`b07l6a_cb7223e813464bbf81de0279f1f54b79`；21版本/7596chunk/42文件/30表，四表使用明确列INSERT SELECT、target artifact重绑新根、真实新checkpoint隔离。收据保存源26表/索引、42文件、所有跟踪原件与源码的前后一致结果，两engine连接归还并dispose；没有模型调用或新embedding。所有L6a当前目标171项通过/17.80秒，Ruff通过。准备是PGscope，未将其physical_instance_id当作Lab实例；独立Lab实际工具链仍待下面新driver验收，不关闭L6a整体。

新Lab驱动初始38失败/10脚手架回归后实现完整preflight与实际执行；其中输出guard为可调用NotImplemented入口缺失，非每项独立业务红。复查发现source目录与真实PG行字段和fixture不符，新增真实shape/参数衔接实际3失败/47通过后修为`sources`与`pg_row.worker_id`，50通过/0.88秒。程序不会给工具结果伪造owner字段，账户依据实际MCP运行配置和host登记清单核对。

真实独立Lab session43823终态exit0，收据`S6/B07-L6a-lab-first/acceptance.json`：新随机instance `07a964521edc461894dbe677674911e6`，账户仍为注册资料owner，两者独立；原不可变镜像锁/源码、只读probe角色、独立register/F00前缀/delay绑定均通过。新业务任务实际completed，真实SDK发现工具并调用get_worker_status/get_queue_status，两项都正常且采样时点/环境/原MCP容器ID匹配；未调用模型、未执行Agent或宣称诊断质量。前后原42文件、复制42文件、prepared/driver/helper及产品源码保持。七资源及本轮PG匿名卷均按归属清理，根独立八次Docker inspect再次确认不存在；121个checksum文件复核同。Agent clone schema和文件保留供L6b使用，原PG命名卷保持。此结果关闭L6a前置环境与账户绑定门禁，不能关闭三轮ReAct/诊断或整体S6。

L6b下一执行：先为透明Bailian入参记录/公开上下文hash及三轮事件对账写可执行测试，运行有效红后实现新显式驱动。正式worker入口串行直调，不把它算作broker投递验收；真实模型若未追问、未查必要证据或超预算则保存失败，不覆盖action、不固定工具顺序、不反复调用直到通过。第二轮需同时取得检索和实际MCP证据，第三轮继承确认条件但重新采样；至少一条MCP观察须进入后续真实decide请求，模型返回与流片段保持原样。

L6a最终相关pytest93032终态173通过/16.99秒，Ruff全src/tests/migrations通过；本轮未改产品源码，不重跑旧全后端或将173当效果指标。汇总`S6/acceptance-B07-L6a.json`，下次从prepared-second ownership读取新运行库，不以旧first或已清理Lab地址继续连接。

L6b测试先行进展（2026-11-30）：新增透明供应商入参记录、三轮真实结构对账和显式执行入口的可调用契约。首轮`B07-L6b-contracts-red.txt`为38失败/14通过：记录器9项缺审计、对账器22项未拒绝违例，属于目标行为失败；输出guard的7项为NotImplemented入口缺失，不当作7种独立业务红。覆盖原样调用/返回/流关闭/取消、请求hash、澄清持久化、历史与条件继承、工具观察进入后续decide、第三轮重新采样及事件因果顺序。缺密钥前置另2项首轮仍由execute占位触发，仅记入口证据。当前正在实现验收helper/driver，尚未执行本片真实模型三轮或声明门禁通过。

L6b首试实际失败（PRD5.40/ARCH8.1）：`B07-L6b-live-first/acceptance.json`保存qwen真实三轮：awaiting_input/completed/partial。第三轮已取得实时worker/queue观察，却反复用retrieve问实时状态，达到12次决策；不得把前两轮通过当完整多轮通过。122个checksum核对，原26表、两份语料/索引与文件保持，worker依赖恢复、双engine释放、本轮Lab及卷清理。下一先写正式图用例：相同query零重复外呼并partial、空召回仍有缺口、不同query/下一轮复查/实时工具复采允许；看业务红后加最小guard及明确的工具选择/结束指引，再回归与新路径真实尝试，不反复试到通过。

L6b当前结果（2026-11-30，整体仍未通过）：透明审计与三轮对账先行31项业务红后实现；close异常再1红/3回归、实际工具内外时点和跨轮观察ID再2红/26回归，最终helper41通过。第三轮前新业务任务先1红/3回归后接入。前置相关239通过/19.77秒；fixture闭包lint修正后28通过，全Ruff通过。没有新全后端或前端验收，不把前置239当真实效果指标。

正式图重复检索先行9项为4失败/5回归（原红日志为合法finish哨兵下实际2次vs期望1，后来fixture改无限重复，不能将旧红追称12次）；guard实现后，正式图/PG恢复/预算/worker/helper相关151通过/50.54秒、Ruff通过。system同时依据首试真实失败补静态知识/实时工具及按当前问题结束的指引。重复查询保持partial，不改写模型finish；未增大12/20预算。

第二次真实尝试`B07-L6b-live-second`在模型调用前因ContextError停止，0轮/0模型：append_user_message在conversation_id=None时会按相同标题找旧会话，继承已清理Lab的条件。新增显式新会话用例先1红/4回归，再使用create_conversation并传真实ID；相关63通过/4.92秒，Ruff通过。旧会话及second原件保留，不改产品按标题兼容行为。

第三次`B07-L6b-live-third`真实结果为awaiting_input/completed/failed。追问已新查worker、queue及logs；第4个generate返回不符合schema，正式worker持久化ProviderError“模型未返回符合规格的结构化结果”。现有公开记录没有具体字段诊断，不能猜是哪个字段、伪造修正后的action或再次试到成功。三次Lab/卷均清理，资料/原DB/源码与跟踪输入均保持，各原件独立保存。当前没有真实三轮通过或质量指标。

下一先为结构化输出校验补安全的类型/已知字段诊断（不含原输入、回答、私密推理或凭据）与预算内有界纠错写测试，区分schema错误、供应商错误和取消；真正原因可见后再实施并做一次新验收。另记录已观察到的后期FIFO裁剪放大重复采样问题，须独立先行测试最新工具事实保留，不通过加大上下文预算掩盖。新graph源码使旧L5d5完整配置过期；正式实验前重新采集冻结，当前诊断仅借其绑定索引身份，不声称配置完全可比。

L6b结构化纠错执行顺序（PRD5.41/ARCH8.2，R07/R10/R15，TC-S4-04/09及TC-S5-04/05）：先测试安全诊断的JSON/字段错误、extra注入名、未知校验码、独立副本、无原异常链；再测真实适配器一次调用/用量/finish_reason、失败和取消。观察有效红后实现该片。图纠错另测一次失败再成功、第二次失败不再修、最后决策额度、工具零误执行、完整请求预算/hash、恢复失败决定和取消/网络/存储错误不重试。按实际红绿记录，不把新增异常类型或import缺失算独立业务红。

结构化诊断及纠错当前红绿（进行中，真实验收尚未执行）：新异常、reserve_repair/invoke_repair及correction参数先提供中性可调用接口，再验证行为。诊断及driver投影首轮23失败/3回归，最小实现后供应商/原索引/上下文相关126通过/7.04秒；完整纠错上下文6项有效红后实现，相关53通过/6.02秒。专用纠错许可在真实PG首轮15失败/12回归，固定run唯一身份、跨attempt nonfresh及并发/取消修正后相关113通过/30.47秒。

正式图首轮16失败/4回归，其中取消参数实际由锁定LangGraph包装为NodeCancelledError，初始测试错误而非业务红；其余部分被第一条schema失败阻挡，不能称15种独立故障。实现后18通过/2取消夹具失败，修正为检查原取消cause/args。另v2兼容先行1失败/20回归后升级GRAPH_VERSION=v3，拒绝旧活动checkpoint而不改写其状态。正式图/PG跨attempt重放/未知结果停止及原预算相关123通过/36.41秒。三轮checker为允许一次有据纠错先1失败/32回归，再实现严格error/context/新correction hash和step/seq绑定，不把失败决策当成功观察反馈。最终本片相关152通过/10.58秒、Ruff通过。全后端session18060正在执行`B07-L6b-structured-backend-full-first.txt`，未得终态前不得称全量通过；不与真实Lab/模型并发运行。

全后端session18060已终态exit0：3959通过/18跳过/5既有Alembic提示，655.07秒。第四次真实`B07-L6b-live-fourth`session54444已终态exit1，三轮awaiting_input/completed/awaiting_input：没有结构化错误或重复检索，第三轮3决策/2真实MCP已查worker与queue，却回到初始任务根因目标，仅索取任务ID，未完成当前状态复查。没有将该结果当成功，也没有本次真实触发纠错的证据。原DB/语料及Lab清理状态保存在收据；下一按PRD5.42/ARCH8.3先明确当前question与历史背景边界，再用新路径完整三轮验收；原第四次作为真实行为红保留，不用脚本动作证明意图判断。

用户暂停停点（2026-11-30）：当前意图SYSTEM修正后的相关121通过/19.05秒，Ruff通过，未再次全量。第五次`B07-L6b-live-fifth`session69416终态exit1：awaiting_input/completed/partial，第三轮4决策/3工具取得新worker/queue观察并回答状态；但引用了不在本轮catalog的历史D编号，最终gap“回答包含不存在或未提供的引用编号”。原始回答和实际O1/O2/O3保留，未伪造补齐D引用，不能宣称完整三轮通过。结构化纠错本片的PG/受控供应商门禁已过；第四、第五真实未发生schema失败，不能将它们当真实纠错效果验证。两次Lab/卷清理、原DB/语料/source/tracked保持。已停止开发和新模型请求；恢复后先为本轮证据catalog与历史引用边界写用例，再实现修正并真实验收。ContextBuilder最新工具观察保留仅有只读设计，尚未实施。

L5d4（进行中，PRD5.36/ARCH6.20，R05/R11/R15/R16，TC-S4-09/TC-S5-01/06及TC-S6-01）：先可调用中性facade/预算参数，再写实际调用预占、三阶段挂起超时/取消释放、安全attempt账和unknown用量；真实PG验证statement_timeout与pg_sleep中止。回答用显式counter验证完整12000边界、10→8条、裁剪后编号、hit.text/身份/provenance篡改、缺tokenizer；runner验证全case超时、无命中缺口、失败保留排名和用量。串行取得业务红后分别实现，跑相关回归及必要全量，再受控HTTP原样SDK和真实百炼smoke。新代码必须新路径重采配置，历史v2原件保持。

L5d4实现记录：budget facade和回答上下文先取得32项真实红（provider模块/上下文契约缺失与runner集成缺口），实现后预算/回答/runner/PG相关125项通过/23.55秒；4项原有正确行为记回归。实际PG deadline真实收到SQLSTATE57014，连接/事务归还；受控原样Bailian HTTP 3项通过（embedding/rerank/stream_text纯文本、429重试、一逻辑调用、SSE关闭）。回答当前上下文已拒绝篡改hit.text/source/version/provenance、只送8条、完整请求计数≤12000、无命中不completed、unknown usage不伪造总量。L5d4正式配置/真实三方案结果待新源码变更后重采，不能使用旧L5d3b配置直接宣称实现已冻结。

L5d4最终相关回归145项/33.71秒，覆盖受控Bailian SDK、provider预算、真实PG deadline、冻结上下文、runner和原S2检索；Ruff通过。后端全量session81773已终态exit0：3519通过/18跳过/5既有Alembic提示/627.22秒。当前源码下真实回答session30197已终态exit0：1次embedding+1次qwen-plus stream_text，1013字符、7条引用、无缺口、usage2320，readonly=on、索引和历史输入保持；收据 `S6/B07-L5d4-answer-live-second`。当前源码变化后完整v2重新采集session85498已终态exit0，生成 `S6/B07-L5d4-current-config-first/config.json`，仍绑定21版本/91src/真实tokenizer；26表/42资料/历史输入保持不变。旧单题smoke和旧配置不代验当前实现。

L5d3后续补强（R16/TC-S6-01/03，PRD5.35/ARCH6.19，进行中）：审查发现独立runtime-v2遗漏corpus/index/源码，formal gate与旧v1结构互斥，且chat路径硬编码/v1会拒绝真实百炼；之前38项狭窄测试不证明正式链路。先测试完整base_config/runtime封装、实际compatible-mode endpoint、跨部分owner/model/prompt绑定、严格类型、v1历史校验和v2正式门禁；CLI先中性路由业务红，再采集真实bundle+tokenizer、无密钥/provider、失败安全与无覆盖发布。正式仍缺完整预算/引用和结果manifest，不扩大完成声明。旧红日志中的ModuleNotFoundError/接口TypeError仅为入口缺失，不能当作每项业务失败；本片先保留最小可调用接口再观察行为断言。

补充审查纠正（原日志保留）：L5d2所谓9项业务红实际全为模块缺失，runner接入红是构造参数TypeError；不能追认为严格业务先行。当前answer仍缺最终8条/12000计数、冻结hit.text/provenance精确校验；budget.reserve未限制远程等待，PG尚未设置生产statement_timeout，usage只统计最后chat，空命中无gold会无答案completed。这些均继续待做。单题1091字/8引用smoke只说明机械连通，不认证引用语义；旧driver未重采实际索引却写database_index_unchanged，后续必须用同视图实际核对补强，旧收据不回写。

L5d3b实施结果：可调用中性binding/CLI先48失败/4通过，再实现完整封装后binding与metadata69通过；embedding实际URL摘要另1业务红后修；writer11项业务红后实现fsync+link，binding/CLI/writer/collector共101通过。freeze入口先8失败/4通过，再迁移统一配置分发；formal执行先3失败/4控制，再按base/runtime正确层读取并重新采集比较。审核包关联实际配置的首轮4失败来自fixture分词profile未同步，不计业务红；修fixture后owner/corpus/index三个真实绕过均失败、原包控制通过，再实现绑定。相关240通过/21.98秒。各轮重叠，不相加当独立缺陷。

全后端session43131终态exit0：3464通过/18跳过/5既有Alembic提示/618.42秒，见 `S6/B07-L5d3b-backend-full-first.txt`。之后追加两项真实SQLAlchemy OperationalError注入，先2业务失败，修复仅v2采集入口的SQLAlchemyError安全转换，相关104通过/4.12秒；不把追加项累加声称全量3466。最终Ruff通过。当前无活动pytest/live句柄。

实际只读采集session21854终态exit0：新driver `tests/live/support_runtime_config_v2_check.py` 默认零资源dry-run已验，显式执行一次真实CLI子进程（provider凭据空、无模型构造）成功导出完整v2；21版本、91份当前src摘要、真实固定tokenizer，旧索引fingerprint保持 `af1e43...`。独立前后只读RR核对全部26张私有表摘要、索引、42个资料文件、4份历史输入hash/大小/mtime、当前源码一致，连接已归还；未写库、freeze、人审/gold或正式指标。见[实际采集收据](../artifacts/support-agent/S6/B07-L5d3b-current-config-first/acceptance.json)与[完整配置](../artifacts/support-agent/S6/B07-L5d3b-current-config-first/config.json)，本片汇总[验收记录](../artifacts/support-agent/S6/acceptance-B07-L5d3b.json)。配置源码绑定今后随代码修改自然失效，须新路径重采，旧文件保留。

下一片先测试并落实生产budget：每次实际embed/rerank/chat调用预占，整体300秒等待和SQL剩余deadline，取消资源释放；回答最多8条、完整请求12000估算计数、只送冻结quote/provenance精确类型，并只允许裁剪后D编号；失败与unknown usage保留所有阶段用量。之后结果无覆盖manifest、正式完整reviewed包freeze的实际演练、三方案真实回答和F00–F04/浏览器/干净部署继续推进。真实60题仍需人审，不用缺配置/收集失败充当业务红或质量结果。

先复用经过新用例验证的账户、版本、检索和任务基础；新增能力放在 v2 接口及 support 模块。当前源码默认入口已切换到 v2 工作台，完整浏览器交付门禁仍待完成，不能由入口切换推断 S5 已完成。使用增量迁移与备份保留现有数据、旧研究记录和历史文件；不清卷、不删除上级ITDesk。故障脚本必须校验supportlab身份。

Python使用类型注解、Pydantic输入约束、Ruff和pytest；前端TypeScript严格模式，复用既有组件规范。长远程调用不持行锁；错误不能被捕获后伪装成功；配置密钥仅环境变量/.env，不记录到事件、报告或截图。模块边界遵循架构，不在API里写提示、不在UI里判断故障根因。

业务实现前先写迁移/兼容测试，迁移先于依赖新结构的服务代码。提交按阶段与功能切片，描述需求ID、行为、测试、真实验收状态；不擅自发布或合并远端。旧DEVELOPMENT文件仅保留兼容指引，本节和第1节为当前开发规范。

最终交付门禁：一台干净环境按说明启动 → 导入示例包 → 解析预览与引用问答 → 多轮诊断与工具观察 → 断线恢复 → 故障复位 → 导出；同时提供实际实验报告与五分钟演示。当前只有部分切片证据，尚未贯通全部门禁，不能写“生产级”“已落地企业”或虚构指标。

## 9. 实施切片记录

B04-C（2026-11-22，TC-S5-01/02/03/06/07）：先补PRD 5.10、架构7.3.3与路线7.6.2；新增实际TCP供应商和产品API，使用原样Bailian/锁定SDK、正式worker、PG与真实HTTP MCP。第一轮4项：首片/断流/重连/引用/导出两项原已正确记组合回归；挂起后HTTP取消/新attempt接手两项实际失败，旧worker超过3秒仍在等待。再写状态检查失败/外部取消两项：前者业务红，后者原已正确记回归。未用缺接口、进程未启动或网络环境故障充当业务红。

最小实现使用owner/run/attempt的无行锁短查询，消费前检查，等待期间每200ms监视；状态无效时取消拥有迭代器的任务并在该任务finally关闭连接，外部取消不转为partial；查询失败固定安全提示和stream_state_unavailable。监视任务退出时取消并等待，不负责续租。51项目标通过，包含实际挂起流取消0.109秒、新attempt接手0.094秒（仅该夹具测量）；新增正式HTTP状态失败回归，确认run.failed与保存正文可由API读取，不暴露底层错误。

最终新增7项，全量458项、84.17秒及Ruff通过，两个既有Alembic提示保留；全量含全部52项目标，51项日志是追加最后1项前的时点。组合链路的模型请求共3次：两次JSON决定、一次实际SDK文本流；MCP握手/调用各一次，14条产品事件连续重放。供应商和探针明确为测试夹具，不记真实百炼、真实故障质量或broker投递。实际配置预检无DASHSCOPE_API_KEY、无MCP连接，真实验收保留blocked_configuration。未重跑浏览器/前端构建、未升级演示库/容器；取消/运行失败后的草稿终态规范化、完整心跳/累计预算与恢复API仍归B05，替代消息展示归B06。记录及hash见 [acceptance-B04-C.json](../artifacts/support-agent/S5/acceptance-B04-C.json)，规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B04-C.json`。


B04-B（2026-11-22，TC-S2-06、TC-S4-09、TC-S5-01/02/06/07）：先补PRD 5.9、架构7.3.2及路线7.6.1。正式PG/图最初14项业务失败、clarify不compose原已正确记回归；证据目录最初16项业务失败。随后接八节点图、实际compose预算审计、只消费stream_text的回答sink、目录范围过滤、原文owner/version/artifact/SHA256/Unicode复核，以及消息/run原子终态与最终引用。

追加六项恢复/快照/报告用例后，第一次集成为8 failed/29 passed：其中新用例5项失败，同attempt拒绝接长原已正确记回归；旧用例另有3项尚未实现。再实现每attempt草稿、message.superseded、跨attempt拒写、快照引用与最终报告引用，37项通过。持久化图无回调时缺evidence.checked的1项，以及新attempt直接finalize旧草稿的1项分别先红后修。首次全量3 failed/446 passed来自两处旧夹具owner不匹配和一处旧事件列表未更新；修正测试契约，未放松产品校验。旧测试provider仅在测试中补显式脚本流，产品无完整answer回退。

最终新增39项，目标81项通过；全量451项、70.27秒及Ruff通过，两个既有Alembic提示保留。完整compose提交后checkpoint前故障复用原消息；BaseException模拟半流丢失后新attempt独立消息，不称为本切片真实进程退出。真PG/导入资料/报告与既有本地HTTP MCP回归已验，模型均为脚本。未调用真实百炼、未重跑浏览器或前端构建、未升级演示库/容器；B04-C/B05/B06/B07继续待验。记录和hash见 [acceptance-B04-B.json](../artifacts/support-agent/S5/acceptance-B04-B.json)，规格检查见 `artifacts/support-agent/S0/spec-validation-2.3-after-B04-B.json`。


B04-A（2026-11-22，TC-S4-09、TC-S5-01/02/06/07）：先补PRD 5.8、架构7.3.1及路线7.6，再写两个新测试文件。最小可调用入口保留既有结构化预算行为及空增量流，取得2项回答预算业务红和13项适配器业务红；预算其余7项原已正确，记回归。第一次适配器红有缺key用例误传None和取消夹具等待超时，单列保留；改成合法空字符串及显式首片断言后重跑13项有效业务红。随后复用预算算法并添加纯文本消息序列化、真实astream、usage-only、stop/空流/截断错误、无自动重试及安全审计，43项相关测试通过。

追加HTTP资源所有权与独立运行器边界，分别先出现1项client未管理、5项保存/终态/关闭/批次/空流业务失败，再修正；原独立流3项保持通过。消息终态改为同事务后，追加空流路径下不存在/用户角色/他人助手3项先红，再让finish_run显式绑定message_id、验证run及助手归属，事务失败不伪装partial成功。最终新增31项，目标79项、全量412项、Ruff通过。真实锁定LangChain/OpenAI SDK处理受控HTTP SSE的UTF-8拆包与结束前首片；固定真实tokenizer4场景另验。模型、供应商HTTP和生成内容为显式夹具，未调用百炼。正式图/worker仍未使用回答流，完整B04和R09保持待验；后续先做B04-B图集成，不跳过证据校验与恢复边界。

B03（2026-11-22，TC-S3-02/03/04、TC-S4-03/08/10）：先补PRD 5.7、架构6.1与路线7.5，再对协议结果/工具schema/凭据、连接配置、运行作用域及正式worker分别取得业务失败。初始协议红中Host/Accept前置问题单独保留，修正测试后两条鉴权断言明确为401/200错误；缺工具原本拒绝，记回归。新增连接配置8项先红；最小运行绑定接口后22项失败，再接逐次授权、参数/时间窗、状态fencing、有界重连、实际尝试计数与工具schema总预算。补充6个边界中脱敏先红，另外5项原本正确，记回归；空/共用控制凭据另2项先红。

正式worker初次3项因空工具注入失败，随后接入ScopedDiagnosticTools；第一轮真实HTTP有3项通过，401暴露SDK后台TaskGroup取消尚未正确退出，留下NodeCancelledError及异步生成器清理日志。这是实际集成失败，修为在原任务清理AsyncExitStack后分类HTTP错误；外部任务取消仍保持取消。再次4项通过，之后真实chunked断流/新连接、实际MCP超时、外部取消及超大工具schema4项均通过，作为新增回归证据，不伪造先红。

最初全量380项通过后，追加真实MCP与正式worker进程退出的组合回归：观察提交后os._exit(78)，attempt 2接续完成，initialize/tools_call各一次、原observation_id与事件复用，观察一条；这项记录为新增回归，不伪造先红。最终新增64项，全量381项通过，Ruff与supportlab Compose静态校验通过；Ruff初次5项仅导入格式，已修。真实HTTP两种观察分别completed/awaiting_input；401仅一次initialize并保存失败观察；断流两次握手/调用、一次已保存观察、tool_calls=2。使用真实PG、正式LangGraph/checkpoint和worker函数，模型/探针/计数器为显式夹具，broker未验。所有测试子进程由fixture清理；演示库/容器未升级，历史验收不覆盖。详见 `artifacts/support-agent/S4/acceptance-B03.json`；整体产品与B04–B07仍未完成。

B02（2026-11-22，TC-S4-03/04、TC-S5-04/05）：先细化PRD 5.6、架构5.4–5.5与路线7.4。图接口缺失的收集错误单列；补最小旧循环包装后，节点分离及两个暂停/恢复断言实际失败，再实现六节点图。最初两个恢复夹具因动作耗尽而失败，补可正常结束的旧路径后取得真实checkpoint断言红，不将夹具异常当业务红。正式引擎入口另先红，再切图。无checkpointer却传sync durability触发锁定SDK的内部属性错误，随后仅在正式PG路径使用sync；资源路径的两项旧monkeypatch更新到实际图模块。这些集成/测试问题单列，不冒充新增产品红。

持久化最小接口后14项PG用例全部实际失败，随后增量加入d5e6f7a8b9c0、逻辑操作日志、官方PostgresSaver与同事务恢复指针/fencing。正式worker无checkpoint、恢复后未重查工具白名单分别先红再修；初次权限夹具耗尽问题亦保留诊断，修正夹具后明确DID NOT RAISE。恢复输入变更/已接受checkpoint缺失两项再先红，修为调用模型前明确拒绝；另外三个原本正确的边界作为回归覆盖。

最终新增35项图用例（14图、21持久化/正式worker/边界），全量后端317项、Ruff通过，真实完整迁移链与ORM无差异。真实子进程在观察与事件提交后os._exit(79)，无finally清理；正式worker领取attempt 2并完成，测试工具一次、观察一条、2条消息，原observation_id保留。provider、工具、计数器是显式夹具，未验真实模型/MCP/broker派发。前端未变、未重跑浏览器/构建；演示库/容器未升级，无临时服务遗留。证据/命令/hash见 `artifacts/support-agent/S4/acceptance-B02.json`。下一步B03先写正式MCP、作用域、协议和观察反馈用例；B04–B07与整体产品仍未完成。


本节为保留的历史记录。旧记录中的测试数量、入口与红绿描述只对应当时状态；当前可执行入口以第 5 节为准，集成缺口以第 7.2 节为准。记录中仅有收集失败而没有业务断言失败的切片，不作为严格 TDD 过程已经完成的证明。2.1 文档校准的检查记录见 `artifacts/support-agent/S0/spec-validation-2.1.json`，其中不包含本轮新增业务测试结果。

B01-B9（2026-11-22，TC-S4-07/08/10、TC-S5-08）：先补规格与12项界面用例，实际全部因确认条件界面缺失失败；再实现内联编辑器、环境服务约束、暂存/已保存分离和消息接受后更新。失败请求不丢正文，网络/5xx按原键/原请求重试，409先刷新并要求再次确认。旧run显示独立快照，快照/事件回调绑定会话。追加已正确边界作为回归覆盖；重复选择同环境单独先红，发现时间格式重算产生多余patch，再修正。最终19项新增条件用例、前端全量42项、后端282项、Ruff及构建通过。

中间检查如实保留：初次实现后role查询阻塞异步加载导致10项失败，改用同义aria-label定位；第二次剩2项断言误把保留正文的textarea计为已保存消息，以及409用例5秒超时，分别限定对话区域和使用15秒用例时限。它们不计为新增产品业务红。浏览器首轮失败后实测两个时间输入框仅38px，保留截图/测量，再修正CSS选择器优先级。由于场景已推进两轮，停止已知测试服务/浏览器，用新测试账户重跑完整四轮；不删除旧账户/记录，不操作演示库。

最终浏览器确认/改时间/换环境/清除/刷新通过，8条消息，模型输入历史0/2/4/6条加独立question、条件revision1/2/3/4，四次带认证SSE排空；390px五个字段均358×44，无横向溢出。直接读research_test核对四条已提交context.built，最大1223 sizing tokens。使用真实固定本地tokenizer和正式worker任务函数，provider明确为夹具，未验真实模型/MCP/broker派发。临时服务和浏览器已关闭，演示库/容器未升级。证据、实际命令及hash见 `artifacts/support-agent/S4/acceptance-B01-B9.json`，截图及完整数据见 `output/playwright/support-b01-context/`。下一步B02；完整产品与真实模型门禁仍未完成。

SDD 2.3 / B01-B7/B8（2026-11-22，TC-S4-09）：先增预算用例，接口不支持 counter 的初次错误单独保存、不算业务红；补最小注入契约后，7项业务断言失败，覆盖问题重复、总预算、历史/观察压缩、审计顺序和缺资源。第一轮实现的 `B01-B7-budget-green.txt` 实际为 **1 failed, 6 passed**，文件名不代表通过；随后历史/原始观察补验出现4项失败。修正后12项通过。继续先测最近窗口摘录、观察来源编码和正式worker缺失/损坏资源失败码，实际 **5 failed, 16 passed**，再补齐实现。

最终预算文件21项、目标82项、全量后端282项、前端23项及Ruff通过。旧集成断言的3项失败保留于 `B01-B7-integration-regression-initial.txt`；按新事件和独立question契约更新断言，离线用例显式注入测试计数器，不依赖未提交的本地资源。另以固定真实Qwen tokenizer验证5场景，最大11848 sizing tokens；只说明请求长度估算，不说明模型效果或计费。新观察按最终JSON字节数保留64KiB，超限明确截断；模型摘录保留来源编码及Unicode区间。正式worker每次决定前先提交context.built，缺资源时保存tokenizer_not_configured且不调用provider。

本轮未跑真实模型/MCP、未重跑浏览器、未改前端产品源码、未部署或更新演示库。浏览器脚本已跟随当前契约改为0/2/4条历史加question，新产物目录为 `output/playwright/support-b01-budget-history/`；旧1/3/5证据保持原样。B9 UI、compose预算/真实增量、LangGraph及后续门禁仍待做。结果、实际命令、源码与日志hash见 `artifacts/support-agent/S4/acceptance-B01-B7-B8.json`。

SDD 2.2（2026-11-22，仅规格整理）：补齐 PRD 多轮业务验收、架构确认条件/原子快照/输入预算契约，增加 TC-S4-07–10 及 B01-B1–B9 的先行测试顺序；同步当前缺口。未写 B01-B 实现、迁移或可执行业务测试，也未重跑此前 218/23 项回归。文档检查与本次文件 hash 见 `artifacts/support-agent/S0/spec-validation-2.2.json`；不计作新增业务红绿证据。

B01-B 后端条件（2026-11-22，TC-S4-07/08/10，完整 B01-B 仍进行中）：迁移用例先出现“缺少 confirmed_context/context_revision”业务断言失败，再添加 c4d5e6f7a8b9；真实旧结构的消息、事件、报告保留，旧条件初始化为空/0。随后 schema 21 项、API 16 项、重复目录 1 项、worker/越权会话 3 项分别先出现目标业务失败再实现。条件以 revision 和请求指纹原子保存，环境切换清旧作用域，每 run 固定快照；worker 使用运行快照且入场重新核验授权。43 项新增测试通过，相关目标 72 项、全量后端 261 项、前端 23 项及 Ruff 通过。

初次迁移夹具误写 users.created_at，保留在 B01-B1-migration-fixture-error.txt，不算业务红；中途批次派发回归因共享夹具的未派发记录超过单批，保留 B01-B-context-batch-fixture-failure.txt，测试改为有界排空并验证唯一派发，未修改产品批量策略。预算/摘要、条件确认 UI、工具调用前权限绑定、真实模型、broker 端到端及演示库部署仍未验收。本轮证据与 hash 见 acceptance-B01-B-backend.json。

B01-A（2026-11-22，基础跨轮消息闭环已完成，完整 B01 仍实施中，TC-S4-01/02/05、TC-S5-02/03/07/08）：先增加运行器/worker 行为测试，实际出现 6 项业务失败：追问被再次领取、三类回复缺少助手消息、正式 worker 只收到本轮问题、问题误取助手回答；另一个会话去重用例实际返回错误会话，单独先红后修。最小实现以同一事务写入助手消息、消息结束及运行结束事件；awaiting_input 不再占活动名额且拒绝迟到写入；正式 worker 加载同一会话截至目标 run 的最近 12 条用户/已完成助手消息，并始终从本 run 的用户消息取 question；显式会话先验归属并加锁，再在本会话内查询幂等键。事务回滚、新轮观察隔离用例在最初即通过，作为回归覆盖，不计作业务红。

前端两项用例先实际失败于追问后仍可取消/继续订阅；最小实现使 live 和 snapshot 的 awaiting_input 均结束订阅并显示“等待补充信息”，随后可发下一轮。29 项后端目标测试、218 项完整后端回归、23 项前端回归、构建与 Ruff 通过。独立 research_test + 18110 测试服务使用产品 API、正式 worker 任务函数和原样 Web 构建；仅 provider 是明确标记的脚本夹具，不调用真实模型/MCP，也不验证 broker 派发。真实浏览器完成三轮、追问后刷新再补充、390px 下第二轮发送、终态排空和最终刷新；模型请求历史长度为 1/3/5，最终保存 6 条消息，每轮仅 1 次带 Bearer 的 SSE，均排空并关闭。

浏览器截图发现旧手机布局仅“无横向滚动”却把输入区压成 24px；先增加真实浏览器宽度断言并观察失败，再修正 Ant Design 侧栏/内容的移动样式优先级与布局。最终 390px 下正文/输入区均 358px、发送/取消高度 44px，输入字号 16px；宽度切换需等布局过渡稳定后测量。修复前截图、红绿日志、最终截图和数据分别保存在 `artifacts/support-agent/S4/B01-*` 与 `output/playwright/support-b01-history/`，汇总及 hash 见 `artifacts/support-agent/S4/acceptance-B01-A.json`。结构化确认条件、上下文摘要/总预算、真实模型多轮与诊断仍待 B01-B/B07，不以本次脚本回复验收替代。

复现 B01-A 浏览器验收：先完成普通测试与 Web 构建（普通测试会重建 research_test，不能并发），运行 `uv run --no-sync python -X utf8 tests/live/support_conversation_browser_fixture.py --port 18110`，再用新的 Playwright CLI session 打开该地址并执行 `scripts/verify_support_conversation_browser.cjs`；可另执行 `scripts/verify_support_mobile.cjs` 检查 390px 可用宽度和控件尺寸。夹具每次启动使用新账户，仅监听 loopback，验收后关闭测试服务与对应浏览器 session。

S1-A（已完成并回归，TC-S1-02/05）：Markdown/HTML 的统一结构解析。返回 body、blocks、content_hash 和 parser_profile；块包含 kind、text、heading_path、start/end、可选 table/language/page/bbox。保留标题、列表、合并表头/跨行单元格和代码缩进，正文位置按 Unicode 计数，不捏造页码；拒绝空文档、无效UTF-8、NUL、超限、异常表格跨度和不支持类型。先记录收集失败，再补无业务实现的最小接口，实际观察14个功能用例失败后实现；新增3个边界用例先复现再修正。当前17个切片测试及52个总回归通过，Ruff通过。证据：artifacts/support-agent/S1/A-collection.txt（不计业务红）、A-red.txt、A-green.txt、A-boundaries-red.txt、A-boundaries-green.txt、A-regression.txt、A-lint.txt。PDF/OCR、导入索引与用户隔离尚未完成。

S1-B（已完成并回归，TC-S1-04）：结构化分块，表格按行组携带表头，代码按行并保留语言，长段落有界重叠；每段都能映射原block/正文，拼接的标题表头不伪装成连续原文引用。10个分块用例先实际失败，再实现通过；8个tokenizer资源用例先失败，再实现通过。真实下载了固定revision的Qwen3 tokenizer，并在中英文/代码/emoji混合长文上检查长度上限、原文区间和无遗漏覆盖，通过记录在 B-tokenizer-live.json；它仍仅是sizing估算，不是百炼计费验证。准备命令的3项契约测试先失败再通过：默认路径、指定路径、资源失败时非零退出且错误可读。总回归73项通过（含旧兼容35项），Ruff通过，不代表S1整阶段验收。证据：artifacts/support-agent/S1/B-red.txt、B-green.txt、B-tokenizer-red.txt、B-tokenizer-green.txt、B-cli-red.txt、B-cli-green.txt、B-cli-live.txt、B-tokenizer-live.json、B-regression.txt、B-lint.txt。

当前可执行入口（项目根目录）：

```powershell
uv run --locked --extra parsing python -m techresearch.cli support-prepare-resources --kind tokenizer
uv run --locked --extra parsing pytest tests/support_agent -q
uv run --locked --extra parsing pytest -q
uv run --locked --extra parsing ruff check src tests
```

已同步依赖时可用 --no-sync 替换 --locked --extra parsing。默认测试不会隐式下载或执行PDF模型；真实 tokenizer 与PDF/OCR检查结果单独记录。PDF适配和持久化导入已完成下面 C1–C3、D 切片；S2 已开始 embedding/profile、pgvector 与中文全文索引，示例资料包导入门禁已完成，用户检索闭环仍待完成。

历史回归基线：本轮实施前旧35项测试通过，输出见 artifacts/support-agent/S0/legacy-regression.txt；仅为兼容基线。

S1-C1（已完成切片并回归，TC-S1-03/04/05）：PDF预检与Docling结果映射。最初23项用例先失败后通过，覆盖加密/损坏/空/超限、坐标原点转换、跨页来源、表格/代码结构、OCR/mixed/unknown、缺页及partial。真实集成发现页码实际上从1开始，补独立用例先复现再修正；底层cell必须通过generate_parsed_pages保留。4项等宽代码恢复契约先失败后通过，3项保守表头来源用例先断言失败后通过，最终31项PDF契约通过；另新增1项分块用例验证推断表头标记不丢失，11项分块用例通过。接口缺失记录只作入口证据，业务红使用C1-code-layout-contract-red.txt、C1-table-headers-contract-red.txt。真实原生样本的字体/行坐标恢复能还原代码缩进；未知表头保留原行并警告，不声称模型自动识别全部结构。

S1-C2（已完成切片并真实准备，TC-S1-03/05）：PDF资源准备。9项用例先失败后通过，覆盖固定来源与版本、重复准备不联网、文件/manifest篡改、路径越界、下载超限/超时/供应商错误时不发布ready资源；新增PDF准备命令2项用例先失败后通过。实际准备8个文件，共348872553字节，hash及来源记录在C2-resources-live.json；资源CLI复用验证见C2-cli-live.txt。fast/accurate都在当前自建样本上漏掉原生表头标记，准确模式仅作实验文件保留；生产解析配置仍固定fast。实验不代表通用解析质量排名。

S1-C3（已完成切片并真实验证，TC-S1-03/05）：隔离PDF推理。12项离线用例先失败后通过，覆盖未配置资源、硬超时、失败退出、无效响应与错误原文件hash；另补3项错误码传播回归，先复现表格错误码被覆盖，再修正，共15项通过。真实3秒超时最初在Windows复现子进程残留和日志占用，改为终止进程树后通过，确认子进程已等待、临时目录已清理（C3-hard-timeout-live.json）。真实解析用例最终2项通过（C3-live-green.txt），覆盖原生20页自建样本的中文、表格、等宽代码、多栏顺序及1页无文本层扫描OCR；扫描页记录15个OCR cell、0个原生cell。表头按显式规则推断，警告和header_method均保留，不当作Docling原生表头识别成功。自建fixture不属于企业资料，也未做人审gold。证据：C3-native-20p-live.txt、C3-scan-20p-live.txt、parser-fixtures/manifest.json。

S1-D（已完成切片，TC-S1-01/02/05/06）：持久化资料导入和 v2 资料接口。先写并运行持久化、API、worker/outbox、Range 与用户隔离测试，实际红绿记录见 D-red.txt、D-api-red.txt、D-worker-red.txt、D-range-red.txt 及对应 green 文件；新增内容身份测试先观察到 ready 版本错误复用 raw hash，再实现 raw_hash 与规范化 content_hash 分离。新增 9 项持久化测试验证原始文件原子保存、解析 artifact、chunk provenance、失败版本不替换 current、取消/重试、owner 隔离，以及不同 raw 文件规范化后冲突时返回 normalized_content_conflict。新增迁移 d8f1a3c4b5e6 并在隔离 research_test 上通过 upgrade/check；v2 API 覆盖导入、状态、取消/重试、原文 Range。全量回归 146 项通过（旧兼容35项、新 SupportAgent111项），Ruff 和 Alembic check 通过。真实官方来源清单 data/support-agent/source-manifest.json 共15条，全部 HTTP 200 并保存内容 hash、版本和授权说明；只代表公开官方资料，不代表企业内部文档。证据汇总：acceptance-D.json；S2 检索切片的证据见 artifacts/support-agent/S2。

PDF切片复现入口（先安装/同步parsing依赖；不会使用API凭据）：

```powershell
uv run --locked --extra parsing python -m techresearch.cli support-prepare-resources --kind pdf
uv run --locked --extra parsing python scripts/build_support_pdf_fixtures.py --font C:/Windows/Fonts/simhei.ttf
uv run --locked --extra parsing pytest tests/live/support_pdf_live.py -q
uv run --locked --extra parsing pytest tests/live/support_pdf_timeout_live.py -q
```

非Windows环境生成样本需指定可用中文TrueType字体；实际生成器版本与字体hash记在样本manifest。实际验收见 artifacts/support-agent/S1/acceptance-D.json；A/B/C历史检查点保留，汇总见 acceptance.json。S1 示例资料包导入已完成；用户可见检索闭环、S2 真实模型与质量评测仍待完成。

S2（已完成最小离线切片，整体待真实验收，TC-S2-01/02/03/04/05/06）：先添加 `test_s2_retrieval.py` 并观察缺少 `SupportRetrievalService` 的收集失败，再实现 SupportChunk 的 1024 维 embedding、解析后 `keyword_ready` 全文索引、RRF、版本/用户过滤和 citation provenance。错误维度、NaN、数量不符时不写入任何向量；向量索引成功后保存 embedding profile、块数和 `index_status=ready`，失败则保留 `keyword_ready`。`vector`、`keyword`、`hybrid`、`hybrid_rerank` 四种离线方案均走同一召回过滤，重排序结果经过位置校验。新增迁移 e9a2b3c4d5f6，兼容测试 fixture 已创建列的 research_test，upgrade/check 均通过。7项 S2 目标测试通过、全量回归 200 项、Ruff 和 Alembic 通过；红绿与回归证据见 `artifacts/support-agent/S2/S2-keyword-only-*`。浏览器已真实导入示例包并检索 `worker_prefetch` 命中。当前限制：未配置百炼 embedding/reranker，未运行真实 pgvector 质量评测，Recall@10/MRR 及引用语义支持率待冻结资料和问题集后统计。


S1-sample-pack（已完成，TC-S1-01）：准备了四份自建 Markdown 公开资料演示包，manifest 明确 `not_enterprise_data=true`、来源 URL 和版本线索。`POST /api/v2/sample-pack/import` 读取本地清单，按用户和固定幂等键创建导入任务；重复导入复用相同版本。1项 API 测试先观察 404，再实现通过。证据：`artifacts/support-agent/S5/S1-sample-pack-red.txt`、`S1-sample-pack-green.txt`。

S3（已完成离线核心切片，TC-S3-02/03/04）：`DiagnosticRegistry` 只执行登记环境中的服务、队列、worker、数据库、日志和依赖探针，双侧限制 owner、时间窗、数量和64 KiB输出；`build_mcp_server` 用 Python MCP SDK 暴露六个只读工具，`DiagnosticMCPClient` 执行 Streamable HTTP 初始化、工具发现、schema核对和调用白名单。4项目标测试通过，真实 supportlab、F00–F04 和故障复位未执行。证据：`artifacts/support-agent/S3/`。

S3-supportlab（已完成真实基础设施切片，TC-S3-01/02/05/06）：先添加 `test_s3_supportlab.py`，未实现时收集失败；新增独立 `lab/compose.yaml`，包含 api、mcp、worker、Redis、PostgreSQL、downstream 六个服务，使用 `supportlab-isolated` 网络和独立端口。控制面 token 保护 setup/verify/reset，F00–F04 均有控制验证；MCP 通过真实本地 Docker/uvicorn 进程完成初始化、六工具发现和 `get_worker_status` 调用，结果不含 fault_id/oracle。9项目标测试通过，Docker Compose 实际 `up -d --build`、F01 控制流程和 reset 通过；容器已清理，证据保留。真实模型驱动的诊断链路仍待 S4。证据：`artifacts/support-agent/S3/S3-supportlab-red.txt`、`S3-supportlab-green.txt`、`S3-compose-config.txt`、`S3-compose-ps.txt`、`S3-live-compose.json`、`S3-live-mcp.json`。

S4（已完成离线核心切片，TC-S4-01/02/04）：`SupportReActEngine` 只接受结构化 retrieve/call_tool/clarify/finish action，按观察继续循环，预算限制步数和工具次数，事件只发布动作目的和结果摘要，不保存私密推理；缺环境可暂停追问，未登记工具直接拒绝。4项目标测试通过；真实 qwen-plus、多轮报告和持久化 worker wiring 待验。证据：`artifacts/support-agent/S4/`。

S5（已完成 PostgreSQL 事件核心切片，TC-S5-01/02/03）：新增 conversation/run/message/run_event 表和 f7a8b9c0d1e2 迁移；同一 `client_message_id` 幂等，单会话只允许一个活动 run，事件在锁住 run 行的事务内分配 seq，snapshot 与 after_seq 可重放，取消后拒绝迟到写入。v2 提供会话、消息、取消、snapshot 和 SSE once/Last-Event-ID 接口。4项目标测试通过，完整回归165项通过，Ruff/Alembic通过；真实 worker 流式、网络断线重连、浏览器验收仍待完成。证据：`artifacts/support-agent/S5/acceptance-S5.json`。

S5-web-v2（已完成离线前端切片，TC-S5-03/07/08）：先添加 `web/tests/support-stream.test.ts` 和 `web/tests/support-workbench.test.tsx`，组件和 SSE 客户端缺失时分别观察到导入失败；新增 UX 用例先观察到登录按钮可访问名称、jsdom 导出 API、工作台入口、资料预览入口和检索入口缺失，再实现最小功能。`SupportRunStream` 支持多行 SSE、UTF-8 分片、`after_seq`/`Last-Event-ID`、指数退避、`run_id + seq` 去重及停止；v2 工作台默认入口恢复会话 snapshot，发送消息，展示 delta/finalized，取消活动 run，工具调用默认折叠，并提供登录/注册、资料列表与当前版本解析预览、认证原始 PDF 预览、keyword 检索命中、示例资料导入、完成事件引用抽屉、本地 Markdown/服务器报告导出和移动端布局。8项目标工作台用例、前端全量 14 项通过，`npm run build` 通过。证据：`artifacts/support-agent/S5/S5-web-stream-red.txt`、`S5-web-workbench-red.txt`、`S5-web-ux-red.txt`、`S5-web-ux-green.txt`、`S5-web-source-preview-red.txt`、`S5-web-search-red.txt`、`S5-web-report-red.txt`、`S5-web-report-green.txt`、`S5-web-pdf-preview-red.txt`、`S5-web-pdf-preview-green.txt`、`S5-search-green.txt`、`acceptance-S5.json`。真实 API 浏览器断线、向量/混合检索质量、其他二进制预览和浏览器真实报告下载仍待验收。

S5-source-preview（已完成离线接口切片，TC-S1-01/03/06、TC-S5-08）：先添加版本、artifact、chunk 与 owner 隔离测试，新增接口前版本列表返回 404；最小实现 `GET /api/v2/sources/{source_id}/versions`、`GET /api/v2/sources/{source_id}/artifacts/{artifact_id}` 和 `GET /api/v2/chunks/{chunk_id}`，返回不可变 hash、解析正文、Unicode 引用范围、页码和 provenance，并由工作台资料抽屉展示当前版本。后端 API 文件 6 项通过，Python 全量回归 182 项通过，前端全量 11 项和生产构建通过。证据：`artifacts/support-agent/S5/S5-source-preview-red.txt`、`S5-source-preview-green.txt`、`S5-web-source-preview-red.txt`、`S5-web-ux-green.txt`。真实浏览器、PDF 原页跳转和在线检索仍待验收。

S5-runtime（已完成离线运行器切片，TC-S5-04/05/06）：先添加 `test_s5_runtime.py`，未实现时收集失败；最小实现新增 `SupportRunRuntime`、`SupportRunOutbox` 与 `a1b2c3d4e5f6` 迁移。消息、run、首事件和 outbox 同事务提交；worker 领取使用行锁，活动 lease 未过期时拒绝重复领取，过期恢复递增 `attempt`；事件写入检查 expected attempt，旧 worker 不能覆盖新尝试。Celery `support_run_dispatch` 对未发布 outbox 只投递一次，`support_run` 在 worker 边界构造真实 provider/检索依赖，缺凭据时保留失败状态，不提供规则回退。4项目标测试通过，全量回归184项通过，Ruff/Alembic通过；真实 Redis/worker/beat 重启后运行进入可解释 failed 终态并可导出报告，证据见 `S5-live-restart-report.json`；真实模型成功流和浏览器重连仍待验收。证据：`artifacts/support-agent/S5/S5-runtime-red.txt`、`S5-runtime-dispatch-red.txt`、`S5-runtime-green.txt`、`S5-reports-regression.txt`、`S5-reports-lint.txt`、`S5-reports-alembic-upgrade.txt`、`S5-reports-alembic-check.txt`、`S5-live-restart-report.json`。

S5-runtime-event-hook（已完成，TC-S5-04/06）：先添加真实 `SupportReActEngine` 运行器契约测试并观察到 `SupportReActEngine.run() got an unexpected keyword argument 'event_hook'`；最小修正让运行器传入的持久化事件回调成为 `run` 的可选参数，并在每个公开 decision/retrieval/tool 事件处使用该回调，同时保留构造器注入的离线测试接口。目标测试 1 项通过，S5 运行器 5 项通过；证据：`artifacts/support-agent/S5/S5-react-runtime-red.txt`、`S5-react-runtime-green.txt`、`S5-runtime-regression-after-fix.txt`。

S5-sse-auth-and-failure（已完成，TC-S5-03/07/08）：先在工作台测试中加入 SSE Bearer 断言，实际观察到 SSE 401；最小修正 `SupportRunStream` 创建时传入当前会话 token。随后新增 `run.failed` 前端测试，先观察到失败事件只停止流而不显示原因，再让工作台持久化失败状态并展示错误类型和后端消息。前端目标测试 9 项、全量 15 项通过，生产构建通过；重建 Web 与后端镜像后，真实浏览器请求 `POST /messages=202`、`GET /events=200`，无 `DASHSCOPE_API_KEY` 时运行落为 `failed`，页面显示 `运行失败：ProviderError：缺少 DASHSCOPE_API_KEY`，未渲染伪造回答。证据：`artifacts/support-agent/S5/S5-sse-auth-red.txt`、`S5-sse-auth-green.txt`、`S5-sse-auth-regression.txt`、`S5-sse-auth-build.txt`、`S5-run-failed-ui-red.txt`、`S5-run-failed-ui-green.txt`、`S5-browser-run-failed-green.txt`、`S5-web-image-build-after-fix.txt`、`S5-backend-image-build-after-fix.txt`。

S5-failure-snapshot（已完成，TC-S5-03/07/08）：先新增后端 snapshot 和前端刷新恢复测试，分别观察到快照缺少 `run.failed` 的错误对象、刷新后页面找不到失败原因；最小实现从持久化事件中提取每个 run 的最后失败类型和消息，随 snapshot 返回，并在工作台加载会话时恢复错误提示。后端目标测试、相关 S5 回归和前端目标测试均通过；重建 API/worker/Web 后真实浏览器刷新 `GET /snapshot=200`，运行保持 `failed`、`last_seq=3`，页面恢复 `运行失败：ProviderError：缺少 DASHSCOPE_API_KEY`，用户消息仍在快照中。证据：`artifacts/support-agent/S5/S5-failure-snapshot-red.txt`、`S5-failure-snapshot-green.txt`、`S5-failure-snapshot-ui-red.txt`、`S5-failure-snapshot-ui-green.txt`、`S5-failure-snapshot-regression.txt`、`S5-failure-snapshot-browser-green.txt`、`S5-failure-snapshot-image-build.txt`。

S5-failure-report（已完成，TC-S5-02/07/08）：先新增失败运行报告和工作台下载测试，观察到报告数据没有错误对象、工作台只接受 completed/partial 运行；最小实现从 `run.failed` 事件写入报告错误字段，并允许 failed 运行生成 Markdown/HTML 报告。目标后端测试、S5 相关回归和前端全量 17 项通过，生产构建通过；重建服务后真实浏览器 `POST /reports=201` 并下载 HTML，报告保留 `failed`、`ProviderError` 和具体消息，回答为空，不生成伪造回答。证据：`artifacts/support-agent/S5/S5-failure-report-red.txt`、`S5-failure-report-green.txt`、`S5-failure-report-ui-red.txt`、`S5-failure-report-ui-green.txt`、`S5-failure-report-regression.txt`、`S5-failure-report-lint.txt`、`S5-failure-report-alembic.txt`、`S5-frontend-full-after-failure-report.txt`、`S5-frontend-build-after-failure-report.txt`、`S5-failure-report-browser-green.txt`。

S5-streaming（已完成离线持久化流式切片，TC-S5-01/02/06）：先添加 `test_s5_stream_runtime.py`，未实现时收集失败；`SupportEventStore` 新增助手草稿、delta 与 finalized/partial 事务写入，`SupportStreamingRuntime` 使用增量 UTF-8 解码，将每个已提交片段同时写入消息和 `message.delta`，最终 flush 后再写 `message.finalized` 与 `run.completed`。供应商中断只保留已提交正文并标记 partial；取消或 attempt 过期时拒绝迟到片段。3项目标测试通过，全量回归172项通过，Ruff通过；真实供应商 delta、数据库写失败、浏览器 SSE 重连仍待验收。证据：`artifacts/support-agent/S5/S5-stream-runtime-red.txt`、`S5-stream-runtime-green.txt`、`S5-regression.txt`、`S5-lint.txt`。

S5-reports（已完成离线切片，TC-S5-02/07/08）：先添加 `test_s5_reports.py` 并观察到报告服务模块缺失；最小实现新增 `SupportReport` 版本表与 `b3c4d5e6f7a8` 迁移，按 run/version 保存不可变 Markdown/HTML、运行状态、观察摘要与检索引用。`operation_key` 对重复导出幂等；运行未进入终态时拒绝；报告和下载接口按用户归属过滤；HTML 对正文、引用和链接转义并仅保留 HTTP(S) 导航。检索事件同步保存有界 citation provenance，报告可定位 version/chunk/range/page。工作台新增服务器报告 Markdown/HTML 下载并保留本地对话导出。目标后端测试 2 项、S4 引用回归 4 项、前端报告测试 1 项通过，全量后端回归 184 项、前端 13 项、Ruff 和 Alembic check 通过；真实 Compose 重启后失败运行仍可生成并下载报告。证据：`artifacts/support-agent/S5/S5-reports-red.txt`、`S5-reports-citation-red.txt`、`S5-reports-green.txt`、`S5-reports-regression.txt`、`S5-reports-lint.txt`、`S5-live-restart-report.json`、`artifacts/support-agent/S5/S5-web-report-red.txt`、`S5-web-report-green.txt`；真实浏览器下载、真实模型引用语义仍待验收。

S6-evaluation-gate（离线切片，TC-S6-01/03）：先新增 `tests/support_agent/test_s6_evaluation.py`，实际收集记录见 `artifacts/support-agent/S6/S6-evaluation-red.txt` 与 `S6-comparison-red.txt`；最小实现 `support/evaluation.py`，提供 SupportAgent JSONL 题集 schema、候选/正式人审模式、重复 ID 与 family 隔离、无答案题缺少 gold chunk 的合法边界、题集指纹、holdout freeze 校验和比较条件指纹。新增 `support-evaluate` 只做预检，`support-freeze` 只为已签署题集生成冻结记录；候选样例位于 `data/support-agent/evaluation/candidates.jsonl`，明确 `human_reviewed=false`，不计为正式 gold。8 项目标测试通过，证据见 `S6-evaluation-green.txt`、`S6-comparison-green.txt`；全量回归 192 项通过，Ruff 与 Alembic check 通过，回归输出见 `S6-comparison-regression.txt`。当前仍缺 60 题人工审核、真实资料/模型配置、解析/检索/诊断实验、部署演练和演示视频，不能填写正式 Recall/MRR 或完成率。

S6-deployment-contract（离线切片，TC-S6-04）：先新增 `tests/support_agent/test_s6_deployment.py`，收集失败记录见 `artifacts/support-agent/S6/S6-deployment-red.txt`；最小实现 `support/deployment.py` 和 `support-deployment-check`，校验 Agent/supportlab Compose 服务、环境模板、部署说明、项目内资料卷、独立网络、API/worker 共享 `data/support-agent` 挂载及示例包 `not_enterprise_data` 标记，并拒绝示例文件路径越界或上级目录数据卷。2 项目标测试通过，CLI 检查通过，两个 Compose 文件均通过 `docker compose config --quiet`；最终证据见 `S6-shared-volume-green.txt`、`S6-deployment-check-final.txt`、`S6-compose-config.txt`、`S6-supportlab-compose-config.txt`。该切片是静态契约，不能替代真实干净目录启动、资料导入、故障复位和浏览器验收。

S6-experiment-entry（离线安全切片，TC-S6-01）：先扩展 `tests/support_agent/test_s6_evaluation.py`，未实现时导入失败记录见 `S6-execute-red.txt`；最小实现 `support-evaluate --execute`，默认仍只做预检，显式执行才加载用户资料快照、检查百炼凭据并调用既有实验运行器；未人审候选即使带 `--allow-unreviewed` 也在 provider 调用前拒绝。9 项评测目标测试通过，执行候选拒绝命令证据见 `S6-execute-candidate-red.txt`；全量回归 195 项通过，Ruff 通过，回归输出见 `S6-execute-regression.txt`。缺少百炼凭据时真实实验仍保持待验，不提供规则回退。

S6-candidate-layout（离线切片，TC-S6-01）：先扩展 `tests/support_agent/test_s6_evaluation.py`，目标函数缺失时收集失败记录见 `S6-candidates-red.txt`；最小实现 `build_support_candidate_cases`、`write_support_candidate_jsonl` 和 `support-generate-candidates`，生成 dev/holdout 各 30 题、每边 12 文档/12 诊断/6 边界题，family 不跨集合，全部保持 `human_reviewed=false` 且不写 gold chunk；补充已签署可回答题缺少真实 gold chunk 的边界测试。11 项评测目标测试通过，候选预检显示每个集合 30 题，证据见 `S6-candidates-green.txt`、`S6-candidate-generation.json`、`S6-candidate-preflight.txt`；全量回归 197 项通过，Ruff 通过。该切片只完成候选布局，人工审核、真实证据绑定和 freeze 仍未完成。

S6-candidate-overwrite（边界切片，TC-S6-01）：先增加已审核文件覆盖测试，实际失败见 `S6-candidate-overwrite-red.txt`；`write_support_candidate_jsonl` 现在只允许覆盖明确标记 `candidate_generated=true` 且尚未审核的候选文件，发现 reviewer、reviewed_at 或 `human_reviewed=true` 时拒绝覆盖。12 项评测目标测试通过，证据见 `S6-candidate-overwrite-green.txt`；全量回归 198 项通过，Ruff 通过，回归输出见 `S6-candidate-overwrite-regression.txt`。这保护人工审核结果，但仍不替代人工审核流程。

S1-path-fix（已完成回归，TC-S1-01）：先新增资料根路径契约测试，确认原始 artifact 不应重复拼接 `support-agent`；红证据见 `artifacts/support-agent/S1/S1-path-red.txt`。最小修正让 `IngestionService.data_root` 只承担一次 SupportAgent 根目录，并在 API/worker Compose 服务共同挂载 `./data/support-agent:/app/data/support-agent`，避免 API 写入的原文件在 worker 容器中不可见。目标测试通过，Ruff、Alembic 及全量后端 199 项回归通过；绿证据见 `S1-path-green.txt`、`S6-regression-pathfix.txt`、`S6-lint-pathfix.txt`、`S6-alembic-pathfix.txt`。

S5-browser-import（真实浏览器切片，TC-S5-08）：重建 Web 反向代理后，使用独立浏览器账户通过 `http://127.0.0.1:15173` 注册、导入示例资料，API 返回 202，4 个任务经真实 Celery worker 进入 `ready`；刷新页面后显示四份资料，打开 Celery Workers 解析 artifact 成功。无百炼 embedding 凭据时，解析后的 `keyword_ready` 资料仍能用 `worker_prefetch` 检索到命中并展示 Unicode 区间，没有伪造向量结果；真实模型问答、浏览器断线重连和报告下载仍待验。浏览器请求与页面快照保存在 `.playwright-cli/` 和 `artifacts/support-agent/S5/S5-browser-keyword-*`，容器路径修复记录与部署检查见 `S1-path-green.txt`、`S6-deployment-check.txt`。

S5-cursor-conflict（已完成切片，TC-S5-03/08）：先为 SSE 客户端增加游标超过服务端末尾时的用例，现状只返回 `stopped`，红证据见 `artifacts/support-agent/S5/S5-cursor-conflict-red.txt`。最小实现增加 `onCursorConflict` 回调；工作台收到 409 后重新读取同一会话的持久化 snapshot，并用返回的 `last_seq` 建立新订阅，旧流在恢复过程中被 fencing 停止。组件测试覆盖首个订阅 409、快照游标从 9 回退到 3、重复连接和最终 seq=4 事件，前端全量 19 项通过，构建通过；绿证据见 `S5-cursor-conflict-green.txt`、`S5-cursor-conflict-ui-green.txt`、`S5-frontend-full-after-cursor-conflict.txt`。这是确定性组件验收，真实浏览器断网/服务端重启后的端到端演练仍待完成。

S5-browser-cursor-conflict（浏览器记录待补验，TC-S5-03/08）：请求清单 `artifacts/support-agent/S5/S5-browser-cursor-conflict-requests.txt` 含旧 Web 镜像的 SSE 409，随后重建镜像并手动刷新才出现 snapshot/SSE 200。它不能证明最新镜像会自动从 409 恢复，也不能证明注入的合成回答已落库或刷新可恢复。409 自动恢复目前只有组件红绿证据；真实浏览器该项重新标记待验。此前真实网络离线开关未中断已建立的 localhost SSE，API 停止时运行已终止，同样不计为重连成功证据。

S5-terminal-tail（已完成切片，TC-S5-02/03/08）：先为正文结束后断线补读尾部工具/运行终态写组件测试，并为 completed/partial/failed/cancelled/timed_out 五种终态写真实 PG + SSE 迭代测试。现状前端在 `message.finalized` 停止，completed 用例看不到尾部工具事件；后端五个用例均因终态后仍等待/发心跳而超时。初次 partial 前端失败含 mock 清理错误，该失败不算业务红。最小实现让客户端只在运行终态停止；`SupportEventStore.event_page` 短事务持有 run 共享锁，返回一致的事件、状态和 last_seq；SSE 排空该批终态事件后关闭。目标后端 10 项、前端 2 项通过，全量后端 208 项、前端 21 项与生产构建、Ruff 通过。红绿、回归和源码 hash 见 `artifacts/support-agent/S5/acceptance-terminal-tail.json`。

S5-native-stream-browser（已通过，合成内容的真实传输验收，TC-S5-03/08）：使用独立端口 18109、仅允许 research_test 的测试服务，产品 API 与原样生产构建的 Web 均参与；测试中间件在真实 SSE 的 seq=4 finalized 已发送后截断 HTTP chunked 连接，无浏览器 route/fetch mock，也未停止 Agent 演示服务。实际两次订阅游标为 2、4，均带 Bearer；第二次收到工具事件 5、运行终态 6，页面正文没有重复，取消按钮禁用，HTML 报告下载包含相同已持久化正文。随后刷新从 snapshot 恢复 completed/last_seq=6，终态快照未新增 SSE 请求。截图、下载及原始事件对账见 `output/playwright/support-sse-tail/`；机器记录及 hash 见 `acceptance-terminal-tail.json`。回答显式标注“网络验收夹具、不是模型回答”；这项验收不证明真实模型、Wi-Fi 故障、多 attempt 或 409 浏览器自动恢复。

复现此次浏览器传输演练（先跑完普通测试，再启动夹具；普通测试会重建 research_test，不能并发执行）：

```powershell
# 终端一：使用现有已迁移的独立 research_test，不连接演示 research 数据库
uv run python tests/live/support_sse_browser_fixture.py --port 18109

# 终端二：使用已经构建的 web/dist；新运行可换一个浏览器 session 名
npx --yes --package @playwright/cli playwright-cli -s=sse-tail open http://127.0.0.1:18109
npx --yes --package @playwright/cli playwright-cli -s=sse-tail snapshot
npx --yes --package @playwright/cli playwright-cli -s=sse-tail run-code --filename scripts/verify_support_sse_browser.cjs
```

夹具每次启动生成独立测试账户，脚本通过真实登录进入工作台，并在页面刷新前完成自动重连断言。演练完成后关闭测试服务；夹具控制接口只存在于 `tests/live`，不挂载到产品 API。

### 7.21 恢复交付工作（2026-11-30）

用户已授权继续五项交付，覆盖此前暂停。先对历史完整消息/摘要中的局部D/O引用、同编号碰撞和缺失本轮引用写测试；覆盖4000及完整12000两条裁剪路径、不同工具最新采样、同工具更新及不可变原件。先保存业务失败，再最小实现、相关回归和Ruff，随后真实三轮。不得把离线通过写成真实模型通过。人审不能代签，完整审核材料准备后再由用户最终确认；其他已授权实现与真实验证继续执行。

### 7.22 五场景真实Agent（开始准备）

先建立提示不泄漏控制端信息、每场景证据需求/结论边界、部分失败继续保留其余场景及恢复后新任务的用例，再运行真实F00–F04。复用现有L4b的真实故障任务与恢复断言，保留其原源码/hash。当前三轮为live-seventh运行中；sixth只因旧提示配置被preflight拒绝，0模型/0资源。

### 7.23 真实浏览器首次发现的检索信息丢失

首轮真实浏览器已调百炼两次决策/一次检索，模型连续相同query，被原保护partial，无回答流；不算浏览器成功。server、execution-1和失败录屏保留于output/playwright/support-bailian-recovery-first。先补多命中原文范围/配额测试再修ContextBuilder，之后相关与全量回归，再重跑真实浏览器与五场景。

### 7.24 重复动作反馈的有界恢复

先测试首次重复经反馈由模型finish、持续重复仍只检索一次、反馈跨checkpoint不重置、两步耗尽不增调用及权限错误仍拒绝；再实现固定安全反馈和v4 checkpoint兼容门禁。不得把额外决策当成额外预算，也不以自动finish使真实验收变绿。

真实浏览器第三次仍重复同query三次而partial，新增拒绝反馈已实际发送且只一次，原件保留。这不能被称为纠错成功。代码复核发现decide无证据目录而用户要求最终引用，stage职责提示存在歧义；仅补SYSTEM/answer描述，再运行同一浏览器问题，不收窄问题或伪造action。

### 7.25 F00实际目录丢失与日志重复采样

最新L6c-second前三轮过，F00 partial含无效D引用，F01因mcp_scope_mismatch越确认时间窗而failed；F02-F04未运行。先测试同scope不同limit不会挤掉KB、六个最新工具加缩小KB能共存、目录只为保留原观察分配、预选不伪造provider审计。保留所有真实失败，之后逐场独立捕获失败并继续其他场景。

### 7.26 本地范围错误反馈

先测试实际ScopedDiagnosticTools参数校验拒绝越窗、合法更正才调用一次、无O引用伪证据、再次错误和无决策余额不恢复、非范围授权错误仍抛出；再接graph/journal重放。旧目录预选首个graph夹具不可压缩headers已占满4000，不能算独立有效业务红；改较小工具结果后再验证目录对齐，原日志保留。

补充进度：scope/journal相关52过，追加真实PG提交后checkpoint前崩溃恢复两种分支均通过；五场景driver的模型失败隔离先2红/20过，修后相关46过，Ruff过。L6c-third三轮过、五场景全部实际运行，F00-F03 partial、F04 completed但缺依赖观察。fourth/fifth改为明确工具的任务后F00-F03机械通过，但正文存在无据推测；F04门禁曾误改为worker，现已恢复原依赖+日志条件。两轮仍保留失败，不能追认总体通过或自主诊断合格。后续先依据正文/原观察核对语义，不再靠调整工具名称门禁追逐通过。

干净部署first在容器下载tokenizer失败，second用宿主机新下载（非继承缓存）后启动全部服务，但API就绪未等；third补就绪后四份资料解析成功、实际broker/worker问答completed，却无检索命中/引用。复核发现driver遗漏显式向量索引（ready导入不等于vector ready），已补四源index阶段，尚待新实际运行。每轮资源/卷清理原件保留。新variant driver先写实现后补7条语义/错误身份断言，不追称严格先红；实际网络拆分/写阶段变体尚待运行。

### 7.27 原60题真实变体与评测入口（进行中）

最终使用三个validated-plan目录：`B07-variants-validated-plan-first`（28包）、`B07-deadline-validated-plan-first`（2包）、`B07-tcp-validated-plan-first`（1包），24个不同primary任务，资源清理全通过。早期包的queue参数错误、active空和采样时点缺口保留，不能用于最终证据。新驱动正式校验queue_name等参数。dev-diag-01实际队列1→0，holdout-diag-07/09原生active包含本任务；HTTP超时/真实hard limit与TCP两阶段超时另有原生见证。deadline是明确的专用profile，不修改默认L1契约。

新60题工作簿`B07-60-review-evidence-second`保留原题、全部21个来源、31包、公开附件与审核者补充事实，审核栏为空。六冲突样本仍需索引/原始评审绑定，不将该工作簿冒充旧36题正式packet。

`run_support_diagnosis_comparison.py`与`support_diagnosis_replay.py`提供无live MCP的固定工作流/ReAct对照；配置前先校验逐点人审声明，dev真实结果绑定后才可冻结，完整holdout匹配冻结。`finalize_support_diagnosis_metrics.py`另核独立答案审核，保留失败分母和unknown用量。组件/CLI/评分/变体契约35过，Ruff通过；CLI首轮11过/评分模块未创建的9个import error只是未实现记录，不算9个业务红。尚无实际正式对照或质量数字。

最新第六次自主真实Agent保留失败：round3使用〈O1〉等有限引用形式，旧校验未识别；F00请求不存在的get_database_records后拒绝。随后新增统一成对引用形式、历史全部形式脱敏v7/v3、六工具Literal及原有一次结构化纠错边界；相关回归已过，当前完整后端`B07-current-backend-full-third.txt`正在运行，真实模型尚待新配置重采后验。

冲突归档适配器采用独立存储URI，正文保留原逻辑URI/版本/时点和原件hash，通过现有正式手册导入、索引和current-review服务；不放宽原入口“同一源不能混用多个当前版本”的契约。预取资料直接绑定已保存官方配置/优化手册；其余五题有10个实际/明确自建归档输入，AI审核结论不进入正文。新脚本先实现、后补5个纯适配器测试，不追称严格TDD；尚待串行回归结束后运行相关测试和实际新schema索引。


### 7.28 原题逐点补证与最新统一状态（2026-12-01）

PRD5.60对应组合引用：先实际第八次[D5,D6]负例，再统一citation_format的逐成员ID/spans、历史整组脱敏、experiment_answer与评分。第五全量4116通过/18跳过/3失败/661.35秒：两项旧v3断言需同步v4；另一项30ms取消测试在SDK冷初始化就耗尽，改为500ms停滞流窗口，生产预算不改，相关20过。第六全量正在执行，不把局部数量累加作全量。

PRD5.61对应最小时序补采：dev-diag-07实际0→1→2→0且两个任务恢复完成；holdout-diag-10真实下游恢复、新任务completed、原HTTP仍running/result null、原Celery FAILURE/TimeLimitExceeded。仅补这两题，新增目录均资源清理。14项最初失败是validator尚未实现导致AttributeError，不算14项业务红；补实现后含旧边界相关29过。保留初次日志，不追称整个切片严格先行测试。

完整外观草稿的loopback TCP fixture先实现并跑实际本地HTTP契约：首轮1失败/3过，发现立即abort会使未消费字节丢失；随后在真实stop帧前等待消费确认，再截断，4项过。实际qwen-plus worker运行4次provider调用、242字全部保存、run/message均partial，原文与转发内容一致。随后正式导入运行/草稿/传输三份归档并真实索引，总36版本，原33版本保持。

第五60题工作簿含36包/24独立primary任务/9份历史附件，242文件hash与687次含重复quote范围核对；120点AI建议第二版包含用户明确的dev-gap-04题意确认。全部原题/必答点未改，人工栏仍空。文档与逐点建议脚本为准备工具，实施后用实际保存材料独立校验，不冒称业务代码TDD或人审通过。

模型探测保留固定F00/F01完整compose输入：qwen-plus思考两次仍过度推断；qwen3-max授权两次均ModelNotFound，随后只读GET模型目录192项，未列此名字；用户另准qwen4-max非思考两次，均有正文但F01仍不合格。用户新增准许qwen4-max思考两次，等全量结束后串行执行，生产.env保留。目录名单、成功返回、合法引用和completed都不是语义质量数字。

第七次F01具体服务名的旧文字勘误：原件仅能证明未登记服务参数，不能确定是postgres。第八次postgres日志mcp_tool_error也不等于数据库宕机。最新面试/部署/评测材料已同步当前边界，旧原件保留，整体五项目标仍active。


### 7.29 隔离的qwen4-max正文思考配置（进行中）

第七完整后端4142通过/18跳过/5既有warning/666.03秒，覆盖profile改动前的v8。最新干净部署fifth同样早于本profile：655字/5引用、MD/HTML与snapshot逐字一致、93源码匹配当时当前代码、全部资源清理；正文来源分组矛盾保留，不算语义通过。

qwen4-max思考两次分别1682/1814字，同F00/F01输入hash及每题一次已核，推断边界改善；F00“失败终态同样会写入”仍引用未直接支持该陈述的D4，AI核对S6/B07-compose-qwen4-max-thinking-ai-audit-first.json。用户明确另准8次真实Agent，.env保留，授权原件B07-real-qwen4-agent-authorization-first.json。用户回答审核“你决定”，只作AI判断，不代签真人。

先PRD5.63/ARCH8.9，再新增实际SDK/配置/公开元数据契约。首5失败4过中，1项是夹具误认max_tokens wire字段（锁定SDK实际序列化max_completion_tokens）；修正夹具后真实4失败5过：正文开关未生效、新模式配置被拒、设置变化未改变采集配置、公开模式缺失。随后Settings默认关闭开关，provider与配置采集共用compose_stream_parameters，stream严格启用1024预算、generate仍false；完整配置支持严格stream覆盖并保留旧形式，调用审计与live克隆传递有效模式。相关241通过/5.89秒，Ruff通过。当前新完整配置只读采集执行中，尚未启动授权8run；profile变更后的完整回归和干净部署另行留证。


### 7.30 原生动作schema与根类型实证（进行中）

第一轮qwen4真实验收B07-L6c-qwen4-live-first已结束：round1 awaiting_input、round2 partial后第三轮未执行，F00–F04全部partial，实际7runs/0 compose。根位置model_type多次经一次原预算纠错仍拒绝；七资源/匿名卷清理、原DB/agent corpus/输入/src保全、双engine连接释放及依赖恢复均true。AI核对B07-L6c-qwen4-live-first-ai-audit.json，不冒充8项通过。

PRD5.64根类型审计先8个行为失败，再实现共用围栏规范化与有限枚举，相关37过。原SYSTEM已要求一个action，最终不叠加额外root提示，不改变原structured_chat_messages消息形式。PRD5.65新模式测试首2行为失败+2缺接口；补最小签名后4行为失败，再实现默认关闭SUPPORT_DECISION_JSON_SCHEMA、caller Pydantic json_schema/strict及完整配置策略。本地解析/权限/一次纠错不变，未把数组转换成动作。

context v9将实际response_format与messages一起计数/绑定hash，历史编码仍v4。SDK与图HTTP集成首1失败/126通过揭露键顺序差异；对新增schema请求规范排序后相关274过/7.93秒，实际SDK native记录器分支等27过/3.04秒，Ruff过。旧消息hash仍独立读取。最新完整仍是改动前第七次4142/18skip，不能当成v9全量。

当前新完整配置B07-L6c-qwen4-current-config-second已实际只读采集通过，明确decision json_schema且非思考、compose 1024思考；原21源等保持。第二次8项实际验收B07-L6c-qwen4-live-second正在运行：三轮已awaiting_input/completed/completed，F00 completed但缺worker当前观察仍failed_evidence_gate，F01/F02 completed且必要证据门禁通过；F03/F04和最终清理待收尾。初读正文仍有引用/假设/时间边界问题，不能仅凭completed或模式修复宣布语义通过。之后须v9完整回归、最新干净部署和当前36源新配置；原formal门禁不代签。


### 7.31 当前 v9 全量、隔离验收与 AI 审核（2026-12-01）

第二次 qwen4 隔离实际8run已结束：三轮 awaiting_input/completed/completed，F00/F01/F02/F04 completed，F03 partial。必要证据2/5；F00缺worker，F04缺依赖，F03虽工具齐全但观察预算省略，不能计通过。45次结构化决策为object，7次compose均1024思考，59次provider尝试报告242220tokens；这些是本轮调用账而非质量指标。三轮纯helper、所有请求hash、逐句AI语义负例和引用范围另存 B07-L6c-qwen4-live-second-ai-audit.json。资源、保全及双engine释放全通过。原.env未改，8run授权已执行，未再调用qwen4。

最新完整后端4165 passed、18 skipped、5既有warning、678.81秒，B07-current-backend-full-eighth.txt；Ruff全src/tests/scripts通过。覆盖context v9、原生schema、完整实际请求预算和正文思考配置；后续只写证据/文档，没有产品src改动。此前第七次4142只代表旧时点，数量不累加。

最新 B07-clean-deployment-sixth 真正从v9源码副本、空卷和新下载tokenizer部署，四源导入/向量index、新broker/worker真实问答，742字5引用，MD/HTML与snapshot逐字一致，93源码逐字一致；自有容器/卷/网络清理通过。independent-verification.json和ai-semantic-audit.json分列：来源分组冲突及无直接证据的CLI细节仍是负例，机械部署不证明语义质量。

用户将证据判断交给AI，B07-60-ai-audit-second完成原60题/120点AI审核，14点补充或收窄，165次含重复文档范围核对；human字段全false，不代签。第五原材料再核242hash/687范围/36包/24primary/9历史，unsigned仍human_review_required。holdout-gap04较晚error不是宕机，holdout02公开附件为空，holdout07/09/11较早running不能冒充最新failed。原题及原件保留。

AI探索协议保存在B07-ai-exploration-procedure-first，使用默认.env的qwen-plus，检索36×3/诊断24×2、每题每方案一次、失败保留，不向模型送审核理由/控制事实；dev实际输出后绑定配置封存再跑holdout。正式人审CLI及gate保持，探索结果均formal_quality_evaluation=false。其有限AI参考排名或同代理AI质量判断不能称真人正式60题结论。当前实际运行以新目录收据为准。


### 7.32 实际探索结束后的上下文缺口（先规格，待业务红）

AI检索108行和诊断48行已按原条件执行结束；原配置/输入/源码保全及连接释放通过，原件不改。TC-S4-09/R06/R07/R11：用真实裸编号正文在完整历史/摘要两路径复现仍有局部编号，再屏蔽独立D/O标签且不扩最终引用格式；代码标识/UUID和当前问题/观察不改，v5兼容旧v4验收读取。

TC-S4-09/R07/R11：真实结构化日志压缩必须保留完整JSON行，含event/task_id/observed_at及原索引，覆盖标记和省略数明确；原结果不变；长单行不能剪成无事件名片段；每表示均≤1000，全部观察≤4000、完整请求≤12000。先真实输入业务红，后最小实现，相关回归/全量full ninth/clean seventh分别留证。零新模型抽样；当前仍不得把旧4165/clean sixth追认为v10绿。


### 7.33 最后摘要与当前工具的优先级（先规格，待业务红）

TC-S4-09/R06/R07：长当前问题10900测试字符、旧背景摘要与最新worker事实，须保留工具并省略旧摘要；同输入无历史的请求11771≤12000。纯复现见B07-last-history-vs-current-tool-discovery-first.json。当前完整第九次先收尾留证，之后正式用例业务红→最小裁剪顺序修复→相关/full tenth→clean seventh。context v11/历史v5，预算不扩大、当前问题不剪、缺口保持。不要把第九次追认为新顺序通过。


### 7.34 v10完整回归与v11顺序修复

v10 full ninth实际4178passed/18skip/5既有warning/656.86秒，session3686已exit0。新增最后摘要用例实际1失败1回归通过；修改摘要/观察顺序后相关105passed/7.80秒，Ruff通过。当前v11 full tenth（B07-current-backend-full-tenth.txt）执行中，之后clean seventh。裸编号6业务红与本次1业务红分别留证，不把原本通过的另一历史窗口用例算红；最终引用格式、预算、权限和原件不变。


### 7.35 完整回归中的既有计划计时假设

v11第十次4179passed/18skip/1fail/5warning/642.73秒。唯一失败为/probe测试期待计划30ms至少耗时25ms，而Windows该次实际约16ms，尚未检查生产测量值。仅改用例记录实际await请求与区间，验证恰一次0.03、响应包含实际等待并保留原返回契约；生产代码/预算不改。相关109过/1skip/12.33秒，Ruff通过。full eleventh另存，不能将计时测试修正计作产品业务红。


### 7.36 v11完整回归通过

full eleventh实际4180passed/18skip/5既有warning/646.02秒，session60487 exit0，覆盖当前v11/历史v5。Ruff已过，之后生产src不改。第十次4179/1fail原件保持；仅测试计时区间修正，不扩生产预算，不另算产品业务红。clean seventh另行实际执行，未以旧部署追认新源码。


### 7.37 v11干净部署与导出复验

B07-clean-deployment-seventh实际通过：当前v11干净副本/空卷/新下载tokenizer/四份样本解析与显式向量index/新broker-worker真实问答743字5引用，MD/HTML与snapshot逐字一致，93源码逐字一致；11自有资源独立docker inspect确认已清。语义另存ai-semantic-audit：D3来源分组自相矛盾、D6不直接支持-Q/queues语法；不据机械通过宣布答案质量通过。原.env默认qwen-plus保留，未新增qwen4请求。正式人审与五场景语义仍缺，整体不完成。


### 7.38 v11追加授权的8run复验及交付收尾

用户明确追加8次qwen4-max复验，收据B07-real-qwen4-agent-authorization-second.json绑定v11 third配置。session94128已exit1，原因为five_scenario_evidence_gate_failed。三轮awaiting_input/completed/completed且机械检查通过，F00–F04全部completed，必要证据3/5：F00缺worker状态、F04缺依赖探测。41次决策根object，7次正文1024思考，54次provider（41chat/7stream/6embedding）报告213473tokens、未知0；48份实际请求hash与日志完整原行重新核对。12/20/300、原题和门禁未改，guided=false，原.env保留；8run额度已执行完。旧second2/5仍保留，不能据批次计数推断因果改善。

原件B07-L6c-qwen4-live-third；逐句AI审计B07-L6c-qwen4-live-third-ai-audit.json与review/review.md。全部8输出实际阅读，9处负例绑定原文Unicode范围和实际compose目录：无文档仍写结果语义、日志不齐称齐全、较晚探针跨范围排除、未经核实任务身份、聚合深度确认特定消息、运行引用不支持一般失败写入语义、把尝试保存published说成保证保存。F04主要超时诊断方向适当；全文引用与必要证据仍未过。未收到的日志不算模型漏读，未发现本批ID串用，不凭负例推断其来源。

独立机械核对B07-L6c-qwen4-live-third-independent.json复核hash/分母/算术/9范围/8自有资源docker inspect缺失。首次核对器只识别no such network而拒绝network ID not found措辞，错误原文保留，修核对器后通过；不是产品业务红或资源清理失败。恢复独立核对另存：四项新任务完成且HTTP/PG一致，F01原任务完成，F02同原任务显式重试后完成，F03已完成旧记录与被拒0行保留，F04旧failed/downstream_timeout保留。原DB、语料/index、输入、src、两套文件树、worker依赖恢复及双engine连接释放均true。

本批只写证据与文档，产品src未变，未重复已通过4180全量和clean seventh。DELIVERY_STATUS/REPORT、ACCEPTANCE、部署、评测、面试与AGENTS同步当前终态；此前“待授权/运行中”仅在原历史文件保留。正式真人gold/质量、完整成功诊断视频仍缺，整体五目标不能标complete。不无修改收费重抽，后续先确定真实负例对应的最小改动和验收条件。

### 7.39 v11真实负例后的日志和提示修订（先规格，待业务红）

保存只读原型B07-log-shared-fields-discovery-first.json：实际F00/F03/F04原12行，v11各保留4行，公共字段原型各保留6行且包含领取/开始，实际token828/827/834≤1000，重建与原值相同，0模型调用。新PRD5.68/ARCH8.13明确无损共享编码、当前问题明确task_id优先、旧收据兼容、类型与冲突拒绝，再写正式测试复现当前缺少领取/开始的业务红。实现后相关/全量/clean另留证，不追认旧4180和clean seventh为v12通过。

同时发现COMPOSE_SYSTEM肯定断言“失败状态也会写入”与无文档只报当前事实的来源规则冲突，真实第三轮实际复述。去掉未绑定的肯定业务知识，保留一般来源/时点/路径/覆盖约束。提示字符串检查不代表模型效果，本批新收费额度尚未授权，修复与只读准备先继续。

### 7.40 恢复目标后的评测输入修复（先规格，待业务红）

用户恢复active并允许必要真实模型直接调用，无需逐批问费用，保存B07-real-model-continuation-authorization-open.json；旧8run限制不再阻止后续必要实测。v12 full twelfth已exit0：4195/18skip/5warning/656.71秒，尚无新部署/模型效果。

当前回放将大历史JSON拼question，旧dev07/08已证明挤掉当前工具。PRD5.69/ARCH8.14先规定公开非历史记录完整保护、历史附件独立可裁剪1500通道、原行/范围/来源保持、跨环境/未来拒绝、两方案输入相同及固定流程完整省略审计。正式用例先复现真实输入与合成预算边界，再实现context v13，旧v9指标保持。

### 7.41 v13实际收尾与v14实证修订

v13全量4206/18skip/5warning/595.62秒；clean eighth823字5引用、真实broker/93源码/双格式/11资源清理核对通过，正文语义负例另存。qwen4 fourth实际8run：三轮机械过，五场景F03partial其余completed，必要证据2/5；42决策根object、7正文1024思考、55provider报告225817tokens、49请求hash核对。8输出逐句AI核对8处问题，原DB/语料/index/输入/src/连接与8资源清理通过。独立核对器首次沿用旧终态计数失败，修为本批原件复算后过，原日志保留，不算产品红。

24题只读输入测量显示1500历史上限丢关键旧状态；B07-replay-v13-history-budget-discovery-first证明4000仍在总预算且保留dev07/08队列/worker。F03旧/新API日志实际相同，去重误报缺口发现B07-v13-redundant-log-omission-discovery-first。先PRD5.70/ARCH8.15，再正式用例真实业务红，v14保留历史4000与严格等价日志来源，不改旧partial/门禁；简化无长度要求的正文和补足自主当前基线取证说明，效果另实测。


### 7.42 v14完整回归、部署与真实取证收尾

full fourteenth 4216passed/18skip/5既有warning/605.90秒，相关104及Ruff已过。clean ninth实际762字5引用/真实Agent broker/93源码/双格式/11资源清理核对通过，2正文范围负例另存。六次保存F00/F02正文筛选完成，qwen4两答未见实质错误；DeepSeek两答越界、Kimi两次请求失败，未改.env、不重抽，不将筛选当完整验收。

v14 qwen4 fifth完整8run：三轮awaiting_input/completed/completed且机械及独立AI通过，F00–F04全部completed，必要取证5/5；50决策object、7正文1024思考、63provider报告271034tokens、未知0。57请求hash/24压缩日志原行/93源码/DB语料输入和双engine保全通过，8资源独立确认缺失，4恢复新任务completed，F04原失败保持。逐句AI仍有3处负例（F00原因排序、F01建议范围、F04通用状态到业务库内容），整体未通过；首次核对器仅network条目缺容器卷键失败，保留后修正，不算产品红。

36源默认v14完整配置只读采集passed。AI v2基准原型先契约/9fail3pass，修为16项纯unittest通过及目录Ruff通过；失败正文保留排名分母、调用前冻结漂移锁存，未改产品src/原协议/旧实验。尚未freeze/新模型对照。浏览器新计划保留原问题及四次真实执行，增加恢复/retry completed判据、独立语义/下载逐字核对并绑定113文件，尚未执行，不替代实时Lab验收。


### 7.43 v14真实浏览器失败的最小修正（先规格，待业务红）

output/playwright/support-bailian-v14-first已执行原问题/四attempt：恢复completed，取消保留，retry partial，成功门禁实际exit1。21provider已知tokens小计54380、2usage未知，总量unknown。5下载正文逐字、113绑定文件不变、server保全/连接/临时token删除通过；独立AI指出正文引用与绝对推断问题。只读catalog重核16/16有效，目录仍全来自第一观察。另36源3原dev词法问题0命中，3单词对照331/26/38，完整DB/语料/输入/src保全通过，零模型。

PRD5.71/ARCH8.16先明确strict-first词法空召回OR回退及8条目录跨检索轮流选择。目录真实第9条/无效来源仍gap，预算/权限/原问题/失败分母不变，不降低浏览器成功门禁。接着正式业务红→两个独立文件最小实现→串行相关/全量→新配置与必要真实复验。当前4216/clean ninth/live fifth/browser first全部只属修改前v14，不能追认为新修复通过。


### 7.44 修复后实际复验与AI v2预注册运行

full fifteenth4247/18skip/5warning/2subtests/683.84秒，clean tenth707字4引用/93源码/双格式/真实Agent broker/11资源核对通过（默认qwen-plus4语义负例）。隔离qwen4 config sixth通过，实际8run三轮通过、必要取证4/5；F03partial因9tool/8目录及预算省略，F02一句无证据因果。52决策object/7正文1024思考/65provider报告292370tokens未知0，59请求hash/24日志原行/7目录审计/保全/8资源/4业务恢复核对，原失败保持。

新浏览器保留原问题4执行，恢复/retry均partial，成功门禁exit1；23provider已知63930tokens、2usage未知，总量null；15请求hash、5原生下载逐字、112文件保全通过。独立AI3处支持问题与主题缺口另存；轮流目录生效不等于语义覆盖完整。

新36源qwen4配置2853aff5…875c只读passed。AI v2执行器最终保全缺口先离线红后25项纯unittest绿，失败保全非0退出，汇总器拒绝false/missing，未改产品src。首次dev前已预注册模型/配置/源码/runner/参考/分母/评分规则/前置失败记录并文件核对60题120点；原.env保留。当前唯一外部执行检索108行（session91208），随后48诊断回放；dev后封存holdout、跨mode不调参，原human门禁未签，尚无最终指标。不覆盖旧结果或以低分重抽。

### 7.45 AI v2检索108行与逐句评分实际收尾

旧91208已terminal exit0，108行全部completed/nonempty；六项保全严格true，cleanup无错。dev54行实际hash绑定后封存并执行holdout54，112项manifest和108正文请求hash独立核对；原60题120点、参考、配置和实现不改。检索252次provider已报告546803tokens、unknown0。有限AI参考30题/方案：vector Recall@10=29.72%、MRR=.3183；hybrid=25.00%/.2562；rerank=29.44%/.3459，未证明混合/重排普遍收益。

全部108答案逐句AI审核并独立核绑定/分母：点176/216、结论95/108、全文引用51/90、无据35/108、空0/108、不足证据16/18；IO越权0但答案范围违规2，质量与机械终态分开。见[本批报告](AI_BENCHMARK_V2_RETRIEVAL_RESULTS.md)。当前唯一外部进程16909串行运行同冻结48行诊断回放（live MCP=0），完整156行仍未完成，未据dev评分调参，原人审仍未签。真实Agent/浏览器失败和成功演示缺口保持；不改旧失败或冒称全目标通过。

### 7.46 AI v2原60题156份对照与逐句AI评分完成

16909诊断48已terminal exit0，35completed/13partial/空0；retrieval108与diagnosis48全部逐句AI审核、source/answer/protocol/request绑定/Unicode与实际来源检查、固定分母直接复算完成。两批six preservation stricttrue、cleanup无错；164manifest/78dev封存/263实际request hash独立核对，跨mode351文件（93src）一致，60题120点逐字不变。共455provider已报告1564672tokens，unknown0，诊断live MCP=0。

完整点270/312、结论136/156、引用84/138、无据47/156、不足证据16/18；实际IO0违规、答案scope2违规、空0。诊断fixed/react点47/48与47/48、结论23/24与18/24、全文引用19/24与14/24、无据2/24与10/24，不能预设ReAct更优。两mode各dev→freeze→holdout，未调提示/配置或低分重抽，原件不覆盖。见[完整报告](AI_BENCHMARK_V2_RESULTS.md)。

原真人gold/评分仍未签，不代填human。实时sixth Agent4/5/F03partial/F02因果及最新浏览器双partial/主题缺口、完整成功演示仍待修复验收。当前无外部评测进程，仅只读修复提案/独立汇总审计；提案不是实现，不将基准执行完成替代五目标完成。


### 7.47 评测后运行引用容量修复（规格已写，待业务红）

PRD5.72/ARCH8.17先修订：同一最终可见合法tool在既有20调用以内均可引用，不再独立截前8，真实溢出/无效分原因，1000/4000/12000及12/20/300不变、D8及partial不变。先保存sixth F03公开9观察/8目录缺口，再新增一般9/20/21与无效源/两位引用重核业务红→最小实现→相关回归；不得宣称预算/检索/语义已修好。156已冻结对照不修改或重跑，新配置/源码另记录。


7.47实施进展：4纯业务红→4绿，运行引用容量对齐20且容量/无效原因分开。新增真实PG保存/快照/双导出检查发现采样身份未渲染的业务失败，最小reports.py补工具/采样编号脚注并转义HTML；首相关107过/2失败+2subtests保留，修复后112passed/2subtests/15.49秒，Ruff src/tests/scripts过。旧F03公开请求原值不改，9O重建6617token（旧6485，+132）仍<12000，原D缺口及partial保持，零模型。完整sixteenth session89599执行中，新部署/实时Agent/浏览器尚未复验；156旧实验不追认新源码效果。


7.47回归收尾：sixteenth session89599已terminal exit0，4252passed/18skip/5既有warning/2subtests，732.93秒；产品仍仅answer.py/reports.py两文件与冻结AI版不同。完整后按代码复核补强测试，使MD和HTML都逐项核原ID/时点/工具名，单独PG1passed/1.53秒及该文件Ruff过，产品未再改，不重复全套。S6/B07-runtime-catalog-authority-first/acceptance.json与manifest已保存。没有新模型/部署/实时验收；156旧结果与原失败保持。

下一片只读原型已量化：F03文档quote仅目录一次，9tools3857+检索骨架169合并4026，仍超4000共26；共享相同环境头的假设可无损还原为3686观察/855最大单项/8992完整。未验证raw artifact_id或创建合法新目录，不能将原型发模型。且原8raw本来没有SupportLab结果存储/生命周期直接手册，需独立改进检索上下文而非只省token。


### 7.48 Compose单次计划与公共环境（先规格，待业务红）

PRD5.73/ARCH8.18先写：全部raw先核有界目录，再一次最终预算；正文doc-once、同值当前环境头可逆共享，仅解释表示，v15/历史v5。决策输入、12/20/300、1000/4000/12000、D8/O20及真实gap→partial不放宽。保存F03/浏览器公开输入先取正式业务红，再最小实现/相关/完整回归，新配置和真实验收另采。old156已完成，原件分数不改；业务手册/主题缺口仍须另修。


7.48相关回归：5业务红→5绿，143pass/2subtests；malformed citation3实际error再修非dict跳过，v4活动checkpoint1红/1原绿后graphv5。相关第二批306passed/1既有warning/5subtests/60.43秒、Ruff src/tests/scripts过。document-once骨架/公共环境精确反解及原F03检索+9tool同输入、纯graph只build一次、provided/history原来源与预算保留。尚未新全量/部署/真实模型，不追认旧4252或156分数；下一步决定能在D8下保持原问题主题的文档证据单元，同阶段合并完整回归。


### 7.49 章节证据单元（先规格，待真实业务红）

PRD5.74/ARCH8.19选择新导入section_window_v1；保持原chunk边界校验，避免动态多span契约。以保存Celery真实名/default/定义/限制连续原文和原两题可容纳集合先红；只组合可证明同leaf的原生无页heading/段落/列表/代码，512含前缀+2000char双限，表格/PDF/重复heading不跨越。旧ready去重/旧36/7986与156冻结原件不改，验收另新owner/source/index。新306相关仅证明v15，分块再改后需相关/合并完整回归与真实模型，不虚构提升。

7.49实施中：初版section_window_v1及新导入profile/metadata已写，4项保存官方资料fragmentation业务红→4绿。最新相关回归 **23 failed / 173 passed / 3 skipped / 24.22秒**，日志S6/B07-section-context-first/related-first.txt。22项导入失败来自旧review._chunk仅支持单parser block，另1项来自无页码native PDF误受2000字符上限；ARCH8.19已补严格passage来源分支及PDF/provenance/scope要求，尚未实现修复。原失败保留，不能移除来源校验求绿。新完整回归/配置/部署/实时Agent/浏览器均未执行，旧306/4252及156指标不追认当前源码。

7.49回归收尾：严格passage连续原block/真实heading/range/原文/metadata验证及is_native_unpaged_text统一边界已修。独立复核的外部heading损坏/删除新声明降级legacy3红已保留并修；相关319passed/3skip/3subtests。首次全量seventeenth4fail/4385pass保留，4项旧fixture或旧预算预期适配保持原rollback/来源/目录检查；相关49pass。eighteenth完整 **4389passed/18skip/5既有warning/5subtests/680.96秒**。之后仅新增日志等价真实build_compose省略→提示/metadata映射和事件变化保gap正负2例，2pass；产品源码未再改、Ruff全通过，不重复全量。下一步fresh独立owner/schema从旧36原始字节重新正式导入及真实embedding/index，再采新配置/真实Agent/浏览器/部署；旧156不改、不追认新分数。

### 7.50 真实新语料准备的连接编码失败

first新schema已建26产品表，但checkpoint setup InvalidSchemaName，36原文尚未导入、provider0；旧DB/文件/.env/156保全六项全true、连接归还/engine释放全true，原失败保留。已查SQLAlchemy URL query空格变+后被psycopg当字面值，污染search_path；产品Saver同转换存在同类风险。先PRD5.75/ARCH8.20→真实PG红→最小修复→相关/完整回归，另fresh second重导，不覆盖first或把它说成模型失败。


7.50回归收尾（2026-12-02）：真实PG有效red-second复现options/appname空格及+被误解；最小dialect参数修复相关133passed/1warning、Ruff通过。full nineteenth已terminal4392passed/18skip/5既有warning/5subtests，31072.94秒含用户暂停，不作性能比较。first新语料0模型/六保全全true且26表保留；下一步fresh second重新正式导入、真实embedding/index，旧156不追认新源码。


### 7.51 新语料与8run、浏览器first真实结果（2026-12-02）

36 original正式重导/1149新块/137embedding/config采集完成，旧36/7986/156/env六保全全true。新8run全采，F03解除partial但F04缺dependency取证4/5，独立语义问题仍在；65provider304620tokens未知0。browserfirst3执行保留真实中断/重连/刷新/取消及4下载逐字核，恢复partial，正常取消EventConflict被夹具误判fatal导致第4queued/第5未执行。first清理/保全通过；先修artifact精确取消证明/真实futureidle/SSE关闭后另fresh second，产品当前4392全量不改，旧失败不重写。

### 7.52 新有界文档目录（先规格，待业务红）

browsersecond五执行已采齐：恢复completed/重试partial/第5Labcompleted，实际4MCP与4O。七下载已实际readonlyDB逐字核、8自有资源独立实探缺失，九保全全true；server因retry非completed正确失败，原D8/语义缺口保留。PRD5.76/ARCH8.21新版本D16、原1000/4000/12000及12/20/300/O20不变；先原问题/16/17业务红→最小实现→相关/完整及新配置/真实验收。容量不替代最终支持审核、取证计划或真人门禁，旧156不重写。

7.52实现收尾（2026-12-02）：9项实际原件/组件容量业务红及真实PG保存/旧v5恢复2项业务红后，answer单一D16常量/审计同源、contextv16/graphv6已实现。相关105通过；full20为4401通过/2旧D8目标失败，原件保留。图审计改三批各8继续验证24→16/8省略及partial；两批目录与六工具共存的字符计数夹具缩小非目标细节（250→80），原预算不改，真实Qwen完整原件预算另有测试。适配首轮9返回被既有每检索8裁掉的失败保留，改三批后3相关通过。full21为4403passed/18skip/5既有warning/5subtests/687.34秒，Ruff通过。证据在S6/B07-document-capacity-first；旧失败不追改。

新配置B07-document-capacity-config-first已实际只读核36源/1149块/全部新schema表及原索引复用，0模型/embedding、7项保全与连接/engine清理通过；SHA256为9bdb845ef2234aa83e3919a7d9bf58b401364f3b4ccc6f7e7ba299498d0704f2。旧corpus config/156不覆盖，该次采集不等正式freeze。取证覆盖仅有独立stdlib草案/17离线绿，尚未接图；需要新规格/正式业务红。

一次正文审核可行性原型B07-review-prototype-first：两份旧F00/F02实际post-budget packet/原稿，41离线严格检查通过（8有效guard红已修，最初loader错误不算业务红）。各1次qwen4-max非思考structured生成，实际29139tokens/unknown0，但两份均locator_requires_scalar拒应用；独立14unit/70定位核20非法object、5完全缺ref绑定，并发现无据因果/比较排序/省略行任务归属等残余语义问题。0acceptedpatch，不接产品、不放宽定位追认。下一协议需更细的服务端文本单元和可追溯有限证据单元，正式账本/原稿透明修订/恢复/SSE/报告仍未实现；不能把原型或纯模块检查当真实质量通过。

### 7.53 正式取证覆盖接线（先行规格，待产品业务红）

PRD5.77/ARCH8.22明确公开能力与任务profile、首正常动作scope、服务端补齐整类任务必采、一次有预算/可恢复反馈。尝试与值分开，错误探针不自动导致失败或证明宕机；资料尝试不证明主题支持。scope误分类仍须真实AI独立审核。先可调用中性接口和正式图/PG漏整个依赖的有效业务红，再并行实现metadata/纯覆盖与图接线；DB/pytest/model仍root串行。新contextv17/graphv7，旧v16完整4403只属前一切片；新配置/真实复验/部署须另留证，不改旧失败。


### 7.54 嵌套环境无损编码（先规格，待业务红）

PRD5.78/ARCH8.23先行。v17新8run已terminal失败：三轮过、五场景机械2/5，F00/F02/F03手册被预算裁掉；独立语义F00/F02/F04四material另修。环境路径共享离线11744可保F00全部8O+8D，先在当前builder用三份公开原件留红，再纯codec/单次预算最小接线、v18/v8边界及必要相关/完整回归。预算不扩大、旧失败不追认。env-only相关first为7fail83pass，其中F03实质仍删检索（全保需12209），其余为旧v1/v7契约夹具；保原失败后追加严格同字符串observed_at alias候选以覆盖第三份实际输入。后续新配置、真实8run/浏览器、评测/部署/演示仍必须完成。

### 7.55 复验暴露的正文与目录容量缺口

按 PRD 5.79 与 ARCH 8.24 验证保存的 F04 输入及原浏览器重试的检索控制。正文检查包括压缩前后的证据身份、逐字引文、工具字段与真实预算。检索检查包括真实适配器调用选项、默认额度、超额返回、64 KiB 保存与恢复。产品回归通过后重新采集配置，串行执行真实 Agent、浏览器和干净部署。五分钟演示和评测均绑定各自实际使用的版本及收据。

### 7.56 核对结论、建议和提要中的证据边界

按 PRD 5.80 与 ARCH 8.25，用原第三轮、F02 和浏览器重试的保存输入核对提示。复验核对完整证据、结果和成本，保留 v19 的八次运行、浏览器与干净部署原件。

### 7.57 资料补查与任务关联

按 PRD 5.81 与 ARCH 8.26 验证组件计划下的合法手册补查、实时范围变更拒绝，以及按本轮提供身份区分实际送达日志。重新采集配置后验证真实 Agent、浏览器和空卷部署，保留 v20 验收收据。

### 7.58 真实 Agent 与浏览器回答的语义闭环补齐（context v25 / graph v15）

按 PRD 5.85 与 ARCH 8.30 先行补齐覆盖 F00/F01/F03/F04 及注入安全边界的业务红测，确认基线复现失败后实施最小源码改动，升级版本至 `support-context-v25` / `support-graph-v15`，完成全量单元测试、Ruff 校验、只读配置重采、独立新目录真实 8-run（三轮对话 + F00–F04）机械与逐句语义核对，以及独立新目录真实 5 流程浏览器取证、7 份导出 DB 字节一致性与回答语义核对（Lab 显式给出 `GET /tasks/{task_id}`，重试文档回答严格收窄 `celery.backend_cleanup` 与 `celery beat` 条件）。

### 7.59 在线检索与证据核验（PRD 5.86，ARCH 8.31）

| 用例 | 初始条件与操作 | 验收标准 |
| --- | --- | --- |
| TC-RAG-01 | 同一用户以相同模型重复查询，期间更换版本或删除资料 | 开启缓存时只请求一次向量，每次按当前权限和版本重新召回。跨用户、查询、模型与端点隔离，坏值和服务中断可回源 |
| TC-RAG-02 | 在两路召回之间切换资料版本 | 同一轮只见同一快照，候选查询不回传向量、分词索引等大字段 |
| TC-RAG-03 | 聊天开启重排并指定三条结果，中途恢复运行 | 先重排再截断，只消耗一次检索预算，配置漂移不能混用已保存的操作 |
| TC-RAG-04 | 多轮命中两份手册的多个片段，生成期间篡改或删除一份 | 每阶段一次批量查询，每份文件最多读取一次，逐条核验，保留另一份手册的有效引用 |

**2026-12-13 验证记录**

- 在隔离 PostgreSQL 17 / pgvector 上，两份资料共 9 次命中的生成前核验，改动前执行 18 次 SELECT，改动后执行 1 次，每份文件读取一次。生成后单独再查询一次并重新核验。删除、篡改、越权与重复误引均有回归用例。
- 并发删除测试在全文检索和向量检索之间提交变更。修改前只剩一路分数，修改后两路共享快照，下一次检索不再返回已删除资料。
- 真实 Redis 7、数据库与 Worker 入口配合模拟供应商，两次同用户同查询共调用一次向量生成、两次重排，每轮一次检索预算。未调用付费模型，未测量真实问答质量或端到端加速比。
- 后端全量回归 4683 通过、18 跳过、5 条警告。跳过项依赖符号链接权限或 POSIX 文件语义。随后补测默认方案切换向量模型、端点及缓存故障后重复写入，复现 3 项失败，修复后相关回归 301 项通过。Ruff 通过。两轮测试覆盖有交集。

### 7.60 导入与事件可靠性（PRD 5.87，ARCH 8.32）

| 用例 | 初始条件与操作 | 验收标准 |
| --- | --- | --- |
| TC-DOC-01 | 上传同内容的两份不同资料、重发、删除后重传，或用显式键绑定不同 URI | 独立建档、同请求复用、重传可见、冲突返回 409 |
| TC-DOC-02 | 旧版本后完成、重试并发、原件缺失或损坏 | 不回退当前版本，每次重试只投递一个任务，失败版本可查询 |
| TC-DOC-03 | 预览多版本、片段和部分原文，随后删除资料 | SQL 数量稳定，原文按需读取，删除后不能读取 |
| TC-STREAM-01 | 回放一次、持续回放、游标异常、连接迟迟无响应或主动停止 | 首批只读一次，数据库查询不堵塞事件循环，错误及时返回，超时重连且停止后不重试 |

### 7.61 资料状态与引用展示（PRD 5.88，ARCH 8.33）

TC-DOC-04 验证有无密钥、向量未建立、配置不匹配和已匹配时的资料状态，检查上传后提示和刷新。TC-REF-01 验证工作台对不含文本片段的运行引用仍展示真实来源信息。

TC-REF-02 在取回片段后、生成最终引文前终止或澄清，导出保留检索过程，引用列表为空。TC-DOC-05 预览时资料被替换，按旧版号触发建索引应无外呼并返回 409。

**2026-12-13 验证记录**

- 发布顺序、并发重试、原件损坏和取消测试首次 8 失败、1 通过。报告新增用例首次 6 失败。前端等待响应头超时相关用例首次 3 失败。修复后，重复请求只发布一次，解析期间可以取消，报表只将正式引文作为新运行的回答依据，等待响应头超时后按原游标重连。
- 扩大回归发现同一来源、同一原件换媒体类型时，需要独立导入记录。现记录 `media_type_conflict` 并保留原版本，不派发错误的解析任务。预览完整文件与完整原文下载均校验 SHA-256，部分读取只检查归属、删除状态、长度及字节范围。
- 后端相关回归覆盖 S1、S2、流式输出、恢复、报告、语料和冻结检索等，787 通过、3 项因 Windows 符号链接权限跳过、1 条警告。Ruff 通过。前端 7 个文件、123 项通过，生产构建成功，存在打包体积提示。Playwright 在 1280 × 820 和 390 × 844 下使用模拟接口检查资料状态、刷新、手册预览和运行引用。未调用外部模型。

### 7.62 使用与评测（PRD 5.89，ARCH 8.34）

- TC-SCOPE 验证普通问答不预取环境、切换环境清理子项、确认与清除、跨会话隔离、过期版本冲突及重试一致性。
- TC-QUALITY 对已知数据校验 Recall、MRR、引用准确性、无据断言比例及缺失审核分母，不修改冻结数据或代签审核。
- TC-PLAN 对标识符、复杂多主题、指代追问检查直接检索、拆分/改写、来源与预算。
- TC-USAGE 验证真实请求与缓存命中区分、耗时与缺失用量、重放及旧数据兼容。
- TC-DELTA 验证首字、时间窗、字节拆分、持久化失败和取消，记录微增量的写入次数。
- TC-BUNDLE 比较生产构建首次加载字节数，验证按需加载后引用、Markdown 及移动布局。
- TC-AUTH 验证初始请求和事件流返回 401 后均可回到登录页，重新登录后重新加载工作台。

#### 2026-12-13 验证记录

- 隔离 PostgreSQL 和 Redis 的后端全量回归 4749 项通过、18 项跳过、5 条警告。跳过项涉及 Windows 环境的符号链接权限与 POSIX 文件语义。随后增加了两项先失败的回归，修复首尾空白导致重复查询、派发失败误计检索次数的问题。包含全部 S4 及相关缓存、流式和离线评测的复测 595 项通过、2 条警告。这两次有重复覆盖，不能相加。
- 128 次连续单字输出在测试中产生 3 条增量写入，首字立即持久化，正文保持一致。供应商分段和响应间隔不同，写入次数也会变化。
- Vite 生产构建的入口 JS 从 992.82 kB 降到 499.15 kB，gzip 从 312.81 kB 降到 160.10 kB。进入工作台再加载 330.86 kB，Markdown 168.18 kB 和现场诊断 4.09 kB 按需加载。体积变化仅针对入口脚本，未测真实网络耗时。
- Playwright 使用本地生产构建与模拟接口检查 1280 × 820 和 390 × 844 的登录、Markdown、运行指标、诊断范围确认及清除、引用抽屉。手机宽度下未发生横向溢出。
- 前端 9 个文件、144 项测试通过。两次默认 5 秒限制下各有一项不同的组件测试超时，最终验证使用 `npm test -- --maxWorkers=2 --minWorkers=1 --testTimeout=15000`，未调整全局限制。jsdom 仍提示文本框高度计算为 NaN，浏览器检查未复现。TypeScript、Vite 生产构建、Ruff 和 `git diff --check` 通过。
- 离线复算 v24 的 108 份检索回答，三种方案的指标与历史记录相符。详见[质量评测](RAG_QUALITY.md)。本次未请求外部模型、进行正式人工审核或部署生产服务。

### 7.63 多主题证据分配与长会话（PRD 5.90，ARCH 8.35）

- 验证三主题各有八条独立候选、命中较少或重复、明确指定额度及恢复执行。
- 验证长事件流的分批查询、首个游标、断线续读、单次读取边界与终态关闭。
- 用长会话测试衡量流式增量和草稿输入时已有消息的重复渲染次数，同时检查新正文、指标和引用。
- 检查恢复长会话后的定位、滚动跟随和上翻阅读。生产构建初测，在 820 px 高视口恢复第 31 轮时，最新回答顶部仍在视口坐标 6452 px。

#### 2026-12-13 验证记录

- 新增后端用例首次 7 项失败、1 项通过。修正后，三主题独立候选按 5、5、6 条取回，16 条全部送达，状态从部分完成恢复为完成。首次仅命中 2 条时，后两次额度调整为 7 和 7。测试同时覆盖去重后释放的额度、显式限制与恢复执行。
- 从序号 8 开始的单次回放读出 131 条事件，三批分别为 64、64、3 条。读取期间新增的第 140 条留到下一次请求，持续订阅可收到终态。后端 S4、S5 及相关检索、资料、浏览器测试共 1516 项通过，5 条 Alembic 既有弃用警告。
- 30 轮历史对话、10 次独立增量下，历史运行指标组件的额外调用从 300 次降至 0 次，输入一次草稿从 30 次降至 0 次。该用例统计组件调用次数，未测端到端耗时。
- Playwright 使用生产构建、模拟快照和事件流，回放 130 条增量后，最新回答在桌面视口中的顶部坐标约为 495 px。在 390 × 844 视口展开指标并查看引用通过，未见横向溢出。
- 前端 9 个文件、146 项测试通过，单项测试时限为 15 秒。TypeScript 检查、生产构建、Ruff 和 Git 空白检查通过。jsdom 仍有既有文本框高度警告。未调用外部模型或部署线上服务。

### 7.64 回答质量与诊断成本（PRD 5.91，ARCH 8.36）

执行[分阶段方案](ANSWER_QUALITY_PLAN.md)。先复现空答、错引、合并查询绕开拆分、单项检查多次规划，再逐步修复。每步覆盖无证据、取消、跨环境、恢复或适配器失败中的有关分支。已知题样例和新增测试分开登记。

2026-12-14 已实现五步并完成抽查。后端相关回归 1,575 项通过，规则调整后复测 125 项通过。前端 151 项通过。实际多主题检索按 5、5、6 分配，附加重排和复核增加了用量。单项检查在本地 HTTP MCP 测试中未请求模型。完整 60 题重新评估及人工审核待正式推广前执行。

### 7.65 相同采样与澄清（PRD 5.92，ARCH 8.37）

在完整 60 题基准运行后单独验证。先复现同一参数多次调用导致耗尽步数的诊断，再加入重复检查保护。确认显式复查、不同参数、失败和状态改变仍能继续。分别核对模型检索、澄清和引用质量，单独记录调整后的结果。

2026-12-14 已完成 60 题逐答 AI 复核和后续四题定向试验，保留一题的两轮复测。已接入重复采样保护、证据提示和内部编号检查。重点回归 202 项通过。详见[方案及实测限制](ANSWER_QUALITY_PLAN.md)。

### 7.66 发布前逐项检查（PRD 5.93，ARCH 8.38）

以 60 题聊天实测为对照，先覆盖伪造引文、参数错配、错误任务、流中断和恢复，再验证真实模型能否遵守协议。分别统计整答引用支持、要点覆盖、澄清、停止、运行失败及调用成本。交付时复跑完整测试、工作台和新版本的 60 题，不把警告数量当作准确率。

### 7.67 恢复回答完整性（PRD 5.94，ARCH 8.39）

按[回答质量方案](ANSWER_QUALITY_PLAN.md)依次验证段落选择、目标任务日志保留、同一读数去重和多项问答。先用开发题对照输入及原始输出，再运行完整回归和独立的 60 题已知题评审。并列引用充分性、要点覆盖和无据断言，保留所有失败和澄清。

### 7.68 用足已取得的材料（PRD 5.95，ARCH 8.40）

优先验证同名配置跨来源、同任务多时点、用户提供的异步状态与只读实测混用。以开发题验证后再独立运行已知题。所有测评保留源码和成本记录。

### 7.69 补充恢复记录与核查建议（PRD 5.96，ARCH 8.41）

先复现第四轮遇到的恢复记录未显示、遗漏已取得的观察、建议夹带跨组件配置等情况，再分别修改解析、呈现与回答协议。逐题对照有无依据、要点与结论变化，保留每次尝试的原始结果。

### 7.70 处理已观察事实与缺口相冲突的情况（PRD 5.97，ARCH 8.42）

在第五轮已冻结的真实模型结果之外，独立核验候选句子与既有读数冲突、文档内容挤占原任务记录的情况。只对显示前处理做离线验证，保留第五轮原始输出和得分。

### 7.71 逐项补全与模型对照（PRD 5.98，ARCH 8.43）

固定开发题的模型输入，记录不同模型在送达资料不变时的原始候选与可见回答。分别衡量检索、证据选择与显示损失。先写失败用例，再处理核验与搜索策略，采用相同题目和计分条件进行整批检验。未达标时保留该批，分析失败模式再验证，不按题号编写规则或替换原始结果。

### 7.72 减少无据断言与检索遗漏（PRD 5.99，ARCH 8.44）

第六轮严格通过 32/60，含无据断言 12/60，参考覆盖 83.78%。先验证上下文补充、跨组件配置、诊断核查建议和单独聊天配置，再实测整批及预先固定的新增题。

### 7.73 按标题规划互补检索（PRD 5.100，ARCH 8.45）

第七轮严格通过 32/60，诊断通过 18/24，文档相关题有 11 道含无据断言。开发集 15 道可答文档题的标题规划原型参考覆盖 98.33%。先验证范围、计量、恢复与邻段审计，再用模型实测正文及完整题集，保留预定门槛。

### 7.74 核查显示与独立样本（PRD 5.101，ARCH 8.46）

第八轮严格通过 38/60，达到五项门槛。对比已归档的候选与可见结果，验证条件和核对措辞。另对预先固定的 12 题各执行一次，严格通过单独统计。

### 7.75 提高严格通过率至 85%（PRD 5.102，ARCH 8.47）

基线 38/60。先分析未通过的 16 道文档相关题和 6 道诊断题。用开发组检查生成前的证据核对、条件保留和对照建议。完成受控实现和回归测试后对完整 60 题及新增 12 题分组实测。保留旧分数和失败样本。

### 7.76 让检索与正文关注同一组技术术语

第九轮 39/60，诊断 22/24，文档 17/36。补充术语覆盖、错引、建议被误拦及越界回归。用同一份题集、证据、指标和预算完整复测，逐题记录未通过原因。

### 7.77 发布前核对断言和保留意见

第十轮 49/60。先对拒绝的建议、时态歧义和无关配置建立反例。复用整批真实候选核对发布变化，真实调用单独统计，保留各次失败和未通过内容。

### 7.78 补齐可复核的配置和观测字段

第十一轮 47/60。第十和十一轮引用与输出保全，比较相同模型草稿下的确定性变化。用新增独立批次确认端到端表现，已知题结果单独保留。

### 7.79 提高严格通过率至 90%

以前一轮 51/60 为基线。先按检索、实际送达、生成草稿、发布和引用复核逐项定位，再验证分句、相邻证据和探测阶段的正反例。固定草稿重放与新模型全量运行分开。按原 60 题至少 54 题通过验收，另查 12 题。

### 7.80 验证同一问题不同表述下的证据完整性

第十三轮 42/60，包含两次无输出的请求失败。优先处理引用范围不完整、只读建议被误删、跨系统的同名状态以及失去限定词的断言。保留每轮独立成绩，在同一份模型输出与重新生成的回答上分别复核。

### 7.81 验证长答复中的证据与步骤

第十四轮 47/60，文档 24/36，诊断 23/24，参考片段平均送达率 95.56%。先验证条目分配、跨段字段、限定词和旁支证据，再按既定预算重新执行完整评测。

### 7.82 验证原文定义补充和诊断边界

第十五轮 48/60，115/120 个要点，59/60 个结论。继续修复字段定义直接依据、版本时间及未获支持的建议前提。加入改名、改值、否定和不相关场景测试，保留版本隔离，重新测量原 60 题及追加题。

### 7.83 低成本验证证据核验和漏答补全

先用改名、改值、否定、来源冲突与中断用例验证新版。再逐题复现旧版原始草稿的可见正文和引文，对照新版并逐项复核差异。保留失败分母，禁止调用外部模型、向量或重排接口。实现冻结后另建未参与调优的留出题集，题目和评分依据分开封存，后续单独授权实测。

### 7.84 先冻结再单次验证

开发仅用已曝光的 72 题、压力测试和工程回归。额外验证使用与开发和盲测题材分离的合成文档，保留其原始判定。固定代码、题面哈希与评分规则后，按既有留出约定完成一次 20 题实测。按用户授权累计估算费用不超过 6 元，包含向量、重排和对话，禁止付费重跑。成本不明时停止，答案封存后才能对照参考，结果不得反馈到本轮产品或混入开发分数。

### 7.85 按已曝光的问题做离线回归

先用其他领域的正反例验证标题错配、限定词、缺失条件、配置入口和核查建议，再离线复现既有输出，逐条复核变化。上轮 20 题和全部合成样本均视为已曝光。不得把回放计作新的盲测或推断新提示的实际收益。本轮无需供应商请求。


### 7.86 验证子问覆盖和跨主题泛化

先以其他主题的正反例验证提要、正文、引用及预算边界，复查旧答案。冻结实现后另建 20 题，隐藏评分包，原序各调用一次，全部计入严格分母。独立设置本批次累计估算上限 12 元，禁止付费评委、补抽与重试。单列引用、覆盖、无依据断言与成本。


### 7.87 跨段和缺证对照验证

用新主题正反例、混合问法和旧检查点核验行为。对开发草稿逐题检查变化，在不同领域补测相反条件。已曝光的两次 20 题均只算开发回放。若再实测，须另行授权新题，沿用严格评分。


### 7.88 上下文回归与盲测独立复算

先用带数值、上下文和混合需求的追问复现误拒，验证检查点兼容、实际图分支和串流。离线核对封存答案、逐项分数、用量和汇总，篡改时拒绝。已封存的备用题不进入开发回归，不新增付费请求。

### 7.89 验证声明归属与现场核查

已授权的第二批单次实测已封存。用其他行业的正反样例覆盖标题归属、独立参数、单位、限定条件和统计口径，复查所有变化及保留原有评分。再测只能使用另外的新题，回放与合成数据不计作泛化分数。

### 7.90 区分句子角色与测量对象

先用跨领域样例暴露定义被拦截、相邻参数回指失败、必要条件词序、警示与强制混淆、并发峰值替代等问题。用反向条件、相邻不同主体、伪造段落和现场断言检查错误放行。验证历史格式不变、逐项审阅离线回放差异。最后一批实测已结束，后续不再调用供应商。

### 7.91 验证相邻方法和枚举的绑定

用户已将累计模型预算更新为 100 元。[v21 新题实测](SUPPORT_PILOT_RESULTS.md)现转为开发资料。用无关主题先测声明边界、错误默认值和安排重试的反例，再做全流程新题验证。

### 7.92 复核提要与正文的一致性

[v22 新题验证](SUPPORT_SIGNATURE_RESULTS.md)发现多种句型的有据内容被省略。先验证两次陈述和段落一致、伪造或矛盾的内容被排除、无提要仍可回答，再按相同严格标准做一次性新题验证。

### 7.93 验证文档连续性

[v23 的八道失分题](SUPPORT_REVIEW_RESULTS.md)仅作开发诊断。先用其他主题构造长表格、跨段、错对象、伪造边界和混合提问测试，再用旧草稿离线回放。冻结改动后用新题一次独立验证，保留全部结果。

### 7.94 缺证与资料题分路

[v24](SUPPORT_WINDOW_RESULTS.md)的资料题通过 14/16，缺证题仅 1/4。用不同领域测量问题验证调用次数、口径和隔离，并检查资料验证路径。旧题回放后单独冻结新题和标准。

### 7.95 固定 40 题验收

v25 同版两次共通过 33/40。保持 32 道资料题、8 道缺证题，每题两个要点、一次全流程调用、所有附带事实也须有依据。预先封存所有输入与评分依据，合计 37 道或以上视为样本上超过 90%。不以小批峰值代替。

### 7.96 验证方法与单位归属

v26 参考范围送达 6103/6109 字符，主要损失在引用审核和核查口径。用无关产品的正反例测类型、错误条件、分行单位和错误主体，再按冻结的 40 道新题统一计分。

### 7.97 验证已送达证据的利用率

v27 的 31/40 与 v26 相同。补测提要伪造、原文含指令、另一片段同句、错误数值和没有正文确认的情况，冻结后按相同 40 题标准独立考核。

### 7.98 验证补证方法和数量绑定

先测试非技术场景的统计、混合问题和带实测值的反例，再对照旧答中分行时长与错误单位。冻结新题后继续 32 题资料与 8 题缺证的整答评估。

### 7.99 复核最终展示的步骤

对时间范围、多个用户意图、相反的开关条件和审计语句补回归。用另一套 40 道封存题检验，计分只看最终回答。

### 7.100 规划与统计核验

用无关领域的术语做预算和隔离回归，验证恢复时不重复生成计划，复验人工设计的统计筛选语句和无据断言。单独记录过往未执行到正文阶段的超时题。

### 7.101 比例、时段与筛选复验

测试带限定词的筛选和伪装为筛选的现场结论，验证重叠时段、极值与比例的核查路径。独立单次实跑新题，保留严格通过率与历史原文重合度。

### 7.102 跨领域检索与 FAQ 验证

先用离线替身和隔离数据库验证不同措辞、跨产品同名概念、四条路线、无证据与预算。验证原文绑定、历史隔离、Redis 故障、换版删除和恢复幂等。保留旧模式作对照。付费评测暂停期间只报告机制验证，泛化准确率留待新盲测。

### 7.103 验证第二版语义检索

用隔离库和模型替身覆盖跨领域规划、动态数量、同章节补充与越界保护、追问、取消、旧运行恢复、引用误拦和伪造。用冻结的真实候选与原始草稿分别回放排序和展示，记录动作前后的差异。回放不折算为新题准确率，付费新题另行验证。


### 7.104 离线验证发布改动

用独立测试覆盖技术字面量、缩写、互补引文、错误拼接、示例与必要条件、最小化追问和旧运行恢复。冻结输入重放前后两个版本，逐题核对新增、遗漏、引用位置及无依据断言。缺证提示与回答提示的真实收益另用新题验证。


### 7.105 分块与词项的独立验证

先用跨领域样例复现相邻定义混合、完整名称被常用词淹没，再以实际 PostgreSQL 验证词项、父段边界、跨租户隔离和引用回源。冻结原始字节和历史索引，分别比较原词项、只更新词项、重新解析分块后的全文检索。离线复查不推算端到端准确率，不发送供应商请求。


### 7.106 回放文档答案并验证反例

在无供应商调用的条件下复现参数定义被拆分、括号时长被误删。先验证跨领域的正反例，再对照三批冻结草稿，检查逐行变化、伪造段号、错单位、错误默认值、跨定义拼接和引文回源。回放仅归因到发布阶段。


### 7.107 默认值反事实测试

先复现相反布尔值通过同一引用的问题。固定跨领域的参数交换、单位变换、条件和版本示例，核对误放和误删。重放历史草稿、已有布尔值样本及问答图，独立记录有条件声明。保留已冻结的真实测评题，不在本期使用付费模型。


### 7.108 复核草稿与原文

先校验错误放行、无须复核、单次预算和失败回退，再按同一触发规则遍历已冻结的 20 题。每个触发问题至多一次复核，不重新检索、生成初稿或付费评分。复用原题的结果单列为回放，不能用来估算新问题的正确率。


### 7.109 分离可回查证据和语义复核

先用跨领域反例验证错单位、条件丢失、标题归属、跨版本和伪造段号。用冻结草稿和已记录的逐行判定检验新旧协议的证据选择差异。旧判定未保存原选句和段号，离线模拟结果须与真实复核分列。

### 7.110 父段问答逐点回放与误放检查

先验证参数归属、大小写、连续引文与降级，再按[优化路线](SUPPORT_AGENT_OPTIMIZATION_ROADMAP.md)核对 40 份历史草稿的 80 个必答点。固定旧判定回放、真实模型定向复核及新题评测分别记录。

### 7.111 返回值段的方法归属

R11 / TC-S4-06、PRD 5.137、架构 8.82。以中英文返回值段复现方法名误拦。验证语法段或紧邻调用与返回值段同时进入证据目录、两处出处可回查。反例包括仅标题有名、名称不符、中间切换方法、跨块、越权补参数、数字及复核降级。对首次运行草稿只作离线回放，另记变化。

[验证结果](RAG_QUALITY.md#n-批百题与返回值修复)覆盖两次失败复现、35 项定向测试、1,746 项相关回归及 97 份草稿离线回放。真实模型、实时工具、浏览器与人审验收均未覆盖此修复。

### 7.112 父段联合核验

[实测记录](RAG_QUALITY.md#父段联合核验实测)包含固定草稿的 78 次真实复核、12 次全链路问答、5 次差异复核、测试失败记录及 968 项相关回归。保留首次成绩和后续定向结果。

JX07、JX09、JX10 的布尔属性绑定以双语正例、错误属性、读写方法冲突、无相反分支、下一字段干扰和降级为验收边界。

对真实复核中出现的省略号示例误替换，验证不提供截断句、保留其后完整句、拒绝未经授权的替换判定。

同批冲突题按 R11 / TC-S4-06 检查命名空间、读写方法配对、原句完整性和冲突时的阻断。

R11 / TC-S4-06、PRD 5.138、架构 8.83。先在 `test_parent_joint_evidence.py` 验证同父段跨块声明、同块语法和属性名、参数默认值、比较式、原句替换及故障降级。反例覆盖其他版本、缺段、歧义、反向比较、数值与单位错配、标签注入及无关原句。保留 N 批原分，以原送达证据和草稿核对所有受影响候选，实际复核独立留档。

### 7.113 缺证追问最小化

R07、R11 / TC-S4-01、TC-S4-06。先在 test_parent_missing.py 复现索取待求结论、字段误去重、缺乏测量条件与多余追问。验证保留原始测量、事件关联、时长端点和多轮条件，过滤敏感及无效输出，其他模式不改，仍只调用一次规划。N 批缺证 20 题使用原标准，目标至少 18/20。额外样本单列，混合和纯文档检查路由。

若模型漏掉可比条件，使用与题号、产品名无关的配对类型补足。反例覆盖无关意图、未知类型、已包含条件和脱敏字段。不同版本保留完整结果，禁止从多次执行中逐题择优。

2026 年 12 月 17 日完成[专项验证](RAG_QUALITY.md#父段缺证追问实测)。N 批原题固定输出回放 20/20。另取 X 批首次调用，12/12 追问和 8/8 路由对照通过。38 个定向用例全部通过，相关回归共 1006 通过、4 跳过。后续验证 M18 子查询降级的实际影响和新资料全链路表现。

### 7.114 V 批后续修复

R07、R11 / TC-S4-01、TC-S4-06。按[修复方案](SUPPORT_AGENT_V_REPAIR_PLAN.md)先测试混合与纯文档、无证据与取消、查询降级、有限现场追问、数字与主体绑定正反例。保留原批成绩，离线和实测分别报告。

已完成[同题实测和定向复测](SUPPORT_AGENT_V_REPAIR_RESULTS.md)。首轮 92/100，混合 9/10。第二轮定向 18/19，随后 V033 单次固定草稿复核保留两个要点。最终相关回归 1,096 项通过、4 项跳过。独立资料和人审尚未完成。

### 7.115 W 批后续修复

先测罕见技术标记的候选与送达、声明绑定、双要点和不确定后果的正反例。补跑完整回归。冻结代码后，换独立资料与问题做单次盲测，分开记录候选、直接、送达、最终有据要点和误删，按 85/100 和 60/70、16/20、9/10 逐项验收，另报混合专项。

Y 批后另做补丁。保留扩展查询的隐私拦截，按原问题和现有候选中的符号选择简写。不能把同名选项的签名和新增说明合并掉。检测连续示例中输入与输出的实际绑定、布尔声明与混合问题的现场限制，缺证或归属不明时不得推断。补丁后的独立小批与 Y 批主评分别记录。

2026 年 12 月 18 日完成[两版实测](SUPPORT_AGENT_Y_RESULTS.md)。Y 主评 81/100，混合 3/10。补丁后 Z 主评 7/10，混合 2/2。最终工程回归 6639 项通过、24 项跳过。新资料泛化目标仍未验收，下一步按[优化路线](SUPPORT_AGENT_OPTIMIZATION_ROADMAP.md)验证负数与选项、冲突两侧的引文和候选遗漏。

### 7.116 分段依据和事实保留

先用独立正反例验证录入、子问、重叠片段、主体和示例绑定，再回放已曝光输入。复核候选变化与最终答对分别报告。完整套件通过后冻结代码、全新资料、题单和评分口径，主评 70/20/10，门槛 85/100 与分项 60/70、16/20、9/10。另报十道混合题。每道首轮结果保留，按实际用量含异常预留控制费用。

AA 首轮 84/100，冲突 7/10，有答案 58/70，缺证 19/20，混合 7/10。已曝光输入保留原分。

### 7.117 版本、比较和直接引文

先用全新正反例验证比较方向、声明范围、跨语言限制、原句主体、现场字段与版本说明检索，回放 AA 并检查旧稿是否退化。再冻结下一版，在另一批新领域上沿用 7.116 的分母和护栏，分别核算盲测、错误来源与费用。

[AA、AB 两轮结果](SUPPORT_AGENT_AB_RESULTS.md)已归档。AB 主评 85/100，有答案 61/70、缺证 15/20、冲突 9/10，混合 7/10。后续针对重叠版本记录与跨行误匹配的回归已恢复 AA031 的直接命中。此项使用本地固定向量与排序，只计作检索验证。
