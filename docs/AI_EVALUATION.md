# 60 题 AI 探索性评测

方案 A 使用 AI 逐点核查证据、逐份评分，并保存可复算的依据。结果记录 `reviewer_kind="AI"`、`human_reviewed=false` 和 `formal_quality_evaluation=false`。正式人工评测另有签署入口。[正式评测流程](EVALUATION_REVIEW.md)

## v24 证据与运行条件

离线预检已核对原 60 题与 120 个必答点。检索参考的 165 处摘录绑定当前 36 个资料版本和 1149 个片段。诊断参考绑定 24 个主任务、36 个真实观察包和 9 个历史附件。候选理由沿用已有 AI 逐点判断，本轮核对了材料绑定。预检使用 v24/v14 的 97 份产品 Python 源码和隔离配置，实际供应商调用为 0。[参考证据与预检](../artifacts/support-agent/S6/B07-ai-benchmark-v24-prepare-first/README.md)

v24 的运行入口与最终登记已通过预检，并在隔离 PostgreSQL 上只读复核了当前索引和完整配置。两类对照各自在保存完整 dev 输出哈希后冻结，再运行原 holdout。原题已曝光，按已知题回归报告。[离线协议](../artifacts/support-agent/S6/B07-ai-benchmark-v24-prepare-first/protocol.json) · [执行说明](../artifacts/support-agent/S6/B07-ai-benchmark-v24-execution-first/README.md)

## v24 检索实际对照

108 份回答全部完成并通过 AI 评分绑定校验。必答点覆盖 **179/216**，结论适当 **99/108**，整答引用支持 **62/90**，含无据断言 **30/108**。预先确定的六道证据不足题在三方案下有 13/18 份达到严格评分条件。[检索评分与绑定](../artifacts/support-agent/S6/B07-ai-v24-retrieval-quality-first.json) · [排名与运行指标](../artifacts/support-agent/S6/B07-ai-v24-retrieval-mechanical-first.json)

| 分组 | 方案 | 必答点覆盖 | 结论适当 | 整答引用支持 | 含无据断言 |
|---|---|---:|---:|---:|---:|
| dev | vector | 30/36 | 17/18 | 11/15 | 5/18 |
| holdout | vector | 29/36 | 17/18 | 9/15 | 6/18 |
| dev | hybrid | 31/36 | 17/18 | 11/15 | 4/18 |
| holdout | hybrid | 23/36 | 15/18 | 9/15 | 7/18 |
| dev | hybrid_rerank | 35/36 | 18/18 | 13/15 | 3/18 |
| holdout | hybrid_rerank | 31/36 | 15/18 | 9/15 | 5/18 |

vector、hybrid 和 hybrid_rerank 在 30 道文档或冲突题上的有限参考 Recall@10 分别为 50.11%、47.06% 和 64.00%。保留集重排覆盖 31/36 个必答点，三个方案的整答引用支持均为 9/15。三方案均未取得 `result_expires` 和 `pg_basebackup` 题所需的关键摘录。[原始运行与冻结](../artifacts/support-agent/S6/B07-ai-v24-retrieval-regression-first/freeze.json)

## v24 诊断实际对照

48 份历史观察回放均保存了答案，其中 18 份为 `completed`、30 份为 `partial`。最终 AI 评分包含对 11 份保留集答案的二次复核。合计必答点覆盖 **91/96**，结论适当 **45/48**，整答引用支持 **18/48**，含无据断言 **28/48**。固定流程平均 20.80 秒、48 次供应商尝试和 274303 个已报告 tokens。ReAct 平均 46.97 秒、172 次尝试和 987277 个已报告 tokens。两方案均使用相同历史观察回放，实际 MCP 外呼为 0。[最终诊断评分与绑定](../artifacts/support-agent/S6/B07-ai-v24-diagnosis-quality-all-final-first.json) · [诊断运行指标](../artifacts/support-agent/S6/B07-ai-v24-diagnosis-mechanical-first.json)

