# 离线复算 RAG 检索与回答质量

在 `research-agent` 目录运行 [rag_quality.py](../scripts/rag_quality.py)。脚本只使用 Python 标准库，读取本地文件并向标准输出打印 JSON。不会连接模型、数据库或网络，也不会改写实验记录。

## 从新克隆开始

```powershell
python scripts/rag_quality.py --demo --k 3
python scripts/rag_quality.py --example
```

`--demo` 运行三道合成题，便于检查空召回、无答案和缺失审核的计分。输出标记为 `source=demo`。用 `--example` 查看输入格式。要比较自己的结果，可在新文件中保存样例，替换题目、命中和审核标签，再运行以下命令。

```powershell
python scripts/rag_quality.py --input my-cases.json --split dev --k 5
```

一次输入对应一套实验条件。建议用数据快照、分块、向量和生成模型、提示词、评分协议的共同配置摘要作为 `config_id`，只让 `arm` 指定的检索方案变化。脚本核对每行声明的配置，无法独立验证本地标签来源。此模式标记为 `reviewer_kind=unverified`。

| 字段 | 约定 |
| --- | --- |
| `arms` | 所有待比较方案的唯一名称列表 |
| `cases[]` | 每题一个对象，含唯一 `id`、`split`（dev 或 holdout）、`category`、`references` 和 `results` |
| `references` | 各方案共用的参考片段 ID 列表。doc_qa、conflict 至少有一条。unanswerable 不参加排名 |
| `results[]` | 每题每方案恰好一行，含 `arm`、与顶层一致的 `config_id`、有序片段 ID 列表 `hits` 及两个审核标签。空召回填 `[]` |
| `citation_supported` | 审核者判断整份回答的关键陈述是否均有相应引用支持。无答案题填 `null` |
| `unsupported` | 审核者判断这份回答是否包含至少一项缺乏依据的断言，所有题型都适用 |

审核标签取 JSON 布尔值，未审核填 `null`。缺失整行、混入不同配置、重复 ID、同题重复方案均拒绝汇总。每次都在选择数据划分前检查整份输入。

## 复算 v24 历史检索实验

本机保留 [v24 评测记录](AI_EVALUATION.md) 时，可以执行以下命令。历史 `artifacts/` 未纳入 Git。缺失或被修改时脚本会报错退出。

```powershell
python scripts/rag_quality.py --v24 artifacts/support-agent/S6
python scripts/rag_quality.py --v24 artifacts/support-agent/S6 --split holdout --k 5
```

脚本以固定 SHA-256 核对运行清单与审核绑定文件，逐份校验计划、冻结配置、命中记录、回答和审核结果，再对同一题的三个方案核对参考片段。以下是从 36 题 × 3 个方案的 **108 份已保存回答** 复算的全量结果，包含已曝光的 holdout。6 道无答案题不参加排名及整答引用支持率。两项审核指标在各自适用范围内均无未审核项。

| 方案 | Recall@10 | MRR@10 | 整答引用支持率 | 含无据断言的回答比例 |
| --- | ---: | ---: | ---: | ---: |
| vector | 50.11% | 0.3309 | 20/30（66.67%） | 11/36（30.56%） |
| hybrid | 47.06% | 0.3667 | 20/30（66.67%） | 11/36（30.56%） |
| hybrid_rerank | 64.00% | 0.4937 | 22/30（73.33%） | 8/36（22.22%） |

这是历史 AI 已知题回归，使用有限参考片段与 AI 语义判断。未经过人工正式签署，不能据此推断当前在线代码的改进幅度、未见问题表现或人工确认的幻觉率。诊断实验另有 24 题，未混入此表。

## 指标解释

- **Recall@k** 按片段 ID 保留首次命中顺序并去重，取前 k 项，逐题计算覆盖的参考片段占全部参考片段的比例，再对适用题目等权平均。
- **MRR@k** 对每题取前 k 项中首个参考片段的排名倒数，再逐题等权平均。未命中和空召回都记零。k 可取 1 至 10，只影响排名指标。历史回答仍按原运行实际送入的证据评分。
- **整答引用支持率** 和 **含无据断言的回答比例** 分别使用自己的适用范围和审核记录。输出 `positive`、`reviewed`、`unreviewed` 和 `rate`。比例按正例数除以已审核数计算，零分母返回 `null`。缺乏依据的陈述可能为真，也可能为假。引用编号合法本身无法证明引用支持其结论。
