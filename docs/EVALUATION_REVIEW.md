# 60 题证据审核与正式执行

原 60 题和 120 个必答点均已保留。方案 A 采用 AI 探索性评测，v24 批次的 108 份检索答案和 48 份诊断答案已评分并按 dev/holdout 汇总。本文记录仍待真人签署的正式流程。[AI 探索性评测](AI_EVALUATION.md) · [当前交付状态](DELIVERY_STATUS.md)

已有精简的 24 道诊断题逐点审核表和离线导入脚本，36 道检索题沿用现有精简表。真人审核与正式评测待完成。[统一审核入口](../artifacts/support-agent/S6/B07-human-review-entry-first/README.md)

## 36 道检索题

当前评审包绑定 36 个资料版本、1149 个片段。复制未签署审核表，填写本人标识、带时区的审核时间、每题结论和理由。每点在 `evidence` 中填写经核对的 `chunk_id`、`start` 和 `end`，或在 `gap` 中写明缺口。165 个候选摘录可用于定位原文。不可答题保留空 gold 并逐点说明缺口。逐点完成后由审核者确认 `human_reviewed`。[36 题未签署审核表](../artifacts/support-agent/S6/B07-retrieval-question-review-notes-first.json) · [当前原始评审包](../artifacts/support-agent/S6/B07-current-section-review-36-first/packet.json) · [可读评审材料](../artifacts/support-agent/S6/B07-current-section-review-36-first/review.md)

审核表可转换为原生评审包。待执行的隔离配置已采集，绑定 v24/v14、qwen4-max、正文思考和决策 JSON schema。源码变更后须重新采集。[v24/v14 配置](../artifacts/support-agent/S6/B07-v24-context-config-second/config.json) · [配置收据](../artifacts/support-agent/S6/B07-v24-context-config-second/acceptance.json) · [所有权收据](../artifacts/support-agent/S6/B07-section-corpus-second/evaluation-ownership.json)

```powershell
$src = 'artifacts/support-agent/S6/B07-current-section-review-36-first/packet.json'
$actual = 'artifacts/support-agent/S6/B07-v24-context-config-second/config.json'
$owner = Get-Content -Raw 'artifacts/support-agent/S6/B07-section-corpus-second/evaluation-ownership.json' | ConvertFrom-Json
.venv/Scripts/python.exe -B scripts/convert_support_retrieval_question_reviews.py convert --source-packet $src --notes 'REVIEWER-NOTES.json' --output 'REVIEWED-NEW'
(Get-Content -Raw 'REVIEWED-NEW/packet.json' | ConvertFrom-Json -DateKind String).cases | ForEach-Object { ConvertTo-Json -InputObject $_ -Depth 100 -Compress } | Set-Content -Encoding utf8NoBOM 'REVIEWED-NEW-CASES.jsonl'
$evalArgs = @('--execute','--source-packet',$src,'--reviewed-packet','REVIEWED-NEW/packet.json','--actual',$actual,'--username',$owner.username,'--data-root',$owner.data_root)
.venv/Scripts/python.exe -m techresearch.cli support-evaluate @evalArgs --split dev --output 'RETRIEVAL-DEV-NEW'
.venv/Scripts/python.exe -m techresearch.cli support-freeze --dataset 'REVIEWED-NEW-CASES.jsonl' --actual $actual --output 'RETRIEVAL-FREEZE-NEW.json'
.venv/Scripts/python.exe -m techresearch.cli support-evaluate @evalArgs --split holdout --freeze 'RETRIEVAL-FREEZE-NEW.json' --output 'RETRIEVAL-HOLDOUT-NEW'
```

每个分组运行 18 题 × 3 方案。证据不足的文档或冲突题可保存审核意见，进入正式冻结前须补足相应证据。题目已曝光，结果按已知题报告。[正式入口指引](../artifacts/support-agent/S6/B07-formal-evaluation-entry-pointer-first/README.md)

旧 7986 片段索引的 packet 继续作为历史原件。dev-gap-04 按用户确认解释不同场景的配置建议及适用部署版本缺口。holdout-gap-06 使用完整正文后的 TCP 中断归档，核对已保存草稿与实际运行终态。[旧索引评审包](../artifacts/support-agent/S6/B07-complete-draft-index-first/current-review-36/packet.json) · [冲突题证据](../artifacts/support-agent/S6/B07-six-conflict-evidence-first/README.md) · [完整正文中断收据](../artifacts/support-agent/S6/B07-complete-draft-cut-first/acceptance.json)

每组原生检索结果生成后，先导出独立答案评审表。审核人在副本中填写 `human_reviewed`、每行的 `reviewer_kind=human`、标识、带时区时间、理由及各项判断。所有行均须评审，包括失败和空答。每处正文引用填写一次 Unicode 码点区间、是否支持该陈述及理由。对 holdout 追加原执行使用的 `--freeze`，有显式选题时沿用原 `--case-id`。

```powershell
.venv/Scripts/python.exe scripts/review_support_retrieval_answers.py prepare --bundle RETRIEVAL-RESULT-DIR --source-packet SOURCE.json --reviewed-packet REVIEWED.json --actual artifacts/support-agent/S6/B07-v24-context-config-second/config.json --output ANSWER-REVIEW-DRAFT.json
.venv/Scripts/python.exe scripts/review_support_retrieval_answers.py finalize --bundle RETRIEVAL-RESULT-DIR --source-packet SOURCE.json --reviewed-packet REVIEWED.json --actual artifacts/support-agent/S6/B07-v24-context-config-second/config.json --reviewed-answers ANSWER-REVIEW-SIGNED.json --output RETRIEVAL-METRICS.json
```

