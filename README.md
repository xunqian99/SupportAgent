#                                                             SupportAgent

面向技术支持与排障场景的 **可核验 RAG + 只读 MCP 诊断 Agent**。基于 **FastAPI · LangGraph · PostgreSQL/pgvector · Celery/Redis · MCP · React/TypeScript** 构建，提供从文档结构化解析、混合检索与精准溯源，到多轮上下文压缩、有界工具调用与断线可重放流式输出的全链路实现。

---

[阶段成果与评测体系](docs/SUPPORT_AGENT_STAGE_REPORT.md) · [两轮新资料盲测与失分分析](docs/SUPPORT_AGENT_AB_RESULTS.md) · [优化路线](docs/SUPPORT_AGENT_OPTIMIZATION_ROADMAP.md) · [评测题库与运行记录清单](docs/SUPPORT_AGENT_EVAL_INVENTORY.md)

## 核心特性

- **可核验文档解析与混合检索（Evidence-Grounded RAG）**
  - 支持 Markdown、TXT、网页与 PDF（Docling + RapidOCR / pypdf）结构化解析与分级分块，解析结果绑定不可变版本、Artifact SHA-256 与原文 Unicode 字符区间。
  - 基于 PostgreSQL `pgvector`（1024 维 `text-embedding-v4`）+ `jieba` 中文分词全文索引 + RRF（倒数排名融合）+ 可选 `qwen3-rerank` 重排；按 `owner_id` 与资料版本严格隔离检索作用域。
  - 生成阶段执行双重引用校验：只有本轮证据目录 `evidence_catalog` 中逐字通过原文比对的 `[D*]` / `[O*]` 才允许保留引用，拦截虚构引用与跨轮引用混用。

- **多轮记忆、上下文预算与无损压缩**
  - **显式确认上下文**：支持按会话版本乐观锁（`expected_context_revision`）更新 `environment_id`、`service_id`、`component_version` 与 `time_range`（最长 1 小时），切换上级环境时自动级联清理下级范围。
  - **12,000 Token 精确预算与逐级降级**：使用本地固定 Qwen Tokenizer 估算请求总大小；最近 11 条历史消息保留原文（同时屏蔽历史 `[D*]` 编号），更早轮次进入 `history_summary` 摘录压缩，无关键词命中时优先保留尾部数字/配置实体区间，确保纯指代追问不断裂。
  - **观察无损折叠与超限裁剪**：多条同环境工具观察自动采用 `shared-environment-v1/v2` 与 `observation_aliases` 无损折叠；超大日志按相关任务 ID 优先保留关键行并提取 `shared-fields-v1` 公共字段；单条原始观察严格限制在 64 KiB 内。

- **有界 ReAct 规划与只读 MCP 诊断**
  - LangGraph 显式 8 节点状态图驱动（`load_context` → `decide` → `validate_action` → `execute` → `persist_observation` → `compose_stream` → `validate_evidence` → `finalize`），模型仅返回受严格 Pydantic Schema 约束的动作（`retrieve` / `call_tool` / `clarify` / `finish`）。
  - 集成 6 个强类型只读诊断 MCP 工具（`get_service_health`、`get_queue_status`、`get_worker_status`、`check_database_connection`、`get_recent_logs`、`get_dependency_status`），强制校验环境归属、服务范围、时间窗与 `additionalProperties: false`；参数越界时在本地拒绝并通过单次 `action_feedback` 引导模型自我纠错。
  - 提供独立隔离靶场 **SupportLab**（[lab/](lab/)）：包含完整 `HTTP API → Redis → Celery → 下游服务 → PostgreSQL` 业务链路及独立的故障注入/复位控制面（Agent 无任何写控制权）。

- **先落库后推流与弱网/故障恢复**
  - 流式回答的首段立即落库，后续增量每满 64 字符或等待约 50 毫秒就合并写入。增量与状态事件先写入 PostgreSQL 并分配单调递增 `seq`，SSE 端点（`/api/v2/runs/{run_id}/events`）按 `after_seq` / `Last-Event-ID` 追赶重放。
  - 前端 `SupportRunStream` 具备指数退避重连（`1s → 15s` ±20% 抖动）、`409` 自动拉取 `/snapshot` 游标对齐、`15s` 半开连接心跳超时看门狗、`401/403/404/422` 快速止损及连续断网次数上限保护。
  - 后台运行采用事务 Outbox、Worker 租约（Lease）与心跳、Attempt Fencing 及幂等操作日志（`SupportGraphOperation`），支持运行取消、安全 `resume` 与 `retry`，并可导出 Markdown / HTML 诊断报告。

