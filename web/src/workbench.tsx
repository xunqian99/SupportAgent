import { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  App,
  Button,
  Drawer,
  Empty,
  Form,
  Input,
  Popconfirm,
  Select,
  Skeleton,
  Space,
  Steps,
  Table,
  Tabs,
  Tag,
  Upload,
} from "antd";
import {
  ArrowRightOutlined,
  BookOutlined,
  FileTextOutlined,
  LogoutOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
  SettingOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import { api, download, token } from "./client";
import { EvidenceExcerpt, PlanEditor, RunLog } from "./components";
import type {
  Citation,
  Configuration,
  Report,
  Research,
  RunEvent,
  SavedEvidence,
  Source,
} from "./types";

const names: Record<string, string> = {
  queued: "等待执行",
  planning: "分析需求",
  needs_clarification: "待补充",
  awaiting_confirmation: "待确认计划",
  researching: "研究中",
  checking: "检查证据",
  completed: "已完成",
  partial: "部分完成",
  failed: "执行失败",
  timed_out: "已超时",
  cancelled: "已取消",
};
const active = new Set(["queued", "planning", "researching", "checking"]);
const example =
  "已有 PostgreSQL，预计 100 万个中文知识片段，两名后端。是否引入独立向量数据库？请比较过滤召回、维护成本和迁移风险。";

export default function Workbench() {
  const { message } = App.useApp();
  const [logged, setLogged] = useState(!!token());
  const [register, setRegister] = useState(false);
  const [view, setView] = useState("research");
  const [config, setConfig] = useState<Configuration>();
  const [configOpen, setConfigOpen] = useState(false);
  const [tasks, setTasks] = useState<Research[]>([]);
  const [selected, setSelected] = useState<Research>();
  const [sources, setSources] = useState<Source[]>([]);
  const [versions, setVersions] = useState<
    { version: number; created_at: string }[]
  >([]);
  const [reportVersion, setReportVersion] = useState<number>();
  const [report, setReport] = useState<Report>();
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [evidence, setEvidence] = useState<SavedEvidence>();
  const [citation, setCitation] = useState<Citation>();
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [problem, setProblem] = useState("");
  const [constraints, setConstraints] = useState("");
  const [clarification, setClarification] = useState("");
  const [error, setError] = useState("");
  const cursor = useRef(0);
  const fail = useCallback(
    (err: unknown) => {
      const text = err instanceof Error ? err.message : "操作失败，请重试";
      setError(text);
      message.error(text);
    },
    [message],
  );
  const refresh = useCallback(async () => {
    if (!token()) return;
    const [items, docs] = await Promise.all([
      api<Research[]>("/researches"),
      api<Source[]>("/sources"),
    ]);
    setTasks(items);
    setSources(docs);
  }, []);
  useEffect(() => {
    api<Configuration>("/configuration").then(setConfig).catch(fail);
  }, [fail]);
  useEffect(() => {
    const expired = () => {
      setLogged(false);
      setTasks([]);
      setSelected(undefined);
      setError("登录已过期，请重新登录。");
    };
    window.addEventListener("session-expired", expired);
    return () => window.removeEventListener("session-expired", expired);
  }, []);
  useEffect(() => {
    if (logged) {
      setLoading(true);
      refresh()
        .catch(fail)
        .finally(() => setLoading(false));
    }
  }, [logged, refresh, fail]);
  const choose = useCallback(
    async (task: Research) => {
      setSelected(task);
      setReport(undefined);
      setVersions([]);
      setReportVersion(undefined);
      setEvents([]);
      cursor.current = 0;
      setView("research");
      setError("");
      try {
        const all = await api<{ version: number; created_at: string }[]>(
          `/researches/${task.id}/reports`,
        );
        setVersions(all);
        if (all[0]) {
          setReportVersion(all[0].version);
          setReport(
            await api<Report>(
              `/researches/${task.id}/reports/${all[0].version}`,
            ),
          );
        }
      } catch (err) {
        fail(err);
      }
    },
    [fail],
  );
  useEffect(() => {
    if (!selected || !logged) return;
    const key = selected.id;
    const controller = new AbortController();
    let stopped = false;
    const update = async () => {
      const task = await api<Research>(`/researches/${key}`);
      if (stopped) return;
      setSelected((old) => (old?.id === key ? task : old));
      setTasks((old) => old.map((item) => (item.id === key ? task : item)));
      if (["completed", "partial"].includes(task.status)) {
        const all = await api<{ version: number; created_at: string }[]>(
          `/researches/${key}/reports`,
        );
        if (stopped) return;
        setVersions(all);
        if (all[0]) {
          const data = await api<Report>(
            `/researches/${key}/reports/${all[0].version}`,
          );
          if (!stopped) {
            setReport(data);
            setReportVersion(all[0].version);
          }
        }
      }
    };
    const listen = async () => {
      while (!stopped) {
        try {
          const response = await fetch(`/api/v1/researches/${key}/events`, {
            headers: {
              Authorization: "Bearer " + token(),
              "Last-Event-ID": String(cursor.current),
            },
            signal: controller.signal,
          });
          if (response.status === 401) {
            window.dispatchEvent(new Event("session-expired"));
            break;
          }
          if (!response.ok || !response.body) throw new Error("进度连接中断");
          const reader = response.body.getReader(),
            decoder = new TextDecoder();
          let buffer = "";
          while (!stopped) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let boundary;
            while ((boundary = buffer.indexOf("\n\n")) >= 0) {
              const block = buffer.slice(0, boundary);
              buffer = buffer.slice(boundary + 2);
              if (block.startsWith(":")) continue;
              let id = 0,
                kind = "",
                data = "";
              for (const line of block.split("\n")) {
                if (line.startsWith("id:")) id = Number(line.slice(3));
                if (line.startsWith("event:")) kind = line.slice(6).trim();
                if (line.startsWith("data:")) data = line.slice(5).trim();
              }
              if (id > cursor.current) {
                cursor.current = id;
                const event = { id, kind, payload: JSON.parse(data || "{}") };
                setEvents((old) =>
                  old.some((item) => item.id === id) ? old : [...old, event],
                );
                await update();
              }
            }
          }
        } catch (err) {
          if (controller.signal.aborted) break;
          setError("进度连接中断，正在重新连接。研究会继续执行。");
        }
        if (!stopped) await new Promise((resolve) => setTimeout(resolve, 2000));
      }
    };
    listen();
    return () => {
      stopped = true;
      controller.abort();
    };
  }, [selected?.id, logged]);
  const act = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };
  const showEvidence = async (value: Citation) => {
    await act(async () => {
      setEvidence(await api<SavedEvidence>("/evidence/" + value.chunk_id));
      setCitation(value);
    });
  };
  const canResearch = !!(config?.configured.model && config?.configured.search);
  const newStudy = () => {
    setSelected(undefined);
    setReport(undefined);
    setEvents([]);
    setView("research");
    setError("");
  };
  const reportSections = report
    ? [
        { title: "约束对照", items: report.constraints },
        { title: "方案取舍", items: report.tradeoffs },
        { title: "来源冲突", items: report.conflicts },
        { title: "证据缺口", items: report.gaps },
        { title: "待验证事项", items: report.verification },
      ]
    : [];

  return (
    <div className="workspace">
      <aside className="sidebar">
        <a
          className="brand"
          href="/"
          onClick={(e) => {
            e.preventDefault();
            newStudy();
          }}
        >
          <SearchOutlined />
          <span>TechResearch</span>
        </a>
        <p className="brand-note">技术选型，有据可查</p>
        <Button type="primary" block icon={<PlusOutlined />} onClick={newStudy}>
          新建研究
        </Button>
        <nav aria-label="主要导航">
          <button
            className={view === "research" ? "selected" : ""}
            onClick={() => setView("research")}
          >
            <FileTextOutlined />
            研究工作台
          </button>
          <button
            className={view === "sources" ? "selected" : ""}
            onClick={() => setView("sources")}
          >
            <BookOutlined />
            资料库{logged && <span>{sources.length}</span>}
          </button>
        </nav>
        <div className="history">
          <h2>最近研究</h2>
          {tasks.length ? (
            tasks.map((task) => (
              <button
                key={task.id}
                className={task.id === selected?.id ? "current" : ""}
                onClick={() => choose(task)}
              >
                <span>{task.question}</span>
                <small>{names[task.status] || task.status}</small>
              </button>
            ))
          ) : (
            <p>
              {logged ? "你的研究会保存在这里。" : "登录后保存研究和资料。"}
            </p>
          )}
        </div>
        <div className="sidebar-bottom">
          <button onClick={() => setConfigOpen(true)}>
            <SettingOutlined />
            服务配置
            <span className={canResearch ? "status-dot ready" : "status-dot"} />
          </button>
          {logged && (
            <button
              onClick={() =>
                act(async () => {
                  await api("/auth/logout", { method: "POST" });
                  sessionStorage.removeItem("techresearch_token");
                  setLogged(false);
                  setTasks([]);
                  setSources([]);
                  setSelected(undefined);
                })
              }
            >
              <LogoutOutlined />
              退出登录
            </button>
          )}
          <small>资料版本与引用一同保存</small>
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <span>{view === "sources" ? "资料库" : "研究工作台"}</span>
          <Space>
            <Button
              type="text"
              icon={<ReloadOutlined />}
              aria-label="刷新数据"
              onClick={() => act(refresh)}
            />
            <span className="service-summary">
              {canResearch ? "研究服务已配置" : "研究服务待配置"}
            </span>
          </Space>
        </header>
        <div className="content">
          {error && (
            <Alert
              closable
              onClose={() => setError("")}
              type="error"
              showIcon
              message={error}
            />
          )}
          {!logged ? (
            <div className="login-page">
              <div className="intro">
                <h1>
                  让每个技术判断
                  <br />
                  都有证据可循。
                </h1>
                <p>从业务约束出发，确认研究计划，再回到原始资料做决定。</p>
                <div className="workflow-preview">
                  <span>提出问题</span>
                  <ArrowRightOutlined />
                  <span>确认计划</span>
                  <ArrowRightOutlined />
                  <span>核对证据</span>
                </div>
              </div>
              <section className="login-form">
                <h2>{register ? "创建你的工作区" : "登录工作区"}</h2>
                <p className="secondary">研究记录和资料仅对你的账户可见。</p>
                <Form
                  layout="vertical"
                  onFinish={(values) =>
                    act(async () => {
                      const result = await api<{ token: string }>(
                        "/auth/" + (register ? "register" : "login"),
                        { method: "POST", body: JSON.stringify(values) },
                      );
                      sessionStorage.setItem(
                        "techresearch_token",
                        result.token,
                      );
                      setLogged(true);
                    })
                  }
                >
                  <Form.Item
                    name="username"
                    label="用户名"
                    rules={[
                      { required: true, message: "请输入用户名" },
                      { min: 3, message: "至少3个字符" },
                    ]}
                  >
                    <Input autoComplete="username" maxLength={80} />
                  </Form.Item>
                  <Form.Item
                    name="password"
                    label="密码"
                    rules={[
                      { required: true, message: "请输入密码" },
                      { min: 12, message: "密码至少12个字符" },
                    ]}
                  >
                    <Input.Password
                      autoComplete={
                        register ? "new-password" : "current-password"
                      }
                      maxLength={128}
                    />
                  </Form.Item>
                  <Button htmlType="submit" type="primary" block loading={busy}>
                    {register ? "创建账户" : "登录"}
                  </Button>
                </Form>
                <Button
                  type="link"
                  onClick={() => {
                    setRegister(!register);
                    setError("");
                  }}
                >
                  {register ? "已有账户，去登录" : "首次使用，创建账户"}
                </Button>
              </section>
            </div>
          ) : loading ? (
            <Skeleton active paragraph={{ rows: 8 }} />
          ) : view === "sources" ? (
            <>
              <div className="page-heading">
                <div>
                  <h1>资料库</h1>
                  <p>保存原始资料与版本，让结论可以回到出处。</p>
                </div>
                <Upload
                  showUploadList={false}
                  accept=".md,.txt,.html,.pdf"
                  beforeUpload={(file) => {
                    act(async () => {
                      const body = new FormData();
                      body.append("file", file);
                      await api("/sources/upload", { method: "POST", body });
                      await refresh();
                      message.success("资料已保存");
                    });
                    return false;
                  }}
                >
                  <Button icon={<UploadOutlined />} loading={busy}>
                    导入文件
                  </Button>
                </Upload>
              </div>
              {!config?.configured.model && (
                <Alert
                  type="info"
                  showIcon
                  message="当前可保存文字资料与进行关键词检索；配置模型后可建立向量索引。"
                />
              )}
              <Tabs
                items={[
                  {
                    key: "library",
                    label: "已保存资料",
                    children: (
                      <Table<Source>
                        rowKey="id"
                        dataSource={sources}
                        locale={{
                          emptyText: (
                            <Empty description="还没有资料，导入文件或下方官方网页即可开始。" />
                          ),
                        }}
                        scroll={{ x: 650 }}
                        pagination={{ pageSize: 8 }}
                        columns={[
                          {
                            title: "资料",
                            dataIndex: "title",
                            render: (title: string, row: Source) => (
                              <div>
                                <strong>{title}</strong>
                                <p className="source-url">{row.uri}</p>
                              </div>
                            ),
                          },
                          {
                            title: "索引",
                            dataIndex: "status",
                            render: (status: string) => (
                              <Tag
                                color={status === "ready" ? "green" : "default"}
                              >
                                {status === "ready"
                                  ? "已建立索引"
                                  : "已保存文字"}
                              </Tag>
                            ),
                          },
                          {
                            title: "保存时间",
                            dataIndex: "fetched_at",
                            render: (date: string) =>
                              new Date(date).toLocaleDateString(),
                          },
                          {
                            title: "操作",
                            render: (_, row: Source) => (
                              <Space>
                                {row.status !== "ready" &&
                                  config?.configured.model && (
                                    <Button
                                      type="link"
                                      loading={busy}
                                      onClick={() =>
                                        act(async () => {
                                          await api(
                                            `/sources/${row.id}/index`,
                                            { method: "POST" },
                                          );
                                          await refresh();
                                          message.success("向量索引已建立");
                                        })
                                      }
                                    >
                                      建立索引
                                    </Button>
                                  )}
                                <Button
                                  type="link"
                                  onClick={() =>
                                    act(async () => {
                                      const result = await api<
                                        { id: string; fetched_at: string }[]
                                      >(`/sources/${row.id}/versions`);
                                      message.info(
                                        `保存了 ${result.length} 个不可变版本；当前版本 ${row.version_id.slice(0, 8)}`,
                                      );
                                    })
                                  }
                                >
                                  版本
                                </Button>
                                <Popconfirm
                                  title="从新检索中移除这份资料？"
                                  description="历史报告的引用版本仍会保留。"
                                  onConfirm={() =>
                                    act(async () => {
                                      await api("/sources/" + row.id, {
                                        method: "DELETE",
                                      });
                                      await refresh();
                                    })
                                  }
                                >
                                  <Button type="link" danger>
                                    移除
                                  </Button>
                                </Popconfirm>
                              </Space>
                            ),
                          },
                        ]}
                      />
                    ),
                  },
                  {
                    key: "search",
                    label: "检索资料",
                    children: (
                      <SourceSearch
                        onEvidence={(value) => {
                          setEvidence(value);
                          setCitation(undefined);
                        }}
                        onError={fail}
                      />
                    ),
                  },
                ]}
              />
              <section className="source-import">
                <h2>导入官方网页</h2>
                <Form
                  layout="vertical"
                  onFinish={(values) =>
                    act(async () => {
                      await api("/sources", {
                        method: "POST",
                        body: JSON.stringify(values),
                      });
                      await refresh();
                      message.success("网页资料已保存");
                    })
                  }
                >
                  <Form.Item
                    name="title"
                    label="资料名称"
                    rules={[{ required: true }]}
                  >
                    <Input placeholder="例如：PostgreSQL 全文检索文档" />
                  </Form.Item>
                  <Form.Item
                    name="uri"
                    label="官方资料地址"
                    rules={[{ required: true }, { type: "url" }]}
                  >
                    <Input placeholder="https://www.postgresql.org/docs/current/textsearch.html" />
                  </Form.Item>
                  <Button htmlType="submit" loading={busy}>
                    保存网页资料
                  </Button>
                </Form>
              </section>
            </>
          ) : selected ? (
            <>
              <div className="page-heading task-heading">
                <div>
                  <Tag
                    color={
                      selected.status === "completed"
                        ? "green"
                        : selected.status === "failed"
                          ? "red"
                          : "default"
                    }
                  >
                    {names[selected.status]}
                  </Tag>
                  <h1>{selected.question}</h1>
                  <p>{selected.constraints || "未填写额外约束"}</p>
                </div>
                <Space wrap>
                  {["failed", "partial", "timed_out"].includes(
                    selected.status,
                  ) && (
                    <Button
                      onClick={() =>
                        act(async () => {
                          setSelected(
                            await api<Research>(
                              `/researches/${selected.id}/resume`,
                              { method: "POST" },
                            ),
                          );
                        })
                      }
                      loading={busy}
                    >
                      继续研究
                    </Button>
                  )}
                  {![
                    "completed",
                    "partial",
                    "failed",
                    "timed_out",
                    "cancelled",
                  ].includes(selected.status) && (
                    <Popconfirm
                      title="取消这次研究？"
                      onConfirm={() =>
                        act(async () => {
                          setSelected(
                            await api<Research>(
                              `/researches/${selected.id}/cancel`,
                              { method: "POST" },
                            ),
                          );
                        })
                      }
                    >
                      <Button danger>取消研究</Button>
                    </Popconfirm>
                  )}
                </Space>
              </div>
              <Steps
                size="small"
                current={
                  selected.status === "completed" ||
                  selected.status === "partial"
                    ? 3
                    : selected.status === "researching" ||
                        selected.status === "checking"
                      ? 2
                      : selected.status === "awaiting_confirmation"
                        ? 1
                        : 0
                }
                items={[
                  { title: "分析需求" },
                  { title: "确认计划" },
                  { title: "收集与核验" },
                  { title: "研究报告" },
                ]}
              />
              {selected.error && (
                <Alert type="error" showIcon message={selected.error} />
              )}{" "}
              {selected.status === "needs_clarification" && (
                <section className="clarify">
                  <h2>先补充几个条件</h2>
                  <ul>
                    {selected.clarifications.map((q, i) => (
                      <li key={i}>{q}</li>
                    ))}
                  </ul>
                  <Input.TextArea
                    aria-label="补充条件"
                    rows={4}
                    value={clarification}
                    onChange={(e) => setClarification(e.target.value)}
                  />
                  <Button
                    type="primary"
                    loading={busy}
                    disabled={!clarification.trim()}
                    onClick={() =>
                      act(async () => {
                        setSelected(
                          await api<Research>(
                            `/researches/${selected.id}/clarify`,
                            {
                              method: "POST",
                              body: JSON.stringify({ answer: clarification }),
                            },
                          ),
                        );
                        setClarification("");
                      })
                    }
                  >
                    提交补充信息
                  </Button>
                </section>
              )}
              {selected.status === "awaiting_confirmation" && selected.plan && (
                <PlanEditor
                  key={selected.id + ":" + selected.plan_version}
                  plan={selected.plan}
                  busy={busy}
                  onConfirm={(plan) =>
                    act(async () => {
                      const edited = await api<Research>(
                        `/researches/${selected.id}/plan`,
                        {
                          method: "PUT",
                          body: JSON.stringify({
                            plan,
                            expected_version: selected.plan_version,
                          }),
                        },
                      );
                      setSelected(edited);
                      setSelected(
                        await api<Research>(
                          `/researches/${selected.id}/confirm`,
                          {
                            method: "POST",
                            body: JSON.stringify({
                              expected_version: edited.plan_version,
                            }),
                          },
                        ),
                      );
                    })
                  }
                />
              )}
              {report ? (
                <article className="report">
                  <div className="report-toolbar">
                    <h2>研究报告</h2>
                    <Space wrap>
                      <Select
                        aria-label="报告版本"
                        value={reportVersion}
                        options={versions.map((item) => ({
                          value: item.version,
                          label: "版本 " + item.version,
                        }))}
                        onChange={(value) =>
                          act(async () => {
                            setReportVersion(value);
                            setReport(
                              await api<Report>(
                                `/researches/${selected.id}/reports/${value}`,
                              ),
                            );
                          })
                        }
                      />
                      {["md", "html"].map((format) => (
                        <Button
                          key={format}
                          onClick={() =>
                            act(() =>
                              download(
                                `/researches/${selected.id}/reports/${reportVersion}/download?format=${format}`,
                                `research-v${reportVersion}.${format}`,
                              ),
                            )
                          }
                        >
                          导出 {format.toUpperCase()}
                        </Button>
                      ))}
                    </Space>
                  </div>
                  <p className="report-date">
                    资料日期 {report.information_date} · 引用对应保存版本
                  </p>
                  <div className="conclusion">
                    <h3>结论</h3>
                    <p>{report.conclusion}</p>
                  </div>
                  {reportSections
                    .filter((item) => item.items.length)
                    .map((item) => (
                      <section key={item.title}>
                        <h3>{item.title}</h3>
                        <ul>
                          {item.items.map((value, i) => (
                            <li key={i}>{value}</li>
                          ))}
                        </ul>
                      </section>
                    ))}
                  <section>
                    <h3>引用与原文</h3>
                    {report.evidence.length ? (
                      report.evidence.map((value, i) => (
                        <button
                          className="citation"
                          key={i}
                          onClick={() => showEvidence(value)}
                        >
                          <span>[{i + 1}]</span>
                          <div>
                            <p>{value.quote}</p>
                            <small>
                              查看保存原文 · 版本 {value.version_id.slice(0, 8)}
                            </small>
                          </div>
                          <ArrowRightOutlined />
                        </button>
                      ))
                    ) : (
                      <p className="secondary">当前没有通过程序核验的引用。</p>
                    )}
                  </section>
                </article>
              ) : (
                active.has(selected.status) && (
                  <section className="research-progress">
                    <h2>
                      {selected.status === "planning"
                        ? "正在分析问题"
                        : "研究正在进行"}
                    </h2>
                    <p>
                      已登记 {selected.tool_calls}{" "}
                      次工具调用。结果会自动更新，你也可以稍后回到这里。
                    </p>
                    <Skeleton active title={false} paragraph={{ rows: 3 }} />
                  </section>
                )
              )}
              <RunLog events={events} />
              <details className="run-config">
                <summary>本次研究配置与用量</summary>
                <pre>{JSON.stringify(selected.metrics, null, 2)}</pre>
              </details>
            </>
          ) : (
            <>
              <div className="page-heading">
                <div>
                  <h1>开始一次技术调研</h1>
                  <p>写下要做的决定，以及你的业务约束。</p>
                </div>
                <Tag>RAG 与后台任务选型</Tag>
              </div>
              {!canResearch && (
                <Alert
                  type="warning"
                  showIcon
                  message="开始研究前，先配置模型与搜索服务"
                  description="在项目 .env 填写百炼和 Tavily 密钥并重启服务。你现在仍可以在资料库保存和查阅文字资料。"
                  action={
                    <Button onClick={() => setConfigOpen(true)}>
                      查看配置
                    </Button>
                  }
                />
              )}
              <section className="research-composer">
                <Form
                  layout="vertical"
                  onFinish={() =>
                    act(async () => {
                      const result = await api<Research>("/researches", {
                        method: "POST",
                        body: JSON.stringify({
                          question: problem,
                          constraints,
                        }),
                      });
                      await refresh();
                      await choose(result);
                    })
                  }
                >
                  <Form.Item label="你想研究什么？" required>
                    <Input.TextArea
                      aria-label="研究问题"
                      placeholder="例如：已有 PostgreSQL，是否还需要独立向量数据库？"
                      value={problem}
                      onChange={(e) => setProblem(e.target.value)}
                      rows={5}
                      maxLength={4000}
                      showCount
                    />
                  </Form.Item>
                  <Form.Item label="业务背景与约束">
                    <Input.TextArea
                      aria-label="业务背景与约束"
                      placeholder="数据规模、已有技术、团队人数、预算、时效要求……"
                      value={constraints}
                      onChange={(e) => setConstraints(e.target.value)}
                      rows={3}
                      maxLength={8000}
                    />
                  </Form.Item>
                  <div className="composer-footer">
                    <span>先提出计划，由你确认后再研究</span>
                    <Button
                      htmlType="submit"
                      type="primary"
                      icon={<ArrowRightOutlined />}
                      loading={busy}
                      disabled={!canResearch || problem.trim().length < 2}
                    >
                      生成研究计划
                    </Button>
                  </div>
                </Form>
              </section>
              <section className="example-section">
                <h2>从一个具体问题开始</h2>
                <button
                  onClick={() => {
                    setProblem(example);
                    setConstraints(
                      "已有 PostgreSQL；两名后端；预计 100 万个中文知识片段。",
                    );
                  }}
                >
                  已有 PostgreSQL，要不要引入向量数据库？
                  <ArrowRightOutlined />
                </button>
                <button
                  onClick={() => {
                    setProblem(
                      "研究任务最长运行5分钟，要求可取消、可重试、服务重启可恢复。请比较 Celery 和持久化工作流引擎的取舍。",
                    );
                    setConstraints("两人后端团队，已有 PostgreSQL 和 Redis。");
                  }}
                >
                  后台任务，选队列还是工作流引擎？
                  <ArrowRightOutlined />
                </button>
              </section>
            </>
          )}
        </div>
      </main>
      <Drawer
        title="服务配置"
        open={configOpen}
        onClose={() => setConfigOpen(false)}
        width={480}
      >
        <p>
          密钥在项目的 <code>.env</code> 中填写，保存后重启 API 与后台服务。
        </p>
        {config && (
          <dl className="configuration">
            {[
              ["百炼模型", config.configured.model],
              ["Tavily 搜索", config.configured.search],
              ["GitHub 只读工具", config.configured.github],
              ["调用观测（可选）", config.configured.tracing],
            ].map(([name, ready]) => (
              <div key={String(name)}>
                <dt>{name}</dt>
                <dd>
                  <Tag color={ready ? "green" : "default"}>
                    {ready ? "已配置" : "待配置"}
                  </Tag>
                </dd>
              </div>
            ))}
          </dl>
        )}
        <p>
          默认模型：{config?.model}；向量模型：{config?.embedding}（
          {config?.dimensions} 维）；重排：{config?.reranker}。
        </p>
        <Alert type="info" message="密钥配置状态不代表真实调用已验收。" />
        <Button
          style={{ marginTop: 20 }}
          onClick={() =>
            act(async () =>
              setConfig(await api<Configuration>("/configuration")),
            )
          }
          icon={<ReloadOutlined />}
        >
          重新检查
        </Button>
      </Drawer>
      <Drawer
        title="保存的原文"
        width={560}
        open={!!evidence}
        onClose={() => {
          setEvidence(undefined);
          setCitation(undefined);
        }}
      >
        {evidence && (
          <>
            <h2>{evidence.title}</h2>
            <p className="source-url">{evidence.uri}</p>
            <dl className="evidence-meta">
              <div>
                <dt>资料版本</dt>
                <dd>{evidence.version_id}</dd>
              </div>
              <div>
                <dt>章节 / 页码</dt>
                <dd>
                  {evidence.section} / {evidence.page || "无页码"}
                </dd>
              </div>
              <div>
                <dt>保存时间</dt>
                <dd>{new Date(evidence.fetched_at).toLocaleString()}</dd>
              </div>
              <div>
                <dt>原文位置</dt>
                <dd>
                  {citation
                    ? `${citation.start}–${citation.end}`
                    : `${evidence.start}–${evidence.end}`}
                  （字符）
                </dd>
              </div>
            </dl>
            <h3>引用上下文</h3>
            <div className="evidence-text">
              {citation ? (
                <EvidenceExcerpt
                  body={evidence.body}
                  chunkStart={evidence.start}
                  chunkEnd={evidence.end}
                  start={citation.start}
                  end={citation.end}
                />
              ) : (
                evidence.text
              )}
            </div>
            <p className="secondary">
              此处显示保存版本，资料更新不会改写历史引用。
            </p>
          </>
        )}
      </Drawer>
    </div>
  );
}

