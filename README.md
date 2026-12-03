# SupportAgent

面向Python开发者的文档问答与只读故障诊断Agent。使用FastAPI、LangGraph、Celery/Redis、PostgreSQL/pgvector和领域MCP；模型按观察选择检索、工具、澄清或结束。

回归测试、真实基础设施、模型和浏览器验收按源码修订记录。60 题已有 AI 探索性指标，正式人工评测待签署。[交付状态](docs/DELIVERY_STATUS.md) · [交付报告](docs/DELIVERY_REPORT.md) · [AI 评测](docs/AI_EVALUATION.md)

- 文档导入、结构分块、中文全文/向量/RRF和可选重排，引用绑定不可变资料版本与Unicode区间。
- 多轮确认条件与环境权限；有界ReAct、只读MCP、调用预占与持久化观察。
- 流式正文先落库后推送，SSE按run/seq续传；outbox、租约、执行令牌、取消、接续与重新尝试。
- 独立SupportLab提供真实HTTP→Redis→Celery→下游→PostgreSQL链路；主机控制端注入/复位故障，Agent没有故障控制权限。

资料来自公开官方文档、自建演示手册及评测归档。当前评测索引含 36 个资料版本和 1149 个片段，使用 1024 维向量。历史演示基线为 21 个版本和 7596 个分块，历史 v14 评测为 36 个版本和 7986 个分块。

## 运行与验证

Python 3.12、uv、Node.js及Docker是开发环境前提。按照 [部署说明](docs/DEPLOYMENT.md) 准备本项目`.env`；密钥只写本地配置，不写入仓库或聊天。官方固定tokenizer须显式准备：

```powershell
uv run --frozen python -m techresearch.cli support-prepare-resources --kind tokenizer
```

后端测试使用独立`research_test`，必须显式选择自己的测试端口；本机当前验收端口为15434。普通测试会重建public表，不能与真实验收同时运行。

```powershell
$env:RESEARCH_TEST_DATABASE_URL='postgresql+psycopg://research:research@127.0.0.1:15434/research_test'
uv run --frozen pytest -q
uv run --frozen ruff check src tests
```

Web开发：在`web`目录执行`npm ci`、`npm run dev`；生产构建执行`npm run build`。当前工作台为v2；旧研究接口只保留兼容，不算新产品成果。

## 文档

- [需求](docs/PRD.md)、[架构](docs/ARCHITECTURE.md)、[路线与测试映射](docs/ROADMAP.md)
- [当前状态](docs/DELIVERY_STATUS.md)、[验收入口](docs/ACCEPTANCE.md)、[评测协议](docs/EXPERIMENTS.md)、[60题审核与执行](docs/EVALUATION_REVIEW.md)
- [部署](docs/DEPLOYMENT.md)、[五分钟演示与简历](docs/INTERVIEW.md)

历史TechResearch规格与成果在[归档](docs/archive/techresearch-v1-before-support-agent/ARCHIVE.md)，不混入SupportAgent质量数字。正式60题须逐题核对参考证据与语义，未审核候选不能进入freeze或正式执行。