| 分组 | 方案 | 必答点覆盖 | 结论适当 | 整答引用支持 | 含无据断言 |
|---|---|---:|---:|---:|---:|
| dev | 固定诊断流程 | 23/24 | 12/12 | 4/12 | 8/12 |
| holdout | 固定诊断流程 | 23/24 | 12/12 | 5/12 | 6/12 |
| dev | ReAct | 22/24 | 10/12 | 5/12 | 7/12 |
| holdout | ReAct | 23/24 | 11/12 | 4/12 | 7/12 |

诊断结果中常见的问题是把历史采样窗口扩展到稍后探针、把 `no_response` 解释为没有成功采样，以及把 Celery 状态直接当作 SupportLab 业务最终状态。以上指标是 AI 探索性质量记录，不是人工正式质量结论。

## v18 实际对照结果

v18 冻结运行生成了 108 份检索答案和 48 份诊断答案。本次复核了 AI 评分记录与原始回答、引用区间的绑定，并重新计算指标。必答点覆盖 282/312，结论适当 150/156，整答引用支持 112/138，含无据断言 25/156。156 份回答全部非空，12 份 `partial` 均按实际保存正文评分。原保留集已经用于此前实验，本批属于已知题回归。[检索评分与绑定](../artifacts/support-agent/S6/B07-ai-v18-retrieval-quality-all-first.json) · [诊断评分与绑定](../artifacts/support-agent/S6/B07-ai-v18-diagnosis-quality-all-first.json)

| 分组 | 方案 | 必答点覆盖 | 结论适当 | 整答引用支持 | 含无据断言 |
|---|---|---:|---:|---:|---:|
| dev | vector | 30/36 | 17/18 | 9/15 | 6/18 |
| holdout | vector | 31/36 | 18/18 | 14/15 | 1/18 |
| dev | hybrid | 30/36 | 16/18 | 11/15 | 4/18 |
| holdout | hybrid | 29/36 | 17/18 | 12/15 | 3/18 |
| dev | hybrid_rerank | 33/36 | 17/18 | 12/15 | 3/18 |
| holdout | hybrid_rerank | 34/36 | 17/18 | 8/15 | 7/18 |
| dev | 固定诊断流程 | 23/24 | 12/12 | 11/12 | 0/12 |
| holdout | 固定诊断流程 | 24/24 | 12/12 | 12/12 | 0/12 |
| dev | ReAct | 24/24 | 12/12 | 11/12 | 1/12 |
| holdout | ReAct | 24/24 | 12/12 | 12/12 | 0/12 |

检索的有限 AI 参考 Recall@10 在 vector、hybrid、hybrid_rerank 三个方案中分别为 50.11%、47.06% 和 64.00%。重排覆盖的必答点最多（67/72），同时整答引用支持少于向量检索（20/30 与 23/30）。每个检索方案的引用指标只计预先指定的 30 道文档或冲突题。其余 6 道题在三方案中有 17/18 份正确处理了证据不足。[排名与运行指标](../artifacts/support-agent/S6/B07-ai-v18-retrieval-mechanical-first.json)

两种诊断方案在原 holdout 上均覆盖 24/24 个必答点，12/12 份答案的引用支持和结论适当性均通过 AI 评分。诊断使用相同的真实历史观察回放，本批实际 MCP 外呼为 0。[诊断运行指标](../artifacts/support-agent/S6/B07-ai-v18-diagnosis-mechanical-first.json)

在 `research-agent` 项目目录可离线复核答案绑定与指标。输出使用新的文件名。

```powershell
.venv/Scripts/python.exe -B -X utf8 artifacts/support-agent/S6/B07-ai-benchmark-v18-prepare/verify_reviews.py --mode retrieval --split all --output v18-retrieval-recheck.json
.venv/Scripts/python.exe -B -X utf8 artifacts/support-agent/S6/B07-ai-benchmark-v18-prepare/verify_reviews.py --mode diagnosis --split all --output v18-diagnosis-recheck.json
```
