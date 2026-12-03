# 本轮交付报告

`support-context-v25` / `support-graph-v15` 当前源码（97 份 `.py` 文件，tree SHA-256 `24c5bb69c75400c681d52a9cb8ede7903499b51a24e7d4a7737d2dedc96225cf`）的 **4654 项全量回归与 Ruff 检查全部通过**，只读配置采集、真实 8-run Agent 验收与五次真实浏览器流程均已保存最新机械与逐句语义复核收据。[全量回归](../artifacts/support-agent/S6/B07-current-backend-full-v25-third.txt) · [只读配置](../artifacts/support-agent/S6/B07-v25-context-config-second/acceptance.json)

真实 Agent 批次 `B07-L6p-qwen4-v25-context-second` 通过三轮对话与 F00–F04 共 8/8 机械取证（71 次供应商尝试、476207 reported tokens、0 unknown、7 项自有容器与卷清理为 0），独立逐句核对 8/8 通过：F03 明确解释当前 HTTP 503 `storage_unavailable`（读取阶段）与先前 `result.write_committed`（写入阶段）的时间与阶段并存关系；F04 完整纳入用户给出的 `failed`/`downstream_timeout`/`published` 响应及独立 `GET /tasks/{task_id}` 核对建议；第三轮仅将 `[O1]`/`[O2]` 用于对应探针读数与局限，发布结果未知句子不再误附 `[O2]`。[Agent 收据](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second/acceptance.json) · [Agent 逐句复核](../artifacts/support-agent/S6/B07-L6p-qwen4-v25-context-second-review/semantic-review.md)

真实浏览器第四批 `support-v25-context-lab-fourth` 通过五次真实流程（`passed_five_execution_browser_mechanics`、`server_authority_passed=true`、`registered_queue_evidence_passed=true`、`all_owned_lab_resources_absent=true`）与 7/7 PostgreSQL 报告 UTF-8 逐字节一致性核验；独立逐句核对 5/5 通过：Lab 回答显式给出按同一任务 ID 查询业务结果行的 `GET /tasks/{task_id}` `[D1]`，文档重试在固定原题下直接引用 `result_expires` `[D9]` 并于正文与对照要点严格收窄 `celery.backend_cleanup` 每日 4 点清理、`celery beat` 与适用后端前提。[浏览器收据](../output/playwright/support-v25-context-lab-fourth/server-evidence.json) · [7 份导出核对](../artifacts/support-agent/S6/B07-v25-browser-report-bytes-fourth.json) · [浏览器逐句复核](../artifacts/support-agent/S6/B07-v25-context-browser-fourth-review/semantic-review.md)

60 题 AI 探索性评测（156 份实际答案及 dev/holdout AI 评分）已完成（`v24` 批次、`human_review_performed=false`、`reviewer_kind="AI"`）；当前 `v25/v15` 已通过最新独立空卷干净部署验收（`B07-clean-deployment-twentyfirst`、`owned_resources_absent=true`，97 份源码 SHA-256 与当前源码一致），且已取消演示视频交付项。[AI 探索性评测](AI_EVALUATION.md) · [部署范围](DEPLOYMENT.md)

[交付状态](DELIVERY_STATUS.md) · [验收入口](ACCEPTANCE.md) · [正式评测](EVALUATION_REVIEW.md)
