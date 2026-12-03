"""Prepare candidates, NEVER gold labels. Each family stays in one split."""
import json
from pathlib import Path

PG = "https://github.com/pgvector/pgvector/blob/master/README.md"
CELERY = "https://docs.celeryq.dev/en/stable/userguide/tasks.html"
TEMPORAL = "https://docs.temporal.io/workflows"
FTS = "https://www.postgresql.org/docs/current/textsearch.html"
MCP = "https://github.com/github/github-mcp-server"

# category -> ten independent families -> two meaningful questions per family.
# Sources are review leads, not an assertion that the answer is present.
families = {
"fact": [
 ("pg_distance", PG, "距离算子与排序方式", "pgvector支持哪些常用向量距离算子？", "余弦距离检索为什么需要按距离升序并限制条数？"),
 ("pg_dimensions", PG, "向量类型与维度限制", "vector和halfvec的索引维度限制是否相同？", "1024维embedding是否可直接使用HNSW，如何核对类型限制？"),
 ("fts_dictionary", FTS, "配置与词典", "PostgreSQL全文检索的configuration和dictionary分别解决什么问题？", "中文分词结果写入simple配置时保留哪些限制？"),
 ("celery_ack", CELERY, "确认与重投边界", "acks_late如何改变任务确认时间？", "worker_lost时Celery是否必然重投，需检查哪些配置？"),
 ("mcp_readonly", MCP, "只读开关与工具白名单", "官方GitHub MCP如何启用只读模式？", "怎样限制GitHub MCP仅开放文件读取和Releases工具？"),
 ("hnsw_build", PG, "HNSW建索引", "HNSW构建前是否必须已有训练数据？", "HNSW的m和ef_construction分别影响什么？"),
 ("ivf_lists", PG, "IVFFlat训练和lists", "IVFFlat为什么要关注建索引时的数据分布？", "IVFFlat的lists和probes如何影响召回与开销？"),
 ("celery_retry", CELERY, "重试语义", "Celery retry与普通异常重抛的行为有什么区别？", "自动重试如何设置退避与最大次数？"),
 ("temporal_history", TEMPORAL, "事件历史与重放", "Temporal工作流事件历史起什么作用？", "Temporal恢复状态为什么依赖确定性重放？"),
 ("fts_ranking", FTS, "全文相关度", "ts_rank与ts_rank_cd有哪些区别？", "PostgreSQL内置ts_rank_cd是否可以直接称为BM25？"),
],
"synthesis": [
 ("vector_and_fts", PG, "向量与关键词互补", "中文技术名词检索为什么要同时考虑关键词与向量？", "结合pgvector与PG全文检索设计一个双路召回流程。"),
 ("celery_and_db", CELERY, "事务outbox与至少一次", "数据库创建任务成功但消息未发出如何避免丢任务？", "任务至少一次投递与业务幂等为什么需要一起设计？"),
 ("snapshot_citation", PG, "不可变版本与引用", "技术报告如何同时保留旧引用和最新资料检索？", "正文规范化、分块与原文位置之间应建立什么关系？"),
 ("mcp_provenance", MCP, "MCP与来源追溯", "用官方MCP读取README和Releases后如何保存来源版本？", "GitHub工具结果和网页资料如何进入同一个证据库？"),
 ("rag_rerank", FTS, "融合与重排", "RRF解决了向量和关键词原始分数的什么问题？", "重排模型应放在多路召回之前还是之后，为什么？"),
 ("hnsw_filter", PG, "过滤与近似召回", "结合HNSW和用户过滤解释候选不足的原因。", "iterative scan、精确检索和分区各适合怎样的过滤负载？"),
 ("workflow_activity", TEMPORAL, "工作流与外部副作用", "持久化工作流重放和外部HTTP幂等之间是什么关系？", "哪些操作应放在Activity中，哪些属于工作流状态逻辑？"),
 ("retry_observe", CELERY, "任务重试与可观测性", "如何把任务尝试、模型调用和工具失败关联起来？", "失败率统计为何要保留重试前的失败尝试？"),
 ("deletion_evidence", FTS, "删除过滤与历史报告", "资料软删除后检索与历史报告应如何分别处理？", "用户隔离应覆盖检索、片段查询和导出哪些环节？"),
 ("context_budget", MCP, "上下文压缩与证据", "多子题研究如何压缩证据同时保留原文可追溯性？", "为什么两个并发研究子图不应共享完整原始消息？"),
],
"selection": [
 ("small_team_pg", PG, "团队约束与迁移", "已有PG、两名后端、100万中文片段，是否引入独立向量库？", "同样规模但每周只有半天运维时间，先验证哪些PG指标？"),
 ("queue_five_min", CELERY, "短后台任务选型", "5分钟内完成、可取消的研究任务，Celery是否够用？", "两人团队需要后台重试与状态查询，先选任务队列还是工作流引擎？"),
 ("chinese_acronym", FTS, "术语召回约束", "中文文档含大量英文缩写，纯向量RAG是否合适？", "精确错误码和模糊业务描述混合时如何选检索方案？"),
 ("filtered_tenants", PG, "高选择性过滤", "多个租户共享索引且过滤命中率很低，如何评估HNSW？", "过滤后经常不足10条，应先调什么还是迁移数据库？"),
 ("github_research", MCP, "只读研究与权限", "技术研究只需README和版本信息，应如何配置GitHub权限？", "在不挂载Docker socket的worker中如何接入官方MCP？"),
 ("long_workflow", TEMPORAL, "长期等待与恢复", "任务需等待人工审批数天，Celery与持久化工作流如何取舍？", "跨服务补偿和多次人工干预出现后，迁移工作流引擎的理由是什么？"),
 ("index_write_load", PG, "写入与索引成本", "资料每小时大量更新，HNSW与IVFFlat要验证哪些成本？", "召回延迟与入库速度都严格时如何设计对照实验？"),
 ("offline_reports", FTS, "固定快照与实时查询", "可审计报告更适合固定资料快照还是实时联网？", "技术选型涉及最新版本时如何组合快照评测与联网验收？"),
 ("budget_research", MCP, "调用预算与覆盖", "5分钟20次工具调用限制下如何分配三个子问题？", "最多两轮补检索时如何优先处理必答点缺口？"),
 ("ops_recovery", CELERY, "可靠性投入", "不能接受重复扣费的模型任务如何设计重投保护？", "PG作为状态源、Redis做投递时需要承担哪些恢复责任？"),
],
"freshness": [
 ("pg_release", PG, "版本与抓取日期", "如何核对pgvector某功能在哪个发布版本可用？", "README当前内容与已安装pgvector版本不一致时以什么为准？"),
 ("celery_stable", CELERY, "stable别名与固定版本", "引用Celery stable文档时如何记录实际版本？", "半年后复核Celery配置建议，如何找回当时的资料？"),
 ("mcp_tools_version", MCP, "工具名称变更", "GitHub MCP升级后工具名变化，如何验证白名单仍有效？", "官方MCP最新README不能证明旧二进制支持某工具，怎么办？"),
 ("pg_current", FTS, "数据库主版本", "PG current文档中的功能是否适用于PG15？", "技术报告应怎样区分数据库版本日期与网页抓取日期？"),
 ("model_dimension", PG, "嵌入配置漂移", "embedding从1024维改到1536维后旧索引还能混用吗？", "模型别名更新后如何记录实验的实际模型配置？"),
 ("archived_reference", MCP, "参考项目生命周期", "参考Agent仓库已归档会影响哪些技术选型判断？", "采用已归档仓库的编排思想时应该保留什么说明？"),
 ("temporal_sdk", TEMPORAL, "SDK与服务版本", "Temporal文档中的SDK示例如何对应自己的SDK版本？", "升级工作流代码前如何核对兼容与重放限制？"),
 ("release_vs_main", PG, "主分支与发布版本", "GitHub主分支README和最近Release内容不同应如何引用？", "报告声称某特性已发布，至少需要哪类时间证据？"),
 ("stale_snapshot", CELERY, "资料过期与刷新", "固定快照半年未更新，能否回答当前Celery配置建议？", "资料刷新后如何保证旧报告不悄悄引用新正文？"),
 ("retrieval_drift", FTS, "分词与索引设置版本", "更换中文分词词典后实验结果还可直接比较吗？", "RRF参数和重排模型更新后需要冻结哪些配置？"),
],
"conflict": [
 ("approx_exact", PG, "精确与近似检索口径", "一处说pgvector精确检索，一处说近似召回，是否矛盾？", "资料中的100%召回说法如何与HNSW近似检索区分？"),
 ("ack_retry_conflict", CELERY, "投递配置条件", "一篇文档说晚确认会重投，另一篇说worker丢失不重投，如何解释？", "Celery任务重试和broker重新投递能否视为同一件事？"),
 ("readonly_token", MCP, "工具只读与令牌权限", "server只读但Token有写权限，能否称整体最小权限？", "工具白名单与GitHub token scope说法冲突时如何处理？"),
 ("chinese_fts_claim", FTS, "分词能力边界", "文章说PG内置支持中文全文，官方配置又没有中文分词，如何核对？", "应用层jieba切词与数据库原生中文词典是否是一种实现？"),
 ("benchmark_context", PG, "性能结论适用条件", "两个向量检索benchmark结论相反，应比对哪些条件？", "官方参数建议与他人低延迟结果不同能否直接判一方错误？"),
 ("retry_idempotency", TEMPORAL, "恰好一次的边界", "工作流持久恢复是否代表外部扣费请求恰好一次？", "资料声称exactly-once时应核对它指状态还是外部副作用？"),
 ("filter_claims", PG, "过滤能力与召回", "支持元数据过滤是否意味着过滤后召回不受影响？", "过滤后结果不足和数据库不支持过滤是否等价？"),
 ("queue_durability", CELERY, "持久化不同层次", "Redis持久化能否替代数据库任务状态与outbox？", "消息没有丢失但任务状态不一致时是哪层保证缺失？"),
 ("rerank_vs_rrf", FTS, "算法角色", "RRF和rerank都叫重排时如何澄清各自作用？", "某实验把关键词原始分数和余弦直接相加，能与RRF公平比较吗？"),
 ("source_authority", MCP, "来源权威与证据", "官方README与Release说明冲突时如何同时呈现？", "最新网页一定比旧版本官方手册更适合当前系统吗？"),
],
"unanswerable": [
 ("unrun_qps", PG, "无实测则拒绝性能承诺", "没有基准数据，能保证100万中文片段达到200QPS吗？", "仅凭官方文档能否给出本机HNSW的P95延迟？"),
 ("private_cost", CELERY, "缺少业务费用数据", "不知道调用量和单价，能算出每月研究成本吗？", "没有任务时长分布能否给出Redis所需内存精确值？"),
 ("future_release", MCP, "未发布信息", "官方未公布时能否确定下个MCP版本发布日期？", "能否承诺某GitHub工具半年后仍保持原接口？"),
 ("missing_security", TEMPORAL, "缺安全审计证据", "没有安全评估能否断言某方案符合企业全部合规要求？", "只看README能否保证依赖不存在漏洞？"),
 ("unknown_scale", FTS, "缺关键约束", "未提供数据规模和过滤条件时可否断言最优检索方案？", "没有中文问题集时能否确定混合检索提升百分比？"),
 ("missing_gold", PG, "无评测标注", "120题未经人工核对能否宣称引用支持率95%？", "只有成功任务日志能否计算整体任务完成率？"),
 ("unseen_private", MCP, "无访问权限", "没有仓库权限能否推断私有项目使用的工作流实现？", "只读公开资料能否回答某公司的未公开事故根因？"),
 ("zero_snapshot", CELERY, "无资料场景", "资料库为空且搜索失败，能否生成带真实引用的选型报告？", "原文版本已丢失时能否宣称引用位置已复核？"),
 ("model_guarantee", FTS, "无法保证模型质量", "单个演示问题答对能保证真实业务问答准确率吗？", "评审模型打高分能否代替人工核对引用支持关系？"),
 ("migration_risk_unknown", PG, "缺迁移验证", "没有数据样本能否承诺向量库迁移无损且零停机？", "未验证备份恢复能否给出确定的灾难恢复时间？"),
]}

cases = []
for category, groups in families.items():
    for index, (family, url, point, *questions) in enumerate(groups):
        for number, question in enumerate(questions, 1):
            cases.append({"id": f"{category}-{index+1:02}-{number}", "category": category, "family": family, "split": "dev" if index < 5 else "test", "question": question, "required_points": [point], "reference_sources": [url], "expected_chunk_ids": [], "human_reviewed": False, "reviewer": None, "reviewed_at": None, "notes": "候选题；参考URL只是审核线索，需对照保存快照补充原文与必答点"})
target = Path("data/evaluation/candidates.jsonl")
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text("\n".join(json.dumps(case, ensure_ascii=False) for case in cases)+"\n", encoding="utf-8")
print(f"Prepared {len(cases)} unreviewed candidates")
