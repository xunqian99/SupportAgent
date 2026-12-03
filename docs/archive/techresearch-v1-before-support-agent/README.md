# TechResearch

一个独立实现的 Python 技术调研 Agent：澄清业务约束，提交可编辑的研究计划，在用户确认后调研官方资料、资料库与 GitHub，检查证据缺口，输出可定位保存原文的报告。

**当前状态：核心实现和本地测试已落地；真实模型/搜索/MCP验收、120题人工核对及正式实验待完成。没有规则模型或伪造的效果数据。**

## 从哪里开始

- [产品需求](docs/PRD.md)、[技术架构](docs/ARCHITECTURE.md)、[阶段路线与红绿记录](docs/ROADMAP.md)、[开发规范](docs/DEVELOPMENT.md)。
- [部署说明](docs/DEPLOYMENT.md)、[验收记录](docs/ACCEPTANCE.md)、[实验协议](docs/EXPERIMENTS.md)、[五分钟演示与面试材料](docs/INTERVIEW.md)。

```text
src/techresearch/
  api.py             账户、资料、计划、任务、SSE、报告接口
  providers.py       百炼适配、严格结构解析、失败与用量记录
  acquisition.py     Tavily、公开地址校验、固定IP抓取
  github_mcp.py      官方只读MCP、白名单、有限重连
  parsing.py         Markdown/HTML/文字PDF、分块与原文区间
  retrieval.py       版本快照、中文FTS、pgvector、RRF、重排
  graph.py           计划中断、隔离子图、证据检查、有界补查
  evidence.py        引用校验、不可变报告版本、转义导出
  runtime.py         租约、取消、恢复、数据库预算与执行
  worker.py          Celery、事务outbox投递、故障回收
  evaluation.py      指标、人审与冻结门禁
  experiment.py      相同快照的三方案与消融运行
web/                 React / TypeScript / Ant Design
tests/               分阶段的离线、PG集成与故障测试
data/                官方来源清单、保存快照、120题候选
```

## 本地启动

需要 Docker Desktop。所有命令在 `research-agent` 内执行，使用独立端口，不影响上级旧项目。

```powershell
# 仅首次执行；已有 .env 不覆盖
if (!(Test-Path .env)) { Copy-Item .env.example .env }
# 在 .env 填入 DASHSCOPE_API_KEY、TAVILY_API_KEY、GITHUB_PERSONAL_ACCESS_TOKEN
docker compose up -d --build
```

工作台：<http://localhost:15173>；API：<http://localhost:18100/docs>。首次进入创建自己的账户。未填密钥时可以导入文字资料并进行关键词检索，研究入口会解释缺少的配置。

默认使用北京地域 qwen-plus 非思考模式、text-embedding-v4 1024维、qwen3-rerank。不同百炼工作空间可能要求专属 endpoint，请按账户控制台设置 MODEL_BASE_URL 与 RERANK_URL；实际调用需要单独验收。

```powershell
uv sync --locked
docker compose up -d postgres redis
uv run pytest
uv run ruff check src tests
uv run python -m techresearch.cli live-smoke
docker compose exec worker python -m techresearch.cli mcp-smoke
```

前端：在 `web` 目录执行 `npm ci`、`npm test`、`npm run build`。真实模型命令缺凭据时非零退出，不能作为通过记录。

## 参考机制

[Open Deep Research](https://github.com/langchain-ai/open_deep_research/blob/main/src/open_deep_research/deep_researcher.py) 的分层研究和压缩、[Onyx](https://github.com/onyx-dot-app/onyx) 的资料检索组织、[RAGFlow](https://github.com/infiniflow/ragflow) 的分块与引用定位。逐项对照和取舍见架构文档。GitHub工具使用[官方MCP服务器](https://github.com/github/github-mcp-server)，固定v2.1.0、只读白名单；源码为本项目独立编写。

不要将当前候选数据或单元测试输出写成简历里的召回提升、引用支持率或真实任务成功率。
