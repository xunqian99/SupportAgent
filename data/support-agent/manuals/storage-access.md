# SupportLab 数据库访问与结果持久化

## 适用范围

本手册说明业务记录与只读数据库探针各自能证明什么。任务身份、输入 hash、执行与投递状态，以及受支持的完成或失败结果保存在专用 PostgreSQL 表中。Celery 在本示例中忽略结果后端，通用结果查询不能替代业务记录查询。

## 连通检查与业务写入

`check_database_connection` 使用固定登记的探针账户，验证可建立连接、事务为只读以及固定查询成功。`reachable=true`、`read_only=true` 只说明该账户在本次采样范围内通过检查，不证明 API 或 worker 的业务写权限，也不审计其他账户、数据库或全部任务结果。

业务 worker 会先领取 `accepted` 任务，再调用下游，最后执行带任务状态和 worker 身份条件的终态写入。完成结果必须与同一任务、原输入及其 hash 对应。已有完成或失败终态不会被另一次终态写入覆盖。

## 如何阅读事件

`task.received` 表示 worker 收到了消息，`task.started` 表示领取成功；`downstream.request_completed` 表示下游请求返回了有效结果。`result.write_started` 与 `result.write_committed` 用于说明保存阶段，后者在数据库事务返回成功后记录。

`result.write_error` 也可能出现在领取阶段，此时尚未调用下游，因此不能直接写成“计算完成但结果丢失”。写入异常还可能发生在事务已经提交之后，服务不会据此尝试保存第二种终态。日志采用尽力记录，缺少提交事件同样不能单独证明数据库没有提交。

## 只读检查顺序

先核对环境和采样时点，再比较 API 查询、worker 错误与只读探针是否描述相同目标和时间窗。对用户给出的任务 ID，核对请求身份、输入 hash、执行状态、worker 身份及开始、结束时间。随后关联领取、下游与保存事件，区分连接失败、尚未计算、已返回结果和持久化结果不确定。

连接恢复后，重新查询原任务并与恢复前已保存的记录比较。对于故障期间的提交，应先确定是否存在对应业务行；新任务完成只能证明当前链路可用，不能证明旧任务都已补写。

## 结论边界

数据库不可达不等于持久数据已经永久丢失，探针成功也不等于业务写入成功。证据不足时，应保留原记录、时间窗和错误观察，说明仍需核对的任务或提交结果。不要把建议的恢复动作描述为已经执行，也不要通过改写原终态来表示当前环境恢复。

## 源码依据

- [固定只读连接检查](../../../src/techresearch/supportlab_probes.py)：`database_connection`、`_database_query`。
- [业务记录与条件写入](../../../src/techresearch/supportlab_storage.py)：`LabTaskStore.start`、`succeed`、`fail`。
- [执行与持久化事件](../../../src/techresearch/supportlab_tasks.py)：`execute_lab_task`。
