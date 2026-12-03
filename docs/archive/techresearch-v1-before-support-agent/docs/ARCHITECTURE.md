# TechResearch 技术与架构 · v1

## 1. 开源参考与独立实现边界

以下资料于 2026-11-21 核查。参考机制，不复制整个产品；不声称完成其同等能力。

| 参考 | 机制 | 本项目实现及取舍 |
|---|---|---|
| [Open Deep Research](https://github.com/langchain-ai/open_deep_research/blob/main/src/open_deep_research/deep_researcher.py) | supervisor 分解、researcher 子图并行、压缩、迭代限额 | LangGraph 显式计划确认、独立子图上下文、结构化发现；限 3 子题、2 并发。该库已于 2026-08-21 归档，仅作架构参考 |
| [Onyx](https://github.com/onyx-dot-app/onyx) | 多来源接入、资料元数据、权限与混合检索 | 自建小型来源/版本/分块模型、用户过滤；不实现其企业连接器与索引集群 |
| [RAGFlow](https://github.com/infiniflow/ragflow) | 结构分块、召回重排、引用定位 | 保留标题/页码与字符区间，原始资料快照；不做 OCR/复杂版面识别 |
| [GitHub MCP](https://github.com/github/github-mcp-server) | 官方仓库工具、只读与工具白名单 | stdio 固定版本二进制，GITHUB_READ_ONLY=1，白名单 get_file_contents/search_repositories/list_releases；无 Docker socket |
| [pgvector](https://github.com/pgvector/pgvector) | HNSW、过滤与 iterative scan | 1024 维向量、PG 中文分词全文、RRF；ts_rank_cd 不是 BM25，实测后再调索引 |
| [Langfuse](https://github.com/langfuse/langfuse) | 模型与工具 tracing、实验 | 可选 callback；核心审计和实验记录留在自己的 PG，观测故障不能丢任务 |

## 2. 组件与版本策略

Python 3.12 + uv 锁文件。FastAPI/Pydantic 边界校验；SQLAlchemy+Alembic 迁移。LangGraph 管编排与 PG checkpoint，LangChain 管模型适配；不再叠加其他 Agent 框架。Celery/Redis 只投递任务，PG 为事实源。React+TypeScript+Ant Design 工作台。

模型默认百炼北京：qwen-plus，enable_thinking=false；text-embedding-v4 1024 维；qwen3-rerank。独立 HTTP/模型适配器，禁止业务层直接取环境密钥。记录实际模型名、维度、温度及 endpoint；不在日志记录密钥。参考：[Qwen](https://help.aliyun.com/zh/model-studio/qwen-plus)、[Embedding/Rerank](https://help.aliyun.com/zh/model-studio/embedding-rerank-model/)、[Tavily](https://docs.tavily.com/documentation/api-reference/endpoint/search)。

本地独立 Compose 项目 techresearch：PG 55433、Redis 56380、API 18100、UI 15173。不修改旧 ITDesk、text2sql 服务。生产环境单独配置 HTTPS、密钥、备份。

```mermaid
flowchart LR
 UI[React 工作台] --> API[FastAPI / 用户与版本校验]
 API --> PG[(PostgreSQL / pgvector)]
 API --> Q[Redis / Celery]
 Q --> W[Worker / 租约与预算]
 W --> G[LangGraph / 研究子图]
 G --> M[百炼模型适配器]
 G --> T[Tavily / 网页 / GitHub MCP]
 G --> R[检索 / 证据核验 / 报告]
 G --> PG
 W -. 可选观测 .-> LF[Langfuse]
 PG --> SSE[持久化事件 / SSE]
 SSE --> UI
```

## 3. 状态与恢复

```mermaid
stateDiagram-v2
 [*] --> queued
 queued --> planning
 planning --> needs_clarification
 needs_clarification --> queued: 补充
 planning --> awaiting_confirmation
 awaiting_confirmation --> researching: 确认计划版本
 researching --> checking
 checking --> researching: 缺口且剩余轮次
 checking --> completed
 checking --> partial: 缺口或预算耗尽
 researching --> cancelled
 researching --> failed
 researching --> timed_out
 failed --> queued: 显式恢复
 timed_out --> queued: 显式恢复
 partial --> queued: 显式恢复
```

顶层图：plan → interrupt(人工确认) → research → check → 补查/compose。研究子图：select_tool → acquire → compress。并发子题使用不同 checkpoint namespace、局部消息；只合并 findings/evidence/gaps，不合并原始工具消息。业务状态与人工确认保存在 PG；graph checkpoint 存储节点结果供恢复。

任务采用事务 outbox：创建/确认/恢复与待投递记录同事务，独立 dispatcher 重投。worker SELECT FOR UPDATE 领取任务、写 lease_token 与 lease_until，心跳续约；重复消息不能再领未过期租约。所有写入检查租约 token，防旧 worker 覆写。acks_late+worker_lost 重投；过期租约由恢复扫描重新排队。外部请求至少一次，不能声称恰好一次；资料 hash 去重，节点结果 checkpoint 降低重复模型开销。取消原子写状态，工具前后检查；网络超时小于任务预算。恢复保留总工具计数，创建新 attempt 与新执行时间窗，保留前序事件和来源。

## 4. 数据模型与不可变约束

所有业务表有 user_id（或经 research/source 的归属联查），服务层显式过滤。

| 实体 | 核心字段及约束 |
|---|---|
| users | UUID、用户名唯一、密码 hash；会话 bearer token hash/过期时间 |
| sources | 用户、URI、标题、软删除时间；用户+URI 唯一 |
| source_versions | source、content_hash、正文、原文件摘要/类型、fetched_at；source+hash 唯一，不可变 |
| chunks | version、section/page、start/end、text、embedding vector(1024)、tsvector；位置以规范化正文为准 |
| researches | 用户、问题/约束、状态、计划 JSON+版本、预算、attempt、lease、错误与模型配置 |
| findings（checkpoint JSON） | research thread、子题、压缩结论、evidence JSON、gap；由LangGraph的PG checkpoint保存，首版未重复建独立findings表 |
| events | research、单调递增 ID、类型、payload、时间；SSE id 对应此主键 |
| reports | research、版本号唯一、执行编号幂等、结构化报告、Markdown/HTML、引用核验结果；追加不覆盖 |
| outbox | research、投递键、投递时间、下次重试；避免 PG 写入后 Redis 投递丢失 |
| experiments | config、snapshot、split、case、scheme、指标/用量/错误；失败也记录 |

模型不生成裸的引用编号：每份 Evidence 必须含 chunk_id、version_id、quote、start、end。服务验证 quote == saved_text[start:end] 且 chunk 区间包含此证据。报告历史不随资料更新或软删除改变。

## 5. 导入、检索与证据链

下载公开白名单域名 → DNS 地址验证与固定解析（禁私网/回环/链路地址，逐跳检查，默认拒绝重定向）→ 大小/类型检查 → 解析 HTML/Markdown/文字 PDF → 规范化正文 → 章节或页码片段 → 内容 hash → 原文件与正文保存 → 子块约 600 token、重叠 80 → embedding → PG。

中文按 jieba 切词写入 simple tsvector；query 同样分词，websearch_to_tsquery。向量 top20 和关键词 top20，按 1/(60+rank) 做 RRF，最多30条送真实 reranker，正文取8；实验记录重排后的前10用于Recall@10，向量基线同模型/过滤条件top10。命中子块附带同版本、同章节的 parent_context，上限2000近似 token，包含命中区间；父上下文只辅助理解，合法引用仍限子块原文。旧资料的父区间为空时回退子块，不猜测历史章节边界。HNSW过滤召回下降需实验，配置 iterative_scan 并保留参数。

来源证据只从持久化 chunk 构造；压缩模型必须返回结构化发现和原文 quote。程序检查引用存在性/位置；语义支持、冲突是否真实由人工评测，模型仅辅助。证据检查将必答点缺失、无效引用和冲突作为定向检索输入。证据不足时生成 partial，列出缺口，不强行给推荐。

## 6. API v1（JSON，Bearer 认证）

| 方法 / 路径 | 行为 |
|---|---|
| POST /auth/register, /auth/login | 注册/登录；令牌不经 query string |
| GET /health, /configuration | 健康与配置布尔状态，不回显密钥 |
| POST /sources；POST /sources/upload | URL/文本、文件导入；返回状态/版本 |
| GET /sources；GET /sources/{id}/versions；DELETE /sources/{id} | 来源/版本与软删除 |
| GET /evidence/{chunk_id} | 保存原文、版本、章节/页码、位置 |
| POST /search | scheme、query、版本过滤，返回排序和分数 |
| POST /researches；GET /researches；GET /researches/{id} | 创建/列表/详情 |
| POST /researches/{id}/clarify | 补充答案后重新规划 |
| PUT /researches/{id}/plan | 编辑计划，expected_version 乐观锁 |
| POST /researches/{id}/confirm | 确认 expected_version，写 outbox |
| POST /researches/{id}/cancel, /resume | 幂等取消，合法状态恢复 |
| GET /researches/{id}/events | SSE，Last-Event-ID 续传，fetch stream携带授权 |
| GET /researches/{id}/reports；GET /researches/{id}/reports/{version} | 版本列表及 JSON |
| GET /researches/{id}/reports/{version}/download?format=md\|html | 导出，HTML 转义外部内容 |

错误：401 未登录、404 不存在或不属于本人、409 状态/版本冲突、422 输入、429 限流、503 配置缺失。分页、内容长度、文件大小均限制。SSE 不携带密钥和原始模型私密推理。

## 7. 预算与失败处理

程序独立计数，不接受模型增大限额；全任务并发共享计数和deadline，工具调用登记后才执行。模型调用单独记录 tokens/耗时，HTTP 超时、429 指数退避但计入限额。每次调用前后检查取消与租约。MCP 断开记录 tool_error，有限重连一次；无凭据不能假装成功。Langfuse 可选且失败不影响 PG 审计。

## 8. 验证边界

实验逐条结果中的 human_labels 可以为 null；未审核记录必须正常汇总，并保持语义质量指标为空。报告发布在事务内检查执行令牌、活动状态与租约到期时间；租约过期即拒绝写入，不能依赖随后才发生的故障回收。

字符位置统一为规范化正文的 Unicode code point 下标（左闭右开），前端定位不能直接使用 JavaScript UTF-16 下标切片，含 emoji 或扩展汉字时也必须高亮同一段原文。

真实 PG/Redis 集成、模拟 HTTP 故障和假模型测试用于逻辑；真实模型/工具另行 opt-in。120 题初始生成只能叫候选，未经用户人工审核不能标 gold；保留集运行需显式冻结。当前没有性能、支持率或召回提升结果。部署只面向本地演示，公开部署前检查 HTTPS、持久化、密钥与配额。