指标单独保存，按检索方案与题型统计排名、必答点、引用支持、结论适当、含无据断言、业务完成率、耗时和用量。整答引用支持以文档题和冲突题为分母。引用与陈述配对支持以实际出现并已审核的引用为分母。输出绑定原结果、题包、配置及答案审核文件，可与原运行收据一同复核。

正式诊断对照的 fixed_workflow 和 react_workflow 当前均显式绑定 legacy_free_text composer、格式和 system prompt hash。任务诊断正文协议的接线不会静默改变这批历史实验条件。若正式评测采用任务诊断协议，必须重新冻结配置、提示和评分协议。

## 24 道诊断题

24 道诊断题对应 36 个真实观察包、24 个彼此不同的主任务及 9 份较早的采样附件。复制 60 题工作簿，逐点审查 24 道诊断题，仅在 `review` 中填入审核者标识、带时区时间、审核理由与证据 ID。证据不足应填写缺口。先签齐 24 道，再用同一份工作簿执行 dev、生成冻结文件和执行 holdout。公开观察可以进入模型，`reviewer-only` 资料用于审查。回放以原采样时间为准。[逐题材料](../artifacts/support-agent/S6/B07-60-review-evidence-fifth/README.md) · [审核工作簿](../artifacts/support-agent/S6/B07-60-review-evidence-fifth/review.json) · [证据核对](../artifacts/support-agent/S6/B07-60-evidence-fifth-independent-second.json)

诊断对照入口默认dry-run，既不加载部署设置，也不创建资源：

```powershell
.venv/Scripts/python.exe scripts/run_support_diagnosis_comparison.py
```

使用按目标源码重新采集的完整配置 v2、隔离 schema 的所有权收据及新的输出目录。脚本按所有权收据建立只读连接，在模型调用前核对索引和配置。同一轮的三个命令使用同一份已审核工作簿。示例中的大写文件名需换成实际路径。[v24/v14 隔离配置收据](../artifacts/support-agent/S6/B07-v24-context-config-second/acceptance.json) · [所有权收据](../artifacts/support-agent/S6/B07-section-corpus-second/evaluation-ownership.json)

```powershell
.venv/Scripts/python.exe scripts/run_support_diagnosis_comparison.py --execute --source-bundle artifacts/support-agent/S6/B07-60-review-evidence-fifth --reviewed REVIEWED.json --actual artifacts/support-agent/S6/B07-v24-context-config-second/config.json --ownership OWNERSHIP.json --split dev --output artifacts/support-agent/S6/DIAG-DEV-NEW

.venv/Scripts/python.exe scripts/run_support_diagnosis_comparison.py --execute --source-bundle artifacts/support-agent/S6/B07-60-review-evidence-fifth --reviewed REVIEWED.json --actual artifacts/support-agent/S6/B07-v24-context-config-second/config.json --dev-result artifacts/support-agent/S6/DIAG-DEV-NEW/result.json --freeze-output DIAG-FREEZE-NEW.json

.venv/Scripts/python.exe scripts/run_support_diagnosis_comparison.py --execute --source-bundle artifacts/support-agent/S6/B07-60-review-evidence-fifth --reviewed REVIEWED.json --actual artifacts/support-agent/S6/B07-v24-context-config-second/config.json --ownership OWNERSHIP.json --split holdout --freeze DIAG-FREEZE-NEW.json --output artifacts/support-agent/S6/DIAG-HOLDOUT-NEW
```

每次结果包含result.json、answer-review.json和manifest.json。两个方案按题交替先后；固定工作流只做一次原题hybrid检索、逐个读取真实采集目标，ReAct使用正式图自主选择。两方案同模型、索引、六工具权限、12/20/300预算和12000/4000上下文限额，实际MCP外呼为0。失败和partial保留；本组件是实验输出内存汇总，不宣称产品持久化或broker投递。

开发集和保留集的答案各自独立审核。分别复制其 `answer-review.json`，为每行填写真实审核标识、时间、理由、各必答点是否覆盖、引用支持、作用域、无据断言及结论是否适当。失败和空答也应审核。对两个结果包分别运行下方汇总命令。

```powershell
.venv/Scripts/python.exe scripts/finalize_support_diagnosis_metrics.py --bundle artifacts/support-agent/S6/DIAG-HOLDOUT-NEW --reviewed-answers REVIEWED-ANSWERS.json --output DIAG-METRICS-NEW.json
```

评分分别输出各方案的必答点覆盖率、全点覆盖率、结论适当率、引用支持答案率、作用域遵守率、含无据断言答案率、终态分布、耗时与实际调用账。分母包含全部case×arm；未知tokens保留null并单列已知小计。不能把这些24题指标称为60题总体、Recall/MRR、实时MCP延迟或生产根因准确率。当前尚无可引用的正式质量数字。

## 历史评测记录

用户委托 AI 评审原题证据，保存的逐点材料记录了 AI 身份。旧评测完整保留 108 份检索答案与 48 份诊断答案，报告的必答点为 270/312、结论适当为 136/156、整答引用支持为 84/138、含实质无据断言为 47/156。[旧 156 份实际报告](AI_BENCHMARK_V2_RESULTS.md) · [旧协议](../artifacts/support-agent/S6/B07-ai-benchmark-v2-protocol/protocol-ready-draft.json) · [历史 v11 采集收据](../artifacts/support-agent/S6/B07-current-36-config-v11-first/acceptance.json)
