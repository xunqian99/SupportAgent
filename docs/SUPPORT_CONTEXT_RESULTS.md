# SupportAgent v19 范围判断与复验

**上一次新题实测为 [13/20（65%）](SUPPORT_INTENT_RESULTS.md)，v19 尚未实测。** 上次的要点覆盖率为 36/40（90%），但整题还要通过结论、全文依据及引用检查。[v18](SUPPORT_BOUND_RESULTS.md) 修复了回放时误删关键句及无依据补充的问题。v19 进一步处理了“只知道”一类措辞造成的误判，减少忽略用户数据、上轮证据及其他子问的情况。已保存的旧会话仍按原版规则处理。

## 回答范围

高质量模式在打包上下文前检查是否真的只有一个缺证的现场统计需求。仅在无上下文、无已知计数、无独立手册需求且问题明确缺证时，才走只保留判断边界和核验步骤的路径。其余情况仍保留经过校验的直接回答。选择结果由程序写进请求，历史裁剪和模型提要不能自行改变发布策略。对已给两个数的情况，本次验证的是保留回答机会，计算结论还需核对数据口径和实际回答。

| 例子 | 预期处理 |
|---|---|
| 只有说明书，昨晚实际开机几次，应该怎样核实？ | 说明缺少现场记录，并给出取证步骤 |
| 只知道昨天成功 320、失败 80，失败率是多少？ | 保留用户给出的数据，避免直接判为缺证 |
| 光靠计费说明，月费怎么计算？能算出昨日实际费用是多少吗？ | 保留有依据的规则解释，单独处理缺失的现场数据 |

## 离线检查

第一版 `ddc1f76` 在第一批 12 组中有 9 组同时选对两个方向，问题包括月费算法、附加操作步骤和没有“多少”字样的用量提问。最终版 `8d37bf3` 在这批开发资料的复测中为 12/12。第二批 12 组最初记录为 10/12，检查发现两对同题面随上下文变化的样本按文本相等错误地传入了相同的历史。改按正反方向传入历史后为 12/12，产品代码和题面保持不变。

两批都只检查回答路径选择。题目由 AI 设计，实际回答质量、复杂口语、跨知识库泛化和新题准确率都未由此得到验证。数字检测保守，仍存在未识别的量词或混合请求。

[第一批首测](../artifacts/support-agent/S6/context19-routing-1216/results.json) · [第一批复测](../artifacts/support-agent/S6/context19-retest-1216/results.json) · [第二批原始](../artifacts/support-agent/S6/context19-routing-second-1216/results.json) · [第二批校正](../artifacts/support-agent/S6/context19-routing-second-1216/corrected.json)

[184 份旧草稿回放](../artifacts/support-agent/S6/context19-final-1216/summary.json)中，按保存的问题和上下文重建范围标记后，正文与引文均同 v18 一致。

针对性测试 500 项通过。Windows 全量测试 5,648 项通过、18 项跳过、36 项子测试通过，另有 5 条警告。跳过的符号链接、命名管道和目录同步相关测试在 Linux 上补测，18 项均通过。Ruff 检查通过。

### 复验路径选择

[24 组输入](answer-quality-context-routes.json)分别保存每一侧的提问与历史消息。每组须同时选对两个方向。第一侧只要求说明现场数据缺口和核查办法，第二侧保留完整回答机会。两批中 v18 分别通过 1 组和 2 组，最终版均通过 12 组。在项目根目录运行以下命令即可核对，不依赖历史归档或在线服务。

```powershell
@'
import json
from pathlib import Path
from techresearch.support.evidence_brief import BOUND_DOCUMENT, GAP_DOCUMENT, document_system
from techresearch.support.grounded_answer import BOUND_FORMAT, CONTEXT_FORMAT

groups = json.loads(Path("docs/answer-quality-context-routes.json").read_bytes())
expected = {"gap": GAP_DOCUMENT, "retain": BOUND_DOCUMENT}
for name, pairs in groups.items():
    assert len(pairs) == 12 and all(pair.keys() == expected.keys() for pair in pairs)
    for version in (BOUND_FORMAT, CONTEXT_FORMAT):
        hits = [
            all(document_system(version, pair[k]) == prompt for k, prompt in expected.items())
            for pair in pairs
        ]
        print(name, version, sum(hits), "/", len(hits))
        if version == CONTEXT_FORMAT:
            assert all(hits), [i for i, ok in enumerate(hits, 1) if not ok]
'@ | .venv\Scripts\python.exe -B -
```

## 历史成绩核对

在保存了原归档的本机，以下命令重新计算原有评审标签的通过率，逐题核对可见答案的哈希、两项要点、结论、引用要求、无据项和每次请求的预留与结算。运行无需供应商服务。评分的语义判断仍来自原 AI 复核。

```powershell
.venv\Scripts\python.exe -B -m scripts.verify_support_holdout --batch semantic --review
.venv\Scripts\python.exe -B -m scripts.verify_support_holdout --batch intent --review
.venv\Scripts\python.exe -B -m scripts.verify_support_holdout --batch bound
```

| 记录 | 整题通过 | 要点 | 请求数 | 估算费用 |
|---|---:|---:|---:|---:|
| 更早预算下的单次盲测 | 10/20 | 32/40 | 211 | 3.708309 元 |
| 本次 12 元预算下的单次盲测 | 13/20 | 36/40 | 219 | 3.746272 元 |

[备用题包](answer-quality-bound-holdout.json)的 20 道题在 v18 冻结后编写，未经模型回答。它早于本次 v19 的额外改动，不能称为 v19 冻结后独立新编的验证集。后续实跑应注明这一限制。题面及评分包哈希保持不变，若进行第二批付费验证，先扣除已用的 3.746272 元，剩余估算上限为 8.253728 元。每题至多一次，不额外调用付费评委。

预设目标为整题超过 90%，即至少 19/20。即便在独立同分布的抽样假设下，19/20 对应的 Wilson 95% 区间也约为 76.4% 至 99.1%。题目由 AI 编写，来自同一知识库，实际代表性还有局限。仅凭这 20 题无法证明线上总体水平稳定超过 90%。
