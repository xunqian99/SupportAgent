# SupportAgent 验收入口

| 层次 | 最新结果 |
|---|---|
| 确定性测试 | v25/v15 完整回归 **4654 项通过、18 项跳过、5 个警告、5 项子测试通过**（含 Ruff 全绿）。[全量回归](../artifacts/support-agent/S6/B07-current-backend-full-v25-third.txt) |
| 真实 Agent | `B07-L6p-qwen4-v25-context-second` 通过三轮和 F00–F04 共 8/8 机械取证（71 次尝试、476207 tokens）与 8/8 逐句语义复核。[Agent 收据](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second/acceptance.json) · [逐句复核](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second-review/semantic-review.md) |
| 真实浏览器 | `support-v25-context-lab-fourth` 通过五次真实流程、7 份导出 DB 逐字节一致性核对及 5/5 语义复核（含 `GET /tasks/{task_id}` `[D1]` 与 `result_expires` `[D9]` 条件收窄）。[浏览器收据](../output/playwright/support-v25-context-lab-fourth/server-evidence.json) · [字节核对](../artifacts/support-agent/S6/B07-v25-browser-report-bytes-fourth.json) · [语义复核](../artifacts/support-agent/S6/B07-v25-context-browser-fourth-review/semantic-review.md) |
| 部署 | 当前 **v25/v15**（`B07-clean-deployment-twentyfirst`）通过独立空卷部署、四份样本文档索引、真实 Redis broker / Celery worker 问答、双格式报告导出及资源全清；部署副本 97 份源码与当前源码全部一致。[部署范围](DEPLOYMENT.md) |
| 评测 | `v24` 的 156 份实际答案均已生成并完成 AI 评分。正式人工流程仍待签署（`human_review_performed=false`）。[AI 评测](AI_EVALUATION.md) · [正式流程](EVALUATION_REVIEW.md) |
| 面试 | 对齐 v25/v15 的简历与技术追问材料已备（已取消演示视频交付项）。[面试材料](INTERVIEW.md) |
