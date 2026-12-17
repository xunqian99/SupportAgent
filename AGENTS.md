# SupportAgent 新对话必读

每次新对话开始处理 SupportAgent 时，先读 [阶段报告](docs/SUPPORT_AGENT_STAGE_REPORT.md)，再结合用户当前需求和仓库状态继续工作。成果和卡点集中在这份报告中。

- [已取得的成果](docs/SUPPORT_AGENT_STAGE_REPORT.md#一已经实现的能力)和[实验结论](docs/SUPPORT_AGENT_STAGE_REPORT.md#二三组实验分别证明了什么)记录已实现的功能、实测版本、样本量和结论边界。
- [卡点与优先级](docs/SUPPORT_AGENT_STAGE_REPORT.md#三卡点与优先级)列出尚未解决的问题、已做的修复和待验证事项。区分离线回放与真实模型实测。
- 涉及准确率或泛化能力时，核对[评测体系](docs/SUPPORT_AGENT_STAGE_REPORT.md#四评测体系)及[题库与运行记录清单](docs/SUPPORT_AGENT_EVAL_INVENTORY.md)。需要实现细节时查阅 [RAG 质量记录](docs/RAG_QUALITY.md)。

项目 Git 根目录是 `research-agent/`，不改上级旧项目。下方旧记录中的进程、版本、预算和调用授权仅描述当时情况。付费调用以用户当前有效的授权为准。实际调用使用隔离配置，正式评测须有真人签署。

## 历史交接（2026-12-03）

截至 12 月 3 日，当前代码为 context v25 / graph v15（源码树 97 份 `.py` SHA-256 `24c5bb69c75400c681d52a9cb8ede7903499b51a24e7d4a7737d2dedc96225cf`）。v25/v15 完整回归 4654 passed、18 skipped、5 warnings、5 subtests，Ruff 检查全部通过。只读配置 `B07-v25-context-config-second` 绑定当前 97 份源码与 36 源 1149 片段（`config_sha256` `f6d464ac...`）。真实 Agent 批次 `B07-L6p-qwen4-v25-context-second` 完成三轮和 F00–F04 共 8/8 机械取证（71 次供应商尝试、476207 tokens、0 unknown、7 资源+卷全清）与 8/8 独立逐句复核：F03 解释 HTTP 503 `storage_unavailable` 与先前 `result.write_committed` 并存原因，F04 纳入用户 `failed/downstream_timeout` 响应并交代业务行独立核验，第三轮清除发布不确定句误附的 `[O2]`。浏览器第四批 `output/playwright/support-v25-context-lab-fourth` 通过五次真实流程（`passed_five_execution_browser_mechanics`、`server_authority_passed=true`、`registered_queue_evidence_passed=true`、Lab 资源全清）、`B07-v25-browser-report-bytes-fourth.json` 7/7 导出字节核对与 5/5 逐句语义复核：Lab 明确给出 `GET /tasks/{task_id}` `[D1]`，重试保留固定原题、直接引用 `result_expires` `[D9]` 并收窄 `celery.backend_cleanup`/`celery beat`/适用后端条件。

多轮编号隔离和紧凑文档目录回归已通过，浏览器恢复（16/16 摘录、11357 tokens）、重试（15/15 摘录、11896 tokens）与 Lab（6/6 观察、11834 tokens）均在 12000 tokens 内零裁剪送达。任务诊断正文协议支持结构化 HTTP 记录边界与安全从用户问题回退解析公开字段、拒绝任意 Q 片段、Markdown 引用注入防护和显式任务身份约束；澄清阶段直接简洁询问范围而不泄露内部字段或先触发无关检索。旧组件诊断没有明确任务身份时继续使用 legacy_free_text composer，避免改变已有 coverage 测试和正式历史实验条件。

方案 A 的 60 题 AI 探索性评测已完成 v24 的 156 份答案与逐答评分，按 `reviewer_kind="AI"`、`formal_quality_evaluation=false`、`human_review_performed=false` 记录。当前 v25/v15 已通过最新独立空卷干净部署验收（`B07-clean-deployment-twentyfirst`、`owned_resources_absent=true`，97 份源码与当前源码 SHA-256 全部一致），且已取消演示视频要求。[AI 评测](docs/AI_EVALUATION.md) · [交付状态](docs/DELIVERY_STATUS.md)

### 历史执行记录

当前无正在执行的DB/model/live外部进程。真实8run second session97597已terminal exit1，B07-L6d-qwen4-coverage-second/acceptance.json为failed_actual_eight_run_evidence_gate；8全attempt，三轮机械全过，F00/F02/F03partial、F01/F04completed且机械取证过，必要2/5。实际72provider/457241tokens/unknown0，9项保全与自有7资源+PG卷清理收据全true；root纯文件独核803项全等，未新开DB/Docker。source冻结已于终态解除，本次仅更新DELIVERY_STATUS/REPORT，旧副本和审核收据在B07-current-status-fourth。不要重抽失败追认。full23 session38429已terminal0：4524passed/18skip/5既有warning/5subtests/718.07秒，当前源码全量通过。产品已改context v17/historical v5/graph v7，新增公开取证scope/profile/oncefeedback/严格attempt覆盖；D16/O20/原预算不变。full22 session8835已terminal1fail4523pass18skip5warning5subtests/712.22秒，唯一当前manual manifest引用supportlab_probes旧hash；核原manual正文和callback行为后只更新当前manifest4个sourcehash，旧6raw/36索引/156不改，86相关pass3skip。相关338pass1skip及新增120专用过、Ruff全过。full21的4403属旧v16，不追认新源码。

新corpus second已terminal finished：artifacts/support-agent/S6/B07-section-corpus-second，schema b07l6a_0ebe77f4fd054913bf9597b170f546c5/newowner830a2dec-a988-470b-b624-fc5d316d4978，36原字节正式导入→1149片段（729passage/420single）/137真实embedding/153989tokens unknown0。body/blocks/hash与旧36一致，仅新chunkprofile；新index/configSHA2b88564be5b01d3de313de5fbe1b3327f6e529f1148737cf0a370bcc0b720f24。旧36/7986/156/env六保全/engine全true。corpus目录sealed manifest，绝不写audit进去，审计另second-review。first失败0模型/26表原件保留。

新真实8run B07-L6c-qwen4-section-first session36307 terminal exit1：8全部attempt，三轮awaiting_input/completed/completed，F00–03completed且取证过，F04completed但缺get_dependency_status；必要4/5。65provider304620tokens unknown0，59requests/7catalog/120原log/预算/当前O/历史mask独立核；AI逐句summary仍R2D5窄错引、F00过度定位/全窗成功/omitted归任务、F02因此无编号、F04elapsed当budget等，未通过。8保全stricttrue+resource/连接清理true，旧156不追认新分数。

浏览器first output/playwright/support-section-lab-first：server26721与CLI55640均terminal exit1；已close专用section-live browser。3执行：providercut前缀163、恢复attempt2 partial2676/8引（16unique returned→D8 cap）、取消127chars；第4retry queued未执行，第5Lab未做。实际4下载已readonlyDB逐字核first-review/report-bytes。409实际是取消EventConflict被fixture误判infra，产品既有tests明确取消拒latewrite抛此错；不是单纯busy。初步busy解释已纠正。关闭浏览器后uvicorn退出、8保全/临时token删/engine/资源清理全true；14明确容器网络+2PG卷均root实探缺失。

browser fixture取消fencing误判已修，并有2实际红→9离线绿与独立收据。second output/playwright/support-section-lab-second五执行已采齐，server36342 terminal exit1/CLI96799 terminal exit0；browser已close。恢复completed、重试partial、第5Lab completed且4MCP/4O；七原生下载实际readonlyDB逐字核，八明确Lab资源Docker实探缺失，九保全/token删除/pool/engine清理通过。server权威门禁正确以actual_execution_state_gate_failed拒绝通过。second-review/semantic-ai.json另记录建议缺证、D8丢掉expires/result_expires和Lab未检索用户所需手册；CLI0不等验收通过。

当前D16切片已实现：answer单一MAX_DOCUMENT_CATALOG_ENTRIES16/审计同源，contextv16/graphv6。S6/B07-document-capacity-first保9component业务红和PG/version2红、105相关绿、3适配绿、Ruff及独立审查；旧活动v5拒新契约，D9/D16真实PG/snapshot/MDHTML身份通过。原1000/4000/12000、12/20/300、O20保持，17仍gap。新只读配置B07-document-capacity-config-first session55810 terminal0 finished，36/1149原index复用、0provider/embedding，新SHA9bdb845ef2234aa83e3919a7d9bf58b401364f3b4ccc6f7e7ba299498d0704f2；7保全stricttrue、新库全部表不变、连接归还/engine释放true。sealed输出不写audit进去，独立审另first-review。配置采集不等正式freeze/真实模型通过。

正文审核原型B07-review-prototype-first已完成：41纯unittest严格绿，8有效guard红→修复；首版loader错误不算业务红。qwen4-max非思考对旧实际F00/F02各1请求(session54753 terminal0)均structured生成成功但locator_requires_scalar拒应用；70locator20object非法，5ref完全缺绑定；独立14unit/10分级finding仍两答质量false，0acceptedpatch。2calls29139tokens unknown0，原稿/两prepared/result不改，.env保全。结果审sealed result-review-first，不能放宽定位追认通过；未接产品review/SSE/revision。需要更细服务端unit/有限证据定位和正式有预算/唯一许可/原稿透明修订实现，不只partial门禁。

取证覆盖已正式接线（PRD5.77/ARCH8.22/ROADMAP7.53）：新diagnostic_metadata/evidence_coverage.py及agent/graph/context/mcpclient/SupportLabProbes，首正常action scope，服务端profile补齐模型漏掉的整体依赖，component/doc范围独立，实际error算attempt非健康。10graph+1PG有效红→绿，取消/两种commit-beforecheckpoint接手/日志子窗/blocked/文档必采/原预算等新120专用过。独审两bug各真实红→修：docscope不能calltool；超64KiB记录保存服务端规范args/status/rawsha有界witness，attempted/incomplete不解析preview。selector唯一性+状态witness又留红修复；外部同名payload不提升顶层。原型artifact纯模块未复制进产品。新scope语义分类/必要profile符合问题仍需独立真实审；不称语义已修。metadata无配置时context.built显式procedural_coverage_configured=false，旧行为不冒覆盖保证。没有代理持有产品代码。

v17新配置B07-coverage-config-first已session87745terminal0finished，SHA bcb296f00e2ab45cd4ff8f85a2e0613557c9552ca891494b781e99e6b0d8597f；95src/36源1149原index/7保全true/0模型embedding/新库全部表不变/连接engine清理true。独审benchmark_readiness正在freshfirst-review，不往sealed输出写audit。一次nativeaction探测B07-coverage-action-probe-first已真正1call，scope task_diagnosis/task-lifecycle、capids空由server补8+docs，4056reportedtokens未知0/4保全true；它不是当前F04实测或8run。root加45秒asyncio总timeout后prepare，原prepared/executed均exclusive，不再发送。

下一真实8run驱动已准备B07-coverage-live-preparation-first/live_driver.py（274dd67fd1fa8988f2d8a8dd30af7108f7598717df27bdbcba72da6544ccdc7e），干跑过，OUTPUT B07-L6d-qwen4-coverage-first尚未执行。保原三问/四故障/健康/门禁/原预算，CORPUS仍section-corpus-second仅原index，CONFIG_BUNDLE为v17新配置；需full23terminalgreen及独审新config后root串行执行。实际lab.prepare_services后新support_coverage_metadata helper观察容器6模块hash和实际registration，入Settings并final再核，不改旧helper。原immutableimage7034e044cde6e008c242e3e878ea70210a429cd013ea166dceceb517c11e4dd7可复用deps+当前src bind，执行前核实际image存在。

正文review第二版实际2call B07-review-prototype-v2-run-first已terminal0但两协议失败（F00漏inline/F02bareO误当leaf+长替换），0应用，25590tokens/未知0；独审40unit仍3material+1建议前提+2精度，major因果/排序已有改善不等通过。source执行结束时全保，后续root改evidence_coverage.py独审记drift_after_execution，不改旧receipt。新rendered协议first离线已封存但root发现把原引用强塞finalsupports会重挂错引，要求new_live_driver仅freshsecond改review-rendered-v2：原refs服务器immutableaudit，弱化可去错引且finalsupports只正确源，k不隐去原引用；wholeO/Q/D+serverrender、800chars/3072公开+1024thinking/12000input，尚无新model请求。代理只artifact独占，无src/tests/docs写。正式review发送许可/12预算/原稿透明revision/SSE/report事务仍未实现。

执行纪律：任何DB/pytest/model/live串行，纯文件审查可并行。pytest必须 RESEARCH_TEST_DATABASE_URL=postgresql+psycopg://research:research@127.0.0.1:15434/research_test + PYTHONIOENCODING=utf-8；普通suite重建public，不碰旧schema/PG15434卷。新结果fresh目录，原题/gold/失败/原始源/配置不覆盖。旧156是v14冻结AI对照，270/312点、136/156结论、84/138全文引用、47/156无据、空0，真人formal门禁未签；不要代签。下一步完成D16后的证据质量修复→新配置/真实8run和浏览器复验→新版本评测、clean部署及成功五分钟演示；旧失败保留，不能重抽美化。

关键入口：docs/PRD.md、ARCHITECTURE.md、ROADMAP.md，docs/DELIVERY_STATUS.md、DELIVERY_REPORT.md；代码前先规格→有效业务红→最小实现→必要相关/完整→新配置/真实验收。Playwright技能已读，npx可用；CLI独立session，禁HAR/trace/token落盘。artifact脚本在S6/B07-section-context-first：reimport_driver.py(精确second)、live_driver.py(原三轮+五故障自主)、browser_fixture.py、verify_browser.cjs。不要同时跑模型与其它live；执行前看当前权威进程句柄，不因超时/暂停重启。

当前真实8run second已terminal：R1awaiting_input/R2completed/R3completed，F00/F02/F03partial，F01/F04completed；三个partial的正文模型流全completed。F00已采唯一检索被输入预算裁掉，8O全送；不能仅归4000区或用删后7872推断删前有空间。详见fresh B07-coverage-compose-budget-design-first/DESIGN.md：精确工具序full12169（保原gap），实际构建trace无gap12159均超12000，v2仅共享重复环境字段可full11744/区3212/单max829，还原9项规范观察逐值全等；都是离线设计，产品未改。原first输出B07-L6d-qwen4-coverage-first已terminal0model0resource preflight failure：新driver把旧corpus config交currentpromptvalidator拒旧system，receipt false是baseline未采，不改。freshsecond ee2210f6762ffae6d4fb6f80f28ced8dd852270763eac26566430795de5f70ae只旧config exacthash+原index/manifest身份，当前config仍strict+actual全等，first失败纳入保全。root纯stdlib10门禁检查实际过，日志preflight-review-first/stdlib-first.txt；首失败后10file保全核对过，DB无首baseline不追认。session97597已终态，src/tests未变，本次文档状态更新发生于批次结束后的803项文件独核之后。

rendered-v2真实2call B07-review-rendered-run-first已terminal0，两protocol合法但partial（okfalse+g），0产品应用；24369tokens未知0。独审40unit仍3material（省略归任务/用户缺请求time而关联/可能→必然）+建议前提/精度；g主要是有据诊断不足而非无据句，不能拿partial门禁当修复。原稿/候选/rendered/serverfootnotes审计齐，renderer源标签范围还有局限。new_live_driver仅fresh B07-review-independent-model-prepare-first准备deepseek-v4-pro独立review路线（历史thinking1024成功记录，故最终true/1024，SYSTEM/公开3072/总4096保持，只有model变）；不得自己发送，待当前8runterminal后root新预注册最多2次。benchmark_readiness仅fresh B07-coverage-compose-budget-design-first量化实际F00重复字段losslesscodec以保sole检索，不改活动src。

2026-12-02本次状态核对：用户仅询问剩余与当前卡点，已答核心为证据送达和语义约束。当前DELIVERY_STATUS/REPORT已同步v17/4524及新8run，其他旧报告保原版本身份。screening_review已完成B07-L6d-qwen4-coverage-second-review/semantic-screening-first.{py,json,md}：8全读/7实际compose核对/0模型DB网络/8sourcehash全保，三轮与F01无material；F00/F02/F04共4material，F03正文有界但手册未送。所有引用ID合法，错误是语义/前提；整批未过。new_live_driver已封存B07-review-independent-model-prepare-first，27新文件+39父输入/11unit/0模型，deepseek-v4-pro仅model差异、true1024/公开3072/总4096不变；尚无execute/预注册，须root先查hash并fresh注册最多2request方发送，不能把准备当调用。当前不需要用户再次许可模型。下一步先完成预算无损方案实现前的规格/业务红及语义修订方案，不能用partial门禁当修复。

### v18 续接记录（2026-12-02）

PRD 5.78 / ARCH 8.23 / ROADMAP 7.54 已实施为 context v18 / graph v8。新 codec 在实际 compose 预算内共享逐字相同的环境值与同一观察时间。F00/F02/F03 保存输入原回归三红，现全保九个观察和八个文档引用，实际 sizing 11460/11483/11966。相关105过，full24 session77719已 terminal1（4575过、1旧测试压缩后不再触发裁剪）；测试加入实际全请求压力后62过，Ruff全绿，尚缺新完整绿。独立三轮 checker 现支持v2，旧 receipt 可读。

DeepSeek独立正文审核 session43576已terminal1，2次调用均45秒超时，无有效结构化候选，两usage未知，原件与.env保全，输出 B07-review-independent-model-execution-prepare-first/execution.json。v18只读配置 session81256已terminal0，B07-nested-env-config-first，SHA109beb5afd0a8ce03cbba07d27e307685f0c52b1ba100c217fbb5cd7473eea13，36/1149、96源码、10项保全和连接释放均true，0模型/embedding。

当前唯一外部进程 v18真实8run session87023，B07-nested-env-live-preparation-first-execute.txt，输出B07-L6e-qwen4-nested-env-first。查权威句柄终态前不要重启/并发DB/pytest/model/live或修改受保护的src/scripts/tests/live/docs。套件三轮 awaiting_input/completed/completed、F00和F01已completed且机械证据通过，仍须最终receipt及逐句审。new_live_driver仅准备v18 fresh browser artifact。benchmark_readiness已封存B07-ai-benchmark-v18-prepare，重绑165处相同跨度、60题120点，AI身份和已曝光回归性质明示；正另备五分钟可录制稿。正式AI新156行与当前clean部署、浏览器、实际演示仍待。

v18 后续：87023 terminal0，8/8机械、72 provider/460705 tokens无未知，5辩题8O/8D无输入裁剪。独立逐句审封存B07-L6e-qwen4-nested-env-first-review，F01 1处实质矛盾，R2/F04 2处轻微。浏览器 v18 80094 terminal1/18960 terminal0，5实跑，恢复completed、Lab completed而独立重试partial（24候选22unique16送6溢出；所有四个主题正文有引文），7下载DB逐字待核，浏览器已关闭。full25 session12211 terminal0 4576 passed/18skip/5 warnings/5 subtests。评测freeze_runtime已terminal0，源96配置109beb5a，原60/120/165。

当前唯一外部进程 89822，B07-ai-v18-retrieval-regression-first-execute.txt，v18冻结检索108份生成，每行JSON增量落盘。查终态前不要重启或改冻结绑定文件，不并行DB/模型/live。诊断48随后，现可并行作纯文件独审和评分。新版语义修复、浏览器超额检索修正、导出逐字复核、干净部署和演示仍需。

替代前句外部进程状态：89822 retrieval terminal0 108/108 real outputs all completed；B07-ai-v18-retrieval-mechanical-first.json 已汇总，三臂 AI有限参考 Recall@10 vector50.11% / hybrid47.06% / hybrid_rerank64.00%，MRR .3309/.3667/.4937，30题排名/6题不答排除。浏览器7份 DB精确 UTF8 只读核验 terminal0，B07-nested-env-browser-report-bytes-first.json，仍保持原服务端失败。当前唯一外部进程51130 diagnosis，执行日志B07-ai-v18-diagnosis-regression-first-execute.txt，原48行真实生成。查权威终态前不要重启或改冻结src、执行入口和配置、并行DB/model/live。逐行AI审核已启动，review文件在B07-ai-benchmark-v18-prepare/answer-review/。待诊断终态先summarize，有空档后运行tests/live/support_clean_deployment_check.py --execute --prepare-on-host --output artifacts/support-agent/S6/B07-clean-deployment-eleventh（确保不存在），保留实际终态与bytes。new_live_driver只在artifact准备检索容量代码修复，待冻结生成终态再评估应用。

完整评测状态：retrieval all108 verify通过，指标187/216点、102/108结论、66/90 whole citation、24/108 unsupported；diagnosis all48 verify通过，95/96点、48/48结论、46/48 whole citation、1/48 unsupported，207 attempts/1144084 tokens。AI/exposed regression/human=false/formal=false。干净部署B07-clean-deployment-eleventh terminal0 passed_clean_deployment_and_real_answer，actual_model_answer/broker/report_exported/owned_resources_absent全true。仅完整五分钟录像和F01修复后新真实复验尚未完成。

### v18 历史状态（2026-12-02）

v18 完整回归为4576 passed、18 skipped、5 warnings、5 subtests。真实 Agent 8/8完成且机械5/5，逐句AI复核发现F01一处实质矛盾。浏览器5次真实执行，恢复和Lab完成，独立重试因22 unique文档超过D16而partial，7份导出与实际数据库报告UTF-8字节完全一致。新版空卷干净部署已通过真实broker/worker回答、报告导出与资源清理。原60题新版AI回归已完成156行绑定评分，retrieval 187/216点、102/108结论、66/90整答引用支持、24/108含无据断言，diagnosis 95/96点、48/48结论、46/48整答引用支持、1/48含无据断言。均为AI已曝光回归，human/formal=false。

剩余工作是修正F01正文一致性并重跑真实Agent复验，处理浏览器D16超额的检索计划候选并重跑成功闭环，录制新版五分钟演示。

### v19 历史状态（2026-12-02）

当前源码为 context v19 / graph v9。F04 保存输入用例已验证 8D/8O 在原预算内完整送达。检索额度接入正式图，超量及 64 KiB 截断保留真实计数和缺口。完整后端 4590 passed、18 skipped、5 warnings、5 subtests。配置 B07-v19-config-first 完成，只读采集绑定 36 源/1149 片段，原配置、语料、旧评分和 .env 保全通过。

真实 Agent B07-L6g-qwen4-v19-first 终态机械 8/8；73 次供应商尝试，492174 已报告 tokens。独立逐句审核发现在第三轮及 F02 共三处实质归因问题。F01 矛盾未重现。新 F04 保留 6D/8O 并准确报告实测耗时。后续三组保存输入的真实正文对照各跑两次。追加说明纠正三处主要问题，精简说明出现无依据的前后读数比较，限定读数来源后第三轮改善，F02 仍建议用队列探针按任务核对。结果保存为 B07-v19-claim-scope-probe-first-results、B07-v19-claim-scope-probe-concise-results 和 B07-v19-claim-scope-probe-source-bound-results；产品提示待后续修订和真实复验。

浏览器 support-compose-retrieval-lab-first 终态通过五次真实机制验收，独立 retry 返回 6/8/2、15 个唯一文档全部送达，Lab 六次真实 MCP，七份导出与持久化报告 UTF-8 逐字节相等。B07-clean-deployment-twelfth 终态通过当前空卷部署。五分钟成片与字幕在 B07-interview-demo-video-workflow-first/v19-final，300 秒、7200 帧、94 秒真实录屏、6 秒同批截图、200 秒收据回看，无音轨，qa.json 已保存。DELIVERY_STATUS、DELIVERY_REPORT、ACCEPTANCE、DEPLOYMENT、INTERVIEW、INTERVIEW_QA、RESUME、EVALUATION_REVIEW、EXPERIMENTS 已对齐当前证据。

正式评测当前 36 题原生未签署包为 B07-current-section-review-36-first。24 诊断题仍用原 60 题工作簿签署对应 24 题。同一工作簿用于 dev、freeze、holdout。v18 的 156 行报告为已知题 AI 回归。正式参考证据的真人签署和后续答案审核仍需真实审核者。上述测试、Agent、浏览器、部署和正文对照进程均已结束。
