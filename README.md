#                                                             SupportAgent

面向技术支持与排障场景的 **可核验 RAG + 只读 MCP 诊断 Agent**。基于 **FastAPI · LangGraph · PostgreSQL/pgvector · Celery/Redis · MCP · React/TypeScript** 构建，提供从文档结构化解析、混合检索与精准溯源，到多轮上下文压缩、有界工具调用与断线可重放流式输出的全链路实现。

---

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
  - 流式增量（每 64 字符）与状态事件先写入 PostgreSQL 并分配单调递增 `seq`，SSE 端点（`/api/v2/runs/{run_id}/events`）仅负责按 `after_seq` / `Last-Event-ID` 追赶重放。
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

### 2. （可选）接入 SupportLab 只读诊断靶场

如需体验实时 MCP 工具诊断（检查服务健康、队列深度、Worker 状态、数据库只读连接与时间窗日志），可按 [lab/.env.example](lab/.env.example) 启动隔离靶场，并在主项目 `.env` 中配置 `SUPPORT_ENVIRONMENTS` 与 `SUPPORT_MCP_CONNECTIONS`（将 `owner_ids` 绑定到你的登录账号 UUID）。注意保持控制凭据与 Agent 隔离。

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

- **工程与功能回归**：当前后端测试覆盖文档解析分块、中文全文/向量/RRF/重排、多轮上下文预算与无损编解码、MCP 协议与权限边界、租约/心跳/断点续传等全链路；前端 Vitest 覆盖 `SupportRunStream` 断线重连、心跳超时、`409` 游标校准与并发会话状态隔离（共 111 项通过）。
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
