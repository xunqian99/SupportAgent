# SupportLab 下游请求与超时判断

## 适用范围

本手册解释下游服务存活、依赖探测和实际业务请求的区别。下游的 `/health` 用于进程存活检查，`/probe` 用于依赖路径采样，`/work` 处理关联任务身份的业务输入。一个健康端点可访问，不能单独证明业务请求的响应、内容和结果保存都正常。

## 三类预算

worker 的 `downstream_timeout_seconds` 约束业务下游请求阶段；MCP 的 `network_timeout_seconds` 约束探测中的网络等待；`probe_timeout_seconds` 为完整探针提供总预算。它们是不同组件的配置，实际值由部署者确认，不能把一个工具的等待时间直接当成业务请求预算。

因此，同一个时段内，依赖探针可能已经返回 `probe_timeout`，而业务请求仍在等待，或稍后保存 `downstream_timeout`。这两个错误码应分别保留，并注明工具、环境、采样时间和请求范围。

## 请求与结果字段

worker 向固定下游发送任务 ID 和文本，返回值需要包含同一个任务身份、输入 hash 和对应处理结果。HTTP非成功响应或连接异常会产生 `downstream_unavailable`；无法解析或不符合本任务契约的响应会产生 `downstream_invalid_response`。受支持的失败会进入保存阶段，结果能否持久化仍需查看业务记录。

日志中的 `downstream.request_started`、`downstream.request_completed`、`downstream.request_timeout` 或 `downstream.request_error` 用于区分请求阶段；继续核对 `result.write_committed` 和任务查询结果，才能确认保存的终态。

## 只读检查顺序

先核对 API 与下游的独立采样，再关联同一任务的业务请求和 worker 观察。比较各组件实际预算与错误时点，避免仅凭“超时”两个字合并不同阶段。查询任务状态、`error_code`、`result` 与 `downstream_elapsed_ms`；保留探针的 `latency_ms` 和采样时间作为另一份观察。

恢复后重新采样依赖，并由业务客户端提交新任务验证当前链路。若原任务已经保存失败，原失败事实应保持；新任务成功不能反过来说明原请求没有失败。

客户端与服务端时点也应按相同任务 ID 对齐；无法可靠关联的耗时或日志只能列为待验证材料。

## 结论边界

客户端超时不能证明服务端没有执行或已经取消。探针耗时和业务耗时的测量范围不同，单次值不能推广为性能结论。若业务写入不可用，应报告无法确认保存结果，而不是把请求超时自动解释成已持久化失败。只读工具可提供检查依据与建议，不能代为修改超时参数或执行修复。

## 源码依据

- [下游接口与响应验证](../../../src/techresearch/supportlab_downstream.py)：`create_downstream_app`、`DownstreamClient`。
- [请求事件和失败保存](../../../src/techresearch/supportlab_tasks.py)：`execute_lab_task`。
- [依赖采样与整体预算](../../../src/techresearch/supportlab_probes.py)：`_operation`、`_http`、`dependency_status`。
- [业务与探针预算配置](../../../src/techresearch/supportlab_config.py)：`SupportLabSettings`、`SupportLabProbeSettings`。
