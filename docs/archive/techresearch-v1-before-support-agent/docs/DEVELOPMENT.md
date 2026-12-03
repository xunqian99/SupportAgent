# TechResearch 开发规范

## 1. 规格驱动与测试先行

变更顺序：PRD验收 → ARCHITECTURE接口/状态/模型 → ROADMAP映射 → 可执行测试 → 实际运行红 → 实现最小改动 → 阶段测试及相关回归 → 记录。四份文档在业务代码前完成；后续允许基于实现发现修正规格但保留理由。

每阶段红绿输出落 artifacts/acceptance。不能先写实现再补一个永不失败的测试证明TDD。mock只用于确定性/错误分支，不得作为真实模型/工具验收。离线、PG/Redis、真实供应商、浏览器与人工评测分别报告。不要追逐测试数量。

## 2. 模块边界

src/techresearch：config 配置；schemas数据边界；providers模型；acquisition来源和MCP；parsing文本；retrieval检索；storage事务；graph编排；evidence引用/报告；runtime后台；api路由；evaluation实验。禁止API中拼模型提示、检索层写UI文案、图直接访问环境密钥。协议可替换，测试fake从测试注入，生产不提供demo模式。

## 3. Python与前端

Python3.12、类型注解、Pydantic限制外部输入、ruff格式与静态检查、pytest。优先清晰的小函数；数据库每次事务短小，远程调用不持行锁。HTTP使用明确timeout/大小限制，不能except Exception后返回成功。捕获异常必须保存可操作错误原因，响应不泄露密钥。密码使用安全hash，令牌随机、库中只存hash。

React TypeScript严格模式；Ant Design复用表单/抽屉/确认对话框；aria标签、键盘操作、窄屏；工具调用默认折叠。界面不显示虚构任务和效果统计。错误、空状态、加载、已取消均有清晰行为。

## 4. 数据与安全

PG+Redis使用独立服务、端口、卷、测试库；不清理旧项目。每个用户操作都验归属，包含检索/证据/事件/下载。数据库迁移版本化，历史快照不可变。外部URL只能公开HTTP(S)白名单且验证DNS，禁止跟随未校验重定向。外部文本是数据，不得改变系统提示、工具白名单、预算。MCP官方server只读且工具白名单。

密钥仅.env/环境，.env及原始令牌不提交；日志脱敏。不能遍历用户私有文件找key。HTML导出转义外部内容；资料软删除与报告保留明示。

## 5. 真实模型验收

显式执行live-smoke，保存模型名/维度/地区、日期、真实source版本、token、耗时、定位验证；不要保存key。未配置必须非零退出并列缺失变量。少量真实问题通过也不能外推120题质量。

百炼默认qwen-plus非思考、text-embedding-v4 1024维、qwen3-rerank。Tavily与GitHub MCP测试各自有结果。Langfuse缺key可关闭，但自己的PG审计必须存在。供应商用量响应为准；缺用量标unknown，不能填零伪装免费。

## 6. 实验复现

运行配置、模型参数、程序版本、资料清单hash、分割、检索k、预算、错误和随机性一起保存。候选题必须人审；保留集需要freeze文件并匹配资料hash。评测失败任务留在分母；无答案题不把Recall填成满分。引用存在性由程序检查，语义支持由人工。模型评审单列。简历数据只引用实际产物。

## 7. 验收与提交

通用命令：uv sync --locked；docker compose up -d postgres redis；uv run alembic upgrade head；uv run pytest；uv run ruff check src tests；cd web 后 npm ci / npm run build。前端真实浏览器验收包含创建/确认/事件/引用/导出，缺key时只记录实际能观察的路径。

提交按阶段、说明需求ID与验证；不擅自提交旧工作区或发布远端。改数据库先迁移后模型，破坏性清理需明确用户授权。PR/提交描述交代行为、测试、尚未完成的真实验收。未通过的阶段可以继续基础设施建设，但不能在台账写完成。
