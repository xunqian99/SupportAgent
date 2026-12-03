# 启动与故障复现

## Docker（推荐）

工作目录为 research-agent，复制 .env.example 为 .env 并填写密钥。不要覆盖已配置的.env。执行 `docker compose up -d --build`，等待migrate成功退出，API、worker、beat、web运行。访问 http://localhost:15173 注册账户。

PG localhost:55433，Redis56380，API18100，UI15173。数据卷techresearch_research_pg、techresearch_research_redis；raw资料在data/raw，需与数据库一起备份。不执行上级目录的compose、不删除已有卷。PG初始密码只在新卷首次生效，已有卷改密码需数据库命令配合。

模型和工具密钥只从env读取，改配置后 `docker compose up -d --force-recreate api worker beat`。Langfuse是可选的外部服务；填写公私钥及地址，未配置时本地PG审计照常保留。GitHub MCP二进制从官方v2.1.0镜像复制，不需要Docker socket。

## Python开发

Python3.12、uv、Node22+。`uv sync --locked`；`docker compose up -d postgres redis`；`uv run alembic upgrade head`；`uv run python -m techresearch.cli init-checkpoints`。

分别开终端：

```powershell
uv run uvicorn techresearch.api:app --host 127.0.0.1 --port 18100
uv run celery -A techresearch.worker:celery worker --pool=solo --loglevel=INFO
uv run celery -A techresearch.worker:celery beat --loglevel=INFO
# web目录
npm ci
npm run dev
```

Windows本机调试用solo；正式展示后台并发优先用Docker中的Linux worker。不要同时运行占相同端口的宿主API与Docker API。

## 真实来源

`uv run python -m techresearch.cli snapshot-sources` 将官方清单下载至data/catalog，manifest记录URL、抓取时间、hash、失败原因。网页抓取拒绝私网与未经验证的重定向，使用最终官方URL。

当前电脑的VPN DNS返回198.18/2001:2测试网段，初次获取被安全检查拒绝；使用管理员指定的 `FETCH_DNS_DOH=https://cloudflare-dns.com/dns-query` 得到公开IP后，仍验证全部IP并固定连接地址。普通网络可留空，不能通过放行私网解决该问题。

先在工作台注册，再 `uv run python -m techresearch.cli ingest-manifest --username 你的用户名` 导入保存资料。无模型时状态text_ready；配置模型后再次导入同样资料会补建向量，不创建新内容版本。

## 验收与故障

- `docker compose ps`：确认migrate退出0，其余服务正常。
- `uv run pytest`：测试使用独立research_test数据库，只允许此库名。不会清理research或旧ITDesk数据库。
- `uv run alembic check`：检查模型和迁移无差异。
- `docker compose restart api worker`：验证账户/资料/事件仍存在；有真实任务时验证checkpoint和过期租约回收。重启期间可能出现重复远程请求，不能承诺外部服务恰好一次。
- 取消任务：数据库先取消，旧租约不能再完成报告。已发送HTTP请求可能继续到返回，后续任务写入被阻止。
- MCP断连：最多重连一次；失败保存工具错误。无token不提供伪工具结果。
- 到达预算：停止新工具，已有资料与checkpoint保留；执行超时状态可见，可显式恢复，工具总次数不会清零。

## 部署范围

当前compose仅绑定本机，是面试演示部署。若公开发布，需要自己配置HTTPS、账户注册策略、数据库备份与外部服务额度。此项目没有替你发布到公网。
