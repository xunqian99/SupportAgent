# SupportLab 消费者与队列观察

## 适用范围

本手册用于解释已登记环境中的队列和 worker 采样。只读工具查询固定队列与指定 worker；工具参数不能切换到任意主机、队列或命令。排查前先确认环境、服务、队列与 worker 标识来自同一部署范围。

## 观察字段

`get_queue_status` 的 `depth` 是本次采样时队列列表的长度。消息离开列表后仍可能等待确认或正在执行，因此深度为零不等于所有任务已完成，深度非零也不能唯一说明消费者停止。

`get_worker_status` 分别保留 ping 与订阅队列查询的响应：

| 字段 | 含义 |
| --- | --- |
| `ping_responded` | 指定 worker 是否回复本次 ping。 |
| `queues_responded` | 是否取得本次队列订阅响应。 |
| `response_state` | 两项都有响应为 `responding`，仅一项响应为 `partial_response`，均无响应为 `no_response`。 |
| `queue_subscribed` | 取得订阅响应时，是否包含登记队列；没有响应时为未知。 |
| `unregistered_queue_count` | 响应中其他队列的数量，不提供这些队列的自由查询能力。 |

`status=ok` 表示取得了符合契约的采样，可以同时出现 `no_response` 和 `reachable=false`。`status=error` 则表示本次探针未能完成可靠采样，必须保留错误码，不能填成正常值。

worker 的 `reachable` 根据这次控制回复计算，不是对业务就绪的完整检查。即使已有响应和正确订阅，也仍需核对任务领取、下游请求及结果保存，才能判断用户报告的链路是否可用。

## 只读检查顺序

先看 broker 是否可达与队列深度，再看指定 worker 的两类响应和目标队列订阅。用相同环境、相近时间的多次采样观察变化，并关联用户提供的任务 ID。检查 API 接受及发布事件后，继续核对 worker 的 `task.received`、`task.started`、下游请求和结果提交事件。

如果消息仍在队列而没有 worker 事件，当前证据只能支持“尚未观察到消费”。若 worker 无响应但 broker 可达，还需要区分进程、控制通道、订阅范围或采样等待等因素；必要时由有权限的维护者补充独立的服务管理记录。只读 Agent 不能因此自行执行启停操作。

## 结论边界

历史正常响应不能代替当前采样，瞬时积压也不能单独构成根因。恢复后应查看原任务是否开始并完成，同时用新任务验证当前链路。`task.skipped` 表示这次消息未重新领取已被领取或终结的业务记录，不能仅凭该事件认定任务已经成功。日志缺失或截断时应明确证据缺口，不补造消费过程。

## 源码依据

- [队列与指定 worker 探针](../../../src/techresearch/supportlab_probes.py)：`queue_status`、`worker_status`。
- [固定工具参数](../../../src/techresearch/support/diagnostic_contracts.py)：`QueueInput`、`EnvironmentInput`。
- [领取、跳过和执行事件](../../../src/techresearch/supportlab_tasks.py)：`execute_lab_task`。
- [业务领取条件](../../../src/techresearch/supportlab_storage.py)：`LabTaskStore.start`。
