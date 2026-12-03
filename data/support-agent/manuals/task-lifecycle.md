# SupportLab 任务身份与生命周期

## 适用范围

本手册说明 SupportLab 示例业务的提交、执行与结果查询。它描述随资料清单绑定的代码行为，部署参数需以实际环境为准。业务客户端负责提交任务；只读诊断工具负责观察，不能代替客户端创建或修改任务。

## 身份和状态

`request_id` 标识一次逻辑提交，任务 `id` 标识对应的业务记录。`input_hash` 按原始输入的 UTF8 字节计算，用于核对输入是否一致。相同请求身份和相同文本复用原任务；相同身份配上不同文本会返回 409。排查时应同时记录这三个字段，不能只凭一段相似文本关联任务。

执行状态和投递状态需要分开阅读：

| 字段值 | 可以说明什么 |
| --- | --- |
| `accepted` | 任务记录已保存，尚未被业务 worker 成功领取。 |
| `running` | 某个 worker 已领取，不等于下游处理或结果写入已经完成。 |
| `completed` | 符合本任务契约的结果已保存为完成终态。 |
| `failed` | 已保存受支持的失败终态；其他异常仍可能使状态无法确认。 |
| `pending` / `published` / `unknown` | 分别描述待发布、发布调用已确认返回、发布结果未确认，与执行状态相互独立。 |

`POST /tasks` 的成功响应使用 HTTP202，也可能直接返回已有的运行中或终态记录。它不保证本次新建了任务、重新发送了消息或刚刚完成执行。应读取返回行，再按任务 ID 使用 `GET /tasks/{task_id}` 核对结果。Celery 在本业务中不保存结果后端，不能用它的通用结果状态替代专用 PostgreSQL 记录。

## 只读检查顺序

先对齐环境、请求身份、任务身份和输入 hash，再查看执行与投递状态。随后按同一任务 ID 核对 `task.accepted`、`broker.publish_confirmed`、`task.received`、`task.started`、下游请求及 `result.write_committed` 的时点。成功结果还应关联同一个任务，并与原输入 hash 对应。

如果提交响应中断，保留原请求身份查询或重试，避免把未知结果改成一次无关的新请求。已有终态应保留原事实；验证当前链路恢复时，可以另提交新任务并检查它是否真正完成。

## 结论边界

队列长度、进程存活和单条日志都不足以证明任务完成。日志为尽力记录，缺少某个事件不能单独证明该步骤未发生；写入异常也可能出现在提交之后。无法读取业务记录时，应报告已观察到的事实和仍缺少的材料，不把控制动作或响应外观当成执行结果。

## 源码依据

- [提交与查询接口](../../../src/techresearch/supportlab_api.py)：`LabTaskService.submit`、`create_api_app`。
- [业务身份、状态及条件终态写入](../../../src/techresearch/supportlab_storage.py)：`LabTask`、`LabTaskStore`。
- [执行事件与 Celery 结果配置](../../../src/techresearch/supportlab_tasks.py)：`create_celery_app`、`execute_lab_task`。