---

## 系统架构

```mermaid
flowchart LR
    UI["React 工作台<br/>(SupportRunStream / Snapshot)"] -->|HTTP + SSE| API["FastAPI 服务<br/>(:18100)"]
    API --> PG[("PostgreSQL 17 + pgvector<br/>业务表 / Outbox / Checkpoint")]
    PG -->|Outbox 派发| Q["Redis + Celery<br/>(:56380)"]
    Q --> ING["导入 Worker<br/>Docling / OCR / 分块 / 向量化"]
    Q --> AG["诊断 Worker<br/>LangGraph ReAct + ContextBuilder"]
    ING --> PG
    AG --> RET["混合检索 + 重排<br/>Vector + Full-Text + RRF"]
    RET --> PG
    AG -->|Streamable HTTP| MCP["只读诊断 MCP<br/>(:18201)"]
    MCP --> LAB["SupportLab 隔离靶场<br/>独立 PG / Redis / 下游服务"]
    AG -->|Chat / Embed / Rerank| LLM["百炼模型服务<br/>qwen-plus / text-embedding-v4 / qwen3-rerank"]
    PG -->|seq 持久化事件| SSE["SSE 断点续传"]
    SSE --> UI
```

### 一次问题如何得到答案

以“任务为什么一直在排队”为例，手册可以说明路由配置，现场队列和 Worker 状态则需要在已确认的环境中重新采样。两类证据分开记录，最终回答只引用本轮核验过的内容。

```mermaid
flowchart TD
    Q["问题、对话历史与已确认环境"] --> Scope{"支持范围"}
    Scope -->|已确认环境、工具或现场附件| T["保留诊断图、只读授权与取证预算"]
    Scope -->|首轮纯文档| FAQ["已审核 FAQ · Redis 精确命中或 BM25 选候选"]
    FAQ -->|唯一已审核问法| Verify{"当前用户、版本和原文有效？"}
    Verify -->|通过| Direct["原文直答并附引用"]
    Verify -->|失效| P
    FAQ -->|未命中或仅相似| P
    Scope -->|多轮纯文档| P{"一次结构化决策"}
    P -->|寒暄| G["按历史回应"]
    P -->|缺记录或指代不明| Ask["向用户澄清"]
    P -->|资料问题| Plan["原问题 + 可选假设问题、子问题或回溯问题"]
    Plan --> V["读取向量缓存，批量生成缺失向量"]
    V --> DB["同一 PostgreSQL 快照内全文检索 + pgvector"]
    DB --> R["排名融合与重叠去重，最多 30 条"]
    R --> L["按配置全局重排，兼顾子问题和来源，最多 3 段"]
    L --> B{"核验原文与位置"}
    B -->|无有效证据| Missing["说明缺口"]
    B -->|通过| A["结合历史生成带段落引用的回答"]
    A --> Check["再次核验引用并保存"]
    Direct --> Check
    T --> Check
```

**默认生效**的优化包括双路检索共享数据库快照、候选只取必要字段、生成前后分别批量核验引用。无需迁移数据库或重建索引。

