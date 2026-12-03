# 部署状态

当前 `support-context-v25` / `support-graph-v15` 已通过独立空卷部署（[部署收据](../artifacts/support-agent/S6/B07-clean-deployment-twentyfirst/acceptance.json)），覆盖空 PostgreSQL/Redis 卷、迁移、四份样本文档导入与显式向量索引、经真实 Redis broker 和 Celery worker 派发的真实大模型问答、Markdown/HTML 报告导出及自有容器/卷/网络清理（`owned_resources_absent=true`）。部署副本的 97 个 Python 源文件与当前 `v25/v15` 源码 SHA-256 全部一致（tree SHA-256 `24c5bb69c75400c681d52a9cb8ede7903499b51a24e7d4a7737d2dedc96225cf`）。

上一修订 `v24/v14` 部署收据与早期资源下载失败收据均按原目录完整保留。[v24/v14 部署收据](../artifacts/support-agent/S6/B07-clean-deployment-twentieth/acceptance.json) · [失败收据](../artifacts/support-agent/S6/B07-clean-deployment-eighteenth/acceptance.json)
