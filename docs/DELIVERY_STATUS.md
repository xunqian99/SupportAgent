# 当前交付状态

2026-12-03。当前源码为 context v25 / graph v15，完整回归为 **4654 项通过、18 项跳过、5 个警告、5 项子测试通过**（含 Ruff 全绿）。[全量回归](../artifacts/support-agent/S6/B07-current-backend-full-v25-third.txt)

## 目标状态

| 目标 | 当前证据 | 待完成 |
|---|---|---|
| 多轮引用与上下文 | v25/v15 保留历史编号隔离；浏览器恢复（16/16 摘录、11357 tokens）、独立重试（15/15 摘录、11896 tokens）与 Lab（6/6 观察、11834 tokens）均在 12000 tokens 内完整送达。 | 已完成。 |
| 真实 Agent | `B07-L6p-qwen4-v25-context-second` 通过三轮和 F00–F04 共 `8/8` 机械取证（71 次供应商尝试、476207 tokens、0 unknown、7 资源+卷全清）与 `8/8` 独立逐句复核：F03 解释 HTTP 503 与先前 `result.write_committed` 并存、F04 纳入 `failed/downstream_timeout`、第三轮清除发布不确定句误附 `[O2]`。 | 已完成。 |
| 真实浏览器 | `support-v25-context-lab-fourth` 通过五次真实流程（`passed_five_execution_browser_mechanics`）、`7/7` PostgreSQL 报告逐字节核对及 `5/5` 独立逐句复核：Lab 明确给出 `GET /tasks/{task_id}` `[D1]`，重试保留固定原题、直接引用 `result_expires` `[D9]` 并收窄 `celery.backend_cleanup`/`celery beat`/适用后端条件。 | 已完成。 |
| 60 题评测 | 方案 A 已完成 **v24** 的 108 份检索和 48 份诊断对照，保存了参考证据、开发集冻结及逐答 AI 评分。[AI 评测](AI_EVALUATION.md) | 方案 A（v24）已完成。正式人工流程（`human_review_performed=false`）在需要人工指标时启动。 |
| 干净部署与面试 | 当前 **v25/v15**（`B07-clean-deployment-twentyfirst`）已通过独立空卷部署、四份样本文档索引、真实 Redis broker / Celery worker 问答、双格式报告导出及资源全清，97 份 Python 源码与当前一致；v25/v15 简历与技术追问材料已备（已取消演示视频交付项）。 | 已完成（不设演示视频交付）。 |

## 待办顺序

- [x] 补齐真实 Agent 的语义验收（v25/v15）。F03 解释当前 HTTP 503 `storage_unavailable` 如何与先前成功写入日志并存，F04 纳入用户提供的 `failed/downstream_timeout` 并交代业务结果行独立核验，第三轮去除发布不确定句误附 `[O2]`，八份报告已完成逐句核对。[Agent 8/8 收据](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second/acceptance.json) · [逐句复核](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second-review/semantic-review.md)
- [x] 补齐浏览器回答与复验（v25/v15）。Lab 给出按同任务 ID 查询业务结果行的 `GET /tasks/{task_id}` `[D1]`；文档重试保留原题、直接引用 `result_expires` `[D9]` 并收窄每日 4 点 `celery.backend_cleanup` 与 `celery beat` 适用条件；通过 5 次流程及 7 份 DB 字节核对。[Lab 正文](../output/playwright/support-v25-context-lab-fourth/lab-diagnosis.md) · [文档重试](../output/playwright/support-v25-context-lab-fourth/retried.html) · [浏览器复核](../artifacts/support-agent/S6/B07-v25-context-browser-fourth-review/semantic-review.md)
- [x] 在 v25/v15 上完成独立空卷干净部署复验（`passed_clean_deployment_and_real_answer`，97 份源码 SHA-256 与当前源码一致，8 容器+2 卷+1 网络已清理）。[部署收据](../artifacts/support-agent/S6/B07-clean-deployment-twentyfirst/acceptance.json) · [部署报告](../artifacts/support-agent/S6/B07-clean-deployment-twentyfirst/report.md)

## 最新收据

- [Agent 8/8 收据（v25/v15）](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second/acceptance.json) · [独立逐句复核](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second-review/semantic-review.md)
- [浏览器收据（v25/v15）](../output/playwright/support-v25-context-lab-fourth/server-evidence.json) · [7 份导出字节核对](../artifacts/support-agent/S6/B07-v25-browser-report-bytes-fourth.json) · [独立逐句复核](../artifacts/support-agent/S6/B07-v25-context-browser-fourth-review/semantic-review.md)
- [v25 配置收据](../artifacts/support-agent/S6/B07-v25-context-config-second/acceptance.json)
- [v25/v15 源码空卷部署收据](../artifacts/support-agent/S6/B07-clean-deployment-twentyfirst/acceptance.json)
- [60 题审核入口](../artifacts/support-agent/S6/B07-human-review-entry-first/README.md)

历史失败与旧版收据均按原版本与原目录完整保留。正式人工评测仍待签署。
