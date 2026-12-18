# SupportAgent 技术与架构文档

版本：2.3 · 日期：2026-12-01 · 当前交付状态统一见 [DELIVERY_STATUS](DELIVERY_STATUS.md)。下文切片记录保留各自时点，不代替当前状态。

需求以 [PRD](PRD.md) 的 R01–R16 为准；测试与实施顺序见 [ROADMAP](ROADMAP.md)。本文定义 ReAct、检索、MCP、流式和恢复契约；代码实现、真实工具/模型、浏览器及质量评测分别验收，具体边界以 ROADMAP 的记录和逐片证据为准。

## 0. 核心契约与阅读入口

| 链路 | 必须明确的技术契约 | 详细位置 |
|---|---|---|
| 文档进入知识库 | 保存原文件 → 结构解析/OCR → 可定位分块 → 同profile向量化 → 完整索引启用；失败不破坏旧版本 | 第3节 |
| 检索与证据 | 中文全文与向量召回、RRF、重排；按用户与版本过滤；引用绑定不可变原文位置 | 第3–4节 |
| 多轮与ReAct | 接受时条件快照、合法历史、观察驱动的模型决策；程序限制工具、权限和预算 | 第5–6节 |
| 输出与重连 | 供应商真实增量先保存草稿和事件，再由SSE发送；快照/游标/修订号保证恢复和去重 | 第7.3–7.4节 |
| 进程故障恢复 | outbox投递、租约与attempt、PG checkpoint、逻辑操作重放；迟到写入拒绝及累计预算 | 第7.1–7.2节 |
| 接口和工程边界 | 认证、对象归属、异常码、兼容迁移与模型/工具分开验收 | 第8–9节 |

表中描述目标行为；当前代码差距在第1.1节。后续每个改动必须先在路线中落实对应测试，取得有效业务失败，再实现本节契约。

## 1. 架构决策与开源参考

| 决策 | 首版基线 | 理由与边界 |
|---|---|---|
| 服务与数据 | Python 3.12、FastAPI、Pydantic、SQLAlchemy、Alembic | 复用现有基础，业务与向量数据统一 PostgreSQL 17 + pgvector |
| 文档解析 | Docling 主解析器，RapidOCR 中文/英文识别，CPU 路径优先 | 统一正文、表格、图片、层级与来源结构；S1 验证实际样本，不保证任意 PDF 无误 |
| 解析对照 | pypdf 轻量基线；MinerU 可选对照 | 不同时维护两套主流水线；主解析器切换要先记录样本结果并修订规格 |
| 分块与检索 | 结构分块、父子上下文、中文全文、pgvector、RRF、rerank | 错误码/参数精确匹配与语义召回互补；PG ts_rank_cd 不称为 BM25 |
| Agent | LangGraph 显式状态图，LangChain 模型与工具适配 | ReAct 的每次决策读取真实观察，程序独立执行权限与预算 |
| 模型 | 百炼北京 qwen-plus 非思考模式、text-embedding-v4 1024 维、qwen3-rerank | 沿用已确定模型，通过独立适配器配置 endpoint；记录实际调用配置 |
| 后台执行 | Celery + Redis，PG 保存事实状态、事务 outbox、租约 | SSE 连接不拥有后台任务；重复投递允许，结果写入需幂等 |
| 工具协议 | Python MCP SDK、独立只读诊断 MCP、Streamable HTTP | 复用 uv.lock 可用版本；不机械复制需要不同 SDK 主版本的示例 |
| 工作台 | React、TypeScript、Ant Design、fetch SSE | 可携带 Authorization；工具默认折叠，断线从持久化游标恢复 |
| 观测 | PG 调用与实验记录；Langfuse 可选 | 观测平台故障不影响业务持久化；不保存私密推理 |

开源机制对照（初次核查 2026-11-21；2026-11-22 复核 Docling 文档结构、LangGraph 持久化、MCP 官方指南与 pgvector README）：

