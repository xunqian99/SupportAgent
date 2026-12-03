# TechResearch 路线与验收台账

## 基线

2026-11-21 新项目起点：所有阶段未开始，旧 ITDesk 不计成果。4周完成核心，5–6周用于数据人审、实验、修正和面试。每天2–3小时是学习与完善投入建议；代码初次落地不代表这些验收自动完成。

依赖：SDD → S1 → S2 → S3 → S4 → S5 → S6。可以准备后续测试，不得用后续实现跳过前序验收。每阶段先保存红测试输出，再最小实现、绿色与回归，日志写入 artifacts/acceptance/，必须说明预期失败原因。

## 分阶段

| 阶段 / 建议时间 | 需求 | 先写的测试与失败点 | 交付与验收命令 | 完成标准 |
|---|---|---|---|---|
| S1 / 第1周前半 | R03,R06,R09,R14 | tests/test_s1.py：模型JSON解析/无效格式、真实页面结构位置、无资料、供应商错误 | uv run pytest tests/test_s1.py；uv run python -m techresearch.cli live-smoke | 真实检索+模型+原文位置；缺key则真实项待验收 |
| S2 / 第1周后半 | R04,R05,R13 | tests/test_s2.py：版本去重与更新、中文FTS、RRF、重排、软删除/版本/用户过滤 | uv run pytest tests/test_s2.py；uv run python -m techresearch.cli ingest-manifest | 独立PG集成通过、真实资料快照、真实embedding/rerank待实测时单列 |
| S3 / 第2周 | R01,R02,R06,R07,R08 | tests/test_s3.py：追问与确认、版本冲突、子图隔离与并发、工具路由、预算 | uv run pytest tests/test_s3.py；docker compose exec worker python -m techresearch.cli mcp-smoke | LangGraph执行与恢复、官方MCP只读真连；不能用自建MCP替代 |
| S4 / 第3周前半 | R09,R10 | tests/test_s4.py：不存在/错版本/原文不符、冲突、必答点缺失、导出转义与报告版本 | uv run pytest tests/test_s4.py | 无效引用拒绝；定向补查有界；历史版本可复核 |
| S5 / 第3周后半至第4周 | R11,R12,R13,R14 | tests/test_s5.py：重复投递、过期租约、取消、超时、跨用户、SSE续传、MCP断连；界面交互 | docker compose up -d --build；uv run pytest tests/test_s5.py；前端 npm run build；浏览器验收 | 后台和数据库重启保留状态；真实工作台闭环，运行记录折叠 |
| S6 / 第5–6周 | R15及最终交付 | tests/test_s6.py：Recall/MRR、失败分母、家族泄漏、未人审与未冻结拒跑、部署配置 | uv run pytest tests/test_s6.py；uv run python -m techresearch.cli evaluate --help | 120题人审、60/60隔离、三方案实测+消融、实验报告、5分钟视频 |

## 测试与需求追踪

R01/R02→S3计划和API；R03→S1解析/S2导入；R04/R05→S2检索；R06→S1HTTP/S3MCP；R07/R08→S3图和共享预算；R09→S1定位/S4引用；R10→S4版本导出；R11→S5故障；R12→S5浏览器；R13→S2/S5隔离；R14→S1用量/S5审计；R15→S6评测。

## 四类验收必须分开

