# 实施与验收记录

日期：2026-11-21。新项目独立位于 research-agent；旧 ITDesk 的代码、数据库及历史指标不计入成果。四份 SDD 文档先建立，再按 S1–S6 写失败用例、实现与回归。初次代码落地不等于所有阶段通过最终验收。

## 已观察结果

| 验收 | 实际结果 | 证据 |
|---|---|---|
| 后端离线及 PostgreSQL 集成 | 35 项通过；使用独立 research_test 库 | [regression.txt](../artifacts/acceptance/regression.txt) |
| Python 静态检查 | Ruff 通过 | [lint.txt](../artifacts/acceptance/lint.txt) |
| 前端组件 | 3 项通过：记录折叠、编辑后的计划提交、emoji 后原文高亮 | [S5-web-green.txt](../artifacts/acceptance/S5-web-green.txt) |
| 前端构建 | TypeScript 与 Vite 通过；单包体积仍有构建提示 | [web-build.txt](../artifacts/acceptance/web-build.txt) |
| 数据库迁移 | upgrade head 成功；check 无待生成差异；不管理 LangGraph 自有表 | [migration-green.txt](../artifacts/acceptance/migration-green.txt) |
| Docker 部署 | 构建、启动成功；migrate 退出 0；API 健康接口返回 ok；最后的界面修正已重建并更新 web | [docker-build.txt](../artifacts/acceptance/docker-build.txt)、[docker-up.txt](../artifacts/acceptance/docker-up.txt)、[docker-web-build.txt](../artifacts/acceptance/docker-web-build.txt)、[services.txt](../artifacts/acceptance/services.txt) |
| 后台服务 | Redis、Celery worker 和 beat 运行，观察到定时 dispatch 成功 | Compose 日志；不等于真实研究任务故障演练通过 |
| GitHub MCP 安装 | 官方二进制 v2.1.0 可运行；只读配置与白名单已实现 | Dockerfile、github_mcp.py；真实连接见下表 |
| 页面机械检查 | 没有规则命中 | [ui-review.json](../artifacts/acceptance/ui-review.json)；不能代替浏览器观察 |

## 关键行为及红绿证据

各阶段的初次红、实现后绿和需求映射见 [ROADMAP](ROADMAP.md)。初次模块缺失红与环境失败分别记录；不把构建错误算成业务行为红。

- S2：版本、内容去重、中文全文、RRF、向量/重排适配、删除/版本/用户过滤在真实 PG 上验证。补建索引先复现状态未变 ready，再修正：index-checkpoint-red.txt → 最终回归。
- S2：父章节上下文先复现缺字段，再实现同版本、同章节、2000近似 token 上限：parent-context-red.txt → parent-context-green.txt。旧资料的空父区间回退子块。
- S3：计划确认中断、子图隔离、最多两个并发、共享调用预算、两轮补查、只读工具路由均有用例。MCP base64 解码先复现再修正：mcp-decode-red.txt → 最终回归。
- S4：引用 ID、版本、区间、原文及导出转义有用例；同一次执行重复发布报告先复现再加入 operation_key 幂等：report-idempotency-red.txt → 最终回归。
- S5：重复投递、取消、旧执行者、过期租约、超时、用户隔离、事件游标及跨执行器 PG checkpoint 恢复有用例。API 创建用例验证任务、事件、outbox 提交及配额；没有调用外部供应商。
- S4/S5、S6：final-review-red.txt 记录过期租约仍可发布、human_labels=null 汇总中断，两处修正后进入最终 35 项回归。
- S5：unicode-position-red.txt 记录原文展示组件尚未实现；实现 Unicode code point 切片后，中文引用不会因之前的 emoji 而偏移，3 项前端测试通过。
- 迁移检查曾将 checkpoint 表识别成多余表，已排除非业务表，并修正未发布迁移；迁移只改变本项目业务表。证据：migration-red.txt → migration-green.txt。

测试假模型和模拟 HTTP 仅注入测试，不是产品模式；生产代码没有规则模型替代品。

## 浏览器观察

真实浏览器已完成注册登录、官方网页导入、关键词检索真实资料及保存原文查看。资料页显示 6 份来源，其中 5 份来自批量官方快照，1 份通过网页导入。新版容器启动后账户和资料仍能读取；未创建真实模型任务，不能据此声称活动研究重启演练完成。

1440px 桌面及 390px 窄屏已检查；保存原文可见版本、章节和字符区间。工具默认折叠及编辑计划提交由组件测试验证。由于缺密钥，完整“计划确认 → 真实研究 → 报告 → 导出”的浏览器路径尚未通过。

截图保存在 [output/playwright](../output/playwright/)，包含 desktop-workbench-final.png、mobile-workbench-final.png、desktop-evidence.png、mobile-evidence.png。最终页面控制台检查没有错误或警告。

## 真实验收与剩余工作

| 项目 | 当前状态 | 完成条件 |
|---|---|---|
| 百炼真实聊天、embedding、rerank | 待验，缺 DASHSCOPE_API_KEY | 按实际工作空间配置 endpoint，运行 live-smoke，保存模型配置/用量及原文检查 |
| Tavily 真实搜索 | 待验，缺 TAVILY_API_KEY | live-smoke；单独记录搜索结果和时间 |
| GitHub MCP 真实连接 | 待验，缺 GITHUB_PERSONAL_ACCESS_TOKEN | 容器内运行 mcp-smoke，核验 README 和 Releases |
| Langfuse | 可选，未配置 | 提供外部实例或云服务配置后核对 trace；PG 自有审计照常保留 |
| 真实研究与故障演练 | 待验 | 跨源调研、取消、超时、worker 中断及恢复、完整浏览器流程 |
| 120 题 | 已有 60/60 家族隔离候选，全部待人审 | 审核题意、必答点、保存证据和位置，签署 reviewer/reviewed_at |
| 正式实验 | 工具及冻结门禁已实现，没有质量结果 | 补足来源；同模型/资料快照跑三方案与消融，人审答案后汇总 |
| 五分钟视频与最终简历 | 讲解脚本与草稿已写，尚未录制最终演示 | 真实链路和实验完成后录制；数字只取实际产物 |

[live-smoke.json](../artifacts/acceptance/live-smoke.json) 的 blocked 表示缺凭据，没有执行成功；mcp-live-output.txt 和 evaluation-gate.txt 同样不能列为通过。当前没有召回提升、引用支持率、真实完成率或性能提升的可用数字。

## 继续验收

在项目 .env 中配置密钥，不在聊天或日志粘贴。先注册自己的账户，参照 [DEPLOYMENT](DEPLOYMENT.md) 重建或重启服务、导入来源并建立真实向量索引。宿主机有官方 MCP 二进制时可直接运行 mcp-smoke；默认 Docker 安装使用 `docker compose exec worker python -m techresearch.cli mcp-smoke`。

真实工具通过后，按 [ROADMAP](ROADMAP.md) 继续阶段验收；正式实验遵守 [EXPERIMENTS](EXPERIMENTS.md) 的人审和冻结要求。无需为了试用而清除数据库或旧项目。