| 可选配置 | 默认值 | 用途 |
| --- | --- | --- |
| `SUPPORT_QUALITY_MODE` | `false` | 仅聊天 Worker 使用 Qwen4-Max、原生结构化决策、正文思考、查询规划、混合重排和引用校验。需要相应的模型权限，可能增加费用 |
| `SUPPORT_RAG_PIPELINE` | `semantic` | 纯文档问答默认使用第五版发布协议。`semantic_review_full` 对整份草稿做一次语义复核，`semantic_review` 只复核被拦下的合格候选。`semantic_v4`、`semantic_v3`、`semantic_v2` 和 `semantic_v1` 保留相应版本的回答流程，`legacy` 使用旧的检索规划和回答协议 |
| `SUPPORT_CHUNK_POLICY` | `section_window_v1` | 仅影响新解析的资料。`parent_child_v1` 按定义划分父段并检索子块，`block_v1` 保留单块模式 |
| `SUPPORT_QUERY_PLANNING` | `true` | 与 `SUPPORT_GROUNDED_ANSWERS` 同时开启时启用语义规划。关闭后使用原有动作协议 |
| `SUPPORT_FAQ_ENTRIES` | `[]` | 按用户登记已审核的提问和原文片段。空列表关闭 FAQ |
| `SUPPORT_FAQ_CACHE_TTL_SECONDS` | `0` | 已审核答案缓存有效期，0 关闭，最长 86400 秒。关闭缓存也可从数据库读取已登记答案 |
| `SUPPORT_QUERY_CACHE_TTL_SECONDS` | `0` | 重复查询较多时可设为 `300`。按用户、原始查询、模型端点与向量配置隔离，最长 86400 秒 |
| `SUPPORT_RETRIEVAL_SCHEME` | `hybrid` | 语义规划下 `auto` 仅在产生扩展查询时重排，`hybrid_rerank` 对所有非空候选重排。启用重排可能增加费用 |
| `SUPPORT_PARTIAL_GUIDANCE` | `true` | 决策步数耗尽、重复检索或结构化决策纠错失败时返回进度和下一步建议 |
| `SUPPORT_GROUNDED_ANSWERS` | `true` | 在显示前逐条核验文档摘录和读数，保留引用原句。设为 `false` 恢复普通文本流，单项检查及专用任务诊断仍使用各自的处理方式 |
| `SUPPORT_ANSWER_REVIEW` | `rules` | 本地检查部分证据错配。`model` 在有剩余决策额度时增加一次逐段复核。`off` 关闭这一步，保留显示前检查、编号和来源核验 |
| `SUPPORT_STATUS_SHORTCUT` | `true` | 单项健康、Worker 状态或数据库连接检查满足授权和范围要求时只取一次样，复杂诊断仍由模型规划 |
| `SUPPORT_REPEAT_GUARD` | `true` | 已两次取得相同有效读数后，遇到相同检查请求转入部分回答。保留显式轮询和需要不同时间点的比较 |

查询向量缓存只保存向量和校验值。FAQ 缓存单独开关，启用后会在 Redis 保存审核过的答案原文。两类缓存的键都不含问题明文，请保护 Redis 和持久化备份。缓存故障时分别回退到向量服务和数据库。Celery 投递仍依赖 Redis。

高质量模式会覆盖聊天 Worker 的上述六项设置，其他开关可独立配置。待活动运行结束，在 `.env` 中设置 `SUPPORT_QUALITY_MODE=true` 并重启 Worker。使用 Compose 时执行 `docker compose up -d --build --no-deps worker`。设为 `false` 并重启即可恢复。索引任务和 `/api/v2/search` 仍使用各自的配置。

#### 文档问答的检索策略

启用检索规划和引用回答，且没有现场工具、覆盖策略、确认环境或随附证据时，新问答默认使用 `support-rag-v5`。规划器会接收当前账户可检索的最多 48 个资料标题，以及预算内的对话历史。请确认标题适合发送给模型服务。一次结构化规划同时给出意图、检索方式和待核实的要点。缺少现场资料时，可在同一请求中给出所缺记录和核对所需的最少字段，例如用于去重的脱敏编号。原问题始终参与文档召回，查询改写只用于检索。无效的检索扩展回退到原问题。

