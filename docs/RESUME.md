# SupportAgent 项目简历

SupportAgent｜Python RAG 与只读故障诊断 Agent｜个人项目

- 基于 FastAPI 和 LangGraph 实现多轮诊断。模型按本轮观察选择检索、只读 MCP、澄清或结束。服务端校验工具权限、参数和累计预算，隔离跨轮局部引用编号。
- 构建文档解析、结构分块及 PostgreSQL/pgvector 混合检索，支持中文全文匹配、RRF 和可选重排。将引用绑定到不可变资料版本和原文区间，对 36 份资料重建了 1149 个片段的 1024 维向量索引。
- 用 Celery/Redis、事务 outbox、租约及执行令牌处理后台任务。持久化增量正文和 SSE 事件，支持游标续传、取消、同 run 恢复和独立重试，并拒绝旧 worker 的迟到写入。
- 完成 `v25/v15` 独立空卷部署、实际迁移、四份样本资料索引、经 Redis broker 和 Celery worker 的真实问答及报告导出（容器/卷全清，97 份源码 SHA-256 一致）。在 `v25/v15` 上用真实浏览器验证流中断、刷新、重连、取消、恢复、独立重试与 Lab 诊断，逐字核对 7 份原生导出与数据库报告并完成逐句复核。

12 月 3 日 `v25/v15` 修订的三轮对话和 F00–F04 五种场景共八次通过机械取证（476207 tokens）与逐句语义复核；`v24/v14` 基于原 60 题运行 156 份检索和诊断对照，保存开发集冻结记录和逐答 AI 评分（`human_review_performed=false`）。[当前交付状态](DELIVERY_STATUS.md) · [技术追问](INTERVIEW_QA.md) · [面试材料](INTERVIEW.md) · [AI 评测](AI_EVALUATION.md)
