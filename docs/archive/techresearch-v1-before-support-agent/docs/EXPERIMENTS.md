# 评测协议与当前结果

当前没有正式质量指标。120题位于data/evaluation/candidates.jsonl，均为**待人工审核候选**，60开发/60保留，每类20题。reference_sources只是审核线索，不是已经证明的答案；目前没有gold证据片段ID。

## 人工审核

逐题打开保存资料版本，修订required_points为可以判定的事实/约束；填写expected_chunk_ids和参考原文位置，无法回答题明确拒答边界。核对题意、来源日期和问题家族，填写human_reviewed=true、reviewer及reviewed_at。不能仅运行脚本将所有题标成已核对。重新修改题意时重审。

## 对照及消融

同一账户的不可变资料版本、同一qwen-plus参数与问题集：vector、hybrid、agent。各方案记录排名前10用于Recall@10/MRR，最多8片段进入生成。Agent指标使用各子题按执行/合并顺序得到的前10个不同片段，并在结果保存全部检索ID，不能把整库召回冒充Recall@10。

Agent快照实验只准local工具，运行时强制拒绝web/github，避免联网更新污染公平性。实时工具验收另行运行。去拆解（一个原问题）、去补查（零补查轮）、去上下文压缩（将原文继续传给最终报告）分别在开发集运行。后者保留发现提取以维持可比的引用结构，消融的是传递上下文压缩，不是取消所有模型摘要调用。

```powershell
uv run python -m techresearch.cli evaluate --username 用户名 --dataset 审核后的.jsonl --split dev --scheme all
uv run python -m techresearch.cli evaluate --username 用户名 --dataset 审核后的.jsonl --split dev --scheme agent --ablation no-followup --output artifacts/experiments/no-followup.json
uv run python -m techresearch.cli freeze --username 用户名 --dataset 审核后的.jsonl
uv run python -m techresearch.cli evaluate --username 用户名 --dataset 审核后的.jsonl --split test --freeze artifacts/experiments/freeze.json
```

冻结文件含资料版本hash、模型配置、代码hash、检索参数和数据集hash。配置改变后必须重新开发集验证与冻结；不能看过保留集结果后继续把它当未见测试集。每次任务结果存PG experiments，同时逐条更新产物JSON，失败保留。

## 人工答案标签

每个结果的human_labels初始null。审核者填写reviewer、citations_judged、citations_supported、points_total、points_covered及说明，再用summarize命令汇总。程序只验证引用版本/位置/原文；不能证明推理被原文支持。模型辅助评审另建字段，不能冒充human_labels。

完成率按status=completed除全部任务；partial（包括有缺口的拒答报告）单独保留，不当completed；可按类别单列合法拒答的人审结果。无gold证据的无法回答题Recall/MRR为null。用量缺失为null，汇总报告unknown_usage_runs；不能将缺失记0。时延报告均值之外应从原始runs计算分位数，样本不足不外推。

## 结果表（待真实运行）

| 方案 | Recall@10 / MRR | 人工必答覆盖 / 引用支持 | 完成率 | 时延 / Token |
|---|---|---|---|---|
| vector | 未测 | 未审 | 未测 | 未测 |
| hybrid | 未测 | 未审 | 未测 | 未测 |
| agent | 未测 | 未审 | 未测 | 未测 |

阻塞条件：模型凭据、来源完整性核对、120题人审及gold位置。当前源快照仅5份，覆盖并不足以回答全部候选问题；需补充Temporal、对应发布版本等官方资料，不能把缺资料误当算法效果。
