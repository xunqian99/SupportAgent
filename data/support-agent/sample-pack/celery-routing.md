# Celery Routing（自建演示摘录）

来源：Celery 5.5.3 官方文档 routing 章节。此文件是面试演示 fixture，不是企业内部资料。

任务可以通过队列名称路由到特定 worker。检查任务没有结果时，需要区分消息是否进入目标队列、worker 是否监听该队列，以及任务执行是否报错。

```python
task_routes = {"support.tasks.check": {"queue": "diagnostic"}}
```