| 阶段 | 离线及本地集成 | 真实模型 | 真实工具 | 浏览器 | 总状态 |
|---|---|---|---|---|---|
| S1 | 解析/结构/错误通过 | 待百炼凭据 | 官方网页获取通过；Tavily待凭据 | 不适用 | 实现落地，真实链路待验 |
| S2 | 真实PG、版本/中文FTS/RRF/过滤通过 | 向量/重排真实效果待验 | 5份批量快照+浏览器导入1份 | 资料查询通过 | 实现落地，真实向量验收待验 |
| S3 | 图中断/隔离/两并发/预算/两轮补查通过 | 待配置 | 官方v2.1.0二进制可运行；MCP真连待token | 组件计划编辑测试通过 | 实现落地，跨源真实调研待验 |
| S4 | 引用/冲突/缺口/转义/报告版本幂等通过 | 真实报告语义待审 | 原文快照可定位 | 原文抽屉通过；模型报告流程待验 | 实现落地，真实报告待验 |
| S5 | 租约/重复投递/取消/恢复/隔离/SSE/PG checkpoint通过 | 待配置 | Celery/Redis与容器部署运行 | 注册/网页导入/检索/原文/390px通过；完整链路待验 | 本地可靠性通过，真实任务重启待验 |
| S6 | 指标/分割/冻结门禁通过；120候选完成 | 实验待配置 | 固定快照已准备 | 五分钟完整演示待录 | 评测工具落地，人工评测与最终交付未完成 |

## 实际红绿记录

2026-11-21的实际记录如下。每个阶段先写tests/test_sN.py，运行缺实现红，再实现；前端亦先写组件测试再创建组件。第一次红为模块缺失；环境问题另行记录，不冒充功能红。

| 阶段 | 实际红 | 实现后验证 |
|---|---|---|
| S1 | artifacts/acceptance/S1-red.txt：模块缺失 | S1-green.txt，之后纳入最终regression.txt |
| S2 | S2-red-initial.txt：retrieval缺失 | S3-regression.txt及最终regression.txt；真实PG |
| S3 | S3-red.txt：graph缺失 | S3-green.txt及最终回归；补充MCP解码红见mcp-decode-red.txt |
| S4 | S4-red.txt：evidence缺失 | S4-green.txt；报告重复版本红见report-idempotency-red.txt，最终回归通过 |
| S5 | S5-red.txt：runtime缺失；S5-web-red.txt组件不存在 | S5-green.txt、S5-web-green.txt；真实PG checkpoint测试已通过 |
| S6 | S6-red.txt：evaluation缺失 | S6-green.txt；候选集门禁通过但没有正式质量指标 |

后续行为红：index-checkpoint-red.txt中补建向量未变ready → 增加同版本索引补建；provider-audit-red.txt中401失败无调用记录 → 记录失败与unknown用量。部署首次失败docker-build-first-failed.txt记录前端缺Node类型；修正依赖后docker-build.txt成功。migration-red.txt记录外部checkpoint表被识别为待删除 → 排除非业务表并修正未发布迁移，migration-green.txt通过。详见ACCEPTANCE.md。

S2父章节上下文：parent-context-red.txt记录缺少parent_context → 保存章节区间并回填不超过2000近似token的同版本背景；parent-context-green.txt通过，引用范围仍限定命中子块。新增nullable字段迁移8726b7e2f005，旧资料回退子块。

收尾验收增加S6未审核标签为null的汇总，以及S4/S5租约已经过期但尚未被回收时的报告拒写用例；两项均先验证失败，再修正。

S5前端补充Unicode原文定位用例，包含emoji之后的中文引用，防止Python与JavaScript的字符下标含义不同造成错位。

## 评测协议

120题，每类20题，六类：事实、跨文档、约束、时效、冲突、无答案。按问题家族分配60开发/60保留，不能同义改写跨集。每题含source snapshot、expected evidence、required points和human_reviewed。候选集可以自动准备，人审由真实审核者签署，不能自动设置通过。

冻结后才运行保留集；冻结内容包括资料hash、模型参数、检索设置、计划/提示版本、程序版本。vector/hybrid/agent共用模型、资料、问题；开发集消融去拆解/去补检索/去压缩。Recall@10/MRR只评可检索证据；人工支持率/必答点覆盖单独标注，模型辅助结果不能冒充人工。失败纳入完成率，token/耗时记录完整。实时联网验收不和固定快照结果混算。

## 风险与剩余条件

百炼、Tavily、GitHub凭据未配置时，继续本地实现，真实项待完成。120题人工核对、实验运行、演示视频不能由“测试通过”替代。最终交付描述必须准确指出这些缺口。