function SourceSearch({
  onEvidence,
  onError,
}: {
  onEvidence: (value: SavedEvidence) => void;
  onError: (err: unknown) => void;
}) {
  const [query, setQuery] = useState(""),
    [mode, setMode] = useState("keyword"),
    [hits, setHits] = useState<
      { chunk_id: string; text: string; title: string }[]
    >([]),
    [busy, setBusy] = useState(false),
    [searched, setSearched] = useState(false);
  return (
    <div className="source-search">
      <Space.Compact block>
        <Select
          aria-label="检索方案"
          value={mode}
          style={{ minWidth: 140 }}
          onChange={setMode}
          options={[
            { value: "keyword", label: "关键词" },
            { value: "vector", label: "向量基线" },
            { value: "hybrid", label: "混合与重排" },
          ]}
        />
        <Input.Search
          aria-label="检索问题"
          placeholder="输入你要查找的内容"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          loading={busy}
          enterButton="检索"
          onSearch={async () => {
            if (!query.trim()) return;
            setBusy(true);
            try {
              setHits(
                await api("/search", {
                  method: "POST",
                  body: JSON.stringify({ query, mode }),
                }),
              );
              setSearched(true);
            } catch (err) {
              onError(err);
            } finally {
              setBusy(false);
            }
          }}
        />
      </Space.Compact>
      <div className="search-results">
        {searched && !hits.length && !busy && (
          <Empty description="没有找到匹配资料，尝试更短的关键词或导入相关文档。" />
        )}
        {hits.map((hit) => (
          <button
            key={hit.chunk_id}
            onClick={() =>
              api<SavedEvidence>("/evidence/" + hit.chunk_id)
                .then(onEvidence)
                .catch(onError)
            }
          >
            <strong>{hit.title}</strong>
            <p>{hit.text}</p>
            <span>
              查看保存原文 <ArrowRightOutlined />
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
