# SupportLab 消息发布与不确定结果

## 适用范围

本手册说明业务提交到消息发布之间的边界。API 先保存任务记录，再调用发布器，最后保存发布状态。数据库事务与 broker 发送不是同一个原子操作，查询结果时必须分别核对任务是否存在、发送是否确认和是否已经执行。

## 状态与事件

新任务的投递状态从 `pending` 开始。发布调用正常返回后，服务记录 `broker.publish_confirmed`，并尝试将状态写为 `published`；这个标记不能证明 worker 已经收到或完成任务。任务已运行或终结时，重复提交也可能直接返回原行，不重新发布。

| 错误码 | 应怎样解释 |
| --- | --- |
| `broker_publish_unknown` | 发布调用没有取得确定结果，消息可能未发送，也可能已送达但回应丢失。 |
| `publication_store_unavailable` | 发布调用已返回，但保存确认状态未得到确定回应，需要查询原记录。 |
| `storage_unavailable` | 业务存储操作不可用；需要结合接口、时点和原记录确定受影响阶段。 |

发布异常时服务尽力写入 `unknown` 并记录 `broker.publish_error`。若这次数据库写入也失败，原行仍可能是 `pending`，不能把所有 503 固定解释为同一种保存状态。已经为 `published` 的记录不会被后续标记降级；执行状态仍应单独读取。

同一任务重试发布时可能再次记录 `task.accepted`。事件条数不能直接当作新建任务数，应核对任务 ID 和原 `accepted_at`，再解释这次请求产生了什么变化。

## 只读检查顺序

先保留原 `request_id` 与文本，核对原任务 ID 和 `input_hash`。如果能查询到行，分别阅读 `publication_state`、执行状态及时间字段。再以同任务 ID 查 API 接受、发布确认或发布错误事件，并核对同时间窗内 broker 和消费者观察。

如果网络响应中断或返回不确定错误，由业务客户端使用原请求身份查询或显式重试。相同文本复用原身份，不同文本会产生冲突。是否需要再次发布由业务服务依据原行决定，诊断工具没有发布或修改记录的能力。恢复连通性后，还要检查旧任务的保存状态和消费事实，再用新任务确认当前链路。

## 结论边界

发送异常不等于消息没有进入 broker，HTTP202不等于本次发生了新投递，`published` 也不等于结果已经持久化。单次日志缺失不能推断从未发送，依赖恢复不能证明未知投递已自动重发。身份复用减少重复新建业务记录，但不承诺任意异常下外部副作用恰好发生一次。

## 源码依据

- [提交、发布和确认状态顺序](../../../src/techresearch/supportlab_api.py)：`LabTaskService.submit`。
- [单次消息发布与发送预算](../../../src/techresearch/supportlab_tasks.py)：`LabTaskPublisher.publish`。
- [请求复用与投递状态保存](../../../src/techresearch/supportlab_storage.py)：`admit`、`mark_publication`。