第五版在原有的生成请求中，让模型单独列出参数名、默认值、单位和引用编号。服务端从已送达的手册原文独立提取声明，核对后再把结论发到回答流。例子中出现的 `True` 不能推翻同一参数的 `Default: Disabled`。核验事件 `answer.fact_checks` 记录行号、判定、原因和引用编号。非标准句式可能无法识别。[查看默认值核验范围和测试结果](docs/RAG_QUALITY.md#第五版默认值核验)。

第五版继续支持[同一参数的相邻段落和括号等价时长](docs/RAG_QUALITY.md#第四版回答发布回放)。这些检查都在本地完成，不增加模型调用。旧检查点按创建时的版本恢复。需要回退新问答时，可设置 `SUPPORT_RAG_PIPELINE=semantic_v4` 并重启聊天 Worker。

设置 `SUPPORT_RAG_PIPELINE=semantic_review` 并重启聊天 Worker，可在第五版文档回答发布前复核被拦下的普通事实。此模式先缓冲本轮正文，因此首段显示会变晚。服务端先确定每个完整候选句对应的原文区间。有符合要求的句子时，额外向当前模型发送原问题、最多四条候选及对应的局部原文，消耗一次决策预算。不重复检索，不叠加发布后的模型复核。模型仅按行判断整句，不能删改条件或指定其他引用。通过的句子补在原正文前。失败时保留原回答。事件 `answer.publication_review` 记录行号、判定和证据段号。[查看协议及限制](docs/RAG_QUALITY.md#第二版整句复核)。

要同时检查草稿中已经放行的推断和遗漏的要点，使用 `SUPPORT_RAG_PIPELINE=semantic_review_full` 并重启聊天 Worker。每份有可核验候选的文档回答最多增加一次模型请求。正文在复核、组装和来源检查后才开始显示。切回 `semantic` 可关闭该流程。已有检查点继续使用原协议。[第三版整答复核与离线回放](docs/RAG_QUALITY.md#第三版整答复核)。

要启用[父段上下文补充](docs/RAG_QUALITY.md#父段上下文对照)，为导入和聊天 Worker 设置 `SUPPORT_CHUNK_POLICY=parent_child_v1` 和 `SUPPORT_RAG_PIPELINE=semantic_review_parent` 并重启。分块只影响新版本，同一来源重复上传相同字节会沿用旧版本。对照时请用独立资料库导入。该模式沿用整答复核，按子问题和剩余预算分配同父段的片段，不额外发起向量化、重排或复核请求。旧索引不会自动重切。

回答优先引用直接依据。两个段落共同解释同一接口时，分别展示各自的原文位置。数值、单位和必要条件须有直接出处。正文最多八条，前七条依次送出，最后一个位置优先留给排名靠前的证据。核验通过只能说明引用与关键字面信息可追溯，无法保证语义完全正确。见[第三版离线回放](docs/RAG_QUALITY.md#第三版回答发布回放)。

| 事件中的 `strategy` | 使用方法 |
| --- | --- |
| `direct` | 直接检索清晰的原问 |
| `hypothetical` | 加一个资料可能直接回答的问题，补上指代或手册术语 |
| `subquestions` | 加两到三个独立子问题，合并后优先保留各主题的候选 |
| `step_back` | 加一个简化问题，检索具体场景背后的原理 |

一次规划最多生成四个检索输入，未缓存的输入合成一批向量请求。正文检索在同一数据库快照内执行 PostgreSQL 全文排序和向量召回。融合后对同版本的重复或高度重叠片段去重。开启重排时按原问题统一重排一次。

| 待核实要点数和扩展查询数中的较大值 | 按最终排名保留的直接命中上限 | 含章节上下文的总上限 |
| --- | --- | --- |
| 0 或 1 | 3 | 5 |
| 2 | 5 | 7 |
| 3 或 4 | 6 | 8 |

默认的 `section_window_v1` 在同一用户、同一当前版本内，最多补充两个具有相同标题路径的相邻原生文本片段。选用 `parent_child_v1` 时，原生无页码文本的子块含标题前缀最多 256 tokens。父段最多包含三个子块、768 tokens 正文，通过版本内原文区间定位，只补同父段的邻文。HTML 定义列表按定义边界分组，嵌套的普通参数列表随定义保留。表格、PDF 和带定位的片段沿用原策略，不参与父段扩展。直接命中排在前面，每个片段独立编号和核验。

全文检索继续使用 jieba，另将下划线名称、限定名、驼峰名称和长选项编码为 PostgreSQL 能完整保存的词项。严格查询无结果时，最多为完整命中优先保留 10 个位置，剩余位置按全文相关度填充。两路融合和重排次数保持不变。旧库可按版本单独刷新词项，不需要模型密钥，不会重新向量化。

```powershell
uv run --frozen python -m techresearch.cli support-refresh-terms --username "资料所有者" --version-id "资料版本ID"
```

可以重复传入 `--version-id`。命令会更新所选版本的全文索引并改变索引指纹。若需保留旧实验条件，请在独立副本上运行。相同资料的重复上传会沿用原版本，不会切换分块。要试验父子分块，请在隔离库中配置策略并重新导入原始文件。若启用向量检索，新分块需要重新向量化并可能产生费用。[查看离线对照与适用范围](docs/RAG_QUALITY.md#结构化分块与完整标识符检索)。

可通过 `retrieval.completed` 的 `ranked_count`、`context_count` 查看直接命中和章节补充的数量，再用 `context.built` 中的 `catalog_selection.actual_document_ids` 确认实际送入回答模型的证据。默认不启用自主反思或多轮检索。验证方法和适用范围见[离线回放记录](docs/RAG_QUALITY.md#单轮语义检索离线回放)。

#### 登记已审核 FAQ

选取一段能独立作答、长度不超过 2000 字的已入库原文，从检索结果取得 `chunk_id`，确认所属用户并人工核对所有同义问法。把下列示例中的两个 ID 换成实际值，写入部署使用的 `.env` 并重启 Worker。可只登记问法并保持缓存关闭。

```dotenv
SUPPORT_FAQ_ENTRIES='[{"owner_id":"用户ID","chunk_id":"原文片段ID","questions":["订单撤销期限是多久？","订单可以在 7 天内撤销吗？"]}]'
SUPPORT_FAQ_CACHE_TTL_SECONDS=300
```

只有无历史的首轮提问能直答。忽略首尾空白后，问法必须唯一指向该用户的一个已审核片段，且来源仍属于当前版本。Redis 可命中同一问题或同一片段的已审核别名，每次仍核对权限、原文和位置。来源换版后需审核新片段并更新登记。未登记的近似问法可以通过 BM25 增加候选，分数不代表答对概率。模型生成的回答不会自动写入 FAQ。

点击「查看引用」可以查看文档原句和字符位置，展开「完整片段」可查看上下文。位置按解析后正文的 Unicode 字符从 0 开始，包含起点，不含终点。旧引用和没有原句位置的专用回答仍展示完整摘录。运行采样单独显示环境、工具、时间和采样编号。

部分回答可在正文下方展开「回答限制」。会话下载、Markdown 和 HTML 报告也包含这些提示。原句匹配可以验证文字出处，不能保证解释准确。复核不会改写已发布的正文。变更开关前请先结束活动运行，再重启 Worker。详见[回答质量优化方案和验证记录](docs/ANSWER_QUALITY_PLAN.md)。

任务诊断保留独立的取证图。旧检查点沿用原回答协议，无需重建索引。要对照旧的目录检索和相邻段落补充流程，可切换到 `SUPPORT_RAG_PIPELINE=legacy`。以下历史分数仅适用于当时的旧版本。

[第十六轮已知题实测](docs/ANSWER_QUALITY_RESULTS.md)在高质量模式下严格通过 **55/60（91.67%）**，第十二轮为 51/60。另测的 12 道文档题从 9/12 降至 **6/12**。两组题目均已曝光，真实模型生成、AI 复核，诊断用历史工具回放。未验证新问题或生产环境达到 90%。默认配置未切换。参见[逐题数据](docs/answer-quality-definitions.csv)和[启用条件与验证步骤](docs/ANSWER_QUALITY_PLAN.md)。

打开长会话会定位到最新消息。上翻阅读历史时暂停自动滚动，回到底部后继续跟随新回答。断线恢复按序号分批读取积压事件，每次最多读取 64 条，追上后恢复正常轮询。

---

## 目录结构

```text
.
├── src/techresearch/
│   ├── api.py                   # FastAPI v1/v2 接口与 SSE 事件流端点
│   ├── worker.py                # Celery 任务与 Outbox 调度 / 恢复扫描
│   ├── providers.py             # 百炼大模型、Embedding 与 Rerank 适配器
│   ├── storage.py               # SQLAlchemy 数据模型定义
│   ├── support/                 # SupportAgent 核心子系统
│   │   ├── agent.py             # 动作契约 (AgentAction) 与 ReAct 引擎入口
│   │   ├── graph.py             # LangGraph 8 节点状态图与系统提示约束
│   │   ├── context.py           # 确认上下文校验与环境目录 (EnvironmentCatalog)
│   │   ├── context_budget.py    # 12k token 预算控制、历史摘要与逐级裁剪
│   │   ├── observation_encoding.py # shared-environment-v1/v2 无损编解码
│   │   ├── retrieval.py         # 中文分词、pgvector、RRF 融合与重排
│   │   ├── answer.py            # 证据目录构建与引用位置/原文校验
│   │   ├── diagnostic_mcp.py    # 只读 MCP Server/Client 与响应大小限制
│   │   ├── mcp_client.py        # 作用域绑定、脱敏与有界调用重试
│   │   ├── events.py            # 会话/消息/事件存储与 REPEATABLE READ 快照
│   │   ├── streaming.py         # 先落库后推流运行时与状态监视
│   │   ├── runtime.py           # 租约认领、心跳续期与历史消息加载
│   │   └── recovery.py          # resume / retry 恢复与幂等检查
│   └── supportlab_*.py          # 独立 SupportLab 靶场业务、探针与故障控制模块
├── web/                         # React + TypeScript + Ant Design 工作台
├── lab/                         # SupportLab 独立 Docker Compose 与环境模板
├── data/support-agent/
│   ├── manuals/                 # 6 份 SupportLab 运行与排障手册
│   ├── sample-pack/             # 一键导入的 4 份快速演示摘录
│   ├── parser-fixtures/         # 文字型 / 扫描件 PDF 解析测试夹具
│   └── evaluation/              # 60 题评测数据集与参考证据清单
├── migrations/                  # Alembic 数据库迁移脚本
├── scripts/                     # 初始化、语料导入与离线评测脚本
├── tests/                       # 后端单元、PG/Redis 集成、MCP 与契约测试
└── docs/                        # 需求 (PRD)、架构、交付状态、评测与部署文档
```

---

## 快速开始

### 环境前提

- **Docker** 与 **Docker Compose**
- **Python 3.12** 与 **uv**（本地开发/测试需要）
- **Node.js 22+**（前端开发/测试需要）
- 阿里云百炼（DashScope）API Key（用于 `qwen-plus`、`text-embedding-v4`、`qwen3-rerank`）

### 1. Docker Compose 一键启动主系统

在仓库根目录准备本地配置（密钥仅保留在 `.env`，已加入 `.gitignore`）：

```powershell
Copy-Item .env.example .env
# 编辑 .env，填入 DASHSCOPE_API_KEY=...
```

启动 PostgreSQL（pgvector）、Redis、迁移初始化、API、Worker、Beat、Recovery 监控与 Web 前端：

```powershell
docker compose up -d --build
docker compose ps
```

启动完成后访问：

| 服务 | 地址 |
|---|---|
| Web 工作台 | http://127.0.0.1:15173 |
| FastAPI 接口文档 | http://127.0.0.1:18100/docs |
| PostgreSQL (pgvector) | `127.0.0.1:55433` |
| Redis | `127.0.0.1:56380` |

> 提示：进入 Web 工作台注册并登录后，可在右侧资料库点击「**导入示例资料**」快速体验 `sample-pack`，或通过 `/api/v2/sources` 导入 [manuals/](data/support-agent/manuals/) 中的完整手册。

### 上传后如何确认聊天能使用文档

工作台左侧文档库显示当前版本的检索状态。解析完成后先建立全文索引，Worker 再尝试调用向量模型。刚上传时可以点文档库旁的刷新按钮查看进度。

| 显示状态 | 含义和操作 |
| --- | --- |
| 解析中、解析失败 | 当前没有可用于检索的成功版本。检查文件格式和导入记录 |
| 仅可关键词检索 | 全文搜索已可用。稍后刷新，若仍未完成，可以在预览中手动建立向量索引 |
| 模型未配置，可关键词检索 | 检查 API 与 Worker 的模型配置 |
| 需重建向量索引 | 当前向量配置与存量索引不一致，可以在预览中重建索引 |
| 可用于聊天检索 | 当前版本符合聊天召回条件，具体问题能否命中还取决于检索结果 |

刷新状态不调用模型。手工建立或重建索引可能产生模型费用，版本在操作前被替换会收到冲突提示。若同一来源的新版本解析失败，默认检索继续使用之前成功的版本。

### 2. （可选）接入 SupportLab 只读诊断靶场

如需体验实时 MCP 工具诊断（检查服务健康、队列深度、Worker 状态、数据库只读连接与时间窗日志），可按 [lab/.env.example](lab/.env.example) 启动隔离靶场，并在主项目 `.env` 中配置 `SUPPORT_ENVIRONMENTS` 与 `SUPPORT_MCP_CONNECTIONS`（将 `owner_ids` 绑定到你的登录账号 UUID）。注意保持控制凭据与 Agent 隔离。

在已有会话中点击输入框下方的 **现场诊断**，选择有权访问的环境。可选服务、组件版本及最长一小时的本地时间范围。点击 **确认范围** 或 **清除范围** 后，改动随下一条消息保存。此后同一会话沿用已保存的范围。如果另一窗口已修改范围，请核对最新值再确认。普通问答无需打开面板。

### 3. 查看运行指标

执行结束后，展开本次运行最后一条消息下的 **运行指标**。耗时从 Worker 开始执行算起，不含排队时间。模型调用按供应商请求尝试统计，缺失的用量单独列出。还可以查看查询向量缓存及各类检索次数。恢复执行后只显示当前尝试的数据。旧记录、提前取消或由其他进程结束的运行可能没有指标。

---

## 本地开发与测试

### 准备本地依赖与 Tokenizer

```powershell
uv sync --frozen
uv run --frozen python -m techresearch.cli support-prepare-resources --kind tokenizer
```

### 运行后端测试与 Lint

后端测试使用独立测试库（`research_test`），会重建测试表，**请勿与线上验收库混用同一端口**：

```powershell
$env:RESEARCH_TEST_DATABASE_URL = 'postgresql+psycopg://research:research@127.0.0.1:15434/research_test'
uv run --frozen ruff check src tests
uv run --frozen pytest -q
```

### 运行前端开发与测试

```powershell
Set-Location web
npm ci
npm run dev      # 本地开发服务器
npm run build    # TypeScript 类型检查 + Vite 生产构建
npm test -- --run # Vitest 单元与组件回归测试
```

---

## 评测与验证说明

- **离线质量回归**可用 `python scripts/rag_quality.py --demo --k 3` 运行合成样例。已有历史归档时，使用 `python scripts/rag_quality.py --v24 artifacts/support-agent/S6` 复算检索排名、整答引用支持和无据断言。历史数据只反映当时的版本。自定义输入格式和指标分母见[离线评测指南](docs/RAG_QUALITY.md)。
- **工程与功能回归**覆盖文档导入发布、混合检索、引用核验、多轮上下文、MCP 工具边界与断线恢复。前端 Vitest 覆盖首次连接超时、事件重放、资料就绪状态、诊断范围和运行指标。[近期验证记录](docs/ROADMAP.md#762-使用与评测prd-589arch-834)
- **真机与探索性评测**：关于 `v25/v15` 真实模型 8-run 诊断验收、真实浏览器五流程与空卷部署验证，以及 `v24` 60 题检索/诊断 AI 探索性对照指标，详见 [交付状态](docs/DELIVERY_STATUS.md)、[验收入口](docs/ACCEPTANCE.md) 与 [AI 评测说明](docs/AI_EVALUATION.md)（正式人工评审流 `human_review_performed=false` 尚待签署；本地运行生成的 `artifacts/` 与 `output/` 目录默认通过 `.gitignore` 排除在仓库外）。

---

## 文档导航

| 文档 | 内容说明 |
|---|---|
| [docs/PRD.md](docs/PRD.md) | 产品需求、角色边界与 R01–R16 验收标准 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 架构决策、数据模型、RAG/ReAct/MCP 与恢复协议 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 分阶段开发路线与测试追踪 |
| [docs/DELIVERY_STATUS.md](docs/DELIVERY_STATUS.md) | 当前交付状态与验收证据索引 |
| [docs/EXPERIMENTS.md](docs/EXPERIMENTS.md) | 评测协议与对照实验说明 |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | 部署范围与空卷复验说明 |
| [docs/INTERVIEW.md](docs/INTERVIEW.md) | 项目技术亮点与常见架构追问参考 |
