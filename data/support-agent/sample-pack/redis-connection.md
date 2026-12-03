# Redis Connection（自建演示摘录）

来源：Redis 官方 redis-py connection 文档。此文件是面试演示 fixture，不是企业内部资料。

连接检查应记录 endpoint 的登记名称、连接耗时和脱敏错误。Agent 只能调用已登记的连接探针，不能接收任意 URL 或执行命令。

连接超时和连接池耗尽是不同的观察；诊断结果需要保留采样时间，并与应用日志的时间窗对齐。
