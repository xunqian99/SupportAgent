# SupportAgent 面试讲解与技术追问

更新于 2026-12-03（已按需求移除演示视频交付项；历史录屏文件仅作为既定验收摘要校验保留在原目录）。[当前交付状态](DELIVERY_STATUS.md)

## 项目怎样介绍

面向开发者的技术支持Agent：导入公开官方文档及自建运行手册，以带原文引用的RAG回答知识问题；需要排障时，先确认环境与服务，再通过只读MCP查询独立演示系统，以ReAct循环组织证据、假设和建议。所有工具调用有权限与预算限制，流式内容先持久化再展示。

资料是公开来源和明确的自建样本。项目当前用于本地演示与实验，不描述为企业内部知识库、真实生产故障平台或线上用户系统。

## 简历条目

简历覆盖多轮引用、结构化 RAG、Celery 后台执行及可重放 SSE。Agent 8-run、浏览器五流程与空卷部署收据均已更新至 `v25/v15`，60 题 AI 对照收据绑定 `v24/v14` 源码快照。[可投递简历条目](RESUME.md)

## 技术追问与代码入口

| 追问 | 解释重点与证据 |
|---|---|
| 这是Agentic RAG还是2-step RAG？ | 主对话图由模型选择retrieve/call_tool/clarify/finish，属于工具驱动的Agentic链路；三种检索对照采用固定检索后回答，是2-step基线。看[动作契约](../src/techresearch/support/agent.py)和[图](../src/techresearch/support/graph.py)，不能因用了LangGraph就宣称有自主决策。 |
| 解析与向量化具体怎么做？ | 解释原文件hash、规范化正文hash、标题/表格/代码分块、Unicode位置、OCR provenance、固定tokenizer估算、供应商向量维度与有限值检查、完整索引发布。看[解析](../src/techresearch/support/parsers.py)、[导入](../src/techresearch/support/ingestion.py)、[检索](../src/techresearch/support/retrieval.py)。 |
| 为什么PostgreSQL，不用独立向量库？ | 本项目需要事务、用户/版本过滤和持久化事件，当前规模用pgvector即可；是否更换须有容量、过滤召回与延迟数据，不宣称PG永远更快。中文全文排名不是BM25，RRF合并排名，rerank重新判断相关性。 |
| LangGraph与Celery分别解决什么？ | 图保存流程状态，Celery负责后台投递；图checkpoint不自动解决消息投递丢失、重复执行或旧worker写入，需outbox、幂等键、租约、fencing与调用账。看[runtime](../src/techresearch/support/runtime.py)、[calls](../src/techresearch/support/calls.py)、[heartbeat](../src/techresearch/support/heartbeat.py)。 |
| 断线不丢失具体保证什么？ | 已接受消息、已提交事件和正文可重放；客户端按run/seq去重并对齐快照。供应商尚未送达或尚未落库的内容不能凭空恢复；中断保留partial，新attempt不跨流拼接。看[events](../src/techresearch/support/events.py)、[recovery](../src/techresearch/support/recovery.py)。 |
| 引用位置正确就说明答案正确吗？ | 不说明。程序只检查保存版本、范围和quote，语义支持、冲突解释与必答点由人工核对；模型评审只能辅助。看[实验协议](EXPERIMENTS.md)。 |
| 如何证明不是固定脚本？ | 同问题不同观察时决策应能变化；实际工具观察进入下一次模型请求。用必要证据与终止条件验收，不能只断言固定工具顺序。 |
| 测试很多，是否代表效果好？ | 单元、真实PG/Redis、协议、真实模型、浏览器和人工评测分列。数量不代替目标行为与业务质量；失败题进入分母，用量缺失unknown。 |

## 验收范围

12 月 3 日的 `v25/v15` 修订通过八次真实 Agent 机械取证（`B07-L6p-qwen4-v25-context-second`、`71` 次尝试、`476207` tokens）与 `8/8` 逐句语义复核，通过五次真实浏览器执行（`support-v25-context-lab-fourth`）、`7/7` DB 导出逐字节一致核对与 `5/5` 逐句语义复核（Lab 给出 `GET /tasks/{task_id}` `[D1]`，重试直接引用 `result_expires` `[D9]` 并收窄 `celery.backend_cleanup`/`celery beat`/后端条件），并通过独立空卷干净部署（`B07-clean-deployment-twentyfirst`、`owned_resources_absent=true`）。60 题 `v24` 156 份 AI 评分证据见对应收据。[当前交付状态](DELIVERY_STATUS.md) · [AI 评测](AI_EVALUATION.md) · [部署范围](DEPLOYMENT.md)
