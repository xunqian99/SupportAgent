# Celery Workers（自建演示摘录）

来源：Celery 5.5.3 官方文档 workers 章节。此文件是面试演示 fixture，不是企业内部资料。

Worker 进程负责从配置的队列取出任务并执行。排障时需要同时检查 worker 是否可达、绑定了哪些队列，以及队列是否持续积压。

| 参数 | 说明 |
| --- | --- |
| worker_prefetch_multiplier | 每个 worker 预取的任务数量 |
| task_acks_late | 任务执行后确认的示例配置 |