| 来源 | 参考机制 | 本项目自己的职责 |
|---|---|---|
| [Docling 文档结构](https://docling-project.github.io/docling/concepts/docling_document/)与[高级选项](https://docling-project.github.io/docling/usage/advanced_options/) | 结构化文档、OCR、表格与来源信息 | 适配统一结构、版本、分块、索引状态、可核对引用 |
| [MinerU](https://github.com/opendatalab/MinerU) | 复杂版面解析与结构化输出 | 作为可选对照；依赖、模型和结果必须固定版本 |
| [RAGFlow](https://github.com/infiniflow/ragflow) | 文档分块及引用展示 | 独立实现适合技术手册的结构分块与证据抽屉 |
| [Onyx](https://github.com/onyx-dot-app/onyx) | 来源组织、权限和检索 | 用户隔离、资料快照与组件/版本过滤，不复制其连接器平台 |
| [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)与[流式接口](https://docs.langchain.com/oss/python/langgraph/streaming) | 会话状态、checkpoint、模型增量事件 | 业务消息与事件日志、租约、幂等、重连协议仍由本项目负责 |
| [MCP 官方指南](https://modelcontextprotocol.io/docs/develop/build-server) | 工具发现、schema 与客户端/服务器通信 | 自建领域只读工具，不能把本地函数调用冒称为 MCP 连接 |
| [pgvector](https://github.com/pgvector/pgvector) | 向量距离、HNSW、过滤召回 | 同用户/版本过滤和实际召回评测 |
| [OmniDocBench](https://github.com/opendatalab/OmniDocBench) | 带标注的文档解析评测 | 选定小样本解析验证，与领域问答评测分别统计 |

Tavily、官方 GitHub MCP 和旧研究子图不再是首版诊断必需依赖。以后可扩展 README/Releases 查询；核心 MCP 验收使用真实连接的领域诊断服务。开源工具的能力声明不等于本项目验收结果。

2026-11-23再次核对上述四份官方资料：[Docling](https://docling-project.github.io/docling/concepts/docling_document/)保留结构及可用来源位置，[LangGraph](https://docs.langchain.com/oss/python/langgraph/persistence)区分图状态checkpoint与跨线程存储，[MCP指南](https://modelcontextprotocol.io/docs/develop/build-server)提供工具服务及客户端连接方式，[pgvector过滤说明](https://github.com/pgvector/pgvector#filtering)提醒近似索引过滤可能减少返回数量。本文据此保留解析来源核验、产品事件独立持久化、真实协议连接和过滤后召回评测的职责；查阅在线文档不自动升级锁定依赖或证明产品功能通过。

S1 已落地的边界：Docling/RapidOCR 解析结果先经过 Pydantic、原文件 hash、页数和 Unicode 原文区间校验，再以不可变 artifact/chunk 保存；新增资料导入表和 outbox 通过增量迁移进入独立 `research_test` 验证。`raw_hash` 只描述上传字节，`content_hash` 描述规范化解析正文；若两个不同原始版本归一化为同一正文，导入失败并保留原 current 指针。v2 资料接口只返回当前用户可访问对象，原文读取支持 Range，Celery 入口只负责投递/执行导入，数据库状态才是事实源。真实验收证据见 `artifacts/support-agent/S1/acceptance-D.json`；15 条公开官方资料的 URL、版本、hash 与授权记录见 `data/support-agent/source-manifest.json`，这些资料不代表企业内部文档。

S2 检索切片的写入路径为解析事务先写 PostgreSQL simple tsvector 并发布 `keyword_ready`，随后 provider → response 校验 → 单事务更新 SupportChunk embedding → 更新 SupportSourceVersion profile、块数和 index_status。任何数量、维度、非有限数值或权限错误在事务前失败，不能发布半套向量索引。keyword 查询按 owner、source 软删除、current version 或明确 version_ids、`index_status in (keyword_ready, ready)` 过滤；vector/hybrid 查询只允许 `ready`，再执行 pgvector cosine 与全文召回，RRF 合并后才允许 rerank，返回的 citation 绑定 chunk、版本、原文 Unicode 区间和 provenance。默认 profile 是百炼 `text-embedding-v4` 1024 维，离线测试显式注入 test profile；真实调用仍单独记录。

S3–S5 已有组件：`DiagnosticRegistry` 将探针目标限制在登记 environment/service/queue/dependency，`DiagnosticMCPClient` 在握手后核对只读工具集合；独立 supportlab Compose 现在包含显式bootstrap及六个隔离服务，API和只读MCP采用不同工厂，无HTTP控制面，L3主机控制另行实施。`SupportReActEngine` 接受外部传入的最近消息和结构化 observations，动作只允许 retrieve、call_tool、clarify、finish。`SupportEventStore` 保存会话、消息、run 和顺序事件，SSE 读取已提交事件；`SupportRunStream` 按 snapshot 游标订阅并以 `run_id + seq` 去重。工作台已接入认证、资料/解析预览、keyword 检索、引用、示例包与报告下载。正式 worker 已接入多轮历史、确认条件、decide 预算以及 B02 显式图/PG checkpoint；B03 已贯通正式 worker 的 MCP 协议和结构化观察；B04-B已接正式图回答增量与证据复核。D3已有实际模型组合调试证据，B07-L2已有独立真实MCP采样证据，完整真实故障/资料质量仍待验收。具体差距如下。

### 1.1 目标架构与当前代码的差距

以下状态同步到B07-L4b；各切片的实际证据见ROADMAP第7节，不以源码存在代替模型、质量或部署验收。L4a健康窗与L4b故障/恢复包已有真实结果，边界见6.9–6.10和路线7.18–7.19；问题变体及模型驱动五场景诊断仍待验。

| 能力 / 需求 | 目标契约 | 当前代码及尚缺的连接 |
|---|---|---|
| 多轮 / R06 | 同一会话历史与确认条件进入下一次决策；切换环境后重新采样 | 条件 API、revision、作用域清理、不可变快照及 decide 的12000总预算/摘要已接通。B9界面可确认/修改/清除并刷新恢复；独立浏览器四轮验证正式worker收到各run条件。B03调用前作用域绑定及B04-A/B正式compose预算已验；真实模型效果仍待完成，演示容器尚未升级 |
| 编排 / R07、R10 | LangGraph 显式节点、状态与 PostgreSQL checkpoint；恢复从已提交步骤继续 | 八节点显式图及正式PG checkpoint已接入worker，操作日志支持已提交观察重放。B05已接心跳、累计预算、调用预占、resume/retry、独立monitor和真实broker/进程故障验收。D3有真实模型正式worker/检索/脚本MCP/报告组合证据；完整真实资料和故障质量、干净部署仍待B07后续 |
| MCP / R08 | 正式 worker 为授权环境创建真实 MCP 客户端，并把观察交回模型 | ScopedDiagnosticTools按run快照选连接，调用/重连前核验授权和attempt；协议失败与D3模型组合分别留证。L4a健康窗及L4b四故障/恢复8包已实际采样，保留原错误与同任务核验。问题变体、模型自主决策和完整诊断质量仍待完成 |
| 流式 / R09 | 最终回答经供应商 delta → 持久化草稿/事件 → SSE → 工作台 | B04-A已验 `build_compose`、`Bailian.stream_text` 与独立运行器的原子终态/保存失败边界；B04-B正式finish只结束决策，随后调用stream_text，先保存草稿/事件，再复核引用并原子发布；B04-C实际TCP供应商/SDK/worker/MCP/API/SSE组合已验。D3真实百炼流经正式worker保存并导出已验；浏览器真实模型流待验，不关闭完整R09 |
| 恢复 / R10 | 心跳、累计预算、checkpoint、attempt fencing 与迟到写拒绝共同生效 | B05-C/D/E已验租约、写入fencing、预算与显式resume/retry；F2实际Redis/Celery/outbox、worker退出后真实lease到期接续、独立monitor收敛及已保存partial保留已验，供应商为脚本。完整真实模型/资料质量与干净部署的故障恢复仍需最后组合门禁 |
| 浏览器 / R10、R13 | 终态续传、409 自动快照恢复、不可恢复错误停止及会话切换隔离 | B06已有119项前端与真实HTTP四轮浏览器证据，覆盖接受响应截断同身份重发、原生缓存修正、409/404有界处理、snapshot/epoch/消息修订、resume/retry/attempt报告、390px布局。模型/向量为显式夹具，真实百炼成功流和完整部署视频仍待验 |
| 故障控制 / R12 | 固定F00–F04可注入、检查、复位；控制与Agent只读工具隔离 | L3c3已通过真实新绑定、v2控制、F00–F04、5秒HTTP/worker超时/reset新任务，以及实际配置生效后进程退出/unknown新请求恢复。资源/卷清理已有收据；完整Agent诊断质量和用户Compose干净部署另验 |

框架 checkpoint 与产品持久化分工：LangGraph 保存图状态和可恢复节点；应用数据库保存用户消息、运行状态、工具证据、报告及顺序事件。SSE 重放不能替代图恢复，图 checkpoint 也不能替代已展示内容的事件日志。具体 SDK 接口以锁定依赖为准。

## 2. 系统边界与模块

```mermaid
flowchart LR
    UI[会话与资料工作台] --> API[FastAPI]
    API --> PG[(Agent PostgreSQL / pgvector)]
    API --> OUT[事务 Outbox]
    OUT --> Q[Agent Redis / Celery]
    Q --> ING[独立导入 Worker]
    Q --> AG[LangGraph Agent Worker]
    ING --> PARSE[Docling / OCR / 分块]
    PARSE --> PG
    ING --> MODEL[百炼模型适配器]
    AG --> MODEL
    AG --> RET[混合检索 / 证据]
    RET --> PG
    AG --> MCP[只读诊断 MCP]
    MCP --> LAB[隔离演示服务 / 独立PG与Redis]
    PG --> SSE[持久化事件 SSE]
    SSE --> UI
```

继续使用 research-agent 目录与 techresearch Python 包，避免此次规格工作触发包名、端口及数据库重命名。新产品显示名 SupportAgent；核心新增能力放在包内 support 子模块，旧研究图不直接改名冒充诊断图。

| 模块边界 | 职责 |
|---|---|
| 现有 config、storage、providers | 可复用基础，新增协议与迁移需要先测试，不默认兼容 |
| support/ingestion、parsers、chunking | 异步导入、结构化解析、原文件、分块、索引状态 |
| support/retrieval、evidence | 过滤、召回融合、重排、引用与运行证据验证 |
| support/conversation、agent | 消息、显式会话上下文、ReAct 决策、证据摘要 |
| support/mcp_client、diagnostic_mcp | MCP 连接与只读工具服务，后者独立进程运行 |
| support/runtime、events | outbox、租约、取消、恢复、流式片段持久化与重放 |
| support/api、evaluation | v2 接口、实验与验收命令；API 不直接拼业务提示 |
| lab 与测试控制端 | 最小服务、故障注入与 reset；不进入 Agent 工具白名单 |

Agent 保留原端口 API 18100、Web 15173、PG 55433、Redis 56380，Compose 名暂保留 techresearch。`data/support-agent` 是 API 与 worker 共同挂载的资料根目录，原始文件和解析 artifact 直接按 `owner/source/version` 分层保存；不能在此根目录下再次拼接 `support-agent`，否则跨容器导入会丢失。演示环境新增 supportlab Compose，独立网络、卷与服务名；业务 API 绑定 127.0.0.1:18200，MCP 绑定 127.0.0.1:18201。演示 PG/Redis 不发布宿主端口；诊断服务仅访问配置的演示地址。容器内部跨网络仅允许 MCP 受控通道，Agent 不持有 Docker socket。

## 3. 文档解析、分块与向量化（R01–R05）

### 3.1 导入与统一结构

接收文件或公开 URL → 保存原始快照 → MIME/大小/页数校验 → 排队解析 → 统一块结构 → 分块 → embedding/全文索引 → 完整性校验 → 原子启用索引。

状态：queued → fetching → parsing → chunking → `keyword_ready` → indexing → `ready`；可进入 partial、failed、cancelled。解析事务提交后先写 PostgreSQL simple tsvector 并发布 `keyword_ready`，因此没有 embedding 凭据时仍可做关键词检索；向量/重排索引失败保留 `keyword_ready`，不能伪造向量 `ready`。每阶段保存耗时、失败页和可重试原因。partial 资料可预览，首版默认不进入问答检索，修复或拆分重导后再启用。

每份 ParseArtifact 是不可变结构，含 parser/version、OCR 引擎/模型/语言、配置 hash、规范化正文、blocks、页图引用、失败页。Block 包含 block_id、类型、标题路径、正文或表格结构、页码、可选 bbox、阅读顺序、原文区间和处理方式。

PDF bbox 统一为页内左上角原点的归一化坐标 [0,1]，保留原坐标系和转换参数；跨页块允许多个 provenance。规范化正文的位置使用 Unicode code point，左闭右开。HTML/Markdown 没有原生页码，不构造假页码。OCR 文本注明识别所得；原页/原文件始终可查看，图片说明与原文分开。

PDF适配先独立预检大小、加密、页数和文件结构，再映射Docling结构。每页记录 parsed/empty/failed；未返回的页为failed，不因其没有正文就当作空白页。跨页块的page/bbox便捷字段留空，完整provenance保留各页坐标、原坐标系、页尺寸和原item字符区间；子块继承完整来源列表。处理方式根据与块区域相交的底层文本cell记录 native/ocr/mixed/unknown，没有观测依据时不推定native；缺少来源或全局partial状态保留为partial。表格按原网格展开，表头字段不丢失。坐标非法、来源页越界等数据错误显式失败，不生成假位置。

锁定的Docling 2.151.1中，Pipeline Page与ProvenanceItem的page_no均从1开始；适配层不额外加1。该约定由真实集成发现并加入独立回归，用依赖实际接口校正模拟fixture。

原生PDF中的等宽代码可能被布局模型标成paragraph并折叠换行。适配层可用原PDF字体资源与保留的原生行cell恢复：只有同一区域多行均为可识别的等宽字体、没有OCR行时才转换为code，按行坐标恢复缩进，标记structure_method=native_font_layout并保留parser_label；普通比例字体、单行或无法确认字体的文本不猜为代码。此方法不是OCR代码结构保证，扫描代码另列质量限制。

表头来源单独记录header_method。优先使用解析器的column_header标记；若没有标记、至少两列且首行每个非空字段都匹配通用技术表头词（如参数/默认值、名称/类型/说明），可按technical-labels-v1规则推断，标记inferred_labels。规则不读取问题或故障答案；普通数值/数据行不提升为表头。仍无法判断时保留全部行，标记unidentified并记录table_header_unidentified警告。推断结果不计为模型原生识别正确率，原表格与推断来源均可复核。当前自建样本上fast和accurate均未给出原生表头标记，暂保留fast基线，不据此声称两者整体质量相同。

Markdown/HTML 使用结构解析器，保留标题、代码围栏、列表和表格；不把所有内容压成一行。PDF 使用 Docling 标准管线及按需 OCR，预下载并固定模型缓存；模型缺失明确失败。全扫描、多栏和混合页需真实样本验证。视觉模型补说明默认关闭，首版不依赖远程 PDF 上传。

PDF资源通过 support-prepare-resources --kind pdf 显式准备。S1 CPU基线采用Heron布局（commit 8f39ad3c0b4c58e9c2d2c84a38465abf757272d8）、TableFormer fast（docling-models commit fc0f2d45e2218ea24bce5045f58a389aed16dc23）、RapidOCR 3.10.0 的 PP-OCRv6 small 检测/识别及方向模型，语言明确为 iso:zh（含英文），不启用远程服务。准备过程限制下载大小，所有必需文件写完后才发布manifest；manifest记录文件SHA256、来源及组件版本，使用前验证完整性。缺模型、版本不符、文件损坏与准备中不能触发请求路径自动下载。布局/表格/OCR的质量以真实样本为准，切换模型或fast/accurate模式须生成新解析profile。

PDF推理使用独立Python子进程，输入/输出通过任务独有临时目录交换；用固定模块参数调用，不提供任意命令执行入口。父进程设置硬超时，超时后终止并等待子进程，清理临时文件；模型只读本地已校验资源。返回结果须通过Pydantic、原文件hash、页数及原文区间复核，非零退出/无效JSON/错误快照不能算解析成功。Docling内部超时作为第二层保护，不能只依赖它中断长时间模型初始化。

### 3.2 分块策略与长度

先沿标题和结构边界分块，再按长度拆分。初始目标 512 sizing tokens，普通文本重叠 64；配置可实验调整，不能把初始参数写成最优结果。代码优先完整围栏/函数片段，超长时按行分割并重复语言和标题；表格按行组拆分，每组重复表头并保留表格 ID，不能将字段关系拆散。

保存 tokenizer_id/version、长度值与计数方式。默认使用 Qwen/Qwen3-Embedding-0.6B 的 tokenizer，固定 revision 为 97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3；通过 support-prepare-resources --kind tokenizer 显式下载 tokenizer.json、记录 SHA256，分块请求只加载本地校验资源，不隐式联网。资源目录默认 data/support-agent/models/qwen3-sizing，可通过准备命令的 --path 指定；有效资源重复准备不联网，下载失败/超限/格式错误不能发布新 manifest，命令退出非零。加载时禁用截断/填充，防止长度被配置静默压短。它用于 sizing，供应商精确 tokenizer 未核对时明确标记估算，不能声称等同 text-embedding-v4 实际计费 token。供应商长度错误触发进一步分割，保存原分块与派生关系并限制重试。

子块用于召回，父章节上下文最多 2000 sizing tokens。父上下文不自动成为合法引用，引用必须落在对应保存的块/原文位置内。一个引用覆盖多块时列出各 provenance，不生成虚构的连续页面区间。

### 3.3 向量化与索引启用

每个文本块分别调用 embedding；查询使用同一 embedding profile，profile 至少包含模型、维度、endpoint 标识和配置版本。首版使用 1024 维，不支持混合不同向量空间检索。换模型或维度必须创建新 profile 与索引构建，不能仅替换配置后查询旧向量。

text-embedding-v4 每批最多 10 条，每条官方上限 8192 tokens；校验返回顺序、数量、维度、有限数值，记录用量。参考[百炼 embedding 接口](https://help.aliyun.com/zh/model-studio/text-embedding-synchronous-api)。429/临时 5xx 最多重试 2 次，指数退避并计入导入时限；401 和永久格式错误直接失败。

原文件 hash、解析配置 hash、分块配置 hash、embedding profile 共同确定构建身份。同用户同构建重复投递复用已保存结果，不跨用户共享可读缓存。只有块数、向量数和全文索引检查一致时切换 active_index_id；中途失败不暴露半套索引。新版本失败时旧 active 指针保留；旧引用绑定旧 artifact/chunk，不随重建改变。

## 4. 检索与证据链（R05、R11、R14）

默认向量候选 20、中文全文候选 20，RRF k=60，合并最多 30 条，重排后给模型最多 8 条，评测输出前 10。三方案为 vector、hybrid、hybrid_rerank，使用相同快照和过滤条件。初始排序参数只作为基线。

中文以 jieba 分词进入 simple tsvector；错误码、配置名和英文标识符保留原始 token，避免只保留中文分词结果。向量使用 cosine 距离与 HNSW；小数据可用精确检索验证 HNSW 召回，记录过滤与 iterative scan 配置。

所有候选在检索层限制 owner、启用索引、source 软删除状态及指定组件/版本。未指定部署版本时优先演示环境登记版本；冲突时追问或列出限制。不能先跨用户召回再让模型过滤。

文档证据 DocEvidence 包含 source_version_id、artifact_id、chunk_id、quote、start/end、page/bbox、component_version。程序验证归属、保存原文、区间及 provenance；OCR 引用同时能打开原页。历史引用可查看软删除来源的保存快照，但新检索排除该来源。

运行证据 RuntimeEvidence 包含 observation_id、environment_id、service_id、tool_call_id、observed_at、查询时间窗、结构化结果摘要及原始结果摘要/hash。每轮新诊断重新获取动态状态；同一轮对“当前”的状态采样超过 30 秒，必须刷新或标注采样时间，不与历史日志混称实时状态。

最终结果区分 confirmed_facts、hypotheses、excluded_causes、missing_evidence、recommendations、citations。文档位置校验不代替语义支持评审；来源冲突与无答案保留在结果中。

### 4.1 SupportAgent 评测集与冻结门禁

`src/techresearch/support/evaluation.py` 只负责题集契约和实验前置检查，不自动生成语义金标。每行 JSONL 至少包含 `id`、`family`、`split`（`dev`/`holdout`）、`category`、`question`、`required_points`、`reference_sources` 及可用的 `expected_chunk_ids`。正式运行还要求人工填写 `human_reviewed`、`reviewer` 和 `reviewed_at`；`unanswerable`/`conflict` 可以没有 gold chunk，但仍须保留参考资料和缺口必答点。

`build_support_candidate_cases` 和 `support-generate-candidates` 只生成 60 道待审核布局题（两集合各 30 道，12/12/6 分类），记录 `candidate_generated=true`、`human_reviewed=false`，不会写入伪造的 gold chunk。人工审核后必须补齐保存资料中的真实片段和引用位置，才能调用 `build_support_freeze`。

加载器拒绝重复 ID、非法划分、family 跨集合、缺必答点/参考证据和未签署题目。`build_support_freeze` 将题集指纹、划分计数、family 指纹与资料快照、模型、检索和预算配置写入冻结记录；`verify_support_freeze` 在 holdout 运行前逐项比对，失败即停止。`support-evaluate` 只做门禁检查，不调用模型；实际模型实验仍由独立实验命令完成，避免把候选检查或离线假数据当成质量结果。

比较实验通过 `validate_comparison_arms` 建立独立变量边界。解析、检索、诊断不能放入同一个比较组；同组方案必须共享模型、资料快照、题集、提示版本及所有额外条件，诊断还必须固定 `fault_scenario`。只有 `scheme` 可以变化，校验结果带条件指纹，避免把不同起始状态的结果写成可比提升。

部署前由 `validate_clean_deployment` 检查 Agent Compose、supportlab Compose、环境模板、部署说明和示例资料包是否齐全。它只允许项目内的资料卷，校验 supportlab 使用独立 `supportlab-isolated` 网络，并要求示例资料显式标记为非企业数据且文件路径不能越界；该检查不代替真正启动、故障注入或浏览器验收。`support-deployment-check` 是对应的离线入口，Compose 本身另用 `docker compose config --quiet` 校验。

历史实现说明：旧入口曾把显式`--execute`连接到旧实验运行器；L5a已将当前Support正式execute改为先完成人审/配置门禁后明确拒绝，直到L5b新Support执行器接通，避免旧Library/ResearchGraph冒充正式结果。候选检查不会消耗模型额度，也不会生成可冒充正式结果的输出。

## 5. 会话与 ReAct 状态图（R06–R08、R15）

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> deciding
    deciding --> awaiting_input: 缺少关键条件
    awaiting_input --> [*]: 保存追问并结束本轮
    deciding --> executing_tool: 选择工具
    executing_tool --> observing
    observing --> deciding
    deciding --> composing: 证据够用或应说明缺口
    composing --> validating
    validating --> completed
    validating --> partial: 引用失败或证据不足
    deciding --> partial: 达到预算
    deciding --> cancelled
    executing_tool --> failed
    composing --> partial: 模型流中断
    failed --> queued: 合法恢复且预算未尽
    partial --> queued: 合法恢复且预算未尽
    timed_out --> queued: 仅剩余预算允许时恢复
```

图逻辑为 load_context → decide → validate_action → execute → persist_observation → decide；选择 finish 后进入 compose_stream → validate_evidence → finalize。awaiting_input 将追问作为一次已保存的助手消息结束本轮，释放会话活动执行限制；下一条用户消息创建新 run，并加载同一会话历史与确认条件。它不是继续等待模型的活动任务，客户端收到相应运行结束事件后不应无限订阅。此端到端行为须先测试再接入，不能只验证引擎返回了字符串。超时可在任意活动节点结束为 timed_out。

AgentAction 的 kind 为 retrieve、call_tool、clarify、finish。采用模型结构化输出或工具调用协议，schema 严格校验；工具名称、环境、参数、预算由程序二次检查。kind/参数错误只允许一次修正机会并计入决策次数，仍错误则生成可解释失败。工具决策与观察形成模型上下文，不公开私密推理，只展示简短操作目的及实际输入输出。

按会话保存用户确认的 service、environment、component_version、time_range，接口统一使用 service_id、environment_id；缺少必要条件时先询问。仅做文档问答不强制要求运行环境。上下文含系统约束、显式条件、最近最多 12 条消息及带证据 ID 的历史摘要，总输入 sizing 上限 12000。条件的后端 API/快照/传递与 decide 总预算/摘要已实现，包含适配器实际追加的 action schema；B04-A/B已验证compose复用算法、纯文本计数、正式图审计及增量传递；真实模型另行验收。

B01-A 当时的先行范围是最近 12 条消息与回复持久化；B01-B7/B8 进一步让正式 worker 以 `load_question(include_history=True)` 读取合法完整历史，用于带真实消息 ID 的摘要。当前问题始终取目标 run 的用户消息，不得取助手草稿或后来问题；独立 question 字段只发送一次，原有同内容的旧问题保留。正常回答、partial 正文和澄清问题均通过同一短事务保存助手消息、消息结束事件及本轮结束事件；发布失败时一起回滚。awaiting_input 进入本轮只读结束状态：不能被重复领取或追加迟到事件，允许下一条用户消息创建新 run，重复 client_message_id 仍返回原 run。新轮 observations 从空集合开始，历史回答不能视为新环境的实时观察。旧浏览器的 1/3/5 消息计数只属于旧契约；B9 独立浏览器已验证四轮分别为 0/2/4/6 条历史加独立 question，使用脚本 provider，真实模型仍待验。

同一会话最多一个活动 run；活动期间重复提交同一 client_message_id 返回原 run，新消息返回 409，用户可先取消。不同会话的图状态隔离。默认每轮最多 12 次决策、20 次工具实际尝试、300 秒，总体并发 2；首版每轮顺序执行工具，便于观察反馈和恢复。恢复不重置已消耗次数；显式新重试创建新 run 并记录 parent_run_id。

### 5.1 确认条件的输入与更新（目标契约，TC-S4-07/08）

会话保存 confirmed_context 和 context_revision（初始 0）。confirmed_context 只允许 environment_id、service_id、component_version、time_range 四个字段；未知字段返回 422，不静默忽略。自然语言和模型只产生候选，客户端经用户确认后提交 context_patch；确认记录包含来源消息和确认时间，不记录私密推理。

| 输入 | 语义 |
|---|---|
| 省略 context_patch 或传入 `{}` | 不修改现有条件；不增加 revision |
| 非空 context_patch 中省略某字段 | 保留该字段，环境/服务切换的作用域清理规则除外 |
| 某字段为合法值 | 覆盖对应字段；最终规范化值有变化才增加 revision |
| 某字段为 null | 明确清除该字段，按作用域规则清理依赖字段 |
| context_patch 本身为 null；空白字符串；非法字段/类型 | 422，不写入消息、条件或任务 |
| 非空 context_patch | 必须携带非负整数 expected_context_revision；缺失为 422，版本过期为 409 |

environment_id、service_id 和 component_version 为去首尾空白后 1–100 字符；环境/服务 ID 必须匹配登记记录，service_id 必须属于最终 environment_id。component_version 属于最终服务，没有服务时不得单独设置；纯文档问题的版本过滤走检索参数，不强制登记运行环境。time_range 为带时区的 since/until，规范化为 UTC，要求 since < until、跨度不超过 1 小时。时间窗可为空；“刚才/最近”在确认时转成具体时间，不能在旧任务恢复时悄然重算。

更新先根据最终 environment_id 判断是否切换或清除：有变化则清除旧 service_id、component_version、time_range，再应用同次明确提交的新值。服务有变化或被清除时，清除旧 component_version，再应用本次明确版本；保留同环境的 time_range。重复设置相同环境/服务不触发清理。最终状态必须一致；清除环境同时指定服务等矛盾输入返回 422，整次回滚。

环境授权在保存时验证；非本人环境或会话按 404 处理，不泄露存在性。条件是工具执行的约束，不是授权来源。每次调用工具前重新检查当前权限、环境和服务归属；模型参数与运行快照不一致时拒绝执行，不能靠提示词保障隔离。新轮 observations 从空集合开始；环境切换后，历史消息/摘要中的旧观察仅可作为带环境和采样时间的历史记录。

首版授权目录由服务端 SUPPORT_ENVIRONMENTS 配置提供：登记 id、title、owner_ids、service_ids，启动时验证并拒绝重复 ID；默认空目录。配置只保存归属与标识，不接受来自浏览器/模型的探测地址。API 与 worker 读取同一部署配置，GET /environments 只返回当前用户可访问的元数据。MCP 端仍独立验证自己的登记与作用域；本目录不能授予未接通的探针能力。动态管理环境的数据库表与管理界面不在本切片实现。

### 5.2 消息原子接受、快照与兼容（目标契约，TC-S4-07/10）

顺序为：校验输入与归属 → 锁定会话 → 查询该会话的 client_message_id → 检查活动 run 与条件版本 → 合并并校验条件 → 同事务提交条件、用户消息、run 条件快照、首事件及 outbox。以下约束须通过真实 PostgreSQL 集成测试：

1. 同幂等键、相同规范化请求返回原 message/run 及其接受时条件，不再次修改当前会话；即使当前 revision 后来改变，也不能让网络重试产生第二次更新。同键但正文、补丁或期望版本不同返回 409。请求指纹与 run 一起保存。
2. 新消息遇到活动 run、过期条件版本或校验失败，条件/消息/run/outbox 均不改变。不同标签页不能覆盖彼此已确认的修改；不持行锁调用模型或 MCP。
3. 每个 run 固定 context_snapshot、context_revision 及接受时的消息边界；worker/恢复读取该快照，不能回读当前会话的新条件，也不能纳入未来轮次。权限撤销仍立即生效，不因快照存在而继续调用。
4. snapshot 返回会话的当前条件和 revision，并为每个 run 返回其绑定条件，便于界面区分“现在选的环境”和“该次回答对应的环境”。同一事务的一致性与 SSE 游标规则不变。
5. 先写迁移/兼容用例，再增量增加字段。既有会话初始化为空条件、revision=0；既有 run 为空快照、revision=0，不从历史自由文本猜测已确认条件。保留全部消息、事件、资料与报告；迁移在 research_test 演练，不清理演示库。

B01-B9 客户端契约：条件面板从 snapshot 读取当前 confirmed_context/revision，按需请求本人可选 environments。编辑器生成仅含显式变动的 patch；清除发送 null，未变字段省略，依赖字段随环境/服务切换清理。时间以设备本地时间编辑、提交固定 UTC，未修改的服务器时间保持原值。暂存修改与服务器已保存状态分开；只有消息接受响应的 context_snapshot/revision 才能更新已保存显示。消息未接受时保留正文，网络/5xx 结果不明时保留同一 client_message_id 和完整请求，禁止修改该请求后换键重发；重试仍由服务端幂等核对。409 终止本次自动处理，重新读 snapshot，保留问题但清除旧补丁，并要求用户重新确认；不自动重放条件修改。活动 run/发送中禁用提交与条件编辑；加载响应、消息接受响应和事件回调均绑定当前会话，迟到响应不能写入新会话。前端校验仅改善输入体验，归属、版本和最终一致性仍由 API 校验。

### 5.3 输入长度、摘要与证据保留（目标契约，TC-S4-09）

预算针对**每一次** decide 和 compose 模型请求，而非仅首次请求或历史消息数。计数对象为适配器实际发送的系统约束、工具 schema、确认条件、本轮问题、历史、摘要、检索上下文和观察文本的完整序列化输入。当前问题若已存在于最近消息中只计入并发送一次。总上限为 12000 sizing tokens；输出额度另设，不计为已使用的输入额度。

复用第 3.2 节的固定 QwenSizingCounter、本地 manifest 与 hash 校验，记录 tokenizer_id 和 qwen3-sizing-estimate。该估算不是供应商精确 tokenizer 或计费承诺；供应商实际 usage 单独记录，缺失仍为 unknown。请求中不下载资源，缺失/损坏时在调用模型前以 tokenizer_not_configured 失败；不得静默退化为字符数。

构建顺序与裁剪规则：

1. 先放不可丢弃部分：系统/权限/预算约束、允许工具 schema、完整当前问题、完整已确认条件。单独已超 12000 时返回 context_budget_exceeded，不调用模型，不截断这些字段。
2. 加入截至目标 run 的最近最多 12 条合法消息（含当前用户消息）、有来源的历史摘要及本轮证据。单条观察摘要初始软上限 1000、观察摘要合计 4000、历史摘要 1500 sizing tokens；这些是可实验参数，仍须服从最终总上限。
3. 先压缩超长工具/检索内容为与问题相关的摘录并保留 observation_id 或 version/chunk/range；再缩短历史摘要；仍超限则逐条移除最早的非当前消息。有真实 message_id 的移出消息也进入提取式摘要候选，不因原先属于最近窗口就整条静默丢弃；摘要仍受 1500 及总预算约束。每次重新计数，直到 <=12000；必要证据放不下时记录缺口，不能输出无依据的确定结论。
4. 首版历史摘要采用可追溯的提取式记录，保存来源 message/observation ID、环境和时间；不得新增猜测、确认条件或跨环境实时结论。完整历史、受限原始工具结果和引用版本仍在数据库/资料存储中，压缩仅作用于模型输入。
5. 每次请求保存 context_build 元数据：构建规则版本、run/attempt/step、条件 revision、总估算长度、各部分长度、保留/移除的消息与证据 ID。不得在此复制密钥或无边界原始日志。第 5.2 节的运行快照用于恢复，可变摘要只能使用该 run 消息边界内的记录。

边界验收包含恰好 12000、超出 1、长中英文/emoji、12/13 条消息、长工具输出、多次循环增长、空历史、资源缺失/损坏。只传入 messages[-12:] 不满足总预算；测试中可以注入确定性计数器验证分支，另以真实本地 tokenizer 验证长度，不能将前者写成真实模型验收。

B01-B7/B8 实施细节：共享的请求构造函数须包含百炼适配器追加到 system 的 AgentAction JSON schema，避免计数后再隐式追加文本。当前 question 保留在独立字段，历史 messages 中移除同一条当前用户消息；不能删除前文中碰巧相同的另一次问题。正式 worker 取截至该 run 的合法完整历史供提取，最近窗口仍最多 12 条（含作为 question 发送的当前条），摘要带真实 message_id、原文 Unicode 区间、当时环境和时间，不读取未来轮次。

每次决定前先持久化 `context.built`（规则版本、估算长度、保留/裁剪 ID、revision），成功后才调用模型；分项估算不能视为可加的实际计费量，元数据不含正文或日志。新观察生成 observation_id，以 `observation.recorded` 保存有界原始结果及环境/时间，再在下一次请求的副本中压缩。单条原始观察按最终序列化 JSON 的 64 KiB 上限保留，超限注明截断与原始大小/hash；文档原始内容仍由版本/chunk 定位。摘录来源标明 encoding：日志字符串为 unicode-string，对象为 canonical-json（UTF-8、ensure_ascii=False、紧凑分隔符），start/end 均为相应字符串的 Unicode 区间。来源缺少持久 ID 时不伪造 ID。缺资源、损坏资源或必要输入超限在正式 worker 中保存明确 error code，且 provider 尚未调用。完整正文/来源与模型输入摘录分开，摘要不能改写 confirmed_context。decide已接正式构建器，B04-A的build_compose已复用相同裁剪算法并按纯文本消息计数；B04-B已在正式图先提交compose审计、再消费供应商流，目录计入最终请求；已生成结果与checkpoint间重放和半流隔离已有PG证据，真实模型仍单列待验。

### 5.4 B02 图状态与持久化契约（已有切片验收）

显式节点为 load_context、decide、validate_action、execute、persist_observation、finalize；retrieve 和 call_tool 经 execute/persist_observation 返回 decide，clarify/finish 或预算耗尽进入 finalize。B04 再把完整回答替换为 compose_stream、validate_evidence 链路。图状态保存完整本轮问题、合法历史、确认条件及 revision、已完成步数/工具数、结构化 action、观察、缺口和公开结果；不保存私密推理。状态采用可序列化值，不把 provider、会话工厂、凭据或 MCP 连接放入 checkpoint。

每次节点完成使用 LangGraph 同步持久化模式。正式路径使用官方 PostgreSQL saver；测试可注入 InMemorySaver 验证节点分支，但不将其视为进程重启证据。checkpoint thread 由服务端 owner/run/attempt 生成，调用方不能传入任意其他 thread。checkpoint、pending writes 和应用恢复指针必须在同一数据库事务内验证运行归属、活动状态与 attempt，持有运行行锁到提交；模型与工具调用期间不持该锁。新 attempt 只从已被应用接受的 checkpoint 指针复制状态与 pending writes，新旧 thread 分开，旧执行不能推进指针。图版本不兼容明确失败，不从头静默重跑。

图节点的外部副作用另用 run + logical operation key（含节点/步数）记录请求指纹和已提交结果。观察结果与对应公开事件在同一事务保存；checkpoint 前崩溃重放时先读 operation，复用原 observation_id、采样时间和事件，不再次查询或发布。相同 key 的请求指纹不符时拒绝复用。只有未提交的只读外部请求允许重新采样。保存指针和操作记录采用增量迁移，官方 checkpoint 表仍由显式 init-checkpoints 管理；worker 请求路径不自动建表。

### 5.5 B02 先行测试边界

`test_s4_graph.py` 14 项、`test_s4_graph_persistence.py` 21 项已通过全量后端回归；真实子进程退出码 79，正式 worker 接手 attempt 2，采样和观察各一条。通过前已保留节点/恢复、持久化/fencing、正式路径、权限变化及恢复输入/指针错误的实际失败。依赖版本 LangGraph 1.2.24、checkpoint-postgres 3.2.1；官方同步 `PostgresSaver` 通过线程适配异步图调用，避免 Windows 事件循环限制。无 checkpoint 的单元路径不传 sync durability；正式持久化路径始终使用 sync。

先验证可观察的动作分支、追问/结束、步数/工具上限、取消、观察进入下一次模型输入、同引擎新轮隔离及节点中断后的恢复；再验证真实 research_test 中关闭连接重建对象后的恢复、观察提交/checkpoint 前故障、重复节点、旧 attempt/取消/跨用户拒写及 checkpoint 指针事务回滚。最小接口尚未存在时允许先记录导入失败，但补最小接口后仍须取得目标断言失败再实现。B02 未验 MCP；B03 另有正式 worker/真实 HTTP 协议证据。真实模型/真实环境探针、长调用续租和外部强杀仍是独立门禁。

## 6. MCP 工具与隔离故障环境（R08、R12）

独立 diagnostic_mcp 服务使用 Python MCP SDK 暴露只读工具。客户端初始化握手、发现工具、核对 schema 后调用；使用固定版本与协议协商，不通过普通 HTTP 业务接口伪装 MCP。部署采用 Streamable HTTP，凭据由服务端配置，浏览器不直接访问 MCP。

| 工具名 | 必要输入 | 输出与边界 |
|---|---|---|
| get_service_health | environment_id、service_id | 注册服务可达性、组件版本、采样时间；不支持任意 URL |
| get_queue_status | environment_id、queue_name | 指定队列深度、采样时间；不返回/删除消息正文 |
| get_worker_status | environment_id | worker 响应与队列绑定；超时表示未知/无响应，结合其他证据解释 |
| check_database_connection | environment_id | 演示库只读连接探测、耗时和脱敏错误；不接收 SQL |
| get_recent_logs | environment_id、service_id、since、until、limit | 最多 200 条/64 KiB，时间窗最多 1 小时，返回截断提示 |
| get_dependency_status | environment_id、dependency_id | 登记下游的可达性、耗时及错误，无任意地址参数 |

Agent API 验证用户对 environment 的授权，服务端附加 environment 作用域凭证；MCP 服务独立验证。工具默认 10 秒超时，连接探测 3 秒；瞬时连接失败只重连重试一次，实际尝试计入预算。所有结果含 observed_at/status，日志脱敏并限制大小。失败返回结构化错误，不能把空数组等同健康。

supportlab 的 api、worker、redis、postgres、downstream 在独立网络运行。MCP 读取固定日志卷（只读挂载）、只读数据库探测和限定 Redis/Celery inspect 操作；不挂 Docker socket，不授予故障操作权限。故障脚本在演示者控制端执行，并验证 Compose 身份，禁止操作 techresearch 或上级 ITDesk。

F01 停演示 worker；F02 停演示 Redis；F03 停演示 PostgreSQL；F04 设置演示 downstream 延迟高于任务超时。每次按 verify 检查现象，reset 后跑 F00；具体故障标签和 oracle 文件不挂载到 MCP/Agent 容器。

### 6.1 B03 连接、作用域与错误契约（已有切片证据）

部署新增 `SUPPORT_MCP_CONNECTIONS`，每项包含 environment_id、url、token；环境唯一且必须在 SUPPORT_ENVIRONMENTS 登记。URL 只取部署配置，限定 HTTP(S)，禁止用户信息、query 和 fragment；不跟随重定向。token 使用 SecretStr 且排除配置序列化，不返回公开 API。supportlab 使用独立的 SUPPORTLAB_MCP_TOKEN，只认证 MCP；控制端仍使用 SUPPORTLAB_CONTROL_TOKEN，二者互不授权，空 MCP 凭据或与控制凭据相同的配置拒绝启动。MCP 服务凭据代表仅有该登记环境权限的服务身份，最终用户归属由 Agent 每次调用前验证，不能声称 MCP 自动识别浏览器用户。

`support/mcp_client.py` 负责正式运行绑定：只读 run 的不可变 context_snapshot，网络尝试前核验当前进程已加载的授权目录与运行状态/attempt。environment_id 必须等于快照；service_id 必须属于该环境，已确认服务时也必须相等；日志必须使用已确认时间窗或其子区间，未确认时先追问。queue/dependency 的标识由 MCP 登记表再验证。六种参数使用禁止未知字段的本地 schema 校验；工具 schema 一并进入每次 decide 的总输入预算。MCP 侧再次核验服务身份与登记目标。

一次 execute 节点拥有自己的 HTTP/MCP 上下文，在同一异步任务内握手、调用、关闭，避免把 SDK 的异步上下文跨 LangGraph 节点任务持有。默认操作超时10秒、连接超时3秒，传输错误/超时至多再建立一次连接，业务/鉴权/schema错误不重试。每次尝试前检查运行状态、授权及剩余预算；图按实际尝试数量累计，而不是只计算模型动作数。完整跨进程累计与心跳仍归 B05。

客户端从 CallToolResult.structuredContent 或单个 JSON 文本块提取对象，验证 status、带时区 observed_at 与环境绑定；无效/错误 envelope 不能当成功。错误观察使用稳定 code 和安全说明，不复制供应商错误原文、地址或凭据。传输失败也保存观察并允许模型解释缺口；越权和状态冲突直接拒绝。工具列表中的额外名称不进入允许集合；必需工具缺失或参数不兼容时明确 mcp_schema_mismatch。

B03 组合回归通过真实 HTTP MCP、PostgreSQL、正式图及 worker 子进程验证：观察提交后 os._exit(78)，attempt 2 从接受的恢复指针接续，复用原观察与事件，不发起第二次 MCP 查询（initialize/tools_call 各一次）。这只证明已提交逻辑操作的复用；未提交请求、长调用心跳及跨 attempt 累计预算仍按 B05 验收。模型、探针和计数器均为测试夹具，未验 broker 派发。

### 6.2 B07-L1 独立任务系统契约

L1增加supportlab_config.py（SupportLabSettings，SUPPORTLAB_前缀）、supportlab_storage.py（独立LabBase/LabTask/LabTaskStore）、supportlab_tasks.py（真实Celery工厂/有界publisher/worker执行器）、supportlab_api.py（create_api_app）、supportlab_downstream.py（create_downstream_app）和supportlab_logs.py（固定事件JSONL）。supportlab_worker.py改为真正Celery启动入口，不导入Agent worker/settings/Base。原supportlab_app场景字典暂仅保留为历史协议夹具，L2替换正式MCP；本片不部署旧Compose作真实诊断。

SupportLabSettings必需database_url、broker_url、downstream_url；database_url只允许postgresql+psycopg且数据库名supportlab（测试注入独立sessions，不借生产配置连接Agent库），broker_url为无query的redis地址，queue默认supportlab.tasks且只允许supportlab.前缀，downstream_url为无凭据/query/fragment且路径/work的固定HTTP(S)地址。downstream_timeout_seconds默认2秒、上限30，broker_timeout_seconds默认1秒、上限5，db_connect_timeout_seconds默认3秒、上限10。worker_name默认supportlab@%h，log_dir默认data/supportlab/logs。工厂不在import时读配置、联网或DDL。

LabTask表名supportlab_tasks，字段id/request_id/input_hash/input_text/status/publication_state/accepted_at/started_at/finished_at/worker_id/result/error_code/downstream_elapsed_ms。request_id唯一且规范UUID；状态accepted/running/completed/failed，publication_state=pending/published/unknown。时间和终态字段有检查约束，input_hash为64hex；结果只保存JSON，错误为固定码。LabTaskStore(sessions)提供admit(request_id,text)->dict、get(task_id)->dict、mark_publication(task_id,state)->dict、start(task_id,worker_id)->dict|None、succeed(task_id,worker_id,result,elapsed_ms)->bool、fail(task_id,worker_id,error_code,elapsed_ms)->bool。视图含全部业务字段（datetime转ISO）；start对running/终态返回None；succeed/fail只有同worker的running可转终态，重复终态保持原结果返回False，错误worker拒绝。admit用PG冲突处理/行锁支持并发同身份；published不能被unknown降级。单个表无Agent外键。make_lab_sessions(config)只创建engine/session factory，bootstrap_lab_database(config)才create_all，不DROP或调用Agent迁移。

supportlab_tasks.py接口：create_celery_app(config)仅配置独立broker/queue、禁用结果backend和eager；LabTaskPublisher(app,config).publish(task_id)以task_id为消息ID、固定队列和supportlab.execute名称，connection_for_write connect/socket timeout、max_retries=0、apply/send retry=False。execute_lab_task(store,task_id,worker_id,downstream,logger=None)先start，再真实固定下游process(text)->dict（含processed_text/input_sha256），按真实monotonic耗时调用succeed/fail；缺任务/错误输入/底层错误固定LabTaskError，不含DSN，日志只安全字段。下游分类downstream_timeout/downstream_unavailable/downstream_invalid_response；写结果异常result_store_unavailable，不伪造成功。register_lab_task(app,store,downstream,logger=None)登记bound Celery任务，worker_id取实际request.hostname，禁止缺hostname时猜测身份。

supportlab_api.py：LabTaskService(store,publisher,logger=None).submit(request_id,text)->dict，admit落库后发布；已published或running/终态幂等返回，不重发。发布失败先尽力记unknown再安全503；发布成功mark published失败也返回安全503，原task_id不改。消息可能先被worker完成，标记publication只改该字段不能回写accepted。create_api_app(service=None,*,config=None)支持测试明确注入；无注入时由真实配置构造store/publisher。POST /tasks使用Pydantic严格有界text（非空白、无NUL、最多2000Unicode字符）和UUID request_id，拒绝额外参数；响应202；GET /tasks/{UUID}404或安全503；GET /health只返回process alive。

固定下游create_downstream_app(*,delay_seconds=0)真实等待后处理POST /work，输入与响应均校验；延迟仅operator工厂配置，本片不暴露HTTP控制路由。DownstreamClient(config).process(text)用httpx.Client、固定URL、trust_env=False、无redirect、无重试、配置超时，校验响应类型/sha/processed_text与本次输入完全一致。日志LabEventLogger(log_dir,service).emit(event,**fields)->bool为小JSONL单次追加，时间真实UTC；仅固定服务/事件/字段，不接受任意路径/文本，运行期IO失败返回False不伪造日志，DB状态仍是业务事实。L2再增加只读有界采样。

下游调用实际签名为process(text,*,task_id)，/work请求与响应均携带该UUID，便于实际HTTP日志关联；响应另含processed_text/input_sha256，不接受额外执行指令。共用LabTaskError(code,message)定义于supportlab_storage.py，安全固定消息；admit输入冲突code=request_conflict、不存在not_found、错误执行者worker_conflict。succeed/fail返回bool不回写既有终态。结构化事件使用task.accepted、broker.publish_confirmed/error、task.received/started/skipped、downstream.request_started/completed/timeout/error、downstream.received/completed、result.write_started/write_committed/write_error；可选字段仅task_id、worker_id、duration_ms、error_code。

downstream_timeout_seconds同时约束整次HTTP调用，不能由持续到达的小片段无限续期。同步Celery入口拥有独立asyncio Runner，内部AsyncClient流在asyncio.timeout内完成请求与最多64KiB读取；超时在拥有连接的任务内取消并关闭，不遗留后台线程。JSON深度错误归入downstream_invalid_response。日志写入及close的任何IO异常返回False，不影响已提交PG业务事实。实际Celery应用还隔离全局shared_task注册回调，外部应用的任务不能混进Lab worker；锁定Celery版本并用工厂前/后注册两种测试验证，不修改全局回调或Agent注册表。

L1实测：SQLAlchemy状态字段修改后再SELECT数据库时间会触发autoflush，先行测试定位execution_fields约束23514；实现现先读DB时间再同时改状态/时间/结果，未放松约束。真实容器使用已核对uv.lock/pyproject哈希的固定Linux镜像，当前src只读挂载，日志另卷读写，实际Celery inspect确认prefork及唯一supportlab.execute任务。五个独占容器和网络按完整ID/owner/project/role标签控制并清理，未使用15434或A4资料schema。详见路线7.11及L1验收；本片不是新的正式MCP或模型质量结论。

### 6.3 B07-L2 探针、MCP及配置分离

DiagnosticRegistry(environments,*,probe_timeout_seconds=5.0)只调用async函数或async __call__，同步回调在执行前拒绝，不隐式开不受控线程。每次_probe在asyncio.timeout内执行，外部CancelledError传播；固定安全probe_timeout/probe_unavailable/probe_contract_error/probe_failed，忽略异常文本和未知DiagnosticError.code。status/observed_at/error_code/message为Registry保留键，回调不能覆盖。所有输出经过严格JSON检查（无NaN/循环/异常深度/非法Unicode），含包装在内<=65536 UTF-8字节。日志先截数量和完整字节，再校验；保留回调truncated OR Registry截断，不只数各行。旧测试/livetest回调显式改async，不保留产品同步fallback。

SDK call_tool公共入口先用既有TOOL_ARGUMENTS严格JSON模型检查原始参数，再交SDK执行，防止其默认额外字段忽略/数值类型转换绕过本地契约。日期仅按JSON ISO时间允许转换，limit的bool/字符串/浮点及任意url/sql/path额外字段均拒绝；错误不携带输入值。工具名称和catalog结构保持六项固定契约。

SupportLabProbeSettings新增于supportlab_config.py，与业务SupportLabSettings独立；SUPPORTLAB_前缀。必需owner_id（规范UUID）、mcp_token（SecretStr）、api_url（完整/health）、broker_probe_url（无query的redis）、database_probe_url（SecretStr，独立supportlab PG）、dependency_url（完整/probe）；environment_id默认supportlab，queue默认supportlab.tasks，worker_name默认supportlab@worker且不允许%模板，log_dir同业务日志根，network_timeout_seconds默认1且<=3，probe_timeout_seconds默认5且<=10。连接字符串和token不repr/公开dump，网络URL无用户凭据（broker/PG独立SecretStr除外）、覆盖参数或片段。allowed_hosts默认loopback及supportlab-mcp服务名。MCP不加载业务DSN或CONTROL_TOKEN；存在控制环境配置时正式工厂拒绝启动，错误不回显值。

新增supportlab_probes.py：SupportLabProbes(config).registry()->DiagnosticRegistry，方法service_health(service_id)、queue_status()、worker_status()、database_connection()、recent_logs(service_id,since,until)、dependency_status()均async。登记services仅api/redis/worker，queues仅config.queue，logs仅api/worker/downstream，dependency仅downstream；owner仅config.owner_id。事实payload不含保留键，失败raise固定DiagnosticError。HTTP用AsyncClient、禁env代理/redirect、固定目标、小体积<=4096、network和总预算、真实monotonic latency；API须验证alive/supportlab-api，dependency GET/probe须验证固定ok/supportlab-downstream。下游新增/probe，等待同工厂operator delay_seconds再响应；/health继续仅进程存活，不读取场景。

Redis用async客户端，显式Retry(NoBackoff(),0)，PING真值/LLEN严格非负整数，finally aclose含连接池。worker_status使用固定Python子进程执行Celery inspect ping/active_queues，destination精确worker_name、limit=1；凭据经有界stdin传递，不进argv/stdout，最小子环境、stderr丢弃，stdout有界且严格重建字段。父进程总预算，到期或取消kill并wait；取消发生在spawn期间也要取得句柄并回收。只返回ping_responded/queues_responded、responding/partial_response/no_response、reachable、登记queue是否订阅及非登记队列数量，不返回原队列定义/任务正文；并发子进程默认最多2，释放容量前确认退出。

PG用psycopg async、只读独立凭据、固定SELECT 1（可SHOW transaction_read_only确认），启动options固定read_only/statement_timeout/lock_timeout，无任意SQL。查询任务通过asyncio.wait监视而非直接取消传播；超时/外部取消先close连接，再cancel/drain query task，避免psycopg默认取消再等最多10秒突破预算。连接阶段也有截止及清理。实际服务部署在Linux容器；普通Windows单测用明确适配器，Linux实际验收核对真实连接/只读角色，不声称本机Proactor支持PG。

日志读取固定三文件：快照fstat大小，尾读<=1MiB、行<=2048、只读普通文件，拒绝symlink/junction/reparse/目录；Linux用dirfd/O_NOFOLLOW固定根和文件。阻塞文件读取在受限线程中完成，取消后等已启动的有界读取回收；无未登记路径。严格校验服务、UTC时间窗、LabEventLogger字段/事件/错误码、规范task UUID及已登记worker_name，坏行只计数。输出最近200行按时间倒序，含truncated/invalid_lines/tail_capped；Registry再按请求limit与完整64KiB截断。Windows安全检查仅作为离线边界回归，正式运行以Linux原子打开为准。

supportlab_app.py改create_mcp_app(*,config=None,probes=None)，无import时实例化；测试可明确注入async探针。仅健康路由与/mcp挂载，token常量时间校验，SDK Host校验开启，外层middleware拒绝其他路径为404（不让MCP根挂载吞掉/control）。其lifespan拥有SDK session manager和探针资源，客户端断连/进程退出清理。原LabState/create_supportlab_app及控制HTTP移入tests/support_agent/supportlab_protocol_fixture.py，旧测试明确标注脚本状态只作协议回归；公共CLI删除旧support-lab HTTP控制入口，L3另加主机命令。

新增supportlab_bootstrap.py显式准备LabBase与固定supportlab_probe角色：独立密码，NOSUPERUSER/NOCREATEDB/NOCREATEROLE/NOREPLICATION/NOBYPASSRLS，readonly默认on，仅CONNECT，不授予业务表/序列/建schema权限，重复bootstrap保持权限边界并可按operator配置密码。只用固定SQL标识符/安全绑定，异常不回显SQL/凭据；实际角色权限在本轮自有PG验收，不在共享research_test集群创建角色。lab/compose.yaml新增一次性bootstrap服务，API/worker等待成功；MCP仅PROBE DSN、只读日志mount，不挂父目录/.env/socket，不含CONTROL_TOKEN。网络/项目可显式改名，保留默认supportlab-isolated；后续host控制必须验证本轮owner标签。L2不启动旧演示卷或做Agent迁移。

L2验收已使用固定Linux镜像、实际SDK六工具和独立supportlab PG/Redis/worker/HTTP进程。只读role目录权限、同client/session观察停worker/真实积压、同MCP完整容器ID的新进程仍见故障、恢复原worker后同任务完成均通过；原始参数验证的6个直接失败先修复，实际服务器另验11种越界。日志半行需标记truncated，2048字节含换行；HTTP清理异常不能覆盖取消，均先有失败再修。Linux O_NOFOLLOW、symlink/FIFO/目录和尾限额检查使用明确合成文件，不冒充业务日志质量。85文件checksum核对、七资源identity清理通过，见[L2验收](../artifacts/support-agent/S6/acceptance-B07-L2.json)。新版Compose仅静态验证，真实模型与完整故障场景未在本片执行。

### 6.4 B07-L3a 资源清单和只读主机预检

新增supportlab_manifest.py：LabControlError(code)只携带固定安全说明；LabManifest使用strict/extra=forbid，schema_version=supportlab-control-manifest-v1。字段为instance_id（32位小写UUID hex）、project（supportlab或supportlab-前缀，<=80）、environment_id、owner_id（规范账户UUID）、queue（supportlab.*）、worker_name（supportlab@固定名，无%h）、daemon_id（1–128可打印ASCII、不透明ID）、network_id（64小写hex）、created_at（UTC），resources严格为api/mcp/worker/redis/postgres/downstream六键，每项container_id（64小写hex）、image_id（sha256:64小写hex）。七ID不能重复，无环境变量或任意命令字段。

parse_manifest(raw_bytes)限制64KiB、UTF-8、重复键/NaN/额外字段/类型与日期；capture_manifest(*,instance_id,project,environment_id,owner_id,queue,worker_name,daemon_id,network,containers)根据按role映射的实际inspect构建并校验清单，首次六容器均running。verify_manifest(manifest,*,daemon_id,network,containers)重新核对相同完整ID、image、owner/project/role，拒绝paused/restarting/dead和非running/exited。HostConfig.NetworkMode须为登记网络ID或实际Name，NetworkSettings只能有该完整NetworkID；不要求stopped容器的IP/Endpoint。network inspect的Containers须包含当前running的全部登记ID，允许stopped成员有无，拒绝未知成员；网络标签同样校验。返回supportlab-control-inspection-v1白名单观察，含采样时间、实例/daemon、network ID/Name/member_ids及各role的ID/image/running/status。

ManifestStore(control_root).save(manifest)/load(instance_id)使用固定<instance>/manifest.json，独占完整文件发布、可重复读取但不覆盖。control_root为operator可信本机目录；拒绝可见symlink/junction/reparse、非普通文件、超限和替换身份不符。POSIX使用O_NOFOLLOW及文件身份检查；Windows检查祖先reparse及前后handle对应身份，不声称原子抵御同权限管理员改名。后续L3b新增持久锁/state/intent，不能在L3a提前声称已完成。

supportlab_host.py的DockerInspector仅async daemon_id()/inspect_container(full_id)/inspect_network(full_id)，固定docker argv、shell=False，--format提取归属/状态/网络白名单，不请求Env/Args/Mounts；进程stdout<=1MiB、stderr<=8KiB、总5秒（可降低，最高10秒），超量/超时/外部取消均kill并wait。异常不输出原stderr/参数值。register_lab(...,container_ids,network_id,store,docker)读取daemon→六容器→network→daemon后capture/save；check_lab(instance_id,store,docker)load后同样采样、verify；末次daemon变化拒绝。注册和check都不执行Docker写命令，也不默认调用模型或PG。

CLI新增support-lab-host register/check，必填--instance-id，--control-root默认data/supportlab/control；register另要求project/environment-id/owner-id/queue/worker-name及六个--<role>-id和--network-id。未知setup/reset/role/command参数拒绝，旧support-lab HTTP入口保持移除。Windows此命令用默认Proactor Runner以支持子进程，独立于现有PG命令的Selector Runner。仅打印清单或白名单观察，错误为安全说明并exit2。真实Docker读取另验，不能以fake Docker适配器证明实际资源身份。

L3a实际宿主CLI已通过独立七资源验收：5次新CLI进程（登记、正常、停worker、恢复、篡改镜像拒绝），逐次与直接Docker事实比较，调用前后ID/状态/StartedAt完全一致，原manifest字节不变。worker停启来自明确driver owned夹具，产品setup/reset仍未实现。前后两条新任务真实完成，七资源清理和85文件checksum通过，见[L3a验收](../artifacts/support-agent/S6/acceptance-B07-L3a.json)。源证明另进程核对四个host产品模块路径/hash，固定镜像依赖不变。Linux ManifestStore合成文件边界与Windows权限skip分列；不以探针文件测试替代清单文件测试。

Linux ManifestStore另用只读rootfs、无网络、src只读和16MiB /tmp的单一owned容器补验9项文件行为；实际两模块路径/hash与本地相符，临时根移除、outside不变及容器absence通过。执行前只读核实固定镜像含GPG_KEY指纹元数据，原“所有KEY均禁止”的夹具断言有误；原快照保留，修订成实际六个基础环境名加三项Python设置的精确列表，再冻结v2并首次执行通过。修订证据和原件单列，不把夹具修正算作产品业务红。

### 6.5 B07-L3b journal与固定故障状态机

supportlab_fault_journal.py提供FaultStep(role=worker/redis/postgres,verb=start/stop,container_id)、FaultEvent、JournalSnapshot(events,tail_sha256)、FaultState(phase,scenario,request_id)，以及build_plan(action,scenario,manifest)、target_state_met(scenario,observation)、control_state(snapshot)。phase仅idle/faulted/unknown；无终态的intent为unknown，setup F00或reset成功为idle/F00，其他setup成功为faulted/该场景。

FaultEvent严格/禁止额外字段，schema_version=supportlab-fault-event-v1，含seq（1起连续）、previous_sha256、instance_id、manifest_sha256、created_at(UTC)、request_id(规范UUID)、action(setup/reset)、scenario(F00–F03)、kind(operation.intent/step.intent/step.observed/operation.succeeded/operation.unknown)、plan、step_index(nullable)、observation(nullable严格Host白名单)、sent(nullable bool)、error_code(nullable固定安全码)。plan固定并绑定manifest原ID：setup最多1步；reset F01为worker stop/start，F02/F03为依赖stop/start后worker stop/start。每事件仅复制当前小plan，不复制整个请求历史。observation的六ID/image/network/instance/daemon须匹配manifest，不能嵌入任意字段/凭据。

FaultJournal(control_root).locked(manifest)返回上下文内有效的LockedFaultJournal，提供read()->JournalSnapshot及append(request_id,action,scenario,kind,plan,step_index=None,observation=None,sent=None,error_code=None)。永久<instance>/control.lock，Windows msvcrt对offset0单字节非阻塞锁、POSIX flock；禁止unlink，退出/崩溃由OS释放。journal/<seq:08d>.json独占发布、文件fsync，校验连续序号/原始字节prev hash/manifest fingerprint/固定plan/合法step与终态迁移，最多1000事件、单个64KiB；未发布的固定前缀tmp可保留不解释，损坏已发布文件拒绝。操作只在锁上下文中追加，过期/跨进程token拒绝。可信根、reparse/普通文件边界沿用L3a，不声称抵御同权限管理员改名或删完整尾部。

operation.intent开始新request，step.intent必须按plan顺序，step.observed只接对应intent且含实际目标状态和sent bool；全部步骤有观察后才允许operation.succeeded并验证场景目标。任一未终结操作在重启后是unknown，新reset先将旧操作记录operation.unknown/control_interrupted再开始自己的intent；verify不补写成功。不同request不得交错；成功重放不追加事件但要fresh preflight+目标核对；未知请求重放拒绝，不透明重试变更。

supportlab_fault_control.py提供FaultController(manifest_store,journal,inspector=None,mutator=None)的async setup(instance_id,scenario,request_id)、verify(instance_id,scenario=None)、reset(instance_id,request_id)。锁内重读manifest并核对fingerprint；每操作和每步骤fresh preflight，先落intent再调用变更层，观察/终态写失败不继续。未知/取消保留原intent，尽力追加安全unknown；取消必须传播，不能被保存/清理错误覆盖。公开supportlab-fault-result-v1含instance_id/request_id/action/scenario/phase/target_state_met/replayed/last_seq/observation及service_readiness=not_checked。verify返回实际bool，不能凭exit0把false当验收成功。

supportlab_fault_docker.py提供DockerMutator(inspector=None,spawn=None,timeout_seconds=15).apply_step(manifest,step)->{observation,sent}。仅接受固定三role+start/stop和对应完整ID，发送前独立fresh preflight；已有目标可sent=false。变更固定docker container stop --timeout 8 <fullID>或start <fullID>，无隐藏重试；发送后重新观察并核对该步目标。当前Docker实测把旧--time弃用提示写stdout，故选当前支持的--timeout并保持严格完整ID回包验证，不宽泛剥离任意输出。可抽取现有有界Docker进程执行到内部supportlab_docker_process.py供读/写适配器复用，DockerInspector仍只暴露三个只读方法。kill超时CLI并wait只回收客户端，不能宣称取消daemon操作；controller保留unknown。

CLI support-lab-host增加setup --scenario F00/F01/F02/F03 --request-id UUID、reset --request-id UUID、verify [--scenario F00/F01/F02/F03]，都要求instance-id且使用同control-root。不接role/自由Docker命令；旧support-lab仍移除。F04须等L3c真实延迟机制，当前parser拒绝。没有MCP、模型或PG凭据的新需求。

公开reset结果的scenario保留本次复位的原故障范围（如F02），phase=idle时target_state_met按F00计算；后续默认verify的scenario取当前控制状态F00。成功请求重放必须同时满足当前control_state目标和历史请求目标，不能用旧场景恰好匹配掩盖最新idle/F00的外部漂移；拒绝时不追加、不启停，也不改旧成功事实。manifest fingerprint固定为sha256(json.dumps(manifest.model_dump(mode='json'),sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf-8'))。

F03真实验收的Lab PostgreSQL使用本轮独占持久volume，匹配产品Compose的持久化前提；L1/L2/L3a的临时PG tmpfs夹具不用于停启保留数据证明。复位后禁止重新bootstrap掩盖数据丢失，必须验证原表/只读角色仍在并完成新任务。匿名卷与容器完整ID一起记录、按归属清理并核对absence，旧驱动和历史卷保持。

故障层共享observe_fault_state(manifest,inspector)用于DockerMutator发送前后及Controller._preflight。每次先在异常捕获范围外完成_sample（含前后daemon核对），再独立调用原verify_manifest；仅验证阶段identity_mismatch允许一次完整重采样，最多两轮。每轮丢弃整份未通过raw，不拼接数据；第二轮仍执行原始全部身份/网络校验。读取失败、取消及_sample内部daemon不一致立即传播。该重读不覆盖run_docker，不重发变更、不修改L3a纯校验或register/check，也不承诺第二轮事实为原子快照。连续不一致在既有intent存在时按unknown处理。

### 6.6 B07-L3c真实延迟：文件、绑定与版本边界

L3c1新增supportlab_delay.py的DelayConfigError(code)及DelayFile(directory,instance_id)。directory须明确绝对本机非根目录且无`..`分量，拒绝UNC/NUL/非法Unicode路径；本机存储是operator前提，不以绝对路径证明挂载磁盘类型。instance_id须32位小写hex；read()->int返回毫秒，create()仅独占初始化0，set(delay_ms)仅原子替换已存在且属于该实例的有效配置。固定delay.json为UTF-8最多1024字节，严格对象恰含schema_version='supportlab-delay-v1'、instance_id、delay_ms；重复键、NaN/Infinity、BOM、非法Unicode、未知字段、bool/float/字符串数值及非0/5000值拒绝。安全码限定delay_path_invalid/delay_config_missing/delay_config_invalid/delay_storage_error/delay_exists，不输出路径或底层异常。

读取拒绝可见祖先/文件symlink、junction/reparse和非普通/多硬链接文件；使用可用O_NOFOLLOW/O_NONBLOCK、前后身份检查，最多读1025字节，FIFO不得阻塞。写入同目录临时文件、flush/fsync，create以完整文件独占发布，set以os.replace更新并同步目录；替换前失败保留旧内容，临时文件不作配置并回收本次资源。替换后同步或确认失败表示结果未知，不能声称旧内容仍在。可信本机目录不承诺抵御同权限管理员并发替换父目录；后续绑定层负责目录identity和实例OS锁，文件primitive不声称已实现journal控制。

create_downstream_app新增delay_directory/instance_id参数；未显式给目录时读SUPPORTLAB_DELAY_DIR，启用目录时instance取显式参数或SUPPORTLAB_INSTANCE_ID。仅有通用instance环境变量不启用动态模式；目录空值、缺实例或动态目录与非零delay_seconds混用在启动时拒绝。启用后/work和/probe每次DelayFile.read再async sleep；错误统一503 detail={code:'dependency_configuration_unavailable',message:'下游配置当前不可用'}。/health不读文件，无HTTP控制路由。旧无目录实例保持F00–F03。

L3c2/3目标（绑定合同已于6.7实现，v2控制待实施）：私有不可覆盖delay-binding-v1.json含原manifest fingerprint、downstream完整ID、host目录及identity、固定RO目录mount；独立DelayMountInspector读Mounts白名单，原L3a公开观察不变，拒绝RW/单文件/错误CID/目录及额外挂给Agent或MCP。runtime文件不含CID/binding hash，避免容器创建循环依赖。journal按v1/v2解析原始hash链，v2 DelayStep仅downstream/set_delay/0或5000/binding_sha256；reset先清零再原plan，最多5步，F00–F03目标加入delay=0。约5秒HTTP及2秒worker超时须另行真实验收。

### 6.7 B07-L3c2绑定与固定挂载检查

supportlab_delay_binding.py提供严格DelayBinding、binding_bytes/binding_fingerprint、native_directory/directory_identity以及DelayBindingStore(root).save(binding)->Path/load(instance_id)->DelayBinding。模型字段恰为schema_version='supportlab-delay-binding-v1'、instance_id、manifest_sha256、daemon_id、downstream_id、runtime_directory、directory_device（精确int>=0）、directory_inode（精确int>0）、mount_source、mount_destination='/app/supportlab-delay'、mount_type='bind'、read_only=true、created_at（UTC）。路径限4096字符且须本机原生绝对目录表达，无UNC/NUL/非法Unicode/..；形状校验不自动创建目录。directory_identity拒绝可见link/reparse/非目录，返回真实(dev,ino)。文件<control-root>/<instance>/delay-binding-v1.json，最多16384字节，严格重复键/非有限数/类型/UTC校验，并要求原始bytes恰为model JSON-mode的sort_keys/紧凑UTF8/末尾换行；fingerprint=SHA256(binding_bytes)，从而绑定原始保存版本。完整temp fsync+独占发布、文件身份检查、不覆盖，读取普通单链接文件并有界；私有路径不作为CLI结果。

supportlab_delay_host.py提供DelayMountInspector(timeout_seconds=5,spawn=None).inspect_mounts(full_id)，只执行固定container inspect fullID --format，字段仅Id及Mounts的Type/Source/Destination/RW，最多32项；严格ID、字符串、布尔与JSON，无Env或通用命令。复用现有有界Docker runner，取消/错误不重试物理操作。新增安全LabControlError码delay_binding_invalid/missing/exists/mismatch与delay_configuration_unavailable；v1事件格式此片不增加这些码，因为尚不写故障事件。

DelayBindingManager(manifest_store,journal,binding_store=None,inspector=None,mount_inspector=None)提供async bind(instance_id,runtime_directory)/verify(instance_id)。两者在既有永久实例锁内重读manifest并核对fingerprint，验证journal，fresh完整资源观察，再依次读取六个Mounts；只接受能在本机原生解释的Source，完整规范路径和真实目录(dev,ino)与runtime相同，绑定后Source原文精确保持。目标只接受一个固定RO目录bind，不能有父/子目标遮蔽；其它bind若源与runtime或control-root互相包含则拒绝，含downstream的额外别名。无关volume/tmpfs不被当成本机bind路径。目录身份在读取配置前后不变，随后再次完整资源检查，最后才独占保存或返回。bind须idle/F00及delay0，verify可调查faulted/unknown但不追加成功。控制目录和runtime目录互不包含；不枚举未登记的外部容器或猜远程文件系统对应。

prepare_delay_directory(instance_id,runtime_directory,*,control_root)仅独占初始化0，返回supportlab-delay-preparation-v1的instance_id/delay_ms=0/created=true，不读模型、数据库或Docker；先做控制目录隔离检查。CLI support-lab-host增加prepare-delay/bind-delay/check-delay，前两者要求--delay-directory，均保留--instance-id/--control-root；bind/check输出supportlab-delay-binding-result-v1的action(bind/check)、instance_id、binding_sha256、downstream_id、delay_ms和mount_verified=true。无私有路径，错误固定安全消息。此片不接F04、set_delay、v2事件或Compose新挂载，真实整体挂载/超时门禁仍由L3c3独立驱动验收。

### 6.8 B07-L3c3：v2记录与F04控制

保持FaultStep/FaultEvent/build_plan/target_state_met原v1语义。新增DelayStep(role='downstream',verb='set_delay',delay_ms为精确int0/5000,binding_sha256)、FaultEventV2（schema_version='supportlab-fault-event-v2'、必填binding_sha256、场景F00–F04、plan为FaultStep/DelayStep联合最多5步、step_index0–4），严格/冻结。v2 observation的schema_version='supportlab-fault-inspection-v2'，复用六容器/网络字段，加delay={binding_sha256,downstream_id,delay_ms,mount_verified:true}，精确类型/归属且不含路径；event与observation hash一致。v2安全码仅旧集合加五个绑定/配置码，不宽泛接异常文本。JournalSnapshot允许两种event。build_bound_plan(action,scenario,manifest,binding_sha256)固定F04 setup=[DelayStep5000]，其它setup沿原计划；所有reset=[DelayStep0]+原计划（F00/F04无容器步骤）。base_observation(v2)只对严格有效观察提取v1容器事实；bound_target_state_met按本节delay条件与原容器条件判断。

LockedFaultJournal.require_manifest(manifest,*,root)检查有效本进程锁/根目录/同manifest，不重入取锁；read按schema精确分派，prev hash仍取原raw，不改旧文件。append增加可选binding_sha256，None仍写v1，显式hash才写v2。完整链只允许v1前缀→v2后缀；同请求版本/hash不变，v2 hash须匹配当前canonical binding及原downstream/manifest。读取/发布v2前核对绑定，失效拒绝；损坏不回退。v2 idle reset的intent允许容器正常但delay5000，setup和成功仍要求完整目标；单步记录只验证该步效果，最终成功验证完整目标。

DelayBindingManager.observe_locked(manifest,locked,expected_binding_sha256)复用现有绑定/六Mounts/目录/config及采样前后manifest检查，不取新锁。先require_manifest(root=control_root)，固定预期hash，返回完整v2观察并在返回前复验锁、manifest、目录和binding。公开verify在自身锁内调用该接口再投影原public结果。FaultController新增可注入binding_manager（默认按同store/journal/inspector构造，mount_inspector可注入）；每次操作在锁内读取binding和历史，捕获不可变上下文，不能放共享self mode。无binding且只有旧v1才走原分支；F04无binding明确拒绝；有v2历史却binding丢失/改变拒绝，不能fallback。

bound流程可置于独立supportlab_fault_bound.py，通过正式FaultController委派，仍在原OS锁内。容器步骤复用DockerMutator，之后重新取得完整v2观察；延迟步骤在先落step.intent后核对锁/原binding并调用DelayFile.set，已有值可sent=false，随后实际重读v2观察。失败/取消保留本次捕获版本/hash及原intent，尽力追加unknown；不能为保存unknown临时采用漂移binding。取消原样传播，已发变更不透明重试。bound结果schema_version='supportlab-fault-result-v2'，保留原结果字段及binding_sha256，observation为v2；reset的scenario保留原故障、target按F00，service_readiness仍not_checked。

CLI仅在setup/verify的固定choices增加F04，未绑定时拒绝；增加Compose的SUPPORTLAB_DELAY_DIR=/app/supportlab-delay、SUPPORTLAB_INSTANCE_ID及显式绝对host目录RO bind（bind.create_host_path=false），须先prepare，不让Docker自动建错目录。只挂下游，不挂Agent/MCP/worker。独立实际驱动保留所有旧冻结原件，验prepare/register/bind/check、真实F04/原ID/新任务及unknown恢复，另补Linux绑定store文件边界；受控模型和ASGI不当真实故障证据。

### 6.9 B07-L4a：观察包格式与文件边界

新增support/observation_packages.py，公开build_observation_package、validate_observation_package、export_observation_package、load_observation_package。构建仅接受已经采集的图形态观察，不执行探针、不改写result、不推断根因。包schema_version=support-observation-package-v1，字段固定为package_id（规范UUID）、owner_id、environment_id、started_at、finished_at、task_ids（规范UUID列表）、observations、fingerprint。owner/environment为非空且无首尾空白的至多100字符标识；包起止为带时区ISO时间，递增或相等且不超过一小时。

observations为1–32条，任务ID最多32条且不重复。观察字段固定：kind=tool、规范UUID observation_id、environment_id、observed_at、captured_at、tool_name、arguments、result、result_sha256。tool_name与arguments复用六工具的本地契约；arguments和观察环境必须等于包环境。started_at<=observed_at<=captured_at<=finished_at，result.observed_at与观察时点表示同一瞬间；日志请求时间窗递增或相等、最多一小时、不能超出包采样窗，limit按原契约1–200。重复观察ID拒绝；同工具可多次采样，顺序保留。result.status仅ok/error，error须有非空error_code，不伪造健康。动态结果中存在的environment_id或task_id也必须属于包范围。

严格JSON拒绝NaN/Infinity、非字符串键、循环和超过32层嵌套；单条result最多64KiB，arguments最多8KiB，完整包最多2MiB。按UTF8、sort_keys、紧凑分隔、allow_nan=false计算result_sha256；包fingerprint同法覆盖除fingerprint外的完整内容。原始result的JSON值不被规范化或过滤；构建添加result_sha256，加载须验证已有hash。递归拒绝控制/答案与凭据字段名（不做自由文本秘密识别声明）；实际driver另对本轮生成的secrets检查公开字节。

导出在operator可信目录下exclusive mkdir，仅写固定package.json及manifest.json，manifest最后提交；失败只清理本次创建的两个文件/目录，不覆盖已有目录。manifest schema=support-observation-export-v1，固定package_id、package_sha256、byte_size，hash针对实际package.json字节。加载仅接受两个固定普通非链接文件、2MiB包/4KiB manifest，拒绝额外/缺失文件、非严格JSON、错误manifest、hash/归属/时间/参数不匹配。ObservationPackageError仅固定安全code/message，不返回原始内容。文件校验不承诺防同权限本地管理员并发修改；不引入新数据库表、迁移或模型调用。

### 6.10 B07-L4b：故障/恢复采集与对应证明

保持L4a产品schema/API，新增独立actual driver，先冻结纯断言再补采集夹具，不修改旧driver/冻结原件或为既有正确格式制造业务红。SDK调用收据按有序list保存，每条含真实tool/arguments/result/时间和私有连接身份；公开观察逐条从收据构建，保留两个get_recent_logs。每包7观察、六工具、同一真实连接；故障与复位不重启MCP，连接失败则停止本轮并记录，不以重连后新正常状态替代故障样本。日志服务固定api/worker，同窗since/until及limit200，逐条与实际直接日志筛选比较；空日志允许，但不把错误/截断当完整正常。

F01实收HTTP202、原PG行accepted/published、Redis envelope、无worker执行与API接受/确认日志；复位后同task_id/request_id/input_hash/accepted_at的旧任务完成。F02实收503及原PG行accepted/unknown，API接受与publish_error且无对应确认/执行；复位后先核原行，显式使用原请求重试并确认原身份/接受时间，再验新任务。F03以已完成任务作为私有查询样本，PG停止期间POST/GET503，复位后原完成行逐字段保持、被拒request_id计数0，新任务成功；不重新bootstrap，不从连接失败推断结果丢失。F04复用真实HTTP延迟/worker超时断言，另保存复位后旧失败行快照，使before/after可离线核对；MCP dependency错误与worker错误分别记录。

公开包位于public-packages/<UUID>/，只含package.json与manifest.json；私有索引记录scenario/phase/package_id与文件hash，不作为Agent输入。恢复窗口在控制reset前取时点，待原任务（如有）及新任务完成后采六工具；task_ids仅登记该窗口相关的已知任务，允许旧接受时间早于窗口。元观察的observed/captured、日志请求窗仍遵守L4a包边界。每轮保存故障/恢复原始SDK、HTTP/PG/Redis/日志、setup/reset和资源前后事实、源码/冻结证明及清理；旧secrets不落盘，公开字节由现场实际值扫描。本片模块仍在host导出，Lab镜像/应用不变，无新数据库表、模型或依赖。

### 6.11 B07-L4c：本地手册清单与导入服务

新增support/local_corpus.py：validate_local_manifest(manifest)校验并返回JSON副本；prepare_local_manifest(manifest,manual_root,code_root)一次预检并返回仅含不可变manifest JSON bytes和原文bytes tuple的PreparedLocalCorpus；SupportLocalCorpusImporter(sessions,data_root,manual_root,code_root,*,counter=None).import_manifest(owner_id,manifest)同步返回导入记录，内部先prepare再import_prepared(owner_id,prepared)。import_prepared核对内存中的manifest/字节一致性，不重读路径。write_local_import_record(record,path)完整写出且拒绝覆盖。CLI support-import-manuals要求username/manifest/manual-root/code-root/data-root/output，先prepare及检查输出，再读取数据库账户并import_prepared；不引入URL获取、模型或新表。原support-import-corpus保持官方HTTP契约。prepared对象是本进程预检结果，不是来源真实性或防任意Python调用者伪造的授权凭据。

清单schema_version=support-local-corpus-manifest-v1，顶层固定source_count/sources，1–32来源且精确计数，元数据必须可编码为UTF8 JSON。每项固定source_id/source_type/component/version/uri/title/path/media_type/license_or_attribution/raw_sha256/byte_size/code_references：source_type=project_manual，media_type=text/markdown，source_id为1–80字符小写字母开头的字母数字连字符；path为同类中性单文件名加.md（不含目录、反斜杠、..或绝对路径）；uri必须support-manual://supportlab/<source_id>。title至多200字符、component/version/attribution为有界非空单行文本，保留原值且不静默trim；source_id/path/uri分别不得重复。raw_sha256为64位小写hex，byte_size精确正int且至多256KiB；code_references为精确list的1–12项固定path/sha256，path为src/下ASCII字母/数字/下划线/连字符/点/斜杠组成的相对.py路径，无空段/./../反斜杠或冒号/控制字符，引用路径不重复。

整批读取manual_root中的普通非链接UTF8文件，校验实际字节数/hash、非空文本；code_root引用同样只读普通文件，核对实际hash。拒绝可见链接和逃逸路径，不抵御同权限管理员在可信目录内并发替换的对抗行为。一次预检保存全部已校验bytes，随后不重新从路径读取，避免预检后导入了别的文件。整个批次预检失败须零DB/解析/文件持久化副作用；真正解析失败后可逐项partial，不伪造全事务回滚。

复用SupportCorpusImporter._ingest的当前Support版本/重试/快照校验，增加可选title参数：新source用显式手册标题，已有source继续保留原title，官方默认标题不变。标题保留须落在IngestionService.create_job实际查询source的位置：增加preserve_existing_title默认false，corpus路径显式true，避免外层预读后另一合法导入先创建source时覆盖其标题；一般上传原有行为不变。元数据身份仍含alias/URI/实际raw hash/media，正文更新生成新version；声明/版次仅属于新导入记录，不改旧原文或快照。成功结果继承source_id/source_version_id/job_id/parsed_artifact_id/raw_hash/content_hash/index_status/media_type。记录schema=support-local-corpus-import-v1，固定owner_id/manifest_fingerprint/imported_at/status/sources/fingerprint；每来源有alias/uri/component/declared_version/title/attribution/code_references/imported_at和实际导入结果，失败仅固定ingestion_failed及安全message。导入记录writer使用现有不可覆盖完整发布机制；新local schema不交旧官方记录校验器冒充HTTP来源，候选合并/绑定另片实施。

解析发布keyword_ready时，与SupportRetrievalService.index_version复用同一个tokenize(chunk.text)分词函数构建tsvector；不能初始对连续中文原文建词项，等向量化才换为分词结果。新导入中文须在无embedding时召回词中片段；向量化前后同一正文的词项保持一致。只影响新解析发布，不静默重写既有A4词项或资料；正式索引摘要仍需另片覆盖词项/分词配置。

仓库手册置于data/support-agent/manuals/，清单manifest.json以真实文本及当前源码hash生成；正文不写私有候选别名，候选到source_id的对应仅在后续显式私有绑定中完成。实际新21资料语料使用新schema/目录/账户，与旧A4分离；真实Qwen sizing tokenizer解析分块，留官方真实获取记录、本地记录、全21快照与关键词检索结果，状态只报keyword_ready。源码/手册/官方清单/旧证据保持，后续需另做真实embedding、重排、gold/人审及正式冻结。

### 6.12 B07-L4d：向量索引、profile 隔离与索引快照

L4d 继续使用现有 `support_chunks.embedding`、`terms`、`support_source_versions.embedding_profile/index_status/indexed_chunk_count`，不修改旧导入收据。`SupportCorpusIndexService` 接收 owner、排序后的显式 version IDs、实际 provider profile 和 `SupportReviewService` 的资料快照；它先完成全批持久化校验，随后按版本调用现有 `SupportRetrievalService.index_version` 的增强实现。全批预检是 all-or-nothing 的供应商门禁；发布阶段按版本提交，后续版本失败则停止并记录 `not_run`，已完成版本保留可检索。

`Bailian.embed` 按每批 10 条输入要求返回 `0..n-1` 的精确整数集合后再排序；适配器拒绝任何类型错误或非有限元素。`Bailian.rerank` 拒绝重复/越界/非整数索引、非有限分数及超出官方 0–1 范围的分数，允许供应商按 `top_n` 返回部分结果。HTTP 成功响应根节点必须是对象，错误转换为安全 `ProviderError`，不暴露响应正文。

字段类型和批次上限依据百炼[Embedding同步接口](https://www.alibabacloud.com/help/en/model-studio/text-embedding-synchronous-api)与[Rerank接口](https://www.alibabacloud.com/help/en/model-studio/text-rerank-api)。调用记录区分HTTP成功和响应业务校验成功；只保留已识别的非负整数token用量、实际模型/维度、每批输入数量及SHA256，不落原文、query、凭据或任意供应商usage子对象。用量缺失或格式不明时保持unknown。

检索 vector/hybrid/hybrid_rerank 只使用与当前服务 profile 完全相等的 ready 版本；keyword 仍可查询 `keyword_ready`。新 `support-retrieval-index-snapshot-v1` 的每版本 digest 绑定 ordinal、chunk ID、embedding_text hash、固定 float32 向量字节和规范化 `terms::text`，并记录 tokenizer/分词实现摘要。它与已有 `support-corpus-snapshot-v1` 分开，校验时按同一事务视图重建并比较。

独立命令 `support-index-corpus --username ... --data-root ... --version-id <id> [--version-id <id> ...] --output <new-json>` 执行索引，重复 version-id、已存在输出在读取配置/访问DB前拒绝；无真实密钥则安全退出2。使用当前账户与Bailian实际profile构造服务，先全批预检再模型调用。输出 `support-retrieval-index-build-v1` 记录包含成功版本或失败位置及后续not_run、白名单usage/模型/批次摘要；成功还包含经过存储重读的index_snapshot。不可覆盖完整JSON写出；失败只保存固定错误码/安全提示，不保存原异常正文、DSN、key或Authorization。此CLI不接受目录内自动选版本，也不改旧导入收据。

### 6.13 B07-L4e：显式历史来源、当前索引及评审导出

新增support/current_review.py，旧candidate_binding/review v1契约保持。SupportCurrentReviewService(sessions,data_root).build_packet(owner_id,import_records,index_snapshot,alias_map,cases,*,case_ids)要求非空显式题号集，只选doc_qa/unanswerable/conflict；结果按输入题集顺序保留选中/排除项，不自动丢题。全清单、未签署/未选gold、映射结构先校验，再读取DB。官方收据沿旧support-corpus-import-v1校验，本地使用独立support-local-corpus-import-v1字段（uri/imported_at/title/code_references）；各收据归属一致、完整指纹且来源alias在各自收据内唯一。

映射schema=support-current-alias-map-v1，固定mappings/fingerprint；每项固定reference_alias和非空targets，每个target固定import_fingerprint/source_alias。别名及目标对不得重复，禁止标题推断或以HTTP字段替代本地URI。每个目标当前source/version/parsed artifact/URI/raw_hash/content_hash/media_type均须匹配当前授权资料；同source不得混用版本。historical_job_id仅保存收据原字段，verification=not_verified_in_current_database，不读取/伪造当前job作为历史真实性证明。映射及收据SHA256不是签名授权凭据。

SupportIndexSnapshotService新增capture_bundle返回同一REPEATABLE READ视图的snapshot/index_snapshot；原capture接口仍返回索引摘要。新评审服务对传入index_snapshot和实际bundle精确核对，防止同profile的向量/词项变化或跨owner引用。packet schema=support-current-review-packet-v1，包含owner_id/status=unreviewed/human_reviewed=false、snapshot/index_snapshot/import_records/alias_map/selection/cases/fingerprint。每题reference_aliases顺序不变；source_bindings按别名分组targets，保留import_fingerprint/source_alias/实际source/version/artifact和historical_job_id及其未验证标记；reference_sources是展开后的去重source IDs。gold_bindings/expected_chunk_ids保持空，evidence_gaps明确gold_not_selected、semantic_support_not_reviewed和source_coverage_unreviewed；已有证据覆盖说明保留在coverage_notes作为待审备注，不转换为gold或通过标签。

write_current_review_packet先校验完整内在结构和指纹，再独占创建新目录，导出packet.json与review.md，最后发布support-current-review-manifest-v1清单，记录两文件hash/大小和所有快照/收据/映射指纹。已有目录/文件/链接/并发创建均拒绝覆盖，只清理本次实际创建的固定文件，不递归删除未知内容。writer校验不替代service的实际DB/文件授权；无模型、网络、新表或历史记录变更。

CLI `support-current-review` 要求username、可重复import-record路径、纯index-snapshot JSON路径、alias-map路径、dataset JSONL、可重复case-id、data-root与新的output目录。全部文件/收据/映射/题号/未签署状态与已有输出先在离线预检，不读取settings或访问DB；通过后才查owner并调用当前service/writer。成功只报告unreviewed/输出目录/选中及排除数量；缺文件、IO或权限错误安全退出2，不构造Bailian/WebTools/旧Library，不需要模型key。

#### 6.13.1 分块与索引逐项交叉见证

L4e最初纯packet validator仅验证字段、正文SHA256、Unicode区间与embedding_text后缀，无法从corpus chunks重算含逐块向量hash和实际terms的旧chunk_digest。先行测试已复现重签完整指纹链后改合法chunk ID或embedding输入前缀被放行；现在用下面的同视图见证补齐交叉核对。L4d封存的索引schema、摘要及原件保持不变。

当前实现在同一RR视图采集独立 `index_witness`，schema为 `support-index-chunk-witness-v1`，含owner_id、version_ids、versions与fingerprint；每版本有version_id及按ordinal排列的chunks，每块固定chunk_id、ordinal、embedding_text_sha256、vector_sha256、terms。由真实float32字节与已存PG词项产生，不能用假向量或重新分词猜测。将见证与导出chunk的id/ordinal/embedding_text逐项匹配，按L4d原canonical定义重算chunk_digest与terms_digest并核对；缺块、重复、错版本、字段变更或仅重签指纹均拒绝。接口为build_index_witness(owner_id,version_ids,raw_versions,*,dimensions)与validate_index_witness(witness,snapshot,index_snapshot)，纯输入无效抛IndexWitnessError。保留原capture/capture_bundle默认接口兼容性；capture_bundle(...,include_witness=True)才增加index_witness，当前评审构建显式请求。packet必带完整见证，纯writer验证并完整导出，manifest新增index_witness_fingerprint。

逐块向量hash不能逆推vector_digest的原始串联向量字节，因此纯离线校验不冒称重新验证实际向量；实际完整vector_digest仍由service在同一RR事务内与当前索引精确核对。见证相关先141通过/1跳过；全后端2862通过/18跳过后，仅新增无效UTF8错误映射的一项先红修复，相关142通过/1跳过。真实只读服务与独立CLI已导出相同36题包，107项checksum通过，7596个见证与当前索引关联。见[L4e验收](../artifacts/support-agent/S6/acceptance-B07-L4e.json)，不代表人审或质量指标。

### 6.14 B07-L5a：完整检索配置和版本化冻结

新增support/experiment_config.py的validate_retrieval_experiment_config(value)，纯校验后返回独立JSON副本，错误均为ValueError。config schema为support-retrieval-experiment-config-v1，固定顶层schema_version/experiment/owner_id/schemes/corpus/models/retrieval/prompts/implementation/execution_policy。experiment固定retrieval，schemes固定有序vector/hybrid/hybrid_rerank，不把诊断或解析混入同组。

corpus固定snapshot_fingerprint及完整index_snapshot，前者等索引corpus_snapshot_fingerprint；owner等索引owner。索引沿L4d原validator校验，embedding profile固定model/dimensions=1024/profile_version；lexical profile必须包含language/tokenizer/tokenizer_version/dictionary_sha256/active_dictionary_sha256/active_dictionary_total/implementation_sha256，并与retrieval.lexical_profile精确相等。

models固定chat/embedding/rerank/http。chat字段model/endpoint_sha256/temperature=0/enable_thinking=false/timeout_seconds=45/max_retries=0/generate/stream；generate固定response_format={type:json_object}、max_tokens=null、max_tokens_policy=not_sent_provider_default；stream固定max_tokens=4096/stream_usage=true/response_format=null。embedding固定profile/endpoint_sha256/batch_size=10/encoding_format=float，其中profile须精确等索引profile；rerank固定model/endpoint_sha256/top_n_cap=30/return_documents=false。http固定timeout_seconds=45/max_attempts=2/retry_statuses=[429,502,503,504]/backoff_seconds=0.5/retry_transport_errors=false。endpoint只记录摘要，不含密钥。

retrieval固定vector_only_candidates=10/hybrid_vector_candidates=20/keyword_candidates=20/rrf_k=60/fusion_limit=30/default_search_limit=8/vector_metric=cosine/keyword_ranker=ts_rank_cd/rank_tiebreaker=chunk_id_asc/lexical_profile。这些是当前实现的有效参数，不能把默认8误记为评测top10。prompts固定compose_system_sha256/citation_validation_sha256。implementation固定source_sha256/uv_lock_sha256/pyproject_sha256，source_sha256为非空src相对.py路径到SHA256的map，至少包含providers、support/retrieval、support/answer、support/context_budget四个模块；实际采集时必须包含完整src文件集，由后续runtime精确比较验证。

execution_policy固定retrieval_output_limit=10/model_context_limit=8/model_input_token_limit=12000/case_timeout_seconds=300/max_logical_provider_calls=3。这是L5b待实现的实验执行策略，在L5a不宣称已控制运行；不从旧Settings或图预算推断。所有层固定字段集合、严格JSON类型（bool不能冒充整数）、非空标识、小写64位摘要和有限数值，拒绝未知字段。字典比较使用canonical JSON，避免0和0.0或bool被Python相等性混同；JSON声明不认证来源或人审真实性。

Support的build_support_freeze(cases,actual,*,case_ids=None)升级为support-retrieval-freeze-v1；顶层固定schema_version/frozen=true/config/config_fingerprint/dataset_fingerprint/split_counts/families_fingerprint/selection/fingerprint。dataset_fingerprint、split_counts、families_fingerprint均绑定完整输入题集；selection另固定input_case_ids/selected_case_ids/excluded_case_ids并按题集顺序保留。None明确选全部，不自动过滤，所选诊断题拒绝。全部输入题集先通过现有人审/划分/去重检查，再校验完整config；旧v1正式冻结拒绝，不改旧研究evaluation.py。verify_support_freeze(...,split=holdout,case_ids=None)独立校验完整actual与冻结，并对全部字段canonical精确比较，验证配置/题集/家族/所选split非空；不得从freeze补齐actual或只遍历已有keys。

离线support_evaluation_gate的dev候选状态为candidate_validated；已审但无运行核验为dataset_validated，给出完整声明则configuration_validated；holdout完整冻结校验通过为freeze_validated。均formal_ready=false/runtime_verified=false，freeze_checked只表示声明匹配。holdout禁止allow_unreviewed，actual None或{}拒绝。正式support_evaluate在新执行器接通前，于候选/必填检查后、settings/DB/provider/旧experiment_config之前拒绝执行。support-freeze输入和已有输出先预检，支持重复--case-id；经完整builder生成后写同父临时文件并无覆盖发布，安全IO错误返回2，无模型调用。

冻结文件发布边界：写入/flush/fsync在同父临时文件完成后，以无覆盖hardlink发布；发布前失败不得留下目标文件，并清理本次临时文件。发布成功后若仅临时文件清理失败，完整目标仍算成功，保留该临时文件；不得返回“写出失败”却留下成功外观的冻结目标，也不能为了撤回而删除另一并发写者的文件。冻结入口单独实现此清理语义，不改变旧导入记录发布器的历史契约。

### 6.15 L5b实际配置采集与执行器边界

`collect_retrieval_experiment_config`从当前Support同视图bundle、Settings和实际源码/锁文件采集完整声明；endpoint只保存SHA256，密钥不进入结果。实际CLI在21个保留版本上成功生成配置，索引和语料指纹保持L4d身份；配置声明不等同于数据库签名或质量结果。`SupportRetrievalExperimentRunner`只接受显式owner/version_ids/corpus/index指纹，调用当前SupportRetrievalService的vector、hybrid、hybrid_rerank并强制limit=10；结果先按chunk_id去重，模型上下文最多8，失败结果保留在case×scheme分母，usage缺失为null，gold为空的Recall/MRR为N/A。已完成一次真实单问题smoke：三种当前Support检索方案都调用了真实Bailian适配器，连接为只读，结果为partial并保留缺口；该收据不代表正式质量实验、gold或人审。旧Library/ResearchGraph仍是历史兼容路径。

### 6.16 L5c人工审核/gold边界

`support/review_finalize.py`以显式 `source_packet` 为只读基准，先验证原始未审包，再要求独立 `support-reviewed-packet-v1` 和 `source_packet_fingerprint` 精确绑定。审核只允许修改顶层 schema/status/human_reviewed/fingerprint 和每题 human_reviewed/reviewer/reviewed_at/gold_bindings/expected_chunk_ids，以及新增 review_decision/review_notes/point_reviews；其余字段与原包按 canonical JSON 完全一致，避免重算指纹掩盖改题、改来源或改索引。

`review_decision` 为 supported/unanswerable/conflict/insufficient_evidence；`review_notes` 非空；`point_reviews` 与原 required_points 保序一一对应，每项精确包含 point/chunk_ids/gap。chunk_ids 只能引用本题 gold，不能重复；有缺口必须写非空 gap。supported 文档题、conflict 各必答点必须有证据且无缺口；conflict 还需至少两个不同版本的 gold。unanswerable 必须显式空 gold 并逐点解释缺口。任何类别可保留 insufficient_evidence，但必须有缺口，不能据此报告正式就绪。gold 严格验证字段、JSON 类型、本题 source_bindings 的 source/version/artifact，以及正文 Unicode 区间、quote、page、provenance；不将人填 position_verified 当作语义支持证明。

CLI `support-review-finalize --source --input --output` 只读两个 JSON 并调用校验/独立发布，不访问 Settings/PG/provider。输出存在优先拒绝，读取、解码、写出错误转为安全固定消息。writer 先暂存、独占创建输出、逐文件无覆盖发布，manifest 最后出现；发布清单前复核已输出文件，失败不删除未知文件，清理异常不得覆盖原始发布异常。正式题集校验与 freeze 对携带新审核字段或 source_bindings/gold_bindings 的题目复用完整gold格式、人工元数据、决定/逐点覆盖校验并拒绝 insufficient_evidence，不能通过仅复制 cases 或删除三个新字段绕过缺口门禁；不含这些字段的旧测试契约保持兼容，不能以此认证真实人审或当前位置。正式实际执行还需下一片完整reviewed包来源绑定。当前严格机械契约、发布和CLI已有相关293项、全后端3286/18跳过与独立4项CLI门禁证据；实际包仍未签署，fixture只用于验证契约，不能代替语义人审。

### 6.17 L5d1同视图核验检索

`SupportIndexSnapshotService.capture_in_session`在调用方已有的REPEATABLE READ事务中读取完整资料和索引；`capture_bundle`复用此入口，保留已有返回schema与摘要。`SupportVerifiedRetrievalService(sessions,data_root,expected_index=...)`保存独立的严格索引声明，`search_verified(owner_id,query,provider,scheme,version_ids,limit=10)`先核对scope/profile、在只读RR事务捕获并精确比较完整索引，再调用查询embedding并在同一session执行实际全文/向量SQL。普通检索抽出可复用的同session候选查询，保持原召回规则。融合后的重排在释放事务后进行，不因模型/工具失败泄漏连接。

返回 `{hits,snapshot,index_snapshot}`，两快照属于同次RR视图；核验后真实并发更新的SQL提交不会影响同次命中，下一请求必须拒绝旧声明。调用时的版本列表必须独立保存，不能因embedding等待期间外部修改列表而扩大SQL范围；取消时关闭事务并传播取消。此时远程embedding等待会延长只读MVCC事务，不持行锁；后续预算片必须同时限制全case超时与同步PG statement_timeout。来源文件按捕获时hash校验，文件系统不由PG提供快照隔离，后续答案仅使用本批已捕获的正文。

实验runner必须调用search_verified并核对返回索引的自校验指纹、owner、版本及corpus关联；没有接口时failed/unverified_retrieval，身份或摘要不符时failed/scope_drift，不能回退普通search。每行初始化Recall/MRR，检索异常保留分母，已核验排名在后续模型失败时保留。当前旧回答generate包装器仍是后续L5d2待替换的原型，不能用于正式质量验收。

### 6.18 L5d2纯文本回答与case预算

`SupportVerifiedAnswerService`只接收已核验批次的hits和snapshot，按source/version/artifact/chunk、正文Unicode范围、page、provenance重新检查引用；构造最终 `[D1]` 目录后调用 `Bailian.stream_text(COMPOSE_SYSTEM, prompt)`，禁止 `generate(..., ReportDraft)`。回答引用不存在、缺引用或引用位置不符时保存partial/failed和缺口，不补造citation；流中断保留已收到正文，usage只保留非负整数白名单计数。

`ExperimentCaseBudget`以case×scheme计数，向量/混合预留embedding，混合加重排再预留rerank，回答预留chat，调用前检查300秒截止时间和最多3次逻辑provider调用。当前适配器已接入runner，旧普通生成路径仅为兼容旧组件测试；正式配置仍需新版本记录stream_text、实际endpoint、tokenizer与statement_timeout，尚未关闭正式实验门禁。

正式执行入口额外要求 `load_support_reviewed_packet(reviewed_packet, source_packet)`：先校验独立原始包指纹、reviewed schema和每题审核声明，再将同一 reviewed cases 送入 split/freeze 门禁；候选JSONL不能作为正式题集旁路。当前机械加载允许 `insufficient_evidence` 作为待补材料，但只要进入 `support_evaluation_gate(... actual=...)` 就必须完整覆盖并拒绝不足证据，仍不能替代真人语义审核。

正式执行的 `actual` 必须使用 `support-retrieval-experiment-runtime-v2`，由 `validate_runtime_experiment_config` 逐字段核验实际回答路径；v1声明保持历史兼容读取但在收费前拒绝。v2不保存密钥，固定记录纯文本stream_text、实际chat/embedding/rerank endpoint角色、COMPOSE_SYSTEM与citation校验摘要、tokenizer/counting method、PG statement timeout和每方案逻辑调用上限。collector只读取显式Settings字段和传入元数据，不构造provider，不默认补全缺字段。

上段独立runtime-v2为早期元数据契约；正式actual已改为下一节完整 `support-retrieval-experiment-config-v2`。运行元数据本身不满足正式actual，不能丢掉base的资料/索引/源码绑定。配置中的时间/token常量仍是声明，不证明生产限制已经执行。

### 6.19 完整运行配置与兼容

现有 `support-retrieval-experiment-runtime-v2` 只描述运行元数据，不含语料和实现摘要，不能独立用于正式执行。新增封装 `support-retrieval-experiment-config-v2` 精确包含 schema_version/base_config/runtime：base_config复用v1完整资料/索引/模型/检索/源码/lock校验；runtime必须绑定同一个owner，且chat/embedding/rerank模型与实际endpoint SHA256、COMPOSE_SYSTEM/citation校验摘要、输入预算和调用限制与base精确对应。通过统一完整配置校验器接入freeze/gate及执行采集比较；历史v1仍可离线校验，正式执行只接完整v2。

`support-runtime-config-v2` 先拒绝已有输出/重复版本，然后查询授权owner、捕获实际同RR bundle、加载本地固定tokenizer校验信息，再采集两个部分并发布新文件。运行参数URL不导出key，必须有效HTTPS且无userinfo/query/fragment，允许真实百炼compatible-mode路径；embedding endpoint必须逐字等于适配器 `model_base_url + '/embeddings'`。不能使用runtime-unbound占位用户。配置常量只声明目标，预算运行实现仍另验。

freeze和dev/holdout门禁通过统一版本分发器保留完整v2，旧v1只兼容离线机械校验。正式加载审核包时同时比对actual的owner、corpus fingerprint和完整index snapshot；随后从当前数据库/文件/tokenizer重新采集base/runtime，精确比较成功后才构造模型。v2采集入口对SQLAlchemy连接/查询异常返回固定安全消息，失败释放engine；文件写出先fsync同目录临时文件，再os.link独占提交，不覆盖并发目标，清理失败不遮蔽主错误或改变已提交结果。

### 6.20 L5d4执行预算、纯快照上下文与用量

新增 `BudgetedExperimentProvider(raw,budget)`：每次真正embed/rerank/stream_text之前预占一次逻辑调用，使用同一deadline包住await/迭代；流finally执行aclose，外部CancelledError传播。安全审计只保留该case中新发生的当前kind实际尝试、白名单整数usage与固定状态，禁止保存异常正文或凭据。summary把prompt/input、completion/output规范为input/output/total；只有所有调用用量完整且别名一致才求和，任何unknown/非法保留总usage=None及独立已知调用记录。

runner在索引核验前创建case预算，向量/混合2次、重排3次，移除提前预占和普通generate回退，使用核验检索及纯文本回答服务。整体async timeout限制无模型调用的挂起路径；同步PG通过每条语句设置不超过min(45000ms,剩余deadline)的transaction-local statement_timeout限制，finally移除连接监听、关闭会话。取消后的记录不改写为completed；每行保留Recall/MRR和安全全阶段调用账。

`SupportVerifiedAnswerService(counter=...)`只从已捕获snapshot核对source/version/artifact/chunk/Unicode/page及canonical provenance，拒绝篡改hit.text。调用前最多前8条来源，构建纯文本请求；预算不足时从尾部删目录（保持原D编号与明确缺口），不能截断必要问题。按与Bailian同一text_chat_messages计数完整请求，保存tokenizer/计数方法、request_sha256、实际保留/删去的citation ids。模型只能引用最终目录。缺计数器拒绝模型调用，CLI注入同配置采集时验证过的真实QwenSizingCounter；计数为估算，实际token消耗以provider用量另记。

L5d4实现已通过受控原样Bailian HTTP：正常三阶段共3次请求、纯文本无response_format/ReportDraft、429两次HTTP仍1逻辑调用、挂起SSE响应关闭；预算/回答/runner/PG边界相关125项通过。实际生产仍需新路径重采v2配置。

## 7. 持久化、流式与恢复（R09、R10）

### 7.1 关键数据

| 实体 | 核心约束 |
|---|---|
| users、session_tokens | 复用账户基础，密码 hash，token 只存 hash/有效期 |
| sources、source_versions | 用户归属，原始快照/hash/组件版本，内容不可变、软删除 |
| parse_artifacts、chunks | 解析/分块配置版本、结构块 JSON、provenance、不可变原文定位 |
| index_builds、chunk_embeddings | profile、状态、预期/实际块数、1024维向量及全文索引，完成后启用 |
| ingestion_jobs | 解析/索引阶段、失败页、重试、租约、取消及时间预算 |
| 环境登记（首版服务端配置） | id/title/owner_ids/service_ids；外部输入不能创建任意探测目标；MCP 独立核验 |
| conversations、messages | confirmed_context/context_revision；角色、run/attempt、draft/complete/partial；client_message_id 在同一会话内唯一 |
| runs、run_attempts | 不可变 context_snapshot/context_revision、请求指纹、消息边界；状态、累计预算、取消、lease_token/until、活动 attempt、checkpoint 指针 |
| tool_calls、observations、support_graph_operations | run/step/tool key、请求指纹、输入摘要、结果、时间、错误；B02 已保存逻辑节点结果与对应事件，重复节点复用不可变结果 |
| run_events | run_id + seq 唯一，attempt、类型、payload；按 run 分配提交顺序 |
| outbox、support_reports、diagnosis_reports | 投递唯一键；SupportAgent 报告按 run/version 追加，发布幂等 |
| experiments | 问题/资料/环境快照、方案、配置、人审、指标和错误，失败记录保留 |

现有 TechResearch 表保留；新增迁移为增量迁移，旧 nullable 字段不补造 provenance。旧资料只有在重新解析/索引且通过新检查后进入新知识库。文件用 owner/hash 目录与临时文件原子改名，元数据未提交前不可见；孤立临时文件按单独清理任务处理，不能直接删历史引用文件。

### 7.2 请求接受、投递与 worker

用户消息、run、首条事件、run outbox 同事务提交后返回 202。会话行锁与唯一键保证单活动 run 及重复提交幂等。`SupportRunRuntime` 的 dispatcher 将 outbox 投 Celery，投递失败可再次扫描；Redis 不是任务状态事实源。领取时锁住 run 行，活动 lease 未到期拒绝重复 worker，过期领取递增 `attempt`，所有事件检查 expected attempt 后才提交。

worker 原子领取租约，默认 60 秒、每 15 秒续约，长模型/OCR 调用也由独立心跳续约。过期扫描每 15 秒执行。所有业务写入检查活动 attempt、lease token、状态和到期时间，拒绝旧执行者。取消后禁新调用，调用返回时再次校验；已经发出的远程请求可能完成。

LangGraph checkpoint 以 run + attempt 隔离，只有通过租约校验的 checkpoint 指针可作为恢复起点。工具调用先登记，再保存观察，完成逻辑步骤有唯一 operation key；checkpoint 之前崩溃，重放复用已完成调用记录。远程调用发出但结果未保存时可能重做只读查询，记录新的 observed_at，不声称外部请求 exactly-once。

模型等待中不占数据库行锁。默认同一 run 最多共两个 attempt：首次为 1，自动恢复最多接手一次为 2；手动 resume 同样占用剩余 attempt，不能绕过该上限。预算累计；活动执行时间累计最多 300 秒，另设从首次开始到终止的墙钟上限 900 秒，避免故障无限排队。达到上限终止并保存缺口。显式 retry 创建带 parent_run_id 的新 run，使用新的预算，仍受会话活动运行互斥和客户端请求幂等约束。导入任务单独使用 1200 秒预算、独立 ingestion 队列与并发 1，不能阻塞 Agent worker。

#### 7.2.1 B05-B 增量恢复数据与兼容（切片已验，运行器待切换）

在 d5e6f7a8b9c0 之后新增迁移 e6f7a8b9c0d1；只添加本节结构，不在 worker 启动时做 DDL。先用真实旧迁移链和旧记录验证升级，再同步 ORM；不能用清表重建证明兼容。

| 新增字段/实体 | 持久化契约 |
|---|---|
| runs.lease_token、lease_until | nullable String(64) 与带时区时间；必须同时为空或同时非空。回收扫描索引为 status + lease_until；业务 updated_at 不再承担目标租约语义，正式切换归 B05-C |
| runs.first_started_at、active_ms、decision_calls | 首次实际领取时间 nullable；累计活动毫秒使用 BigInteger、累计决策数使用 Integer，非负初值0；已有 tool_calls 保持原值。计数可以记录超限后的实际消耗，不以数据库上限截断事实 |
| runs.budget_state | tracked 或 legacy_unknown。所有迁移前已有行标 legacy_unknown；新行默认 tracked。legacy_unknown 的新计数初值0只是占位，不表示历史消耗为零；不补造首次时间或 attempt 行 |
| runs.max_attempts/max_active_ms/max_wall_ms/max_decisions/max_tool_calls | 每 run 保存接受时的预算上限，默认2/300000/900000/12/20；只能降低，时间与决策/attempt为正，工具可为0。恢复沿用原快照，配置调整不改变已接受 run |
| runs.parent_run_id/retry_request_id/retry_fingerprint | 新 retry 关联原 run；三字段同时为空或同时存在，不允许 parent 指向自身。conversation_id + retry_request_id 唯一，NULL 普通运行可重复；API仍须验证 parent 同会话/归属、请求指纹与客户端键冲突 |
| support_run_attempts | (run_id, attempt) 联合主键，attempt>=1；独立唯一 lease_token；保存 status、started_at、heartbeat_at、lease_until、ended_at、active_ms。时间带时区，heartbeat>=start、lease_until>=heartbeat、end为空或>=heartbeat，活动毫秒非负；状态仅限运行中或明确的完成/失败/取消/超时/失效/等待补充终态 |

迁移保留所有旧列原值，包括 attempt、tool_calls、context_snapshot、graph 指针、消息修订与已导出报告；不“修正”旧结果或猜测用量。旧已启动 legacy_unknown 运行在 B05-C/E 的入口必须明确拒绝续跑并提示 retry；旧 queued 只有在锁内确认从未 started、无助手草稿/操作/工具消耗时才可在第一次领取转 tracked。该判断与预算执行尚不属于 B05-B 数据迁移的验收，不能靠 schema 通过宣称已受保护。

过渡版本若产生 budget_state=tracked、但已启动且缺少 first_started_at/租约/attempt 审计的记录，B05-C 也必须视为历史消耗不可确认，不能只看 tracked 就从零继续。正式部署应将迁移与完整新运行器作为同一次维护升级；B05-B封存时未部署演示库、领取仍为旧updated_at路径。C1–C3现已切换领取、写入和心跳源码；本轮仍未部署，完整预算与恢复由D–F继续完成。

先写结构/保留/默认值测试，观察业务失败后添加最小结构；再验证负预算、半个租约、重复执行凭证、重试键冲突与不合法时间的数据库约束，观察有效失败后补约束。迁移测试使用 research_test 内独立临时 schema/事务并回滚，演示库和容器卷不变。B05-C 再统一切换正式 claim、事件、图 checkpoint 与调用边界的租约校验。

完整迁移链与 ORM 对比包括服务端默认值。新增对比已发现旧 support_source_versions.index_status / indexed_chunk_count 的迁移默认值 pending / 0 未同步到 ORM；保留该业务失败，再补 ORM 的相同 server_default，不改旧迁移和旧记录。累计毫秒还需验证超过32位整数的保存，以及已超限的事实计数不被存储层截断；这不代表运行器已执行预算保护。

B05-B 已在真实 research_test 临时事务中从 d5 旧结构和15条旧记录升级，保留8种旧运行状态及消息/事件/报告/outbox/图操作；旧数据全部 legacy_unknown，无补造时间或 attempt。ORM/迁移两个后端的约束与服务端默认值、BigInteger边界及完整链元数据比较通过；新增65项，相关171项与当时全量552项、Ruff通过。见 [acceptance-B05-B.json](../artifacts/support-agent/S5/acceptance-B05-B.json)。迁移 e6 只在测试临时 schema 验证，未部署演示库；当时正式领取尚未切换，后续C1的实际先行证据见下节。

#### 7.2.2 B05-C 正式租约、续期及写入边界（C1/C2/C3确定性切片已验）

按 C1领取/续期、C2所有业务写入与checkpoint/MCP校验、C3独立心跳和长等待清理的顺序逐项先红后绿；只有三者和正式worker组合验收都通过才关闭B05-C。C1不能用“保存了token”替代C2/C3。

C1领取与续期使用锁后数据库 clock_timestamp 的UTC时间，测试可显式注入独立时钟。领取只锁run，再按run→attempt顺序访问审计，不在远程等待持锁。首次queued生成不可猜测的独立lease_token，保存first_started_at、60秒lease_until和同事务attempt审计/run.started；重复投递在lease_until>当前时间时不领取，updated_at再旧也不能接手。到期条件为当前时间>=lease_until；到期接手先将旧attempt记expired，再递增attempt、生成新token和审计，first_started_at与预算快照不变。默认最多共两个attempt，耗尽后保存run.failed(code=attempt_budget_exceeded)、partial草稿和最后审计，不创建第三条尝试。

`SupportRunRuntime.renew(claim)` 必须验证owner、running、attempt、调用者token、run与attempt的一致token/到期/审计、tracked及首次启动；过期、终态、错误token或旧attempt均拒绝且无副作用。重复续期的相同时刻不重复计时；续期不缩短原到期时间，不因updated_at被业务写入改变租约。首次时间不因接手或续期重置。

active_ms定义为已知租约持有期间的保守墙钟用量，区别于CPU时间。正常续期结算上次heartbeat到当前时刻的间隔并更新heartbeat；失联接手结算至旧lease_until，包含失联后到租约失效的保守窗口。每次向上取整至毫秒，累计到run及对应attempt，审计终态只结算一次，不将失联窗口编造为真实心跳。该时间累计在C1建立，但300秒/900秒和调用预占的实际阻断仍由B05-D统一验收。

旧legacy_unknown或过渡tracked的已启动记录缺少可信start/lease/audit时，领取以legacy_usage_unknown失败并保存明确run.failed及已有partial，不补造历史。旧queued只有attempt=1、计数为0、无start/lease/checkpoint/图操作/助手/attempt记录，且仅有初始queued事件和一条用户消息时，才可在锁内转tracked首次领取；否则同样失败。已知审计不一致拒绝领取/续期，不能把不一致静默当作失联重跑。手动resume进入新queued的语义归B05-E，C1不提供绕过入口。

C2再要求事件/消息/观察/图状态/checkpoint写入与工具调用前显式传递调用者凭证；禁止缺token时读当前token补齐。取消及失联控制端通过单独、已验owner的原子终态路径关闭租约与attempt，不能伪装成旧worker写入。C3独立15秒心跳负责长决定/检索/MCP/compose期间续租与撤权/失效停止，退出时取消并await；不能靠delta或业务事件续租。检查失败停止执行并保存安全错误，外部取消仍原样传播。

C2的worker入口统一接受显式attempt与lease_token；参数缺失也应得到可解释的EventConflict，不按当前数据库值补齐。事件、草稿、消息结束、run结束、journal读取/提交、checkpoint准备/读取/写入/pending writes及MCP每次尝试前都核验owner、running、attempt、token、tracked、可信首启、run/attempt审计一致且now<lease_until。拒绝操作不能更改正文、修订、事件游标、逻辑操作或checkpoint指针。ORM路径按run→attempt→message锁序；官方saver在原psycopg事务中锁run和attempt并用数据库锁后时间校验，不能先验后在另一事务保存。

worker完成/失败/partial/awaiting_input等run终态，结算到本次合法结束时间，关闭对应attempt并清空run租约；消息终态自身不关闭run。cancel是用户控制入口，不要求worker token，允许取消queued或过期执行：可信审计结算到min(now,lease_until)，不伪造心跳，和partial/终态同事务；未启动queued不新增attempt。历史审计缺失或不一致时仍允许本人取消，但标记legacy_unknown，不补造计时；已有running审计仅标cancelled，无法确认的ended_at保持空。重复取消不重复结算，任何终态插入失败须全部回滚。SSE状态监视只读校验租约，不续租；C3再接独立心跳。

finish_run选择显式message_id或内部当前草稿后，均须验证本run、streaming及当前attempt。唯一跨attempt发布来源是已持久化compose.result:{steps}：生成操作attempt必须早于当前尝试，message_id/对应attempt草稿键/操作正文/保存正文/本次content完全一致，结果已明确completed或partial，不能只有未提交前缀；已发布消息一律不可重写。此路径保留完整结果提交后checkpoint故障时的原message_id，不调用模型或拼接正文；正式图仍逐次重新核对证据。partial表示先前生成操作已明确结束并提交的结果，区别于没有compose.result的半流草稿。历史用量未知导致claim保存run.failed时，已有running审计标failed/ended_at=null，保留原已知计数和时间；已明确expired的审计不重复结束或结算。

C1实际实现位于support/runtime.py与support/leases.py：锁仅指定run，再访问attempt；数据库时间在锁后读取。未知历史的失败先提交再向调用者抛RuntimeConflict，避免异常导致终态回滚；审计不一致则原样拒绝，无新attempt或计时。错误token包括空值和非ASCII字符串，不能触发底层比较类型错误。真实PG事务回滚测试核对草稿、审计、累计时间与事件全部恢复原值。

新增54项；领取组先25失败/3通过，最小领取实现后28通过；续租空契约取得11失败/1通过后实现；追加14项边界中非ASCII凭证先1失败/13通过，再修明确拒绝。相关187项、当时全量606项（92.43秒，3条既有Alembic提示）及Ruff通过。旧8处失联夹具改为明确的合成租约时间平移，实际进程退出和HTTP组合断言保留。证据见 [acceptance-B05-C1.json](../artifacts/support-agent/S5/acceptance-B05-C1.json)。C1自身没有自动心跳或全部写入校验，后续C2验收不能替代仍待做的C3。

C2现已将所有正式调用者显式绑定claim token：统一verify_live_lease供ORM与psycopg saver使用，读取run后按run→attempt加锁并取数据库时间；长流监视用无锁短查询核验，仍不续租。worker终态与用户cancel同步关闭审计/租约；未知历史claim失败也关闭已有running审计，不补结束时间。finish_run只接受当前活动草稿或严格匹配的已提交旧compose结果，已发布消息不再改写。

C3独立执行守卫覆盖execute的模型/检索/MCP等待及终态提交。默认lease_seconds=60、heartbeat_seconds=15、poll_seconds=0.2；心跳按事件循环单调时间调度，计费/到期仍使用锁后数据库时间。显式缩短的测试租约使用小于lease的有限正心跳间隔；bool、NaN、inf、0/负数或心跳>=lease拒绝，不改变产品默认值。进入engine前核验显式claim；期间按poll有界检查租约、外部取消信号及当前进程已加载的授权目录，到心跳时刻才调用renew，不插入业务心跳事件。

正式worker注入catalog_loader，每次读取settings()当前进程目录并校验接受时context_snapshot；不宣称配置文件自动热加载。失效/旧attempt返回EventConflict，不能发布旧终态；运行期间撤权使用authorization_revoked，首次入口既有环境检查保留ContextError类型/code。续租系统失败使用lease_heartbeat_unavailable，状态探测系统失败沿用stream_state_unavailable，均为固定安全提示。仍持有效租约时才可提交run.failed/partial，安全失败保存也在线程中执行并设置2秒局部超时，不能阻塞事件循环；持续不可用时保留最后已提交状态等待扫描。外部CancelledError原样传播，不伪装模型失败。

runtime的cancel_event只请求结束当前claim，必须用显式attempt/token的run.cancelled写入，不能走仅验owner的用户cancel控制入口；否则状态检查后接手的竞态可能取消新执行者。用户API取消仍按owner控制整个run，两者入口职责不同。终态发布事务失败必须保留原回滚状态，不在同次execute的异常处理里补写另一终态。

守卫的内部取消仅转换其自身发起的一次取消；同时发生用户外部取消时由外部取消优先。即使engine吞掉取消并返回，也要检查守卫失效原因，禁止发布成功。finally取消并await心跳；to_thread数据库调用使用shield并在退出前等待已发出的调用收敛，不丢下后台续租。心跳数据库查询与锁等待设2秒事务局部超时，不在远程等待持run锁；不能仅取消asyncio Future便声称线程已结束。

C3实现位于support/heartbeat.py、errors.py及runtime/worker连接：守卫覆盖实际engine执行和终态提交；安全失败保存在后台受限事务中，数据库持续不可用时保留原安全错误及最后已提交状态。两次外部取消仍等待已发出的线程调用收敛；终态提交回滚不另发失败终态。正式worker目录loader在等待期间读取当前进程配置，首次既有授权异常仍兼容。

新增35项：首23项先22业务红/1原正确；补8项清理/锁等待等先1业务红/7原正确；正式HTTP三项新增回归；最后取消信号和接手竞态先1业务红再改显式worker凭证写入。此前183项相关回归暴露2个既有兼容问题，均保留原断言修复。最终重点66项、全量723项（119.01秒，3条既有提示）及Ruff通过，见 [acceptance-B05-C3.json](../artifacts/support-agent/S5/acceptance-B05-C3.json)。B05-C确定性门禁完成；D累计预算/调用预占、E恢复API、F扫描/broker及真实模型/浏览器/人审仍待做。

C2新增82项，初63项中48业务失败/15原正确；后追加9项中4业务失败/5原正确；持久化非ASCII token追加2业务失败、真实锁等待时钟1项原正确；完整回归先暴露1项旧compose重放冲突，再追加7项中2合法重放失败/5拒绝分支原正确后修复。最终重点156项（22.10秒）、全量688项（106.73秒，3条既有提示）及Ruff通过，见 [acceptance-B05-C2.json](../artifacts/support-agent/S5/acceptance-B05-C2.json)。真实百炼、浏览器、独立心跳和预算阻断均未验；未部署演示库或本次源码。

#### 7.2.3 B05-D 预算执行（D1已验，D2/D3待做）

按D1累计时间、D2调用预占及审计结构、D3正式图/模型/MCP与崩溃组合逐项测试先行，不能仅用图内step计数关闭D。D1不增加迁移，复用已保存的first_started_at、active_ms、attempt审计及每run上限。有效活动用量为run.active_ms加当前running审计自heartbeat到min(now,lease_until)的未结算毫秒（向上取整）；审计已结束时不再次加算。墙钟为锁后数据库now-first_started_at，包含失联空档。

有效活动>=max_active_ms或墙钟>=max_wall_ms即耗尽，两者同时命中时优先active_budget_exceeded。所有上限沿用接受时快照，首次时间和既有事实不重置。时间边界和计时采用同一锁后数据库时间；测试显式注入共享时钟，不以业务updated_at推定时间。活动计量是保守租约墙钟量，不是CPU、供应商计费量或精确进程活动时长。

SupportRunRuntime.enforce_time_budget(claim)在短事务核验当前lease/owner/attempt/token/audit，未耗尽只检查、不计时/续租/插事件；耗尽则结算已知时间、关闭审计与租约、收敛草稿，再原子保存run.timed_out及安全code/gaps；事务提交后抛RunBudgetExceeded。renew同样在延长前检查，耗尽终态先提交再抛。claim在发新attempt前检查有效总量：活动租约耗尽关闭为timed_out，到期审计保持expired，不创建下一尝试；旧未知历史仍走legacy_usage_unknown，不假设消耗为0。

guard每轮检查和engine前检查时间，RunBudgetExceeded原样停止，不改写成存储故障或追加第二个失败终态。已失效的旧worker不能借预算入口写终态；由合法claim/后续扫描处理。终态插入失败须将草稿、计数、审计、租约和事件全部回滚，不能仅抛异常却丢失状态。D2/D3后续再在每个新远程调用前预占并复用此时间边界，避免等下一次心跳才发现调用预算已耗尽。

engine返回后、发布结果前再次核对累计时间，避免长段不让出事件循环的工作推迟守卫后绕过预算。时间保护以这些执行边界及有界poll检查生效，不声称操作系统层面的毫秒硬中断。

预算run.timed_out保存error=RunBudgetExceeded、固定message、code和gaps；snapshot及报告恢复该原因，预算错误保留code，旧run.failed的既有错误字段兼容。原文、引用和报告版本机制保持不变。

D1实现位于support/budgets.py、runtime/errors/heartbeat与snapshot/report适配。初20项18业务失败/2原正确，实现后20通过；阻塞工作返回后预算未检查的1项、刷新/报告丢超时原因的2项分别先红再修。相关210项、报告/快照37项及全量746项（114.76秒，3条既有提示）、Ruff通过，见 [acceptance-B05-D1.json](../artifacts/support-agent/S5/acceptance-B05-D1.json)。计时上限原子收尾已验，调用预占和次数保护尚未接入，不关闭D。

#### 7.2.4 B05-D2 调用账本与兼容契约（D2a/b已验，正式接入待D3）

D2a只增加结构，D2b再实现短事务预占，D3接正式调用边界。新迁移沿e6f7a8b9c0d1增加runs.call_budget_state（tracked/legacy_unknown）与support_call_reservations；不重用时间预算的budget_state。所有迁移前run的call_budget_state设legacy_unknown，其他列与原表数据原样保留，不补造调用、发送时间或结果；新run默认tracked。后续仅在锁内证明完整的初始queued状态、无执行/调用痕迹后才可转为tracked，已启动未知历史拒绝从0继续。

| 调用账本字段/约束 | 契约 |
|---|---|
| id、run_id、attempt | 独立记录ID；(run_id,attempt)复合外键指向真实执行审计，不能借其他run的attempt；不保存租约密钥 |
| invocation_key | run内唯一的单次调用身份，最长100；调用前生成并保留。相同身份只允许同attempt、category、operation_key和请求指纹的预占重试；不代表可以重复发送 |
| operation_key | 最长100的逻辑步骤身份，可对应多次未完成尝试；按run+operation_key索引，不设唯一，恢复结果仍由graph_operations证明 |
| request_fingerprint | 64位小写SHA256；由明确的模型/工具配置、作用域和请求生成，不保存原始凭据或完整提示 |
| category | decide/compose/retrieve/mcp；decide消耗decision_calls，retrieve和每次MCP网络尝试消耗tool_calls；协议握手/发现不冒充工具执行，重连后再次tools/call须重新预占 |
| status、reserved_at、finished_at | reserved表示“已占额，可能已发送”；succeeded/failed有不早于预占的完成时间。reserved没有完成时间。崩溃后不假装失败、不退还额度，不以此代替逻辑结果journal |
| compose次数 | 部分唯一索引限制每(run_id,attempt)至多一条compose；一次失败需结束本attempt，后续resume按剩余attempt与累计预算执行；已提交结果可直接重放 |

invocation_key/operation_key只接受内部ASCII标识（字母数字开头，后续字母数字、冒号、点、下划线或横线），拒绝空白和超长；category/status、指纹、时间关系、归属关系在ORM与迁移库有相同约束。远程调用始终在数据库事务提交之后，数据库锁不跨网络等待。

D2b服务契约：按run→attempt锁序、锁后数据库时间校验显式claim及时间预算，再核对调用历史与累计额度；同事务插预占并递增真实类别计数。相同预占身份返回已有记录时标记不是新许可；真正重试远程调用必须使用新身份。达到上限拒绝新增，保留已提交成果；调用前失败不退额，以保守额度换取崩溃窗口可追溯。完成记录须由当前有效claim更新，迟到/旧attempt不能改写；已保存成功逻辑结果重放不新预占。D2a不实现这些服务行为，不能由表/约束测试推断正式调用已受保护。

D2a实现为增量迁移7a9c2e4f6b81与SupportCallReservation。research_test中分别验证ORM表及真实e6旧链升级；旧数据逐列一致、历史调用未知，新记录默认tracked，复合外键、调用身份唯一、compose部分唯一和字段/时间约束通过。65项新增（55初次业务红、10新增回归），相关207项及全量811项、138.75秒、Ruff通过，4条相同类型既有Alembic提示（新增迁移测试多触发一次）。新迁移未应用演示库；未改正式worker/图/MCP，没有部署结构过渡版本，见 [acceptance-B05-D2a.json](../artifacts/support-agent/S5/acceptance-B05-D2a.json)。

retrieve的额度口径为一次检索服务调用；内部embedding/重排HTTP子请求另记供应商审计，不把20次工具额度宣称为20次总HTTP请求。D3需关闭decide/compose的隐藏自动重试或逐次预占，使12次决策和每attempt一次新compose不被SDK透明重试绕过；本次尚未修改供应商行为。

#### 7.2.5 B05-D2b 原子调用预占（服务已验，正式接入待D3）

support/calls.py中的SupportCallBudget使用已注入的SupportRunRuntime；reserve接收显式claim、category、operation_key、invocation_key、request_fingerprint，返回不可变CallPermit（id/fresh/status/reserved_at/finished_at）。只有事务成功提交且fresh=True才能发起一次新的远程调用；fresh=False只确认已有身份，不能再次发送。标识和指纹先做同数据库契约的严格验证；错误输入不写库。

短事务按run→attempt→调用记录锁序；锁后读取数据库时间，校验owner/token/attempt/live/audit及时间预算，再核对call_budget_state。时间耗尽复用D1原子timed_out，提交后抛RunBudgetExceeded。调用历史未知时按已知租约时间结算、收敛partial及run.failed（CallHistoryUnknown/legacy_call_usage_unknown），不把已知时间改为未知，提交后再抛；旧到期审计仍expired。claim也执行该未知历史保护；初始queued仅通过既有完整未启动证明且无调用记录才可转tracked。

相同invocation身份只在attempt、category、operation和指纹全部一致时返回原记录，计数/时间/事件不变；任何冲突拒绝。新预占与decision_calls或tool_calls递增同事务；compose由本attempt唯一记录限制，不占决策/工具额度。恰好最后一额可获得许可，后续新请求抛CallLimitExceeded（decision_budget_exceeded/tool_budget_exceeded/compose_budget_exceeded），无写入且不终止另一个已经获准的在途调用。D3由执行编排处理该拒绝并保存预算终态；时间耗尽仍即时关闭本run。已有记录在额度满后仍可查重，但时间/有效凭证不可绕过。

finish(claim,reservation_id,status)只接受succeeded/failed；同一当前attempt的reserved记录可写完成时间，重复同状态幂等，相反终态冲突。先复核租约/时间/历史，完成时间不能早于reserved_at；跨run或旧attempt记录拒绝，计数不退还，不能把reserved视作肯定未发送。两类接口的数据库等待默认使用2秒事务局部statement/lock_timeout，存储失败返回安全CallStorageUnavailable，不返回新许可。新预占/计数或完成写入失败须全部回滚。服务不执行网络请求，不持锁等待供应商。

D2b实现位于support/calls.py、errors.py与runtime.py。47项先在最小契约下取得业务红；预占实现后23失败/24通过，再实现finish；首次全量新用例1失败/46通过，原因为跨run测试的夹具复用同名活动会话，改独立会话，不计业务红。补13项边界后60通过，再补runtime不追加第二个失败终态1项回归；最终61项新增、相关183项、后端全量872项（143.18秒）及Ruff通过，4条相同既有Alembic提示保留，见 [acceptance-B05-D2b.json](../artifacts/support-agent/S5/acceptance-B05-D2b.json)。无新迁移或演示库部署；真实百炼/浏览器/人工未验。独立调用服务与claim保护已生效于源码，正式decide/compose/retrieve/MCP尚未使用该服务，D3继续待做。

D3的已确认缺口：providers.Bailian.generate当前max_retries=1；SupportEventStore.finish_run仍从图payload写回tool_calls，可能覆盖数据库预占累计量。下一切片先测试SDK一次失败不隐藏重发、终态保存不回退预占计数、MCP重连逐次预占，以及取消/存储失败/已提交结果重放，再改正式调用路径；本次未修改这些既有行为。

#### 7.2.6 B05-D3 正式发送边界（切片已验，完整恢复/质量仍待做）

runtime将同一个SupportCallBudget与claim绑定到正式引擎及ScopedDiagnosticTools；脱离runtime的持久化图也必须绑定数据库预算。只有不带存储的组件图可用局部计数，不作为产品回退。新的异步dispatch边界使用shield/drain等待数据库预占提交，再检查取消与当前claim；fresh=True才执行一次work，远程等待不持行锁。预占身份每次新发送生成，operation_key沿用decide:N、observation:N、compose.result:N；指纹含实际请求摘要及公开模型/检索配置，MCP含工具/参数/接受时作用域及连接地址，不包含凭据。

普通异常在仍有效的claim下记录failed后传播；成功记录succeeded后才交给逻辑journal；流式部分正文标记本次compose失败且保留正文；外部取消/失联留下reserved，不伪称远端已失败。预占/完成保存错误安全停止；runtime使用异步且有界的失败保存。接手后已提交逻辑结果跳过新发送，未知/未提交发送仍须新预占，不能用finished状态替代结果journal。

引擎初始预算取run接受时快照与调用方较小值，恢复输入不采用剩余额度（否则破坏同一图输入兼容）；数据库累积调用量始终在发送前决定是否放行。retrieve计一次工具，MCP由ScopedDiagnosticTools在每次连接成功后的client.call之前预占，握手/发现失败不收工具额度；连接尝试仍最多2次。图不得再为该MCP span重复预占。握手后再次核验当前作用域与claim；工具返回后完成调用审计，重试使用新身份。自定义组件工具的一次call按一次工具发送审计，不以返回的attempts补造多笔预占。

正式decide供应商max_retries设0，compose已为0；embedding/重排HTTP重试属于检索服务内部审计。finish_run在同一锁内将payload中的tool_calls替换为数据库事实，禁止回退或放大累计量；runtime返回的工具量也读取数据库。CallLimitExceeded由编排在工作收敛后校验实际额度并原子关闭timed_out/partial，RunBudgetExceeded继续表示终态已提交；错误终态失败全部回滚，不补发第二种失败终态。SDK、实际TCP/HTTP MCP、官方checkpoint重放和进程故障分别留证。

D3补充边界门禁：握手前后的作用域/数据库核验也属于安全存储边界，SQLAlchemy/IO异常统一为CallStorageUnavailable，不能把SQL、DSN或私有错误写入事件。测试在实现修复前复现该缺口；正常业务拒绝与预算异常仍保留原类型。运行中取消或进程在工具返回前退出，reserved保持未知发送，不伪造failed；新attempt重新发送必须用新身份并保留旧额度。调用完成审计写入失败不能将结果提前提交到逻辑journal。quota终态插入失败须回滚整个闭包，不能以另一个失败终态替代。

D3真实组合第三次已产生partial报告及4条引用，但退出日志出现SDK默认异步HTTP客户端在事件循环关闭后aclose的异常，不能算资源清理通过。generate须和stream_text一样显式管理HTTP客户端：使用调用方注入客户端时不主动关闭；自行创建时传给ChatOpenAI并在finally等待关闭，包括模型构造失败、响应解析失败及CancelledError。先用可执行生命周期测试取得实际失败，再实现，不修改真实失败记录。

D3真实证据修正：SupportEvidenceCatalog.build在每次_document验证之后，按source_version_id、artifact_id、chunk_id、start/end、quote/page的精确身份合并相同文档片段。D编号保持首次分配，observation_id更新为最近一次有效命中，以免上下文裁掉旧观察后丢掉仍可用的文档目录。无效重复仍报告核验缺口；不同范围保留；运行采样不合并。8条限制作用于不同文档证据，真实第9条仍有缺口。此修正只处理实际复验中重复命中引起的假超限，不把语义支持率标成已通过。

D3目录修正后的真实验收中，模型曾输出（D1）/（O1）而非方括号，严格引用校验正确标partial，验收日志保留。compose系统提示进一步明确ASCII方括号和句末示例；真实happy-path用例保留completed与已验证文档引用断言，引用解析规则不放宽。真实模型输出仍有随机失败，不能将单次成功当质量实验结论。

D3最终证据见 [acceptance-B05-D3.json](../artifacts/support-agent/S5/acceptance-B05-D3.json)。新增38项（17主链、8故障边界、6客户端生命周期、7目录边界）；27项有业务红，11项新增回归。全量910项（160.24秒）、Ruff通过，4条既有Alembic提示。首次全量缺凭据用例读.env产生1失败/888通过，保留503断言后隔离测试凭据。真实SDK默认客户端退出报错先6红再修；重复片段先2红/5回归再修，冻结轨迹的12次命中归并6条文档证据，不扩大8条不同文档上限。

实际模型四类适配已通；最终真实worker为completed，账本3次decide、1次retrieve、1次MCP、1次compose全部succeeded，实际tools/call恰好1次，报告5条引用，退出日志无未处理客户端异常。资料为明确自建手册、MCP为实际协议及脚本探针，不宣称真实生产故障质量、broker或浏览器通过。前序ConnectError、结构化失败、partial及退出异常原始证据均保留；这组调试验收不作为冻结实验成功率。无新增迁移、演示库/卷/部署或前端变更，下一E/F。

#### 7.2.7 B05-E1 显式retry事务（后端切片已验）

`POST /api/v2/runs/{id}/retry`只接受`{"client_request_id":"UUID"}`，拒绝额外字段。业务服务再次校验UUID并规范为小写带连字符格式。锁顺序：本人conversation → parent run → 同键已有retry/活动run检查；普通消息也先锁conversation，worker不反向获取conversation锁。先验证归属，再查会话内retry_request_id；fingerprint为规范化操作类型和parent_run_id的SHA256，同键不同parent冲突。成功重放返回原接受凭据，不再次投递或修改计数，即使子run已终态。非本人和不存在均not_found，状态/幂等/活动冲突分别使用稳定错误码。

新retry只接受TERMINAL集合的parent。读取其唯一用户消息（缺失、多条、跨会话、空白或超过8000字符均拒绝），复制原问题、context_snapshot/context_revision以及max_attempts/max_active_ms/max_wall_ms/max_decisions/max_tool_calls，重新用当前EnvironmentCatalog验证权限；不继承调用量、开始时间、租约、图指针、操作journal、助手消息或运行观察。不改变conversation.confirmed_context。生成独立的用户消息ID，避免与普通消息幂等键碰撞。新run的request_fingerprint与普通消息的空patch输入规范一致，retry_fingerprint单独标识retry操作。原run与报告不更新。

run、用户消息、`run.queued`（message_id、parent_run_id、client_request_id、context_revision）和SupportRunOutbox同一事务落库。默认2秒事务局部锁/语句超时；SQLAlchemy/IO失败对外安全503，不泄露SQL/DSN；提交前错误全部回滚。数据库已提交、成功响应丢失时保留完整接受记录，同一client_request_id重放返回已创建run，不重新生成。接口202返回conversation_id/run_id/parent_run_id/client_request_id及新用户消息和接受时条件；run生命周期通过snapshot查询。现有parent身份列与会话唯一约束足够，无新增迁移；若后续改变存储仍须先验真实旧链。E2的resume授权及已结束图策略另行先测，不用retry代替同run续跑。

E1实际56项先行用例、相关157项、全量966项（177.26秒）及Ruff通过，见 [E1验收](../artifacts/support-agent/S5/acceptance-B05-E1.json)。原run、消息、报告逐列保留，真实PG并发/2秒锁等待/提交不确定性已验；broker发送器为显式夹具，正式worker模型为脚本供应商。E2恢复授权与已结束图、F实际broker、浏览器及质量实验仍待验。

#### 7.2.8 B05-E2a 恢复授权数据（结构切片已验）

新增`support_resume_requests`，不修改既有运行列。id为独立主键；run_id/client_request_id唯一（UUID小写带连字符）；run_id/target_attempt唯一，防止不同键重复授予同一次执行。from_attempt必须正整数、target_attempt=from_attempt+1且不超过产品总上限2。request_fingerprint为64位小写hex，覆盖操作类型、run_id和expected_attempt。source_status仅failed/partial/timed_out；source_event_seq为原终态事件，queued_event_seq=source_event_seq+1。accepted_at为真实数据库接受时刻；不建立未来attempt，不写未来lease。

三条复合外键分别指向`support_run_attempts(run_id,attempt)`、`support_run_events(run_id,seq)`的原终态与恢复排队事件，不能借用其他run的审计或事件。外键不代表语义校验：E2b仍须锁conversation→run→旧attempt→请求/outbox，验证来源事件类型/attempt、关闭审计及累计预算、当前环境权限和图兼容/未完成状态；领取锁run→旧attempt→请求后重新核验，只有与当前queued末尾事件一致的未消费授权能递增attempt。原终态与授权事件须先flush，再保存请求，全部同事务提交。

请求记录保存原接受凭据，不复用为worker token。授权是否已消费由目标attempt审计及当前run/事件状态确定；排队取消保留请求，不能再次领取，幂等重放不重新排队。E2b必须处理提交不确定性、存储安全503、双击/并发/普通消息互斥、旧worker迟到及排队期间墙钟耗尽。图已结束时应明确要求retry；不能仅重放已结束partial结果后宣称恢复成功。缺失/错误图指针拒绝；未建立checkpoint的已知失败可按同run原输入开始。

增量迁移`8b2d4f6a9c03`沿`7a9c2e4f6b81`新增表，旧数据无回填。先在research_test事务临时schema从真实旧链升级，对照所有旧列、审计/调用/消息/事件/报告/outbox/图操作，验证恢复请求为空及完整迁移与ORM一致。真实旧链和ORM均覆盖唯一性、复合归属、次数/状态/指纹/UUID/序号及时间非空约束。无生产或演示库upgrade；E2a只建立授权结构，接口/领取/取消/图恢复属于E2b。

E2a实际新增69项，相关301项、最终全量1035项（177.37秒）及Ruff通过，5条提示均为既有Alembic path_separator同类弃用提示。61项先有缺授权结构的业务红，最小表后49项约束红/12项通过；增加复合外键/唯一性/边界和DB时间默认值后通过。补8项回归保护原审计/两类来源事件不可删除，并独立核对两个唯一约束。旧表逐列不变、授权表无历史回填、无未来attempt；仅research_test临时schema执行旧链升级，未应用演示库。见 [E2a验收](../artifacts/support-agent/S5/acceptance-B05-E2a.json)。结构不保证来源事件类型、审计关闭、预算或图可继续性，这些语义必须在E2b入口和领取时再验。

#### 7.2.9 B05-E2b 恢复接口与领取（后端切片已验）

`POST /api/v2/runs/{id}/resume`接受UUID client_request_id与严格整数expected_attempt（1–2），extra禁止。锁conversation→run→旧attempt→请求/outbox，2秒事务局部超时；归属先行，同键同指纹返回不可变接受凭据，同键换expected_attempt为409。仅failed/partial/timed_out且当前attempt匹配；无其他活动run。历史时间/调用均tracked，当前及此前attempt审计完整关闭、时间有序且用量相加与run一致，实际调用账本类别计数与run一致，末尾原终态事件类型/attempt匹配。授权与原终态、新排队事件同run，后者type=run.resume_requested、attempt仍为旧attempt，payload关联请求id和目标attempt；同事务更新queued、重置outbox待投递，不建立未来租约/审计。202返回请求id、run/conversation、规范请求键、from/target、接受seq/时间；实际状态通过snapshot读取。

保留原问题、条件revision、图输入、首启、累计时间/调用及预算上限。活动/墙钟耗尽或attempt不足拒绝；调用计数超过上限拒绝，恰好上限仍可完成无需该类新调用的后续步骤，任何新发送继续由原预占服务阻断。当前环境权限在接受及领取重新核验。checkpoint三指针必须同时为空或完整；为空但已有逻辑journal拒绝。完整指针须版本匹配、精确owner/run/旧attempt thread且真实官方checkpoint存在；用正式图只读state检查尚有待执行节点，已结束图返回checkpoint_complete提示retry，损坏/丢失/不兼容不能静默新跑。读取使用同一PG事务连接，不setup/DDLs或远程调用。

claim首次queued证明维持严格；恢复queued必须有与run末尾seq一致、请求指纹/原终态/事件payload匹配的持久授权和可信关闭审计，方可增attempt/新token/新审计，累计预算不重置；重复投递只领取一次。排队时墙钟耗尽先保存timed_out，不创建目标attempt；撤权先保存失败；无授权的手动改状态仍拒绝。用户取消恢复排队时不重写或重复结算旧审计，保留授权但不能再次领取。旧worker的事件/journal/checkpoint/工具发送仍受原fencing拒绝。错误/提交不确定性安全返回503，同键重放不追加事件或重新排队。

恢复排队/运行/完成的snapshot不携带旧attempt错误，当前失败保留自己的原因。原报告版本不可变；新版本只显示当前attempt正文或当前attempt明确重放的原完整消息，新attempt尚无草稿时为空，不套用旧partial，旧错误不进入新成功报告。服务、真实PG并发/事务及正式图/worker的脚本模型分别验收；真实broker/浏览器与实际模型恢复另留门禁。

E2b真实后端证据：新resumptions.py共用关闭用量、终态/审计、queued授权及官方图只读检查，recovery.resume与正式claim分别重验；图/权限检查之后重新读取DB时间，避免检查耗时穿透墙钟上限。实际损坏messages blob的解码异常安全转换为checkpoint_incompatible；原终态和关闭审计状态必须一致（已知expired审计例外）。取消queued恢复不重复结算旧时间；snapshot及新报告仅使用当前attempt错误，新attempt未生成正文时报告为空，旧报告版本不变，partial替代通过message.superseded关联且不修改旧partial正文/修订。

新增69项（58有效业务红/11回归）；先53红/2过（13.61秒），首绿55（16.58秒）；补边界3红及审计状态2红后，相关259（51.99秒），最终全量1104（200.47秒、5条同类既有Alembic提示）与Ruff通过。实际PG/官方checkpoint/正式worker为真实路径，供应商及合成进程丢失异常为夹具，不算真实模型或broker故障。没有新迁移、演示库升级/部署或前端改动。见 [E2b验收](../artifacts/support-agent/S5/acceptance-B05-E2b.json)。后续F扫描/真实broker、B06浏览器及B07质量交付仍待做。

#### 7.2.10 B05-F1 有界扫描与待投递修复（组件及入口已验）

新增SupportRecoveryScanner，复用SupportRunRuntime及既有预算/租约/恢复授权证明。Celery beat每15秒调用support_run_recover，默认batch_size=50（1–100）、stale_seconds=15（1–300，严格整数）。候选查询按run/outbox状态、lease_until、published_at和从first_started_at计算的墙钟/累计用量过滤，不以业务updated_at领取或延长租约。发布冷却只限制再次标记pending，不延后已知预算耗尽或未知执行依据的安全终态。候选查询先排除无需处理的pending/近期发布队列，避免有限batch被积压饿死。

一个批次事务：2秒statement/lock局部超时；run FOR UPDATE SKIP LOCKED → 当前attempt → outbox SKIP LOCKED，取锁后DB clock。已领取且尚有效的普通运行跳过；初始queued严格复用_virgin_queue，恢复queued核验持久授权与已关闭审计。对已过期running核验可信租约/时间/调用状态；可执行者只重置outbox.published_at=None或修复缺行，保留run、事件、租约、attempt和用量，真正接手留给worker。已有pending不动；outbox锁定与不存在须区分，不能误插冲突行。

时间超限复用原原子timed_out闭包；过期attempt用尽保留expired审计并保存failed/partial；调用历史未知但时间可信时复用原结算，时间/租约依据不可信时标legacy_unknown、只保存已知用量并关闭审计而不伪造ended_at。候选终态必须和草稿partial同事务。一个候选准备失败不会虚构成功；提交前的数据库/IO/时钟失败回滚整个批次并抛固定RecoveryScanUnavailable，不泄露SQL/DSN。数据库已提交但回应丢失时，后续扫描不重复重置或追加终态。扫描不调用模型、MCP、broker或claim，不为未执行任务生成worker token。

F1复用现有结构，无新增迁移；F2另验派发器和实际broker/worker进程窗口。测试中明确注入时钟和锁，不把合成到期当真实故障时长；实际broker超时诊断仅保存布尔与错误类型，不保存连接凭据。

F1补独立monitor模块，直接调用扫描服务而不import Celery发送器或启动worker；默认间隔15秒，间隔计入扫描耗时，合法间隔须有限且大于0。显式--once成功退出0，安全扫描错误只输出code并退出1；周期模式对RecoveryScanUnavailable输出固定失败事件后继续，未知程序错误不伪装成功。每轮数据库工作在线程执行并shield/drain，取消时等待已发事务结束再传播，不遗留线程或继续排新扫描。停止信号在相邻轮次前检查，on_result在事件循环线程执行；不把进程内定时器测试当实际独立进程可用性。独立服务的部署/重启和真实broker窗口在F2验收，Celery beat只是补扫路径。

F1实际55项新增，39有效业务红/16回归；原结构/迁移/运行器未改，新增scanning.py、monitor.py与worker补扫任务。候选估算当前审计到min(now,lease_until)的已知租约时间，保证pending outbox也能关闭活动预算耗尽；取锁后重读DB clock。空扫描也验证时钟，避免无效时钟假成功；预算终态不等待被锁outbox。相关292（54.04秒）、监控/扫描首53（12.06秒）、最终全量1159（209.29秒、5条同类既有Alembic提示）及Ruff通过。每例使用research_test专属schema，最终临时schema剩余0。独立CLI的单轮真实PG和周期/取消为确定性测试，尚未证明常驻进程/真实Redis故障可用性。见 [F1验收](../artifacts/support-agent/S5/acceptance-B05-F1.json)。配置broker PING曾TimeoutError，未猜测原因；F2使用隔离Redis/队列/worker另验。

#### 7.2.11 B05-F2a 正式publisher与发送器（组件与静态配置已验）

实现状态：下述publisher、worker有界发送器、recovery Compose及部署校验已验。新增26项，19有效业务红/7回归；相关220过，真实Kombu补测连接重试1业务红后加max_retries=0，目标25过，最终全量1185过/191.32秒及Ruff/Compose静态配置通过。之前14过192环境错误保留原日志，不计业务红；恢复后使用独立15434 research_test，未改演示库/网络/卷。实际Redis/进程、模型及部署仍各自待验，组件证据见 [F2a验收](../artifacts/support-agent/S5/acceptance-B05-F2a.json)。

新增SupportRunPublisher(sessions, send, batch_size=50)，pending outbox与run联查，SQL先过滤终态/健康活租约再limit，默认1–100条；只锁outbox FOR UPDATE SKIP LOCKED，不反向获取run锁，以免与resume/scan的run→outbox锁序死锁。锁后用新语句重新读run状态/租约和DB时间；读后仍可能发生取消/续租/领取，worker原有fencing为最终屏障。回调send(run_id,task_id)只在候选仍有效时调用，发布返回后再读DB时钟写published_at。同批任何提交前异常回滚全部标记；已发消息保留至少一次语义，重复task_id并不等于broker去重保证。

worker.support_run_dispatch委托publisher；发送器每次显式connection_for_write(connect_timeout=2)，Redis transport socket_connect_timeout/socket_timeout各2秒、retry_on_timeout=False；apply_async指定connection与retry=False，结束释放连接。事务statement/lock局部2秒，网络可能包含多个2秒操作，不宣称总耗时2秒。任何发送/存储异常包装固定PublicationUnavailable，可记录安全cause_type但不保存原错误文本或连接对象。服务返回本批实际发送数，healthy/terminal pending保留真实未发送标记。

连接获取与消息publish的重试分别约束：Producer.publish的retry=False不自动关闭Connection.default_channel的建立连接重试。锁定Kombu链路须在transport_options显式设置max_retries=0，快速可恢复连接错误只能建立一次且不退避；先用真实Kombu/注入建立连接失败及sleep计数取得业务红，不靠mock apply_async参数代替实际调用链验证。Redis实际断连仍归F2b。

部署配置增加recovery服务，命令python -m techresearch.support.monitor、依赖migrate完成，使用数据库环境且不依赖Redis。只更新配置/静态验收，F2b前不升级演示数据库或部署过渡镜像。F2b实际子进程/Redis验收单列，使用research_test专属schema与隔离队列，并保留接续、调用、事件及进程日志。

#### 7.2.12 B05-F2b 隔离验收拓扑与事实来源（真实组合已验）

F2a封存后新增tests/live专用worker/producer/beat夹具及显式--execute驱动。只允许research_test，连接options设search_path为本轮f2b_<uuid>,public，使ORM、官方saver和原生SQL都落入同一私有schema；建表/setup只作验收准备，不算迁移证明。独立Redis仅绑定loopback，唯一owner label与容器ID；执行队列和控制队列分开，control worker消费派发任务，beat只发布本轮support派发/恢复计划。独立monitor始终直接连接PG，不依赖Redis。

所有模型和向量只在tests/live注入，provider类/profile在各进程一致，挂起行为由夹具参数控制，避免改变已保存请求指纹；固定1024维测试向量须用明确fixture profile，真实资料导入/检索/证据校验与正式图/worker保持产品实现。generate真实读取图prompt的step/observations；等待时异步让出事件循环，不能阻止心跳。进程记录worker_ready/task_postrun、PID、task/run ID、安全结果及实际调用；父进程只终止自己持有Popen句柄的PID，Windows使用CREATE_NO_WINDOW。

先观察真实Redis队列、pending outbox和producer发送后marker，再kill producer；重投消息保留同一身份。健康重复消息检查not_claimed及无新调用。kill执行worker前保存DB时间、默认租约到期、观察/操作/checkpoint和调用账本；等待真实到期并检查旧记录没有被后续重写。正常恢复预期decide总3次（包含旧未知预占），retrieve总1次；max_decisions=2的对照运行在恢复后新增调用前被拦截。离线预算场景先保存非空草稿，再kill worker及停止本轮Redis；monitor在租约真实过期后≤下个15秒扫描周期保存终态。扫描不会在健康租约内抢占运行。

逐场景冻结事件、消息、报告、调用日志/账本、attempt、checkpoint、PID退出码、lease/DB时刻与队列元数据。先停止并wait本轮进程再清理本轮容器/schema，核对owner label和schema前缀；不动演示服务与资料。若业务断言失败，保留失败证据，先写对应回归并取得有效业务红再修产品；原本正确的实际链路记组合回归，不伪造红。

实际第二轮全部通过，上述链路使用正式worker/Celery/Redis/PG和真实资料算法，模型及1024维单位向量明确为测试适配。首轮发送/接续已过，离线阶段因Windows venv redirector的Popen PID不同而StopIteration，非产品失败；按本机CPython multiprocessing的base_executable与__PYVENV_LAUNCHER__模式启动，先实际探针验证同PID/venv，再增加硬性PID握手并重跑。第二轮旧events/messages/operations/checkpoint/writes/blobs/calls逐行保留；离线前终止control/beat，确认仅monitor写终态，累计closed=3及后续无重复。12自有PID、Redis和schema均已核对清理。普通后端1185绿未被当成此真实验收的替代；见 [F2b验收](../artifacts/support-agent/S5/acceptance-B05-F2b.json)。

### 7.3 模型增量输出与提交顺序

供应商适配器消费真实 delta，合并到最多 200ms 或 64 字符的小批；更新消息草稿和插入 message.delta 在同一短事务中完成，成功提交后 SSE 才能发送。最后小批必须 flush。请求 include_usage；没有返回用量标 unknown。参考[百炼流式输出](https://help.aliyun.com/zh/model-studio/stream)。

final compose 使用已验证可访问的证据目录，流式正文标记为生成中。生成后校验引用编号/原文位置；message.finalized 携带完整规范正文、引用和 revision，前端以最终正文替换草稿。校验失败时保留草稿记录并发布 partial 结果及缺口，不能把无效引用标成已核验。HTML/Markdown 渲染过滤危险内容。

数据库写入失败则停止推送未提交批次并终止本次流；模型流中断保留 partial。`SupportStreamingRuntime` 先在同一事务更新助手草稿并插入 `message.delta`，提交成功后 SSE 才能读取；独立运行器当前按不超过64个Unicode字符立即提交，不额外等待合并。仅在片段提交后增加最终正文；保存失败向上传播，不能在 partial 终态补写未提交内容。流结束时强制 flush，通过 `finish_run(message_id=...)` 在同一事务提交助手消息终态与运行终态，并再次验证助手消息属于本 run。恢复生成时创建新的 attempt/message，发 message.superseded 关联旧片段；B04-B已验证新attempt隔离草稿，完整心跳、累计预算和恢复API仍待B05，不能将不同模型尝试无界拼接为一次回答。已确认发布的最终结果不可被重放覆盖。

#### 7.3.1 B04-A 回答请求和供应商适配契约（独立前提切片已验）

新增独立纯文本消息序列化函数，与结构化 action 请求共用底层消息格式；compose 请求不带 action JSON schema。ContextBuilder 的回答入口复用现有必留输入、最近窗口、提取摘要、观察压缩与来源记录算法，使用纯文本消息计算完整请求 hash 和 12000 sizing 上限，审计元数据标记 phase=compose。decide 的既有序列化及边界保持原契约，不能只计算 prompt 而漏掉 system。

Bailian.stream_text 使用锁定 LangChain ChatOpenAI 的 astream，非思考、纯文本、不绑定 JSON response_format，设置 stream_usage 并限制输出4096 tokens。流式请求不自动重试，消费完 stop 正常结束标记才算完成；空流、length/content_filter、协议/连接异常变为安全 ProviderError，原始异常正文不外传。usage-only chunk 更新审计、不产生正文；若无用量保持 null（产品 unknown）。每次调用记录模型、首正文耗时、总耗时、用量与结果，失败和外部取消也保留审计并在拥有流的任务内关闭迭代器。自行创建的 HTTP client 在该次调用后关闭，注入的 client 由调用者管理。

此入口是 B04 的前提，尚不能证明正式图、SSE 或浏览器已消费真实模型增量。已用真实锁定 LangChain/OpenAI SDK 与受控 httpx 流验证 UTF-8 拆包、结束前首段及 usage-only；这是离线 HTTP 协议测试，没有调用真实百炼。固定真实本地 Qwen tokenizer 的4种 compose 请求最大11830 sizing tokens；合成计数器的恰好12000/超1另外验收。B04-B已补正式图持久化证据，真实百炼及浏览器门禁分别留待后续。

#### 7.3.2 B04-B 图、证据与流式恢复（已有切片证据）

正式图增加compose_stream和validate_evidence。finish.answer不进入compose输入；保留字段仅兼容既有动作输入。上下文构建器将evidence_catalog计入实际请求，并按最终保留的observation_id过滤目录；被裁掉的观察不能仅靠编号当证据。文档目录重新核对owner、source_version、chunk、解析artifact的SHA256及Unicode原文区间，运行目录保留环境和采样时间。程序只核对存在/位置/本次输入，不替代语义支持人审。

生产路径使用绑定run/attempt的回答sink；直接组件图可只消费事件，不宣称持久化或资料归属验收。每段最多64字符，先保存再可供SSE读取。compose请求hash、结果及evidence.checked使用逻辑操作日志；完整结果已提交而checkpoint尚未保存时重放复用原消息与正文。证据在每次验证节点实际重核；同一核验结果按内容hash幂等保存事件，不依赖运行器回调。未完成生成在新attempt建立独立助手消息，旧消息转partial，发布message.superseded；同attempt不能把已有非空草稿再次接长。引用合法性在生成后再次检查，message.finalized/partial与run终态由运行器同事务发布。

最终有效引用随message.finalized/partial保存，snapshot按消息终态事件恢复引用；报告优先采用最终核验引用。历史终态事件没有citations字段时才兼容旧retrieval.completed引用，明确空数组不能回退旧候选。Markdown/HTML保留D/O编号及运行采样时间。

图版本升级为support-graph-v2，增量沿用现有表，不修改旧记录。v1恢复必须明确checkpoint_incompatible，不能静默混用新节点；已终态的旧消息/报告仍可读。B05的长调用心跳、累计预算与完整恢复API，以及B06的替代消息浏览器展示仍各自留门禁。

#### 7.3.3 B04-C 等待期间的执行有效性检查（确定性HTTP已验）

SupportStreamingRuntime已在消费前及供应商无新片段时核对owner/run/attempt与活动状态，SupportEventStore.verify_active_attempt使用无行锁短查询。默认每200ms读取一次轻量状态；终态、旧attempt或状态检查失败时取消拥有供应商迭代器的消费任务，由该任务在finally中关闭上游连接。数据库查询不能长期持行锁；监视任务在消费退出时取消并等待清理。仅监视器触发的取消转为EventConflict或明确保存失败，外部CancelledError原样传播；不能在取消后提交partial/完成事件。B05另外实现完整执行心跳及累计预算，不把此监视器计为续租。

已验证的正式HTTP组合使用真实TCP产品API与本地供应商：SDK实际请求结构化decide与纯文本stream，真实MCP观察经正式worker进入下一决定，首片保存后断开SSE，再以Bearer及Last-Event-ID续读；取消/接手发生在上游挂起期间。所有测试仅research_test，不重建或故障注入演示基础设施。监视器的状态检查失败变为StreamStateUnavailable/stream_state_unavailable，固定安全提示，不发布底层数据库详情；同任务关闭连接，监视器取消并等待，无残留任务。该证据不覆盖broker派发、真实百炼、真实环境质量或完整恢复。

#### 7.3.4 B05-A 异常终态与草稿的原子提交（切片已验）

`cancel`、`append_event` 的 run.failed/run.cancelled/run.timed_out/run.partial，以及 `finish_run(status="partial", content=None)` 都必须在已锁定并验证 owner/attempt 的 run 事务中收敛草稿，再写运行终态。查询仅限本 run、assistant、streaming 的消息，锁顺序为 run → message；历史 partial/completed 与其他 run 的消息不变。

每个待收敛草稿保持已有 content，仅将 status 改为 partial、revision 加 1，并分配连续 seq 的 `message.partial`：payload 包含 message_id、已保存 text、revision、reason（目标运行状态）及显式 `citations: []`。未完成核验的草稿不能用 retrieval.completed 的候选引用兜底。随后分配并写入 run 终态事件；事务提交后 SSE 才可读到整段尾部。不得在收敛中调用模型、补正文或创建不存在的助手消息。

报告选择本 run 最新助手消息的正文，即使其为空；不能按“最新非空正文”回退到已被替代的旧 attempt。旧内容仍可在消息历史查看，不合并成新回答。没有助手消息时报告正文为空，沿用“没有已保存回答正文”的展示。

终态事件写入失败时，消息修订、消息事件、run 状态及 next_seq 一起回滚。cancel 对全部既有终态返回原状态，不重复写 partial；append_event 的过期 attempt/终态拒绝仍优先于任何草稿更改。并发取消、失败或迟到 delta 由同一 run 行锁串行，已提交的终态唯一。已有完整发布消息及核验引用不因后来的异常状态被降级。

先行测试取得17项异常终态业务红及1项空替代草稿报告业务红，再分别实现；29项新增用例与相关正式HTTP/SSE回归通过，全量487项、Ruff通过，见 [acceptance-B05-A.json](../artifacts/support-agent/S5/acceptance-B05-A.json)。这只是 B05-A 的保存语义，不实现独立 lease_token/until、累计活动时间、调用预占或自动恢复扫描；这些后续子项必须分别先验失败再实现。

#### 7.3.5 B06 工作台恢复协议与消息投影（组件及原生HTTP已验）

本节按当前后端实际字段定义接口适配，并落实PRD5.18。F2b通过后，按ROADMAP7.8先写测试、确认业务失败再实现；下述目标行为不能由已有组件测试推断为已完成。

A历史验收时点的连接组件通过先行用例及当时全量90项/构建：SupportRunStream在同一实例持有连续409额度，收到实际新seq后复位；stop阻断迟到fetch/read/恢复回调和同chunk后续帧并清理默认timer。客户端用LF/CRLF帧边界处理持续流，当前401清理失效token并回登录，404保留会话入口；带抖动退避符合7.4。旧消息身份/epoch/恢复控制未因A而验收；12项B纯投影核心尚未接线。见 [A组件验收](../artifacts/support-agent/S5/acceptance-B06-A.json)。

**恢复控制接口**

| 接口 | 请求体 | 当前后端202响应 |
|---|---|---|
| POST /api/v2/runs/{run_id}/retry | client_request_id：UUID | conversation_id、run_id（新run）、message、context_snapshot、context_revision、parent_run_id、client_request_id |
| POST /api/v2/runs/{run_id}/resume | client_request_id：UUID；expected_attempt：严格整数，当前范围1–2 | id（恢复授权ID）、run_id（原run）、conversation_id、client_request_id、from_attempt、target_attempt、accepted_seq、accepted_at |

两个请求体均禁止额外字段。retry的message是新建用户消息；retry针对终态，awaiting_input优先通过新消息补充，也允许用户明确重新尝试。resume候选状态为failed/partial/timed_out，服务端仍核验剩余attempt、时间、调用量、环境权限和实际checkpoint；completed/cancelled/awaiting_input不能resume。

resume响应证明授权已接受，不能据target_attempt把界面标为已经开始新attempt。后端领取时才递增attempt、产生新租约并写run.started。接受后核对同一会话snapshot，订阅使用至少覆盖accepted_seq的有效游标，排除恢复授权之前的旧终态。retry响应也可能为幂等重放，后续状态以snapshot和事件为准。

网络异常或503结果不确定时，保存按conversation_id、操作类型和run_id绑定的原UUID及完整请求体，显式重试复用；不得改变expected_attempt后沿用同键。409不自动重发POST，而是读取最新snapshot并显示服务端安全原因。当前恢复错误响应为code/detail，参数校验422也可能为FastAPI的detail列表，客户端不得假定存在message或retryable字段。同会话活动互斥最终由后端保证，前端另阻止双击与并发控制操作。

**快照与事件的实际字段**

snapshot.conversation包含id、title、confirmed_context、context_revision。

snapshot.messages每项包含id、conversation_id、run_id、role、content、client_message_id、status、revision、created_at，以及按消息终态事件恢复的citations。当前消息对象没有attempt字段。

snapshot.runs每项包含id、conversation_id、status、attempt、tool_calls、parent_run_id、context_snapshot、context_revision、last_seq、created_at、updated_at。当前attempt处于failed/timed_out且有对应终态错误时，另含error.type、error.message；timed_out可另含error.code。此响应不提供完整剩余预算或“保证可恢复”的能力声明。

SSE envelope使用run_id、attempt、seq、type、payload、created_at。message.delta的payload为message_id、text、revision；message.finalized/partial含message_id、完整text、revision，可含citations。明确空citations不能回退成旧候选引用，新message_id不能继承旧消息引用。

message.superseded的实际payload为`{"message_id":"旧消息ID","replacement_message_id":"新消息ID","revision":旧消息当前修订号}`。其中revision属于旧消息。旧partial消息的revision可能不变，替代关系须按事件seq独立幂等处理，不能因修订号相同而丢弃关系。SupportMessage当前初始revision为1；前端不从旧消息修订号推测替代消息修订号，也不假定首次delta为1。

消息投影按message_id维护正文、状态、revision及引用，新message_id建立独立消息；重复或低版本更新不覆盖较新状态。最终事件用完整text替换对应消息正文。替代关系保留旧内容，后续delta只进入replacement_message_id。run.started更新实际attempt，旧attempt事件不改写当前run状态或错误；消息终态与运行终态分开处理。

**逻辑订阅、epoch与409计数**

Bearer只放请求头，after_seq和Last-Event-ID携带相同已应用游标，按run_id+seq去重。连续409计数属于一次逻辑订阅，不能因snapshot恢复后重建物理请求而清零。第一次、第二次409各允许一次snapshot恢复，第三次停止并显示“会话状态无法同步，已停止自动重连，请刷新会话后重试”等固定安全提示。

恢复游标允许回退至服务端有效值，但必须是非负安全整数。无效游标、目标run缺失或恢复回调失败立即停止；snapshot已为终态时正常展示并停止订阅。实际应用目标run的新seq事件后计数归零，重复事件、心跳和仅connected状态不归零。

每次会话切换、显式刷新或新控制操作更新epoch；物理请求另有请求代号或订阅实例身份。409恢复保留该逻辑订阅的冲突额度。异步成功、失败、finally及onStatus/onEvent回调在修改界面前核对epoch与实例，不能通过当前streamRef停止其他订阅。stop后，即使先前reader.read或fetch随后返回，也不得继续发出事件或connected状态。

私有v2 API请求使用`fetch`的`cache: "no-store"`。仅用epoch忽略旧结果不能阻止浏览器HTTP缓存对相同URL的并发读取排队；原生Chromium探针中，默认模式在释放旧503前没有新响应，而no-store模式能先收到独立200。先加组件中的缓存等待回归，再修改请求，最终通过真实HTTP门闩验证新A正文在旧A释放前可见。

**快照一致读与报告**

snapshot的messages、runs和消息引用查询共享同一PG读视图。B06-C1先用独立writer在messages/run查询之间真实提交，复现漏delta及较新引用混入旧正文两项业务红，再于snapshot首次查询前设置连接的REPEATABLE READ；Session关闭结束本次读事务，未加业务行锁。5项用例、相关248项及全量1190项通过；另验证writer可在reader暂停期间提交、owner隔离及后续请求得到新视图。没有强制复用同一物理backend的用例，不扩大该项结论；C前端epoch/错误归属另见本节最新BCD验收。见 [C1验收](../artifacts/support-agent/S5/acceptance-B06-C1.json)。

报告operation_key采用包含run_id与实际attempt的稳定格式，例如`workbench:{run_id}:attempt:{attempt}:report`。同attempt的MD/HTML下载复用一份报告，两次attempt使用不同键，保留历史版本。timed_out可调用现有终态报告接口导出保存正文；没有正文时按后端报告说明展示，不补造答案。


B06-BCD最新实现：工作台同步snapshotRef累积同批事件，由纯projector返回accepted/terminal；副作用在React状态updater之外，仅当前epoch和捕获的订阅实例可停止。新控制请求仅含协议字段，未知结果保留绑定会话/原run/操作的UUID和完整body；202后读取新快照，resume游标不小于accepted_seq，只有run.started更新实际attempt。报告键为workbench:{run_id}:attempt:{attempt}:report，私有v2请求no-store。前端119项、构建及原生HTTP三段已验；后端1190为C1基线，本轮未修改Python产品或重跑后端。见 [BCD验收](../artifacts/support-agent/S5/acceptance-B06-BCD.json)。

B07当前实验入口尚不能作为本产品正式评测：需用SupportSourceVersion/artifact/chunk的实际归属、不可变hash及原文位置形成资料快照；成功分支必须调用当前SupportRetrievalService和SupportReActEngine，不能复用旧Library/ResearchGraph。固定流程与ReAct的诊断比较和三种检索方案分别记录；完整配置冻结、真实gold绑定和人工语义核对仍待实现/执行，不能只检查任意传入字典相等。


B07-A接口：新增只读SupportReviewService(sessions,data_root)，capture_snapshot(owner_id,version_ids)要求非空、无重复且完整可访问的显式ID，允许同owner未删除的历史版本，不回退current。validate_snapshot重新核验DB和文件；build_review_packet(owner_id,snapshot,cases,gold_bindings)返回未审核JSON对象，模块级write_review_packet(packet,output_dir)仅创建新工作包目录。返回schema分别为support-corpus-snapshot-v1与support-review-packet-v1；排序内容的稳定fingerprint不含captured_at。DB清单同一REPEATABLE READ视图，原始/parsed实际字节和body/chunk Unicode区间单独验证；相对路径必须留在指定data_root。keyword_ready允许评审且retrieval_ready=false，不伪装向量就绪。gold绑定含source_id/source_version_id/artifact_id/chunk_id/start/end/quote/page/provenance，严格整数排除bool，需与所选快照和expected_chunk_ids一致。reference_sources本片要求选中资料的实际source_id，未解析别名拒绝，不模糊匹配。

B07-A1题干重复键使用Unicode NFKC、casefold及Unicode空白规范化，不去标点/数字、不声称语义去重；family仍独立核验跨集。B07-A3薄CLI为support-review，要求--username、可重复--version-id、--data-root、--dataset、--output，可选--bindings JSON；先读入数据再capture/build/write，无模型/MCP调用，无新表或迁移。输出snapshot.json、cases.jsonl、review.md及完整性manifest。同父临时目录暂存完整文件，再独占创建最终目录；三份数据文件移入后最后原子提交manifest，完整manifest才代表成功。失败清理自己创建的目标与临时文件，不修改既有目标。

题集中的required_points、reference_sources和expected_chunk_ids每项必须为非空字符串，列表内不得重复，避免必答点或gold重复计权；前两项必须非空，草稿或不可回答题允许expected_chunk_ids为空。此处只验证结构，不能把合法字段当作人工核对完成。


B07-A阶段的历史盘点（2026-11-24，后续L1/L2已修复）：当时supportlab_worker.py仅Event等待，supportlab_app.LabState按scenario返回服务/队列/worker/数据库/下游字典。它可用于MCP协议和受控状态演练，不能作为真实Celery任务消费、任务完成或结果落库的质量证据。保持原PRD4.1目标不缩减：正式F00–F04评测前必须实现真实HTTP提交→隔离Redis→真实Celery worker→隔离PostgreSQL结果及可控下游，并从实际连接/执行/持久化状态采样；故障setup/verify/reset不能只读场景标记自证。


B07-A1–A3组件实际记录（2026-11-24）：先写数据完整性、真实PG/资料文件评审和CLI用例，再分段取得有效失败、实现与回归。当前新增118项：A1题集47、A2快照与评审62、A3命令9；相关130项通过/9.21秒，含旧retry的相关186项通过/21.34秒；最终后端全量1308项通过/216.97秒及Ruff通过，保留5条既有Alembic提示。第一次全量1307过/1失败是旧共享outbox测试把全局发送数当本例数；明确加入另一用户任务复现2≠1后按run/outbox核对，本例与另一任务各一次、再次调度不重复，生产派发器未改。见 [评审组件验收](../artifacts/support-agent/S6/acceptance-B07-A1-A3.json)。本轮未调用真实模型、网络来源或启动新服务，没有新迁移、演示库升级或部署；前端119为B06时点，不用本轮结果代替。

新未审核候选位于data/support-agent/evaluation/candidates-v2.jsonl：60种不同题干、dev/holdout各30，F00–F04原因家族不跨集合，全部human_reviewed=false、无gold、观察包required。旧candidates.jsonl字节未覆盖。support-review可从明确且可访问的Support版本导出snapshot.json、cases.jsonl、review.md和最后提交的manifest；校验真实文件hash、中文/emoji原文位置、gold归属及内嵌/外部绑定一致性，不自动签署。导出的路径正确不等于语义支持或正式gold。

当前仍缺可交真人核对的完整实料：15篇官方资料未全部导入当前Support表，候选来源别名尚需明确绑定，五份runbook和能力政策需依真实系统补齐；supportlab的实际Celery任务链路及API/MCP跨进程采样尚未实现。A1–A3组件通过不能关闭整个B07-A或B07。下一先按manifest导入当前资料/输出别名映射，再补真实supportlab与观察包，之后准备60题人审、改当前实验成功分支和完整freeze；不将runbook文字或模拟状态当运行证据。

#### 7.3.6 B07-A4 公开资料进入当前产品

新增 support/corpus_import.py：validate_corpus_manifest(manifest) 在网络/写库前检查整个清单；SupportCorpusImporter(sessions,data_root,web,*,counter=None).import_manifest(owner_id,manifest) 为 async，逐来源用已有 WebTools.fetch 获取并交给当前 IngestionService。记录schema为 support-corpus-import-v1，含owner_id、manifest_fingerprint、fetched_at、status、sources、fingerprint。sources每项含alias/url/component/declared_version/attribution/status/fetched_at；成功项另含source_id/source_version_id/job_id/parsed_artifact_id/raw_hash/content_hash/index_status，失败项含固定安全error_code/message。整体 status 由所有 requested 来源决定。幂等键包含alias、URL、媒体类型与raw hash；ready重用不再run，failed/cancelled走retry。网络和解析错误不输出底层异常/DSN。模块级write_import_record(record,path)同父暂存后以无覆盖方式发布，指纹用于完整性而非身份认证。

新增 support/candidate_binding.py：SupportCandidateBindingService(sessions,data_root).build_packet(owner_id,import_record,cases,*,category=None)。验证导入记录指纹及字段，拒绝重复alias、越权、缺失或不一致版本，不相信手填UUID；通过SupportReviewService核验实际文件、source URI及版本hash。只收集选中题所需的明确成功来源，失败的未选来源可保留在导入记录。未提供category时不可静默过滤。将reference_sources显式替换成实际source_id，并在每题保留reference_aliases与source_bindings；gold仍交给现有review验证。packet增加selection（category/input_case_ids/selected_case_ids/excluded_case_ids）与import_fingerprint，并重新计算完整指纹。复用write_review_packet；selection及别名映射同时写入评审manifest和review.md，避免导出时丢失范围。

validate_import_record为CLI提供纯结构前检。boundary是选择入口的分组名称，保留原题category=unanswerable或conflict。同版本的不同别名可显式绑定同source，reference_sources按首次出现去重；同一source在所选题中对应不同version时拒绝歧义。导出器重新验证选择题号是完整、不重叠、有序分区，选中ID与导出cases一致，别名列表与source/version/parsed artifact及reference_sources一致；重新计算hash也不能绕过这些关系。

导入复用URI前读取同owner的既有title并保留，避免IngestionService创建新幂等任务时更新来源标题而使旧评审快照失效。声明信息只写本次record。A4使用真实WebTools、固定Qwen tokenizer和research_test私有schema，15篇原始字节共1708872，2篇与历史清单hash不同；差异记录而非覆盖旧manifest。跨进程CLI完成24题/11版本导出及60题缺材料拒绝。无向量、真实模型或人审结论。

CLI：support-import-corpus --username --manifest --data-root --output；support-bind-candidates --username --import-record --dataset --data-root --output [--category doc_qa|diagnosis|boundary]。文件结构先验，再构建数据库服务，不调用旧Library、ResearchGraph或Bailian。partial/failed导入仍写记录但返回非零，绑定不接模型。新增仅 redis.readthedocs.io 到默认官方域名白名单，不泛化为全部readthedocs.io；真实网络、离线适配器和PG测试分别记录。

### 7.4 SSE 与快照一致性

每条事件 envelope 含 run_id、attempt、seq、type、created_at、payload。seq 在锁住对应 run 行的事务内递增，按提交顺序分配；不能用并发全局序列的最大值直接推断所有较小 ID 已提交。

事件类型至少覆盖 run.queued/started/state_changed、tool.started/completed/failed、message.delta/finalized/partial/superseded、run.awaiting_input/completed/partial/failed/cancelled/timed_out。心跳 15 秒，不带业务 seq；服务端每 500ms 检查已提交事件，本轮结束仍先排空已有事件再关闭连接。awaiting_input 结束当前执行，等待用户通过新消息创建下一轮，不占用活动 run 名额。

`message.finalized`/`message.partial` 只结束一条消息，不能当作运行终态。客户端继续消费到 `run.completed/partial/failed/cancelled/timed_out`，或表示本轮已结束的 `run.awaiting_input` 后再停止；若消息结束与运行结束事件之间断线，从最后已应用游标继续。服务端每次读取的事件批次、运行状态与末尾游标必须一致，确认本轮已提交事件全部发送后关闭连接；不能先查事件、再单独查到较新的结束状态而漏发中间提交。B01-A 已为 awaiting_input 补上持久化、SSE 排空与工作台停止订阅的独立验收，真实模型追问及通用重连错误边界仍另外验收。

GET会话snapshot从同一REPEATABLE READ事务视图返回消息、运行状态及各run的last_seq；B06-C1真实PG交错提交用例及回归已验证。客户端先渲染快照，再从对应游标订阅；SSE使用id=seq，Last-Event-ID和after_seq同时出现时取较大合法值。客户端按run_id+seq去重，按attempt/message revision应用。游标超过服务器已提交末尾返回409，按7.3.5的有界策略恢复snapshot。

fetch stream 携带 Bearer；支持跨网络分片、UTF-8拆包、多行data，以及LF/CRLF空行分帧。CR/LF分落两次read时仍须保持帧边界，不等连接关闭才交付；先用有限的真实ReadableStream用例确认边界。网络错误按1/2/4/8/15秒基础间隔加抖动退避（实际等待取基础值的0.8–1.2倍且不超过15秒），实际应用新业务事件后重置基础间隔；stop须撤销默认等待定时器，401停止后清理当前失效凭据并通过既有session-expired通道回到登录入口；404保留登录状态，404/409不无限重试。任何旧epoch/旧订阅失败不能清理新的登录状态。事件首版不自动过期，保留到用户清理功能另行设计。已提交存储是恢复边界，磁盘故障需备份方案。

## 8. API 与接口契约

新公开接口使用 /api/v2；现有 v1 研究接口暂保留兼容，不供新工作台调用。下表是目标契约，其中资料导入、会话 snapshot、消息、取消、SSE 和报告版本下载已有切片实现；部分真实浏览器链路已有证据，完整来源、真实模型及恢复闭环仍按 ROADMAP 单独验收。认证均为 Bearer，列表分页默认 20、最大 100。

| 方法 / 路径（相对 /api/v2） | 行为 |
|---|---|
| GET /health、/configuration | 就绪与功能配置布尔状态，不回显密钥 |
| POST /sample-pack/import | 导入 manifest 指定示例包，返回 ingestion job 列表，重复导入幂等 |
| POST /sources、/sources/upload | URL/文件异步导入，返回 202 job/source ID |
| GET /ingestions/{id}；POST /ingestions/{id}/retry、/cancel | 阶段、错误页与重试/取消 |
| GET /sources、/sources/{id}/versions | 资料及版本列表，返回 current 标记和 artifact 元数据 |
| GET /sources/{id}/artifacts/{artifact_id}；GET /chunks/{id} | 结构预览、分块、引用范围与 provenance |
| GET /sources/{id}/versions/{version_id}/original | 受认证的原文件/PDF，支持浏览器预览所需 range |
| POST /sources/{id}/reindex；DELETE /sources/{id} | 指定 profile 重建，软删除排除新检索 |
| POST /search | query、scheme、组件/版本/source 过滤；返回排序、引用定位和 profile；工作台当前默认调用 keyword |
| GET /environments | 本人可诊断的登记环境及组件版本 |
| POST /conversations；GET /conversations | 创建/列表；创建只接受标题，初始条件为空，首次消息再确认环境 |
| GET /conversations/{id}/snapshot | 消息、confirmed_context/context_revision、各run条件快照及游标；一致读目标待B06-C验收 |
| POST /conversations/{id}/messages | content、client_message_id、可选 context_patch/expected_context_revision；原子语义见第 5.1–5.2 节，返回 202 message/run 及接受时条件版本 |
| GET /runs/{id}；GET /runs/{id}/events | 状态预算；SSE 续传 |
| POST /runs/{id}/cancel、/resume、/retry | 幂等取消；未完成执行恢复；新 run 重试并关联原 run |
| GET /observations/{id}；GET /runs/{id}/reports | 已保存运行证据与报告版本 |
| POST /runs/{id}/reports；GET /runs/{id}/reports/{version} | 从已提交终态运行生成不可变报告；operation_key 幂等 |
| GET /runs/{id}/reports/{version}/download?format=md\|html | 带引用与观察日期的安全导出 |

认证接口沿用现有实现并通过客户端适配统一使用；新增对象全部按用户过滤。错误：401 未登录、404 不存在/非本人、409 活动运行/版本/游标冲突、413 文件超限、422 输入错误、429 配额、503 模型/MCP/解析资源未配置。错误带可操作 code、message、retryable，不输出密钥或内部堆栈。

消息正文最多 8000 字符，client_message_id 为客户端 UUID；工具窗口及大小限制见第6节。预算、工具白名单不接受客户端或模型增大。上传与抓取先限制原始大小；URL 仅公开 HTTP(S) 白名单、逐跳 DNS/IP 校验，禁止私网与回环。演示私网通过登记 MCP 专用通道访问，不扩大 URL 抓取权限。

条件变更请求示例（MessageInput、保存及正式 worker 传递已有 TC-S4-07/10 先行测试；B9 工作台确认入口及隔离浏览器已验）：

```json
{
  "content": "检查这个环境的 worker 为什么不处理任务",
  "client_message_id": "af82c419-2802-4cea-b0b5-fd72edbe260b",
  "expected_context_revision": 0,
  "context_patch": {
    "environment_id": "my-supportlab",
    "service_id": "worker"
  }
}
```

示例 ID 仅表示用户已授权登记对象，不会据此创建环境。后续仅清除时间窗使用 `context_patch: {"time_range": null}` 并携带最新 expected_context_revision。正文和条件必须同时接受或同时失败，接口不能静默忽略 context_patch 后返回成功。确认条件迁移 c4d5e6f7a8b9 与图恢复迁移 d5e6f7a8b9c0 已在 research_test 临时事务中从真实旧结构/数据升级验证；完整迁移链与当前 ORM 对比无差异。演示库未执行这两次迁移或部署。

resume 仅接受 failed、partial、timed_out 且仍有剩余预算的运行，拒绝 completed、cancelled 和正在执行的状态；不重置累计预算。awaiting_input 通过下一条用户消息继续。retry 接受终态运行，创建关联的新 run；要求 client_request_id 去重，双击不能产生两个新运行。cancel 对已取消运行幂等，对其他终态返回原状态，不修改已发布结果。

### 8.1 L6b 决策进展边界

决策system明确retrieve用于静态知识，call_tool用于实时状态；确认条件与历史仅提供作用域及指代，当前观察足以回答当前问题即可finish，同时保留因果缺口。程序在validate_action内检查当前run已持久化的retrieval观察，对完全相同query（只去首尾空白）拒绝重复执行，设置repeated_retrieval stop_reason及安全缺口，经原finalize/runtime保存partial。该规则不匹配相似句、不限制不同query或实时工具、不跨run缓存；不改写模型action、不产生虚构回答，不增大次数或时间预算。上下文hash、checkpoint和调用账继续记录实际行为。

### 8.2 结构化校验边界

供应商新增StructuredResponseError作为ProviderError子类，diagnostics为独立副本，只含固定category及最多8条去重的type/path；path只保留schema声明的顶层字段，其余归固定根标记，arguments任意子键和extra字段名不进入记录。未知自定义错误类型归validation_error。不保留原Pydantic异常链；原成功parse契约不变。generate一条审计覆盖一次实际请求并保留usage，公开finish_reason仅允许已知枚举；JSON/schema失败不在供应商层隐藏重试。

纠错由正式图按新决策步骤编排，安全诊断及调用结果与逻辑操作journal关联，再进入下一次checkpoint。失败和成功调用均消耗既有决策预占，最多一次纠错机会属于run，不因worker接手重置。完整纠错请求仍由ContextBuilder统一计数和hash，不直接拼接超预算提示。取消、租约失效、数据库错误及工具授权错误沿原路径停止。

### 8.3 多轮意图的指令边界

SYSTEM明确question优先于历史消息中的待办目标；confirmed_context与最近相关消息只用于解析作用域和指代。已取得服务/队列当前观察的状态复查可进入finish，在正文保留因果证据缺口与后续建议，不自动升级为整条业务链路诊断。模型仍自主选择合法动作，不由程序看到两个工具结果就伪造finish；真正指代或作用域不明时继续clarify。该行为用实际三轮门禁验证，脚本provider只能证明数据传递与状态转换。

## 9. 测试、观测与迁移

L5d5结果包边界（进行中，对应PRD5.38、R16/TC-S6-02/03）：`support/experiment_results.py`提供纯结果校验和独占目录发布。绑定指纹前复用完整v2校验，case×scheme矩阵与声明题集精确匹配；失败不被丢弃，unknown用量不补造。manifest只记录result.json的SHA256/byte_size，自身不递归hash；同卷staging写入、fsync、os.link无覆盖，manifest最后提交。正常答案/引用的技术字段名与审计错误分别处理；本模块不认证真人审核或引用语义，正式调用接线与当前源码配置重采仍待验。

接线契约：CLI选定已通过原审核门禁的case后记录UTC开始时间，runner返回完整case×scheme行，再记录结束时间；构建结果时绑定完整actual与selected cases，调用writer时再次传相同expected值。runner补固定安全errors列表，异常不输出任意`str(exc)`。`human_reviewed`仅描述题目已有审核声明，答案的`human_quality`保留null；本次产物`formal_quality_evaluation=false`，不将机械执行通过等同语义质量通过。结果validator同时核对split/时区/顺序、gold对应的排名指标、call字段及总usage一致性；未提供gold的独立inspect只验结构，不猜gold。writer只清理本次仍拥有的文件，清理异常不遮蔽发布主异常。实际收费/数据库验收仍与离线CLI组件测试分列。

结果发布以manifest的独占link为提交界限：提交前失败清理本次拥有的发布和暂存文件，保留主异常；提交后只尽力清理暂存，不能回滚已完成目录。CLI正式检索仅支持scheme=all、ablation=none；旧参数选项若仍出现在兼容parser中，执行时也必须先于审核输入和Settings明确拒绝。

L6a验收前置（计划实现，对应PRD5.39、R08/R12/R14及TC-S3-01/02/06）：`tests/live/support_diagnosis_corpus.py`只提供显式验收用的资料复制，不增加产品API。连接固定测试库和端口，schema标识经白名单验证并完整引用；新目标为`b07l6a_<32hex>`，禁止public/源schema和已存在schema。一个RR写事务内先对源用户/版本/实际文件及索引核验，再建目标26张业务表、复制不可登录的最小用户声明及四资料表。明确列名INSERT SELECT原样保存embedding/terms，不通过Python重新计算向量。源/目标快照用各自schema的独立Session读取，保持同一事务视图，不能把跨schema查询混到public。

新文件根与源根互不包含，拒绝link/junction、越界或hash不符；目标文件独占写入、fsync并跟踪身份。artifact.path改为新根下相同相对路径，其他资料字段保留；目标corpus/index必须与源同。提交前失败回滚并尽力清理拥有文件，不覆盖未知文件或主异常；进入commit后若返回不确定，不能据异常就删除可能已提交的资料。官方PostgresSaver后续仅在新schema显式setup，不借public已有表跳过初始化。Lab账户helper另行验证规范UUID及六资源注册参数，旧Lab驱动与断言保持原样。

默认测试进程隔离外部凭据与settings缓存，缺模型前提在用例中显式构造；不从用户部署.env发起隐式真实模型请求。真实百炼验收使用显式执行入口与独立记录，不能混入默认pytest结果。



所有功能执行 ROADMAP 的先红后绿流程。离线 fake/模拟网络用于确定性错误分支；PG/Redis/MCP/Docling 集成、真实模型和浏览器各自记录。Fake 不作为产品运行模式。

记录 run/attempt/step/trace ID、组件及模型版本、解析配置、检索参数、首供应商 token/首持久化可见片段/总耗时、用量、错误与重试。日志/文档均视为不可信数据，不允许改变工具权限。HTML 导出转义，用户、环境、事件和来源访问均验归属。

迁移采用新增表/字段与数据适配。先保存现有数据库备份并验证可读取，再执行迁移；禁止清卷或 drop 旧研究表。当前源码默认入口已切到 v2 工作台，部分浏览器链路已验，完整交付门禁仍待完成；演示容器尚未应用本次迁移。旧 v1 入口保留用于回滚和兼容。旧研究记录只留历史，新规格状态与评测目录独立。回滚可恢复旧 Web 镜像和路由，新增表保留，避免回滚时删除新用户资料。

部署继续 Docker Compose；S0 仅文档，S1 才锁定新增依赖与镜像版本，按实际锁文件/API 适配。公开部署、企业连接器、自动修复和高可用集群均不在本地首版验收内。

### 8.4 历史引用编码与观察保留优先级

ContextBuilder在原文提取之后，将历史副本中的ASCII D/O方括号引用编码为历史标签，并记录citation_scope；摘要start/end仍指向持久化原消息区间，编码字段说明展示文本经过引用标签替换。当前question、observations、evidence_catalog不变。decision与compose均遵守只有本轮目录授予有效引用的边界。

按输入观察的持久化顺序确定每个tool_name最后一条，两个预算循环共用淘汰函数：retrieval、同工具旧记录、各工具最新记录，类内最早优先；保留顺序不重排。完整请求计数含被省略观察的固定缺口说明，确保最终输入仍在12000内。保留不是无条件保证：必要输入过大仍拒绝，工具事实放不下时显式报告省略。

### 8.5 五场景验收驱动边界

tests/live专用驱动复用已有身份绑定Lab及真实三轮的前后资料/索引保全核验。故障方法复用已封存的真实业务断言，不改产品工具为故障oracle。driver只在主机控制已登记资源；Agent仍仅六个只读MCP工具。各run维持12次决策/20次工具和300秒，不因失败扩大预算。根因语义审核单列，机械目录合法性不充当支持率。

8.4历史时点实现修订：support-context-v4按(tool_name,environment_id,排序规范化arguments)区分采样；压缩保留arguments。淘汰次序为同作用域旧工具、旧检索、最后检索、最新工具，类内最早优先。历史摘要excerpt_encoding=historical-citations-v2，范围仍指向原消息；提示仅显示历史资料/采样标签而不显示旧编号。evidence_policy列出当前allowed_ids与document_citations_allowed；最终引用校验保持严格。

### 8.6 检索观察压缩

大retrieval不再从整个hits JSON中取单段。以每个hit的text（缺失才取citation.quote）构造hit_excerpts，记录path/start/end/excerpt；范围针对同一保存观察内原始Unicode字符串。按预算从最多8条分配摘录，独立核对完整序列化后不超过1000；header和引用原件不伪造，完整消息仍12000。

### 8.7 重复动作反馈

图checkpoint保存action_feedback及repeat_feedback_used；validate_action先查原持久化检索，首次重复提交decision.rejected和状态后回decide。反馈引用必须匹配原观察ID/query且failed_step早于当前step；prompt只传固定白名单。journal按step幂等保存拒绝事件，模型调用仍用普通decide预占；不同query/实时工具继续合法。新版graph-v4拒绝旧活动v3 checkpoint，不改旧消息/报告。

8.7补充：SYSTEM开头明确动作选择器与最终正文两个阶段；AgentAction.answer的schema描述同步该职责。单元测试只能证明图不把决策摘要当正文，模型能否遵守仍由真实调用验证。

8.6补充：大观察可在1000以内进一步缩小最新retrieval至750/500/256估算tokens，只有仍含原文摘录才保留；预算不够则照常记录省略ID与缺口。作用域比较忽略日志limit并规范时区等价since/until。compose的预选仅为本地预算计算，不发模型、不发context.built；只对最终真实请求记审计。目录从预选保留的原观察建，最终再按实际保留观察过滤，旧检索不能先占满8条目录。

8.7补充：execute捕获本地mcp_scope_mismatch后持久化kind=action_error（非tool）和decision.rejected，生成绑定该观察/step/tool的action_feedback；目录忽略action_error。与重复query共享repeat_feedback_used现有状态，不扩预算。恢复命中已提交action_error journal时同步恢复反馈/已用标记，防止崩溃重置机会。其余DiagnosticError、ContextError、fencing或存储错误不转为工具成功。


### 8.8 当前引用契约与评测输入（2026-12-01）

当前context为v8，历史摘要编码historical-citations-v4；citation_format对四组成对括号内ASCII逗号/空白分隔的完整D/O编号逐成员解析，reference_spans把每个成员绑定原始完整括号组区间。上下文提示副本整组脱敏，持久化原文及Unicode范围不改；experiment_answer与独立答案评分使用同一契约。v1–v3旧收据仍独立读取，不能改写旧结果。

真实观察回放当前使用24独立primary任务/36包/9份较早历史附件，评测资料包含36版本/7986分块。归档以独立URI存储，保留原运行、版本、时间与hash；三份最新归档为实际完整正文后的终止帧前传输中断。两个方案输入不含控制根因、AI建议或人审理由。120点AI建议只供审核，未形成gold、freeze或质量指标。

新传输fixture只在loopback验收代理截断实际供应商SSE：持续转发非终止帧，观察到空正文stop后等待消费端确认已提交全部字符，再abort本地HTTP TCP且不发送结束chunk。产品通过原SDK报告连接异常、保存partial，不在已结束的模型generator之后伪造错误。终止帧带未交付正文、缺stop或length均拒绝完整正文声明；fixture不进入生产路径。

默认产品模型仍qwen-plus非思考，.env未改。只读目录查询与隔离的qwen3-max/qwen4-max探测不是生产切换或正式冻结；新模型质量必须由实际正文审核和自主取证验收证明。

### 8.9 正文思考的配置边界

SUPPORT_COMPOSE_THINKING默认false；Bailian仅stream_text开启enable_thinking并固定thinking_budget1024，generate继续false。max_tokens4096及原预算不扩大，最终content照常持久化，reasoning不存。完整base配置中chat.enable_thinking保留generate默认false，启用时stream显式覆盖enable_thinking=true/thinking_budget=1024；校验同时支持旧三个stream字段和严格新五字段，禁用时仍输出旧形式。新旧配置可分别加载，当前采集比对不得把启用与禁用认成同一配置。

live三轮驱动从隔离Settings传递此开关，记录有效provider模式并保留8次独立运行。用户.env保持；子进程以CHAT_MODEL=qwen4-max、SUPPORT_COMPOSE_THINKING=true采当前配置，再从已准备的21源clone验证。评测36源的旧配置不能冒充新代码/模型配置，须正式执行前另重采。

### 8.10 原生JSON Schema格式边界（实施中）

第一轮qwen4实测在根位置model_type处失败且原预算纠错仍partial，没有compose调用；不能从有限诊断确定原回复具体是哪一种根类型。有限根类型审计已补8项业务红后实现、相关37过，仍不存原响应。

官方JSON Object仅保证JSON格式，qwen4支持JSON Schema，见[供应商结构化输出说明](https://help.aliyun.com/en/model-studio/qwen-structured-output)。隔离配置新增默认关闭SUPPORT_DECISION_JSON_SCHEMA，Bailian实际response_format由caller Pydantic schema生成；本地校验不依赖供应商承诺。完整配置声明模式及caller_schema_strict生成策略。

ContextBuilder新增可选response_format：启用时计数与hash对象为{messages,response_format}；JSON Object兼容路径仍为messages。graph和实际generate共用provider.structured_format(schema)，预算包装器仅透传，不外呼。记录器保留公开格式及相同hash，三轮断言兼容旧消息hash并校验新格式hash；完整请求超限仍在外呼前拒绝。API schema不是权限来源，不放宽参数检查或纠错上限。


### 8.11 历史标签与结构化日志压缩

context v10 / historical-citations-v5实现（v11继续沿用历史及日志表示）：最终引用四种成对括号的解释不变；历史提示副本额外屏蔽独立D/O数字标签，边界排除字母数字下划线，避免改代码标识/UUID。为保留旧收据读取，v4共用旧的有限括号mask，v5走新历史mask，原正文与位置不改。

大result.logs列表压缩改为log_entries：每项绑定/result/logs/{原索引}和原JSON对象，保留原观察头及结果元字段/覆盖标记，并明确省略行数；不对JSON字符串作字符窗口。保持1000/4000/12000预算，单对象过大无法容纳时明确省略，不从对象中间截取。实际模型请求hash自然绑定新表示。字符串日志兼容原Unicode区间表示；三轮证据核对同时支持旧excerpt和新逐行表示，对每行与原结果严格相等核对，伪改行/索引必须拒绝。


### 8.12 完整请求中的历史与当前观察优先级

context v11：保留完整当前问题/确认条件/system/schema；清理旧消息及所有可省略摘要后，才裁剪当前观察。观察自身仍先旧同scope、旧检索、新检索、最后当前工具。之前先保留一段summary、先丢观察的流程在极限请求下可挤掉本来能容纳的最新工具事实，须移除该保留特例。历史v5及原件身份规则不变。

### 8.13 日志公共字段无损压缩（context v12）

仅大结构化日志的提示副本可用shared-fields-v1：common_log_fields存所选对象行中JSON类型和值都相同的字段，log_entries保留index/path及其余字段。选行时比较完整普通/公共字段候选的实际计数，采用更小者；公共字段至少跨两行，覆盖值不可冲突。重建后与/result/logs/{index}完全相同，result_metadata和omitted_log_count沿用。当前问题中明确出现的task_id原行先考虑，输出仍按索引排序；不含该标识时沿原顺序，不读控制数据。所有大小上限不变，原观察/UI/报告和历史v5不改。

验收器兼容旧完整value与新编码；新编码只允许对象公共字段及对象行，禁止同名行字段覆盖公共字段，未知编码直接拒绝，JSON规范比较区分bool/int/float。模型系统提示只解释合并方式与来源限制，不再把未检索的结果保存业务知识作为系统事实。完整配置因源码/compose提示变化自然失配，新真实验收须另采配置；旧结果保持旧源码边界。

### 8.14 可选公开附件通道（context v13）

SupportReActEngine.run增加可选provided_evidence，仅明确传入时进入初始状态/恢复指纹，旧调用保持原输入形状。decide与compose均透传同一来源数据。ContextBuilder将非历史公开记录保持在provided_evidence，历史包经只读副本转成provided_history，使用现有_observation压缩及来源指针，单项1000、历史合计1500；不进入当前observations或evidence_catalog。包头保留真实身份/环境/开始结束时点；提示解释用户公开数据来源与历史模型消息的区别。

请求每次计数时重建当前/历史省略信息，历史省略ID仅进入审计metadata，模型得到省略数量与缺口。历史较大观察先移除，删除空包；当前工具裁剪前先清理剩余provided_history。公开非历史记录是保护输入，超完整预算拒绝。没有提供附件时不新增空字段，旧收据按实际请求独立读取。

support_diagnosis_replay统一准备两个方案输入，检查公开历史包的环境、timezone及时间边界；不读取reviewer-only。固定流程最终build使用全部原始观察以保留预选省略记录，检索query仍为原题一次；ReAct自主选择不变。实验条件明确记录separate_provided_evidence_v1及1500历史预算；输入指纹与实验文件hash绑定freeze，不能复用旧打包配置。

### 8.15 v14历史上限与日志去重来源

provided_history上限根据实际24题测量改为4000，完整12000及当前4000不变。等价日志去重仅比较get_recent_logs的原始同scope数据，忽略limit且规范timezone等价窗口；结果除外层observed_at采用规范JSON类型和值比较。保留的提示必须完整重建全部原行和覆盖metadata，新的observed_at不早于旧值。满足时equivalent_log_samples保留旧观测来源与参数并指向新ID；不进入新O目录。原始omitted_observation_ids仍包括旧记录，coverage映射解释实际是否缺失。其他任何删除保持gap，不能凭同工具名或较大limit就当无损覆盖。


### 8.16 词法空召回回退与检索目录公平选择

查询策略strict_then_any_token_v1：_candidates_in_session先按既有websearch_to_tsquery(simple,tokenize(query))取最多20条。若该候选列表为空，才对去重的同一词项构建有引号的OR文本并重查相同_base_query；零词项/单词不重复查询。分块、terms索引、embedding profile和RRF k不变；新实现源码hash进入完整配置，旧配置自然失配，不重写历史实验。

目录策略retrieval_round_robin_v1：先按原顺序逐条做_document核验，按精确citation身份合并；重复有效身份保留最新observation_id与所有来源审计。按观察从新到旧轮流取其原排名首个尚未选择的有效不同片段，最多8条，再按确定顺序分配本轮D编号；同一批保持原次序。工具目录独立保持原先O编号/8条上限及环境时间校验。build原二返回值保持；新增build_with_audit返回entries/gaps/audit，审计只含固定原因码、来源ID、chunk/version/range身份、选择/拒绝数量，不含原文、凭据或异常正文。graph的context.built携带catalog_selection元数据；实际模型请求hash仍只核实际messages。所有未验证/超上限缺口保持partial，不靠此改动宣称模型语义通过。


### 8.17 运行目录容量与已有工具预算对齐

在评测后新源码中，SupportEvidenceCatalog对每个传入的合法tool observation按原顺序分配唯一O，最多20项；编号不跨轮继承。全部候选仍先经过原_runtime环境/采样时间核验，无效项不会占合法名额；超过容量与runtime_invalid分开记录固定reason_code和准确用户缺口。build/build_with_audit返回形状、D8及所有真实缺口传播不变。

此片不修改ContextBuilder选择/计数/4000/12000、不改COMPOSE_SYSTEM或prompt文本、检索排序、tokenizer、模型预算及max_tool_calls。graph现有最终过滤仍须保证每条最终可见且已核验工具观察均在目录内；目录增加的metadata计入原完整请求。O9/O20沿现有reference parser/引用重核/snapshot/导出链路定位原observation_id，未知O21不得通过。

先保存F03原prompt中9条与8目录的只读复现收据，纯组件业务红再最小实现；如字段实际超总预算仍按原partial契约，不能仅为新编号隐藏预算缺口。完整配置源码hash自然变化，新验收另采配置；已完成AI v2固定结果保持旧源码身份。


### 8.18 Compose计划与shared-environment-v1

graph.compose_stream先catalog.build_with_audit全部原observations（核验在线程执行），再builder.build_compose一次。ContextBuilder仅在schema=None且明确传入evidence_catalog时启用document-once；未传目录的组件兼容原摘录表示，决策/schema路径不变。目录D由同原观察的hit citation绑定版本、chunk、原范围和quote后形成document_ids骨架，原文只在有界catalog；不存在或映射错误拒绝而非生成指针。显式空目录时无可引用文档正文。

预算内部保留未共享头的当前副本，供既有scope/日志等价核对和优先级使用；序列化与4000合计用同一个可逆环境编码视图，包含observation_encoding及observation_common_fields开销。原始results和arguments不改，反解函数须验证结构、公共环境字符串和每条无覆盖冲突；不将未知编码静默当原格式。最终BuiltContext.prompt为实际计数/hash对应视图，metadata.part_sizing_tokens.observations明确为该完整环境表示的实际估算（非可加），额外记录encoding；最终kept/omitted/current目录仍从实际保留IDs得到。

仅在有当前同值environment头≥2且编码更小时启用；混合环境、缺少字段、非str值保留原表示。COMPOSE_SYSTEM解释合并规则，context rule_version递增v15，历史v5保持。真实三轮核对器按声明codec反解后再与原观察比较，并支持旧无codec；错误/未知编码拒绝。旧checkpoint实际prompt hash变更时仍在新供应商调用前拒绝，不透明重用旧正文。

fixed_workflow回放后续入口采用相同先核目录/单次budget，旧冻结run.py和旧156输出不改；新配置自然绑定代码和提示变化。所有真正目录/预算缺口仍按原partial契约传播；此片没有效果分数承诺。


8.18恢复版本：SupportGraphSaver既有_run/_prepare与resume预检使用GRAPH_VERSION=v5，拒绝v4保存的活动流程，包含已越过compose的checkpoint；新request hash不单独承担此兼容防线。拒绝不得调用供应商/重建状态或改旧终态；已有v4完成报告读取不依赖活动图版本。先PG业务红/后续完整恢复回归留证。


### 8.19 section_window_v1引用单元

split_document增加显式context_policy，默认block_v1保留旧组件契约；新IngestionService待解析任务传section_window_v1。组合仅是供chunker的临时连续原文视图，不修改ParsedDocument.body/blocks；每组首block_id仍是实际原block，DocumentChunk额外source_block_ids及context_policy用于审计，多block输出kind=passage。emit仍绑定单个新保存chunk的[start,end)，_document不放宽已有边界，抽屉/导出无需动态source-span协议。

按真实heading事件和顺序建立leaf实例，正文与相邻原block间的空白一并纳入真实quote；原生pageNone且同实例才可合组。完整quote字数2000与embedding实际512双限检查，每次新增完整block都重新计数，不用分项相加估算。超大block按原split/overlap/code行规则但受2000字上限；table/picture/PDF/OCR边界维持原实现。profile在最终parsed artifact/version及chunk metadata一致登记，body/contenthash不因分块变化伪造；新资料索引重新生成，旧ready版本不重写。

分块策略不改retrieval内部候选上限或正式返回语义，不把旧16/24命中追溯降为内部候选；只让新保存chunk提供完整上下文。新引用仍是独立真实chunk ID与原文区间，位置/quote/provenance以新parsed原件核验；旧版本按旧chunk引用。若新单元后仍多轮超过D8，真实cap gap继续partial，不承诺仅此即可成功。


8.19核对补充：资料快照的旧_chunk检查只允许单个parser block，须对新kind=passage加严格分支：仅profile与metadata均声明section_window_v1、组成ID≥2且真实顺序连续、同真实leaf/no中途heading、native无页无定位provenance、首尾range精确及全部provenance合并一致时通过。未知/缺/重排/跨节IDs、旧block伪装passage、hash损坏继续拒绝。原单block校验保留，不能为了新导入通过而移除位置/来源检查。

2000字符上限仅适用于可证明原生无页文本单元；PDF（含page_count存在但block.page缺失）、OCR/多页或有页面定位provenance与table/picture保持原结构分块，不声称全体资料2000。profile显式记录quote_character_limit_scope；需单独核原单元来源覆盖，不能用全局cap破坏旧PDF边界。

### 8.20 官方Saver使用实际dialect连接参数

SupportGraphSaver.__enter__从真实bind.dialect.create_connect_args(bind.url)取得args/kwargs，以独立关键字传psycopg.connect，避免SQLAlchemy URL query的+被libpq按字面解释。保留现autocommit/prepare_threshold/row_factory/connect_timeout设置，scope、lease、graphv5及checkpoint事务原规则不改。仅显式基础设施准备调用PostgresSaver.setup，新导入准备同样使用新schema专属连接参数，不能依赖public回落。用真实SHOW search_path/statement_timeout/application_name验证两个连接看到相同原配置，模型和DB权限不放宽。

### 8.21 有界D16与同一次最终预算

SupportEvidenceCatalog以单一MAX_DOCUMENT_CATALOG_ENTRIES=16常量产生选择及audit.document_limit，policy仍为retrieval_round_robin_v1（算法未变，容量由独立字段和源码配置绑定）。全部实际候选仍逐条核owner/版本/artifact/hash/Unicode位置；多位D编号走既有reference_ids和白名单。graph继续全部raw先核目录再一次build_compose，文档原文只在目录一次；实际最终目录/metadata/kept IDs同源。目录计入完整12000；历史先裁或转带原ID/范围摘要，不能把移动目录当免费输入。context rule_version=v16；活动图版本v6拒v5恢复，旧完成内容不迁移。

索引及parser未变，复用已封存new36/1149向量时只读重核原index并另采当前源码新配置，不重新嵌入或篡改原config/manifest。单检索limit8及预算不变，17+容量和真实预算省略仍有原gap/partial。D9/D16须经真实PG保存、snapshot与MD/HTML定位到同一原chunk/range/quote，不只测文本编号。

### 8.22 诊断覆盖元数据与正式图

独立diagnostic_metadata模块定义有界extra-forbid公开能力/任务profile，RegisteredEnvironment可选声明，EnvironmentCatalog按owner取得，ScopedDiagnosticTools结合已确认环境/服务/时间窗给出可用性。能力只声明原六工具和固定主体/测量视角，无URL/凭据/控制入口；Lab导出从实际probe注册结构与已知callback视角生成，同一任务profile不因故障而改变。metadata进入模型prompt及source/config身份，但不强迫前端展示内部能力字段。

同一环境的tool_name/subject选择器必须唯一；现六工具没有视角参数，不能用两个capability ID把一次相同调用计作两个不同视角。未配置metadata的旧运行在context.built记录procedural_coverage_configured=false，保持旧行为但不冒称覆盖已验证。

AgentAction增加可选EvidenceScope，仅启用metadata的图要求首个非澄清动作提供；question_quote按当前question精确匹配，程序校验枚举、profile、能力与scope约束。task_diagnosis必采集来自服务端profile并合并模型额外能力；component_status无隐式整链路必采，document_question不接受runtime能力。计划冻结，运行时重新比较metadata指纹。覆盖由本轮已提交observations派生，按规范工具参数/主体/环境/日志完整确认窗匹配，保留真实error/incomplete状态；不使用model自报covered或历史模型结论。

validate_action在finish前计算coverage；最多一次coverage.feedback（包含安全原因、缺项IDs、原计划指纹和failed_step），写固定run级journal操作。coverage.scope同样固定run级保存，正常节点不能旁路message/run终态。独立coverage_feedback_used与feedback状态在每次使用前以journal补恢复；反馈提交而checkpoint未写时仍只发一次纠正且不重收费。公开coverage.planned/checked事件可审计采集，不承诺根因或主题支持。已有缺口沿原compose/partial保正文；取消、lease和源校验仍走原边界。

ContextBuilder完整计算新scope/metadata/feedback输入，不给它们免费token；可省略历史仍先让位于当前事实。context v17/graph v7；原compose键与step计数不因本切片额外增加阶段，所有模型动作经现dispatcher。metadata未配置时不假定全链路覆盖已验证；新八次及新浏览器所用Lab声明须明确绑定，旧v16采集和156份结果保持原身份。正文逐句支持及透明修订协议仍单独待实现。

保存边界补充：bounded_observation在真实工具记录超64KiB时，可从原记录规范校验六工具参数及环境，并保存bounded-tool-attempt-v1（原参数、响应status/error_code和raw_sha256），仍将witness算入64KiB后再裁preview。覆盖只接受与该truncated记录raw_sha绑定且严格形状/参数/环境一致的witness，计attempted/incomplete；preview不作匹配依据。纯文档scope的call_tool在任何dispatcher/MCP外呼前以coverage_action_out_of_scope拒绝，纠正与现一次覆盖反馈共用，不授予新工具或范围。


### 8.23 shared-environment-v2环境路径与版本边界

ContextBuilder保持未编码规范副本用于scope、日志等价及裁剪；compose_observation_view以同一counter选择plain/v1/v2完整区域。v2只共享environment_id固定白名单路径，公共值为所有当前行相同非空str头，observation_common_paths显式零基升序唯一行号；根路径覆盖全部行，嵌套路径仅处理已存在且逐字相等的值。env-only仍使实际F03超209，故另比较v2精确时间alias候选：目标仅/result/observed_at或/result_metadata/observed_at，descriptor严格from=/observed_at及rows升序唯一行号，源须非空str且原目标逐字相同。解码不创建父、不覆盖叶、不合并其他时点，空/未知alias拒绝。expand_compose_observations接受完整prompt，提取并严格验证编码元数据，deepcopy还原且不覆盖现有叶/创建父对象，plain/v1行为保持、未知编码拒绝。

新独立observation_encoding模块封装纯codec，由context_budget原入口兼容导出。序列化、观察区计数和完整request/hash都用同一视图，COMPOSE_SYSTEM仅解释显式字段还原。catalog原文仍只出现一次，audit attempted不因编码变为健康或语义充分，未送入的原件不能给答案补证。context v18 / graph v8；活动旧v7拒绝恢复、已完成历史报告不重写。

### 8.24 本轮证据目录与检索额度

正文先计量完整请求。超过全量预算时比较按 observation_id 复用运行证据目录头的实际请求，只有更小才采用。仅对同一唯一的当前工具观察中逐值匹配的非空 environment_id、observed_at、tool_name 同时省略三个目录字段，并在模型输入注明恢复规则。服务端持有实际送达 ID 对应的完整目录条目，复核和导出沿用该目录。两种视图共用观察选择、历史裁剪、引用白名单和请求哈希。

AgentAction 的可选严格整数 document_limit 用于 retrieve。图在调用前识别适配器是否支持 limit，每次动作只执行一次。记录在 bounded_observation 裁 preview 前携带固定字段的额度审计。截断观察以审计返回数作为保守占位数，恢复保留相同计数和缺口。检索规划余量不承担来源或主题核验。context v19 / graph v9 应与新执行配置绑定，旧活动运行按原版本检查，已完成报告仍可读取。

### 8.25 正文提示的证据作用域

任务身份、组件观测、历史样本和文档条件的边界由同一正文提示应用到报告各部分，提示随实际完整请求计量。该版本沿用逐字流式生成与引用身份校验。正文提示纳入配置哈希。context v20 / graph v10 绑定新请求语义，避免旧活动运行的请求哈希与新版混用。

### 8.26 组件计划与资料检索描述

已接受 component_status 时，只有 retrieve 可以附加合法的 document_question 描述，或复述相同的组件集合并调整资料主题。新描述的引文字段仍须逐字来自当前问题。执行继续绑定已保存的 scope 及其哈希，资料主题描述仅适用于该检索动作。其他模式和实时动作沿用既有计划校验。

正文生成时，从实际进入本轮的日志行提取任务编号，按本轮问题明确标注的任务 UUID 或本轮随附的 HTTP 响应任务 UUID 核对。匹配与未关联的任务编号进入 evidence_policy 并参与请求计量。历史文字、相似错误码和被裁掉的记录不作为关联依据。该字段向模型提供可复核的身份边界，语义验收继续逐句核对。两项变更随 context v21 / graph v11 生效。

### 8.27 订阅采样的登记队列

worker 探针子进程只返回经校验的响应标志、订阅值和未登记队列数量。父进程校验结果后，使用同一登记写入 `registered_queue`。worker 健康检查继承该字段。它经现有 MCP、观察记录和预算构建器送入模型。旧记录可以缺少该字段。响应是否成功、队列是否订阅和任务是否已领取分别用各自的证据表达。

固定工作流回放从 `BuiltContext.evidence_catalog` 获取实际送达编号的完整服务器目录，用于来源复核和引用输出。正文请求仍可使用压缩的运行目录。

### 8.28 本轮同任务事件索引与正文边界

在 context v22 / graph v12 中，正文构建器用最终保留的日志和完整本轮目录生成可选的 `task_event_refs`。按已关联任务 ID 与 O 编号收集可见的事件名，核对登记环境、来源工具、采样、日志服务和查询时间范围。截断且未送达的日志行、未关联候选、工具错误正文和聚合探针均不提供索引事件。完整正文请求经同一 tokenizer 计量，空间不足则省略索引。最终请求哈希包含实际采用的版本。

已完成的旧版本报告继续可读。旧活动检查点使用现有图版本不兼容处理，避免用新请求哈希对接旧正文记录。

### 8.29 正文目录的紧凑文档视图

正文经过来源定位后，预算构建器保留完整服务器目录。在正常历史裁剪后完整请求仍超限时，从相同目录构造模型视图，文档项仅携带与原项相同的 id、kind、observation_id 和引用内的 quote、title、uri、source_version_id 及非空 page。运行项目继续使用已有表示。模型视图经真实计数器验证后与实际请求一同计算哈希，服务器最终目录仍对应同一组选中编号与观察身份。紧凑目录随 context v23 / graph v13 生效。

### 8.30 任务响应解析、并存边界与提示收窄（context v25 / graph v15）

1. **`task_answer.py` 结构化用户响应提取与分阶段说明**：`build_task_answer_plan` 优先读取 `provided_evidence.recorded_http_response`；当该字段缺失或为空时，仅从 `question` 的结构化公开 HTTP 响应表述中安全解析有效 HTTP 状态码（100–599）与 `PUBLIC_RESPONSE_FIELDS` 白名单字符串/空值字段，并经 `_literal` 转义，避免任意键名或括号注入伪引文。结合已关联同任务事件 `event_refs` 及相关只读探针（`check_database_connection`、`get_dependency_status`）实际观测：
   - 针对 `error_code="storage_unavailable"` 与先前 `result.write_committed` 并存场景，生成分时点与分操作阶段（先前 worker 写入提交 vs 后续结果读取/只读探针）的边界说明，结合失败数据库探针 `[O*]`（若存在）与 `GET /tasks/{task_id}` 核对建议；
   - 针对 `status="failed"` / `error_code="downstream_timeout"` 与 `publication_state="published"` 场景，将用户侧失败字段、日志中的下游超时及写入提交记录、`downstream` 探针状态（若失败）与 `GET /tasks/{task_id}` 实查建议纳入 `## 诊断结论` 与 `## 建议核对`。
2. **`graph.py` 与 `answer.py` 提示边界与版本推进**：在 `SYSTEM` 中补充任务诊断检索时包含 `SupportLab` 及对应阶段手工关键词的约束，降低只命中通用文档或归档输入的风险；在 `COMPOSE_SYSTEM` 中强化 `[O*]` 探针引文适用范围限制（禁止标注发布未知/缺失 API 记录句）以及 `result_expires` 结论/总结必须保留 `celery beat` 启用前提、每日 4 点触发条件与 `database`/`filesystem` 后端强制条件。版本常量升级为 `RULE_VERSION = "support-context-v25"` 与 `GRAPH_VERSION = "support-graph-v15"`。

### 8.31 在线问答检索与证据核验

聊天默认使用 `hybrid`，部署时可选择 `hybrid_rerank`。全文与向量查询在同一 REPEATABLE READ 事务中执行，按片段 ID 融合，只读取命中展示和引用需要的字段。重排在事务外执行，在最终条数限制前生效。策略由服务端设置，沿用单次检索的工具预算与目录容量。

新运行的检查点保存检索配置摘要，覆盖方案、向量模型、维度和服务端点。重排模式也覆盖重排模型和端点，并将摘要绑定到检索操作。恢复时若配置不一致，禁止继续混用观察。升级前没有该摘要的检查点只允许按原来的 `hybrid` 继续，无法追溯其向量端点。事件 `retrieval.completed` 公开实际使用的方案，模型端点不写入该事件。

API 和 Worker 可以在 Redis 中短期复用同一用户、模型端点、向量配置与原始查询的向量。缓存默认关闭。键使用以上字段的 SHA-256 摘要，值为 1024 维 float32 和绑定键的完整性校验值。读写分别限制在 250 毫秒内。缓存损坏时重新计算并覆盖，读取故障时跳过本次回写。每次都重新按用户、删除状态、版本和索引配置查询。答案、历史、诊断观察、文档和引用不进入该缓存。索引构建及冻结评测独立执行。

生成前和生成后分别批量查询当前用户可访问的片段和解析文件。每个阶段独立读文件并校验哈希，同一文件在阶段内复用，逐条核验版本、页码、出处、字符区间与原文。保留原有编号、去重、拒绝审计及缺口语义。

### 8.32 导入与读取的一致性

默认上传身份覆盖用户、URI、媒体类型与内容。显式幂等键绑定不可变请求，冲突返回 409。重试与版本发布按数据库锁串行校验，成功版本以创建顺序决定当前指针，保留历史。发布前校验原件，失败记录可查询。原文分段读取只取所需字节。批量读取版本元数据，片段详情只加载需要的列。

SSE 在发送响应头前完成权限和游标检查，复用第一次查询结果，数据库读取移出事件循环。客户端等待首个响应头时也使用心跳超时，继续沿用既有游标、重连上限和主动停止语义。

### 8.33 资料就绪状态

资料列表与版本详情新增 `retrieval_status`，由当前索引状态、向量配置及模型是否配置计算。可用值为 `pending`、`failed`、`keyword_only`、`model_unconfigured`、`profile_mismatch` 和 `chat_ready`。可用于聊天只代表本轮有资格参加召回，实际是否命中取决于问题和排序。工作台对历史响应无此字段的情况兼容。

手工建索引请求可以指定 `expected_version_id`，与当前指针不一致时返回 409，避免用户预览旧资料却给新内容建索引。导出时使用最终消息的引用。没有最终引用的取消、超时、失败、澄清等运行，仅保留检索活动记录，避免把候选显示为回答依据。旧版已完成且未记录引用字段的报告保持兼容。

### 8.34 诊断设置、指标与响应效率

普通问答不加载环境。打开现场诊断时请求 `/api/v2/environments`，确认或清除范围后，将 `context_patch` 及 `expected_context_revision` 随下一条消息提交。提交结果未知时，重试使用原请求。上下文版本冲突时，刷新快照并请求用户重新确认。

在线 Worker 从 `SUPPORT_QUERY_PLANNING` 读取开关。没有可用诊断工具时，`load_context` 可以为单个配置名的指代追问或二至三个明确分隔的配置问题生成建议。建议随图状态保存，恢复执行时沿用。模型查询与原问题相同时可选择尚未检索的主题，比较时忽略首尾空格。保留已聚焦的模型查询和原始问题，遵守现有工具次数、文档目录与上下文预算。独立评测仍显式选择自己的检索条件。

运行时按执行尝试统计供应商请求、已知和未知用量、查询缓存及检索次数。派发器实际进入检索后才计数。终态事件中的 `metrics` 只包含聚合值，快照按运行与尝试编号匹配。恢复执行时清除上次指标，缺失数据时不展示。首段流式正文立即落库，后续文本最多合并 64 个字符或等约 50 毫秒。正常结束或供应商中断时写完剩余文本，取消或租约失效时不补写。

[离线质量复算](RAG_QUALITY.md)直接读取历史实验记录或显式标记的本地回归样本。排名指标和语义审核指标单独计算，未审核项单独计数。

登录表单与工作台分开加载。尚未登录时不请求会话、资料或工作台模块。进入工作台后按需加载 Markdown 与现场诊断面板。工作台卸载时关闭事件流，登录过期后回到表单，再次登录时重新获取会话和资料。

### 8.35 检索额度与长会话

仅对未指定 document_limit 的在线拆分请求，根据去重后剩余的证据位置和尚未查询的主题数分配额度，单次最多 8 条。将实际决定与图动作一起保存，恢复时沿用原决定。已有显式额度、独立评测及旧适配器的审计规则保持兼容。

SSE 追赶按序号分批读取，每页最多 64 个事件，积压期间不插入轮询等待。单次读取模式以首次读取时的末尾为界。保持首屏游标校验、事件顺序及终态语义。前端复用内容、关联运行和回调均未变化的消息行，增量仍逐条投影。

通过 ResizeObserver 观察消息列表与可视区域尺寸变化。仅对正在跟随的会话滚动内容容器，打开资料检索结果时暂停跟随。

### 8.36 回答质量控制

有限回答在原有终态事务内发布。正文复核使用本轮实际送达并复验的证据，按段定位，保留原稿、审核状态和缺口。可选模型复核计入 decide 预算，经派发器授权并将审查结果绑定到原文、证据及操作日志。使用按需重排时记录实际方案和恢复指纹。单项诊断复用原有工具参数校验、预算、租约、观察和发布路径，不申请新权限。

### 8.37 重复诊断检查

只在本轮图状态内比较同一只读工具、环境和完整参数的最近两份有效结果。明确请求复采、结果变化、工具错误、覆盖协议和预算限制优先。拒绝重复请求时保存原因和观察编号，进入现有正文、引用复验和部分结果发布路径。使用检查点中的策略，恢复不重新规划。

### 8.38 流式回答的证据约束

新运行可在 compose_stream 及原有落库边界之间逐行校验。供应商按行返回文档编号、原文和单条陈述，或选择本轮读数、用户记录、待核实事项。后端仅向工作台发送可展示的文本。逐项核对编号、连续原文及关键参数，重新验证来源后附带原句。段落检查与可选模型复核继续工作，不把引文匹配标作语义审核通过。

未完成的行、无效引用、工具返回原始字段和审核模型的输出不能直接发布。输入预算含完整协议。协议版本与正文请求、已发布正文及实际证据绑定。重放复用已保存的正文和原句，仍需校验当前访问权限。已有检查点保持原协议。单项状态检查和已绑定任务的专用协议各自处理。

检索规划启用时，文档问题可在同一次决策中选择原文术语检索。未提供配置名时不得臆造生效配置。按文档问答和运行诊断区分正文提示，保留相同的展示前校验。用户提供的结构化任务时间仅在响应含有效任务编号时显示，保留原始时间和编号。普通诊断日志仅列出同任务事件原名，业务解释由已登记的诊断协议提供。

较长的代码或原文允许提供两段连续边界文本。同一引用内必须存在唯一的一对有序边界，且两者之间的内容全部保留。核验与展示使用取出的完整连续原文。模型只给文档依据而忽略本轮运行采样时，补充最多两条有明确来源的实际观察，给出覆盖限制。用户记录与运行观察的字段互不补全。

### 8.39 连续段落和运行证据

新建流程将协议版本持久化。正文上下文在预算计量前把文档摘录拆为从 1 开始的连续段落，提示里只保留一份原文。后端目录保留原始摘录、版本、绝对起点和权限绑定。编号必须是实际发送的正整数，按数值顺序拼接必须逐字还原原文。只允许同一 D 引用内的有界连续范围，引用保留原始字符区间并经终态复验。旧检查点沿用原协议。原有输入、输出和请求次数上限不变。

日志裁剪按当前用户明确提供的任务编号优先保留相关行，关联时复核工具、目标、环境、任务和时间窗。服务端从实际发给模型的观察生成读数，按目标、环境、时间和有效内容去重。错误和身份缺失不得补成成功。用户记录只呈现允许公开的结构化字段。

运行观察解码、时间线和核对建议独立于模型输出解析。输出完整结束后，若排查类提问没有可用建议，服务端仅用已显示的观察类型及有无同任务记录选择一条建议，保持原缺口。支持数组形式的多个观察编号，每项单独验证。仅有完整 JSON 数组紧接 END 时可省略两个标记间的换行。END 缺失或后附其他内容仍视为不完整。

### 8.40 文档归属与用户提交的历史记录

新流程在模型请求计量前将与本轮检索和片段身份对应的文档标题放入目录。标题本身不支持断言，正文依据仍取自连续原文。显式版本控制新提示与目录格式，恢复旧流程时仍使用原来的模型请求。

历史附件取自实际送达的 provided_evidence。原始响应、运行中采样、后续查询和服务探针按数据类型投影，禁止复制原始附件。只比较经过字段与类型检查的目标，缺失环境不能假设同一现场，用户材料不取得观察编号。异常数据、身份冲突和缺失时间按无证据处理。只读建议、用户材料与 MCP 事实独立展示，不产生新外呼。

第三版正文格式把本轮的文档编号和段落号写在对应原文旁边。每句末尾使用实际标签，至多两个独立核实的文档位置。运行选择只使用观察编号，不采用附带的模型判断。用户指定的任务与随附业务记录冲突时不合并。诊断记录若包含主机和账户，正文只比较是否一致。保留原有正文结束和内容校验要求，旧版引用原句和数字选择仍可处理。

区间计算限于一次用户响应内的明确时点或同一日志观察中的唯一事件对。分别保留日志字段和时间戳差值，使用带时区的整数微秒计算。计算不能补齐缺失的开始或结束时间。用户响应中的状态与错误码只作为受限字段展示。

### 8.41 限定建议的证据范围

在新检查点中单独记录正文协议。保留历史版本的提示、计量及渲染语义，旧检查点不得因升级自动改写已经登记的外呼。新版本只用实际送达的目录和采样。消费建议与限制时分别检查术语来源和是否夹带结论。缺证的文字在流式发送前省略并保留缺口。来源、任务身份、窗口、版本、授权和预算仍由已有模块核查。

历史记录先限定已确认环境与唯一原任务，再识别同一分组内的业务响应和活动采样。恢复后的探针与故障时的探针分别核验，只有明确的目标可以比较。不同服务的账号、地址和连接串等内容不进入回答。历史信息本身不授予工具调用权限。

### 8.42 正文条数与证据优先级

在发布候选句子之前，根据已核实的观察判断缺口与查询范围是否匹配。为用户材料和不同的原任务日志预留条数，同一采样不重复占位。校验与之前版本采用相同的模型输入，新检查点单独标记渲染版本。校验不增加外呼，不在中断或取消后继续发送，受原来八条上限约束。旧检查点保留旧渲染协议。

针对队列读数，只有目标、时点和读数去重后均唯一，且缺口直接否认该次读数时，才能认定矛盾。涉及多个队列、多个时点或从已有深度推断其他情况时，保留无法确认的说明。格式异常的观察不参与核对，也不阻止其他有效观察显示。

### 8.43 多要点问答

新生成协议独立版本化。规划器先确定用户所问的对象与适用范围，再为缺少直接定义或限制的部分补查。诊断只用已授权和已确认条件，保留工具预算与只读边界。生成器按实际问题排序证据，分别说明手册、当前采样、用户记录和核对建议。程序将相同目录编号下相邻的两个明确标签归并为连续区间，再次检查版本、内容、起止范围与术语。原有检查点继续使用原始提示和协议，不改历史答案。

长手册片段中的标题、定义和列表容易被空行切断。新协议对超过 600 字符的片段按自然边界就近分组，单段至多 600 字符，合并两个相邻选择后同样不超过 600。单段中有多个参数时注意默认值归属。短片段和旧协议使用原有分段算法。每条引文重新从核验的完整片段生成分组再比对，不能信任单个选中段落或只看合并后的文本。规划提示要求一次只提交一个动作，工具必须已授权且范围匹配；运行诊断优先取得问题相关事实。

同一手册片段只有一个明确的配置项小节时，后续段落可使用片段开头的配置名，额外保留该小节标题的精确位置。只允许补名称，不从标题补数值、默认含义、示例或未送达信息。出现多个小节、名称不一致、资料版本变化时不补。单独出现且无目标的协议名可保留，实际连接地址仍不展示。

### 8.44 保留上下文与操作入口

高质量模式只在聊天工作进程的配置副本中选择 Qwen4-Max、原生结构化决策、正文思考与混合重排。对新运行固定 v6，恢复使用原协议。文档检索结束时有剩余预算可执行一次本地邻段读取，按原命中顺序去重，限制同一所有者、当前有效版本和索引，保留独立片段身份与证据链。使用既有调用许可、观察日志、取消、恢复与末端校验，不额外调用模型。禁止直接按未经确认的片段参数读取其他来源。

生成阶段区分参考手册与诊断依据。保留具体配置名和实际核查方法。按原任务提取受限格式的用户日志时间和限值，禁止回显任意用户日志文本，拒绝身份不符和无效时间。保留本轮采样及核查建议的显示空间，引用不明或无法送达的内容继续报告缺口。

### 8.45 资料目录与查询计划

新协议 v7 对支持目录的高质量聊天生效。限定当前所有者、有效版本与向量索引，过滤不适合外发的标题，去重后最多 48 条。单轮文档请求用一次结构化决策规划四路短查询。完整请求计量、摘要绑定和持久化复用遵循原决策边界。每路最多六项，按去重后的剩余位置收紧，后续动作仍经过图的校验、派发与持久化。目录不可用或超出输入预算时沿用普通规划。无效输出不直接下发。

只有目录规划的查询可将标题送入重排，引用仍按正文原文和位置核验。邻段策略与四字段计数分开保存。旧协议按检查点恢复。

### 8.46 保留自动行为的适用条件

v7.1 复用 v7 的检索决策与生成输入，仅收紧发布前的条件核验，保留完整的请求名词及明确的归因缺口。新协议按检查点固定，旧协议不追补。用原始候选检查展示差异，新增题独立执行真实检索和正文生成。

### 8.47 回答前核对问题和依据

高质量新协议在文档生成前核对各子问题与证据位置。只有已送达的目录正文可以支撑事实。规划、建议、标题、历史对话不能代替原文。预算、取消、调用许可、恢复与证据边界保持不变。诊断只提取已确认范围内的观察以及明确标记为用户附件的历史读数，独立诊断事件不能合并为任务结果。

### 8.48 让检索与正文关注同一组技术术语

文档检索、依据提要和生成共用受限词表。只用公开产品和运维词汇，不传凭据或根据问题编号分配答案。让模型在原文中选择适用的定义和例外，按实际片段校验。历史记录用原时点与来源校对。诊断增加已授权范围内未采样对象的提示，所有工具仍经模型决策和既有许可校验。

### 8.49 发布前核对断言和保留意见

使用新版本对已收到的模型候选执行发布前检查。只对校验副本做有限规范化，不变更引用原文。按已确认任务的事件判断阶段，不以队列读数推断任务状态。模型输入、调用次数上限和原检查点保持不变。

### 8.50 补齐可复核的配置和观测字段

从模型已选段落核对资料中的操作入口及字段，缺少明确来源时不补。校验副本可识别与原文等价的时间、计数和检查动作。引用仍保持真实文档逐字定位，不扩展到未送达资料。历史记录的工具类型、环境和时间分别检查。

### 8.51 按事实绑定直接证据

高质量模式的新协议沿用原模型、预算及权限。文档回答先核对已选段落与相邻标题，再处理独立事实的对应关系。每条事实需单独通过原有的内容与来源检查，不跨文档拼出某个值或条件。只读观察按原始事件结构判断阶段，标明独立探测与业务任务的区别。发布前完成检查，按实际写入正文保存逐字引文。旧运行按检查点版本恢复。

### 8.52 组装可直接复查的手册说明

模型逐条选证，服务端先识别列表、签名和相邻定义，再校验内容。只有同一版本、完整送达、可逐字定位的条目能补充技术名和字段。对照清单仅提出待核对事项，不能引入新的实测判断、配置值或引用。多项事实各自验证，不增加模型与工具额度。

### 8.53 分配文档答复的展示位置

新检查点按条目类型分别限额，正文和核查步骤共享原来的八条上限。检索时可用受控索引中不同主题的术语分散重复查询。生成时要求独立事实，发布时校验术语、范围、顺序及字段所属同一片段，单独保存相邻说明的原始坐标。附加建议只用受控词表并经过同一安全校验。旧格式保持原路径。

### 8.54 原文定义与记录

以文档术语表和本轮请求限制抽取范围，定义必须有独立的句法或记录字段依据。仅在生成结束后补齐尚未显示的条目。所有新增事实沿用同一渲染与引文验证路径，不能由标题或术语表直接生成。历史时间和数字严格按原文。运行诊断和手册走独立路径。

### 8.55 本地语义核验和按问题补全

新格式沿用原有模型、输入、检索和流协议。将可识别的中英文事实解析成主体、关系和值，再判断相符、矛盾或证据不足。未识别的句式保留原有审核。仅在同一已送达片段内恢复直接相邻的定义，使用原有版本校验与精确引文定位。以已发布正文计算覆盖，只有正常结束后才补充缺项，补充事实仍须通过同一校验。保留 8 条正文、2 条建议和每段 600 字符上限。评测工具与产品代码分离。

### 8.56 局部关系核验和覆盖记录

新协议共享中英文词元、关系及数值表示，限定同一分句内的主体与目标。可处理同义表达、主被动转换、否定、条件和多实体干扰。未纳入关系核验的内容继续走原引用、来源和隐私检查。问题意图可复用已预算的提要和可见事实，提要永久只作索引辅助，不提供事实或可展示文本。每次补充都要走同一证据校验链。

### 8.57 证据分段与子问覆盖

仅新版手册路径启用。源文件校验时识别原文分隔，分段定位器仅在实际送达、同版本同解析文件、紧邻且标题唯一时关联相邻片段。标题只补身份，正文独立验证，指代可附原始先行段。每段沿用原坐标、600 字符上限和发布后复核。复用现有提要和正文请求按子问组织证据，补充内容需重新通过校验。旧检查点、诊断和默认模式保持原契约。


### 8.58 子问与证据分配

新建高质量手册会话使用 support-grounded-v17。复用原提要请求，按子问区分主结论和前提，先保留各子问的短索引，再填剩余位置。输入超限时优先保留原始段落。正文仍独立核验，核查项只在相关时补充。标题别名、行为和配置键仅使用闭合声明、经核验位置及直接原文，禁止跨对象补值。保留历史检查点、默认和现场诊断契约。


### 8.59 按可用证据限制发布

在高质量文档会话采用 support-grounded-v18。通过问题范围与证据类型识别缺少观测的现场问答，复用原有建议校验和预算，不从摘要发布事实。手册路径按已检验位置分别绑定标题和定义，不以标题证明值，时间换算必须量纲同一且数值相等。具有排他含义的断言不得借用无关句子的限定。


### 8.60 在裁剪前确定缺证问答范围

v19 将缺证专用回答限制于单轮、单一现场需求并且没有已给数据的情况。在构建提示前完成范围判断，在请求内记录该决定，避免摘要或历史裁剪变化导致回答和过滤策略不一致。支持从封存答案、原题、人工或 AI 的分项标签复算严格通过率。归档核验不依赖当前产品代码与归档时相同。

### 8.61 按声明边界校验原文

新高质量文档请求使用 support-grounded-v20。在已送达的手册引文内分离声明标题、字段和定义，按所属字段核对数值与量纲，标题只能补全主体。原文坐标、版本、相邻关系、敏感信息和条件方向校验仍生效。现场补证建议按问题选择计数维度，复用现有两条建议和相同流式校验。历史实测另核对累计预算与原始批次哈希。

### 8.62 在已核实段落内区分语义和表述

高质量文档使用 support-grounded-v21。对已送达段落先检验身份和坐标，再以局部句子核对状态定义、必要条件、词形和警告语气，条件与对象不能跨句拼接。仅接受相邻且已核实的类型标题，代词须能唯一回指。仍经过引用、敏感内容、术语和范围校验。诊断、历史格式、请求次数及默认配置保持不变。缺证的峰值核查沿用已有两条建议上限。

### 8.63 方法签名与枚举选项

新高质量文档回答使用 support-grounded-v22。相邻签名只能为同一对象的首段正文提供身份。枚举默认值还须在正文中明确标注并与声明一致，不能把其他选项或后续例子当成依据。核实原始片段和坐标后同时附上标题与直接说明。沿用历史格式，保留模型预算。

### 8.64 复核候选事实

support-grounded-v23 只在高质量文档模式核对提要和正文中的陈述与出处。要求双方完整匹配，原文片段和版本经校验，明确冲突仍需拦截。默认检索和调用预算不变，提要缺失、未确认和历史格式继续使用原路径。原有现场诊断和采样隔离不变。

### 8.65 依据问题定位连续原文

高质量文档协议 support-grounded-v24 仅在已有授权命中内选取连续窗口。按原问题中的精确标识优先补邻段，保留 16 个目录项、每项 2000 字符、单条引文 600 字符及 12000 输入 token 限制。跨块引用要求两段都已送达、属于同一版本、文件及页面且边界经源文件验证。表格默认值要求列名与行内容对应。旧检查点保留原有行为。

### 8.66 缺证问题独立生成

support-grounded-v25 在高质量模式下先判断单轮纯测量请求。已明确无法从手册取得实测数据时，跳过文档检索和提要，只发起一次正文生成，拒绝展示伪造事实和读数。文档场景保留双阶段复核，支持经原文边界验证的带类型标题和相邻条件。

### 8.67 按字段校验与核查建议

高质量模式 support-grounded-v26 将表格名称与对应行限制在已送达、可回查的原文内，要求两次生成选中同一行。沿用跨段边界校验，允许原文明示不指定某选项时的默认行为。纯缺证请求继续只生成一遍核查建议，保留提问中原有的技术名词与严格事实限制。

### 8.68 相邻段落中的方法签名

高质量文档模式 support-grounded-v27 仅对先前未发布的候选，复核正文和提要选中的标签、文档及方法或设置名称。重新定位已送达的相邻签名与声明，限定到下一条定义之前，按原始坐标出引文。检查点恢复沿用其协议。

### 8.69 核验摘录后再写答案

高质量文档回答 support-grounded-v28 仍使用既有两步。第一步为候选答案提供原文定位，第二步复核中文正文。仅在原文和标签完全匹配、当前版本与坐标有效时允许回退到安全短摘录，禁止输出未验证的提要文本或跳过原有数值冲突检查。无观测请求只保留核查过程。

### 8.70 观测请求和数值核验

support-grounded-v29 在裁剪前判定需补证的统计问题，正文复用这一决定。单独识别手册范围、现场时间、统计对象及核查追问，不改写实际问题。资料答复通过带标题的单一声明绑定数值和紧邻的时长定义，只在校验内规范化量纲，原文坐标不变。

### 8.71 对象和筛选条件

support-grounded-v30 的核查步骤按记录范围与计算规则分开。时间词识别包括相对时间段，输入已有实测、历史或独立手册问题时仍走全流程。文档表格中只有原文的显式开关和另一分支都可回查时，方可改写启用条件。禁止在单条引文下重复概括两个独立来源。

### 8.72 简单查询本地规划

support-grounded-v31 在高质量手册路径复用原有查询预算和检查点，遇到一至三个明确的技术标识时，用原词和同题上下文在本地生成检索计划。复杂问题仍走模型规划。分组筛选建议仅在缺少实测的路径中区分筛选谓语和现场断言。

### 8.73 仅对补证步骤做条件归一

support-grounded-v32 保留 v31 的手册路径、引用检查和调用次数，增加按统计类型的检查提示。仅在核查行且要求按记录筛选时，将完成状态作为筛选条件进行安全检查。保留混合问题的手册分支。

### 8.74 版本化语义规划与多路召回

在现有 LangGraph、预算、日志和证据目录内接入 support-rag-v1。已审核 FAQ 按用户和片段绑定，Redis 加速命中，BM25 只排序候选，PostgreSQL 和解析原文为最终依据。未命中时一次结构化决策选择意图及查询。批量向量化后在同一快照做全文和向量召回，融合去重，配置重排时全局只重排一次，选取最多三份互补证据。只将本轮实际送达的段落作为文档事实来源。查询规划和生成均沿用历史裁剪、取消和恢复机制。

### 8.75 单轮语义检索与证据边界

support-rag-v2 使用一次结构化规划，原问题始终参与资料检索。按需求动态选取 3 至 6 个直接命中，按排名保留，最多补充两个同一用户、当前版本、同一章节的相邻子片段，总数不超过 8。按父章节组织证据，逐片段核对引用。答案校验约束证据编号、位置、关键数值、技术标识及安全边界，避免要求所有英文单词完全相同。保留可注入的证据充分性检查接口，默认不启用额外检查、补查或反思。v1 检查点和旧诊断协议继续执行原行为。

- **规划与恢复**。在 `load_context` 固定协议版本。一次规划同时返回检索策略、查询、待核实要点和缺少的资料。缺证或澄清只展示通过校验的短语，不触发检索。原有 FAQ 直答、现场诊断及旧检查点使用各自的协议。
- **检索与交付**。复用文档切分时已有的标题路径与片段序号。在同一个只读快照获取直接候选和可用相邻片段，退出数据库连接后再调用重排。64 KiB 观察上限优先去除重复正文，保留引用原文。生成请求超出 12000 个输入 token 时从末尾逐段缩减，重新绑定交付编号。直接命中和上下文证据使用独立的引用坐标。
- **扩展接口**。`SupportReActEngine.evidence_assessor` 默认为空。可注入本地确定性函数，接收只读的 `AssessmentInput`，其中包含要点、当前可交付的证据编号和原文。函数只能返回尚无依据的要点下标元组，从 0 开始。系统检查下标是否有效、是否重复，再将对应要点写入 `limits.open_requirements`。接口不能新增证据、发起工具调用或修改运行预算。
- **发布**。每个事实行通过同一条校验路径。只有模型实际收到且与原文一致的段落才能作证。同一片段内最近的显式小节标题可补充技术名称，标题和正文分开保存字符位置。数值、时间单位和必要条件仍须在所引正文中核对。


### 8.76 引用核验与回答范围

以 support-rag-v3 固定本次提示和发布协议。校验每个引用与实际交付的正文，分别保留字符坐标。先尝试由直接证据独立支撑，再判断两个片段能否共同支持。保留旧检查点逻辑、调用上限和检索方式。缺证资料和核验字段均来自一次规划，字段只用于澄清。


### 8.77 结构化检索与父段定位

新增 `parent_child_v1`。原生无页码文本按标题出现位置、定义范围和连续原文分组。子块含上下文最多 256 tokens，父段最多三个子块，正文最多 768 tokens。仅子块进入索引，父段通过版本和起止字符定位。最多补两条同父邻文。表格和有页码或定位的内容保持既有处理，旧版章节窗口单独兼容。

完整标识符和通用分词共用 PostgreSQL GIN 索引。查询与入库使用相同的标识符编码，优先保留完整命中，经混合检索统一重排。所有路径复用既有权限与索引状态过滤。模型调用轮数不变。


### 8.78 发布时核验连续原文

以 support-rag-v4 保存新发布协议。单段证据优先。只用已送达的原文，回查相邻编号、文档版本和坐标，同一参数定义内最多核对两个相邻段。时长核对限于同一段内直接附注的等价表达。旧协议的运行和恢复逻辑独立保留，不增加模型、检索或重排请求。


### 8.79 结构化默认值与统一发布检查

新建 support-rag-v5 发布协议。在原有一次生成中使用带 subject、relation、value、evidence 和可选 unit 的单行 JSON 表达默认值。只按程序核验过的事实生成默认值正文。自由文本、旧三元组、单段与双段引用统一在进入流之前核验。判定支持、冲突和证据不足三种情况，保留第四版检查点，不增加模型请求。


### 8.80 单次复核未通过引用检查的文档事实

semantic_review 复用第五版规划、检索和生成，按运行保存模式。复核仅接收问题、候选和已送达的局部原文，程序验证返回行号、引文和文本，按原文坐标展示。复核受决策预算和操作日志约束，不叠加另一轮模型审稿。常规 semantic 保持原行为。


### 8.81 文档复核第二版

新 semantic_review 运行冻结第二版复核协议。把证据选择与模型判定分开。引用段验证通过后，仅在定义结构或共用技术名称可确认时补入近邻段，保持原始位置。每题一次结构化判定，回复只含行号与结论。旧检查点继续使用原复核协议，默认 semantic 不变。

### 8.82 父段候选的名称与原句

在 semantic_review_parent 模式下，绑定器按已送达的同一子块核对方法介绍与直接证据，保留原始坐标。校验器独立核对带下划线的名称，拒绝从相邻代码或背景借用字段和值。只交付原句的候选不参与本地降级。复核按最终文字检查重复与覆盖。离线回放使用冻结摘要和独立的必答点标注，缺少新判定不得沿用旧判定冒充新结果。

对独立的返回值小节，若仅缺一个无参写法的方法名，限定同一已送达子块内连续段号，回查紧邻的调用或同一方法的语法段。标题只用于排除歧义。追加一个真实出处并复用原有硬校验，不能借该段补齐其他字段。新候选必须经过整答复核，两处出处均可回查，本地降级时跳过。

方法介绍仅用来确认归属，不作为可替换返回值的原句。出现其他调用或另一个返回值标题时停止回查。

### 8.83 直接证据与补充出处

若草稿仅引条件句，允许补上同一子块内紧邻且唯一的布尔声明。核对属性与访问器名称，按下一属性边界截断检查范围，禁止借初始值证明效果。仅可由语义复核保留原草稿，不能用声明替换条件。

整答复核原句许可表在父段模式排除以省略号结尾的片段，回放判定仍需匹配可用的原句编号。

限定函数名只规范化已核对声明中点号后的排版空格。布尔属性以相邻声明、配对的读写方法和同句双分支为界，保留属性名及直接段原句，拒绝跨字段和不完整条件。

仅在 `semantic_review_parent` 启用。先检查引用、保密与展示格式。可修复的主体缺失只补一个已送达段，限制在同一子块的语法或属性定义，或同一已验证父段内原文连续、无歧义的函数声明。补入的说明只能证明主体，不能补值。比较运算符和默认值在直接段核验，矛盾与无法核验分开记录。复核只见获准候选，组装按实际保留或授权原句核对覆盖，发布时复查原始坐标。新增候选退出本地降级路径。检索、默认配置与调用轮数不变。

### 8.84 缺证追问的记录与字段

在 `semantic_review_parent` 的一次规划中，`ParentRetrievalPlan` 继承 `FullRetrievalPlan`。只有缺证追问使用新增的 `alignment`，表示原始记录需要如何配对。由服务端把一个已知类别转成固定的比较条件，未知或缺省值不附加条件。其余意图不使用该字段。保留旧模式的请求协议。

`missing_evidence` 记录来源，`evidence_requirements` 记录必要原始观测。服务器对公开字段逐项做既有安全校验，过滤明确的待求结论和重复信息，保留能区分的原始测量字段，统一渲染追问并保存同一份决策。过滤后没有有效内容时仍保持 `awaiting_input`。其他模式、文档及混合检索、澄清和恢复路径不变。

父段规划单独说明如何沿用历史用户提供的事实，明确区分已知值、仍需读取的值、可据此推算的值。对整项明确要求用户计算、推断或去重统计的字段予以过滤。保留实测计数、原始返回值和记录中实际存在的差值读数。资料名中的字段枚举只做完整名称匹配，不能吞掉另一个字段。

配对类型是模型建议。程序结合问题和通过校验的字段排除矛盾提示，区分样式优先级和空间遮挡、页面尺寸与采样序列。边界检查和并发判断若只给出单侧记录，补足边界或读写时序。缺少逐项证据的条件计数使用可关联的记录。只补充固定短语，不把问题文本拼回追问，不新增调用。

### 8.85 分离现场限制与事实核验

在父段模式的单次规划中分别处理文档检索与现场需求。缺口不充当文档证据，按问题与受限类型生成文字。用户和模型的自由文本不直接进入缺口。仅将明确等价的格式差异送复核，核对同一来源中的声明与直接证据，保留原坐标。新增候选不得在复核失效时直接发布。

当原问可明确分为一个现场子问和一个知识子问时，召回仍保留原问和合法扩展，单次重排仅用原问中的知识子问。分句有歧义时保留原问。仅限父段模式，不扩大候选数或上下文预算。

父段模式中，混合问题在既有直接命中名额内为有效的单条扩展保留首个召回结果。对错误的跨条引用，只有原条无可选引文、编号存在于同次复核且剩余判断和覆盖关系能完整复验时，才可删除该条并将涉及的覆盖降级。禁止替换为其他引用、恢复被拒绝的句子或把删除后的覆盖记为完整。无法复验仍按整答失败处理。

父段检索对关键字面量做有界预选，融合去重前后和重排后的直接选择都保留低频精确匹配的机会。原问优先，扩展只提供检索线索。复用已有词项索引、可见性过滤和同一快照，重排最多 30 块，直接上限和补充预算不变。结构核验仅允许在同一已送达子块内补齐可验证声明，保留原文区间，必要时仅送审带条件的原句。复核、撤销重验、降级及缺口判定沿用原协议。

### 8.86 父段模式的子问、原文与核验

将检索扩展、内部要点、公开追问分别校验。保持原有扩展隐私限制和每项长度上限。按同版本实际覆盖区间判断补充价值，短块不得屏蔽含新增正文的长块。引用只能在已送达且可核对的原文内补齐，必须复验所有新增区间。标明直接对应的声明与样例，冲突、缺主体、顺序不符、跨条目借值不能放行，新恢复的候选不参与未复核降级。评测输入按 DOM 顺序保存重复输出及代码内部标记，记录来源和坐标。

### 8.87 版本说明与最小引文

父段模式在当前用户可见、当前生效、索引配置一致的资料中，按原问中的技术名限定版本变化说明的补充范围。使用同一事务，复用已有重排和上下文预算。依靠同段或相邻的唯一声明定位参数，检验精确的数值、范围顺序与比较方向，优先保留足以直接回答问题的原句。新增的引文均须通过同次整答复核，复核失败时不发布任何新增候选。

在合并版本候选时，重叠段须包含版本块的完整文本才能代替该块。版本提示和版本号按同一行匹配，防止独立标题和另一行里的初始版本占用变更记录的名额。常规分支与预算不变。
