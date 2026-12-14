import { lazy, memo, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Alert, App, Button, Drawer, Empty, Input, Layout, List, Space, Tag } from "antd";
import { ArrowUpOutlined, BookOutlined, CheckOutlined, CloseOutlined, DeleteOutlined, DownloadOutlined, EditOutlined, FileSearchOutlined, FormOutlined, MenuOutlined, MessageOutlined, ReloadOutlined, SearchOutlined, StopOutlined, UploadOutlined } from "@ant-design/icons";
import { SupportRunStream, type SupportRunEvent } from "./support-stream";
import { token } from "./client";
import { BrandMark } from "./brand-mark";
import { RunMetrics } from "./run-metrics";
import { projectSupportEvent, type Message, type Run, type Snapshot, type Citation, type ConfirmedContext } from "./support-projection";
import type { Environment, ScopePatch } from "./diagnostic-scope";

const AssistantMarkdown = lazy(() => import("./assistant-markdown"));
const DiagnosticScope = lazy(() => import("./diagnostic-scope"));
const loadEnvironments = (signal: AbortSignal) => supportApi<Environment[]>("/environments", { signal });

type ScopedChange = { context_patch: ScopePatch; expected_context_revision: number };
type Submission = { content: string; client_message_id: string } & Partial<ScopedChange>;

type Conversation = { id: string; title: string; created_at: string };
const retrievalLabels = {
  pending: "解析中",
  failed: "解析失败",
  keyword_only: "仅可关键词检索",
  model_unconfigured: "模型未配置，可关键词检索",
  profile_mismatch: "需重建向量索引",
  chat_ready: "可用于聊天检索",
};
type RetrievalStatus = keyof typeof retrievalLabels;
type Source = { id: string; title: string; uri: string; current_version_id?: string | null; retrieval_status?: RetrievalStatus };
type SourceArtifact = { id: string; kind: string; media_type?: string; byte_size?: number; sha256?: string };
type SourceVersion = { id: string; status: string; retrieval_status?: RetrievalStatus; is_current?: boolean; artifacts?: SourceArtifact[]; page_count?: number | null };
type SourcePreview = { source: Source; version: SourceVersion; document?: { body?: string; blocks?: unknown[]; [key: string]: unknown }; artifact?: SourceArtifact };
type SearchHit = { chunk_id: string; title?: string; uri?: string; text: string; start: number; end: number; page?: number | null; citation?: { quote?: string; start?: number; end?: number } };
type IngestionJob = { job_id: string; status: string; error_code?: string | null; source_id?: string; version_id?: string };

function canIndex({ source, version }: SourcePreview) {
  return version.status === "ready" && version.is_current === true && source.current_version_id === version.id
    && (version.retrieval_status === "keyword_only" || version.retrieval_status === "profile_mismatch");
}

function citationText(citation: Citation) {
  if (citation.kind !== "runtime") return citation.quote || citation.title || "未保存摘录";
  const fields = [
    citation.tool_name && `工具 ${citation.tool_name}`,
    citation.environment_id && `环境 ${citation.environment_id}`,
    citation.observed_at && `采样时间 ${citation.observed_at}`,
    citation.observation_id && `采样编号 ${citation.observation_id}`,
  ];
  return fields.filter(Boolean).join(" · ") || citation.quote || "未保存采样信息";
}
const uploadMediaTypes: Record<string, string> = {
  md: "text/markdown",
  markdown: "text/markdown",
  txt: "text/plain",
  html: "text/html",
  htm: "text/html",
  pdf: "application/pdf",
};

function isBuiltinSample(uri?: string) {
  return uri?.startsWith("sample://") === true;
}
class SupportApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}
type DisplayTool = { id: string; title: string; detail: string; status: string };
type RecoveryOperation = "retry" | "resume";
type RecoveryRequest = {
  conversationId: string;
  runId: string;
  operation: RecoveryOperation;
  body: { client_request_id: string; expected_attempt?: number };
};
type RecoveryAccepted = {
  conversation_id: string;
  run_id: string;
  client_request_id: string;
  parent_run_id?: string;
  from_attempt?: number;
  target_attempt?: number;
  accepted_seq?: number;
};
const finishedStatuses = ["completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"];
async function supportFetch(path: string, options: RequestInit = {}) {
  const session = token();
  const headers = new Headers(options.headers);
  headers.set("Authorization", "Bearer " + session);
  if (!(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch("/api/v2" + path, {
    ...options,
    cache: "no-store",
    headers,
  });
  if (response.status === 401 && session && session === token()) {
    sessionStorage.removeItem("techresearch_token");
    window.dispatchEvent(new Event("session-expired"));
  }
  return response;
}

async function supportApi<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await supportFetch(path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: "请求失败" }));
    throw new SupportApiError(typeof body.detail === "string" ? body.detail : "请求失败", response.status);
  }
  return response.json() as Promise<T>;
}

function answerGaps(run?: Run): string[] {
  if (run?.status !== "partial" || !Array.isArray(run.gaps)) return [];
  return [...new Set(run.gaps.filter((gap) => typeof gap === "string").map((gap) => gap.trim()).filter(Boolean))];
}

function hasAnswer(item?: Message): boolean {
  return item?.role === "assistant" && Boolean(item.content.trim());
}

function snapshotError(value: Snapshot): string {
  const run = value.runs.at(-1);
  if (!run) return "";
  const gaps = answerGaps(run);
  if (gaps.length && !hasAnswer(value.messages.filter((item) => item.run_id === run.id).at(-1))) {
    return `部分完成：${gaps.join("；")}`;
  }
  if (!run.error || !["failed", "timed_out"].includes(run.status)) return "";
  if (run.error.message?.includes("缺少 DASHSCOPE_API_KEY")) return "模型服务暂不可用，请稍后重试。";
  return `${run.status === "timed_out" ? "运行超时" : "运行失败"}：${run.error.type || "UnknownError"}：${run.error.message || "后台运行失败"}`;
}

const MessageRow = memo(function MessageRow({ item, run, onCitations }: {
  item: Message;
  run?: Run;
  onCitations: (citations: Citation[]) => void;
}) {
  const gaps = answerGaps(run);
  return (
    <article className={`support-message ${item.role}`}>
      <div className="support-message-meta">
        <span className="support-role">{item.role === "user" ? "你" : <><BrandMark />SupportAgent</>}</span>
        {item.status === "partial" && <Tag color="orange">部分完成</Tag>}
      </div>
      {item.role === "assistant"
        ? <Suspense fallback={<p>{item.content || "正在生成…"}</p>}>
          <AssistantMarkdown content={item.content || "正在生成…"} />
        </Suspense>
        : <p>{item.content}</p>}
      {gaps.length > 0 && hasAnswer(item) && (
        <details className="support-answer-gaps">
          <summary>回答限制（{gaps.length}）</summary>
          <ul>{gaps.map((gap) => <li key={gap}>{gap}</li>)}</ul>
        </details>
      )}
      {item.citations?.length ? (
        <div className="support-message-actions">
          <Button type="default" size="small" icon={<FileSearchOutlined />} aria-label="查看引用"
            onClick={() => onCitations(item.citations || [])}>查看引用（{item.citations.length}）</Button>
        </div>
      ) : null}
      {run && <RunMetrics run={run} />}
    </article>
  );
});

function useThreadScroll(conversationId: string | undefined, showingSearch: boolean) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const threadRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const thread = threadRef.current;
    if (!viewport || !thread) return;
    if (showingSearch) {
      viewport.scrollTop = 0;
      return;
    }
    if (!conversationId) return;
    let following = true;
    const trackPosition = () => {
      following = viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop <= 32;
    };
    const follow = () => {
      if (following) viewport.scrollTop = viewport.scrollHeight;
    };
    // Markdown, expanded metrics and the composer can resize independently of SSE events.
    const observer = new ResizeObserver(follow);
    observer.observe(thread);
    observer.observe(viewport);
    viewport.addEventListener("scroll", trackPosition, { passive: true });
    follow();
    return () => {
      observer.disconnect();
      viewport.removeEventListener("scroll", trackPosition);
    };
  }, [conversationId, showingSearch]);
  return { viewportRef, threadRef };
}

export function WorkspacePage() {
  return <App><SupportWorkbench /></App>;
}

export default function SupportWorkbench() {
  const { message: toast } = App.useApp();
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [editingConversationId, setEditingConversationId] = useState<string>();
  const [editingTitle, setEditingTitle] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [confirmDeleteConversationId, setConfirmDeleteConversationId] = useState<string>();
  const [deletingConversationId, setDeletingConversationId] = useState<string>();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const sidebarToggleRef = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const [sources, setSources] = useState<Source[]>([]);
  const [sourcePreview, setSourcePreview] = useState<SourcePreview>();
  const [originalUrl, setOriginalUrl] = useState<string>();
  const [sourceBusy, setSourceBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [indexing, setIndexing] = useState(false);
  const [confirmDeleteSourceId, setConfirmDeleteSourceId] = useState<string>();
  const [deletingSourceId, setDeletingSourceId] = useState<string>();
  const [searchHits, setSearchHits] = useState<SearchHit[]>([]);
  const [searchBusy, setSearchBusy] = useState(false);
  const [current, setCurrent] = useState<Conversation>();
  const [snapshot, renderSnapshot] = useState<Snapshot>();
  const snapshotRef = useRef<Snapshot | undefined>(undefined);
  const setSnapshot = useCallback((value: Snapshot | undefined | ((previous: Snapshot | undefined) => Snapshot | undefined)) => {
    const next = typeof value === "function" ? value(snapshotRef.current) : value;
    snapshotRef.current = next;
    renderSnapshot(next);
  }, []);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [streamStatus, setStreamStatus] = useState<"connected" | "reconnecting" | "stopped">("stopped");
  const [tools, setTools] = useState<DisplayTool[]>([]);
  const [toolsOpen, setToolsOpen] = useState(false);
  const uploadInputRef = useRef<HTMLInputElement>(null);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [uploadNotice, setUploadNotice] = useState<{ text: string; error?: boolean }>();
  const [citationOpen, setCitationOpen] = useState<Citation[]>([]);
  const streamRef = useRef<SupportRunStream | undefined>(undefined);
  const [uncertainSend, setUncertainSend] = useState(false);
  const [scopeOpen, setScopeOpen] = useState(false);
  const [scopeChange, setScopeChange] = useState<ScopedChange>();
  const [scopeConflict, setScopeConflict] = useState(false);
  const scopeStale = scopeConflict || Boolean(!uncertainSend && scopeChange &&
    scopeChange.expected_context_revision !== (snapshot?.conversation.context_revision ?? 0));
  const [pendingRecovery, setPendingRecovery] = useState<RecoveryRequest>();
  const recoveryRequestRef = useRef<RecoveryRequest | undefined>(undefined);
  const sendingRef = useRef(false);
  const currentIdRef = useRef<string | undefined>(undefined);
  currentIdRef.current = current?.id;
  const snapshotRequestRef = useRef(0);
  const epochRef = useRef(0);

  function isCurrent(conversationId: string | undefined, epoch: number) {
    return currentIdRef.current === conversationId && epochRef.current === epoch;
  }

  function beginEpoch() {
    const epoch = ++epochRef.current;
    ++snapshotRequestRef.current;
    const retired = streamRef.current;
    streamRef.current = undefined;
    retired?.stop();
    sendingRef.current = false;
    setBusy(false);
    setStreamStatus("stopped");
    return epoch;
  }
  const submissionRef = useRef<{ conversationId: string; body: Submission } | undefined>(undefined);

  const loadConversations = useCallback(async () => {
    if (!token()) return;
    const items = await supportApi<Conversation[]>("/conversations");
    setConversations(items);
    if (!currentIdRef.current && items[0]) setCurrent(items[0]);
  }, []);

  const loadSources = useCallback(async () => {
    if (!token()) return;
    const items = await supportApi<Source[]>("/sources");
    setSources(items);
    return items;
  }, []);

  const loadSnapshot = useCallback(async (conversation: Conversation, epoch = beginEpoch(), preserveError = false) => {
    if (!isCurrent(conversation.id, epoch)) return;
    const request = ++snapshotRequestRef.current;
    if (!preserveError) setError("");
    try {
      const value = await supportApi<Snapshot>(`/conversations/${conversation.id}/snapshot`);
      if (!isCurrent(conversation.id, epoch) || request !== snapshotRequestRef.current) return;
      if (value.conversation.id !== conversation.id) throw new Error("会话快照不匹配，请刷新后重试。");
      setSnapshot(value);
      if (!preserveError) setError(snapshotError(value));
      setTools([]);
      setToolsOpen(false);
      const activeRun = [...value.runs].reverse().find((run) => ["queued", "running"].includes(run.status));
      if (activeRun) startStream(activeRun.id, activeRun.last_seq || 0, conversation, epoch);
      return value;
    } catch (err) {
      if (isCurrent(conversation.id, epoch) && request === snapshotRequestRef.current) {
        setError(err instanceof Error ? err.message : "快照加载失败");
      }
    }
  }, [setSnapshot]);

  const applyEvent = useCallback((event: SupportRunEvent, stream: SupportRunStream) => {
    const previous = snapshotRef.current;
    if (!previous) return;
    const projected = projectSupportEvent(previous, event);
    if (!projected.accepted) return;
    setSnapshot(projected.snapshot);
    const payload = event.payload;
    if (event.type.startsWith("tool.")) {
      setTools((items) => [...items.filter((item) => item.id !== `${event.run_id}:${event.seq}`), {
        id: `${event.run_id}:${event.seq}`,
        title: String(payload.tool || payload.tool_name || "工具调用"),
        detail: JSON.stringify(payload),
        status: event.type.replace("tool.", ""),
      }]);
    }
    if (projected.snapshot.runs.at(-1)?.id === event.run_id && (projected.error || event.type.startsWith("run."))) {
      setError(snapshotError(projected.snapshot));
    }
    if (projected.terminal) {
      stream.stop();
      setStreamStatus("stopped");
    }
  }, [setSnapshot]);

  function startStream(runId: string, afterSeq = 0, conversation?: Conversation, epoch = epochRef.current) {
    streamRef.current?.stop();
    const belongs = () => streamRef.current === stream && epochRef.current === epoch && (!conversation || currentIdRef.current === conversation.id);
    const stream = new SupportRunStream(runId, {
      onStatus: (status) => { if (belongs()) setStreamStatus(status); },
      onEvent: (event) => { if (belongs() && event.run_id === runId) applyEvent(event, stream); },
      onError: (failure) => {
        if (!belongs()) return;
        setError(failure.message);
        if (failure.code === "unauthorized") {
          sessionStorage.removeItem("techresearch_token");
          window.dispatchEvent(new Event("session-expired"));
        }
      },
      onCursorConflict: async () => {
        if (!conversation || !belongs()) {
          stream.stop();
          return;
        }
        const request = ++snapshotRequestRef.current;
        const value = await supportApi<Snapshot>(`/conversations/${conversation.id}/snapshot`);
        if (!belongs() || request !== snapshotRequestRef.current) {
          stream.stop();
          return;
        }
        const run = value.runs.find((item) => item.id === runId);
        const cursor = run?.last_seq;
        if (value.conversation.id !== conversation.id || !run || typeof cursor !== "number" || !Number.isSafeInteger(cursor) || cursor < 0) return;
        setSnapshot(value);
        setError(snapshotError(value));
        setTools([]);
        setToolsOpen(false);
        if (!["queued", "running"].includes(run.status)) stream.stop();
        return cursor;
      },
      token: token(),
      afterSeq,
    });
    streamRef.current = stream;
    void stream.start().catch(() => { if (belongs()) setStreamStatus("stopped"); });
  }

  useEffect(() => {
    return () => { ++epochRef.current; ++snapshotRequestRef.current; streamRef.current?.stop(); };
  }, []);

  useEffect(() => {
    loadConversations().catch((err) => setError(err instanceof Error ? err.message : "会话加载失败"));
    loadSources().catch((err) => setError(err instanceof Error ? err.message : "资料加载失败"));
  }, [loadConversations, loadSources]);

  useEffect(() => {
    if (!current) return;
    setSnapshot(undefined);
    setUncertainSend(false);
    setScopeOpen(false);
    setScopeChange(undefined);
    setScopeConflict(false);
    setDraft("");
    setError("");
    submissionRef.current = undefined;
    recoveryRequestRef.current = undefined;
    setPendingRecovery(undefined);
    void loadSnapshot(current);
  }, [current, loadSnapshot]);

  function closeMobileSidebar() {
    if (document.activeElement?.closest("#support-sidebar")) {
      sidebarToggleRef.current?.focus();
    }
    setSidebarOpen(false);
  }

  async function createConversation() {
    const conversationId = currentIdRef.current;
    const epoch = epochRef.current;
    setBusy(true);
    try {
      const result = await supportApi<Conversation>("/conversations", { method: "POST", body: JSON.stringify({ title: "新的技术研究" }) });
      if (!isCurrent(conversationId, epoch)) return;
      setConversations((items) => [result, ...items]);
      setCurrent(result);
      closeMobileSidebar();
    } catch (err) {
      if (isCurrent(conversationId, epoch)) setError(err instanceof Error ? err.message : "创建会话失败");
    } finally { if (isCurrent(conversationId, epoch)) setBusy(false); }
  }

  function startRename(item: Conversation) {
    setConfirmDeleteConversationId(undefined);
    setEditingConversationId(item.id);
    setEditingTitle(item.title);
  }

  function cancelRename() {
    setEditingConversationId(undefined);
    setEditingTitle("");
  }

  async function submitRename(item: Conversation) {
    const nextTitle = editingTitle.trim();
    if (!nextTitle) {
      setError("会话名称不能为空。");
      return;
    }
    if (nextTitle === item.title) {
      cancelRename();
      return;
    }
    if (renameBusy) return;
    setRenameBusy(true);
    setError("");
    try {
      const updated = await supportApi<Conversation>(`/conversations/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ title: nextTitle }),
      });
      setConversations((items) => items.map((entry) => entry.id === item.id ? { ...entry, title: updated.title } : entry));
      setSnapshot((previous) => previous?.conversation.id === item.id ? {
        ...previous,
        conversation: { ...previous.conversation, title: updated.title },
      } : previous);
      cancelRename();
    } catch (err) {
      setError(err instanceof Error ? err.message : "会话重命名失败");
    } finally {
      setRenameBusy(false);
    }
  }

  async function deleteConversation(item: Conversation) {
    if (deletingConversationId) return;
    setDeletingConversationId(item.id);
    setError("");
    try {
      await supportApi<{ id: string; deleted: boolean }>(`/conversations/${item.id}`, { method: "DELETE" });
      const remaining = conversations.filter((entry) => entry.id !== item.id);
      setConversations(remaining);
      if (editingConversationId === item.id) cancelRename();
      setConfirmDeleteConversationId(undefined);
      if (current?.id === item.id) {
        beginEpoch();
        setSnapshot(undefined);
        setTools([]);
        setToolsOpen(false);
        setDraft("");
        setUncertainSend(false);
        submissionRef.current = undefined;
        recoveryRequestRef.current = undefined;
        setPendingRecovery(undefined);
        setCurrent(remaining[0]);
      }
      toast.success(`已删除「${item.title}」`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除会话失败");
    } finally {
      setDeletingConversationId(undefined);
    }
  }

  async function send() {
    if (scopeOpen || scopeStale) return;
    if (!current || !snapshot || snapshot.conversation.id !== current.id || !draft.trim() || busy || sendingRef.current || recoveryRequestRef.current || snapshot.runs.some((run) => ["queued", "running"].includes(run.status))) return;
    const conversation = current;
    const submission = submissionRef.current?.conversationId === conversation.id ? submissionRef.current : {
      conversationId: conversation.id,
      body: { content: draft.trim(), client_message_id: crypto.randomUUID(), ...scopeChange },
    };
    const epoch = beginEpoch();
    submissionRef.current = submission;
    sendingRef.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await supportApi<{ run_id: string; message: Message; conversation_title?: string; context_snapshot?: ConfirmedContext; context_revision?: number }>(`/conversations/${conversation.id}/messages`, { method: "POST", body: JSON.stringify(submission.body) });
      if (!isCurrent(conversation.id, epoch)) return;
      const nextTitle = result.conversation_title?.trim() || conversation.title;
      if (nextTitle !== conversation.title) {
        setConversations((items) => items.map((item) => item.id === conversation.id ? { ...item, title: nextTitle } : item));
      }
      setSnapshot((previous) => previous?.conversation.id === conversation.id ? {
        ...previous,
        conversation: { ...previous.conversation, title: nextTitle, confirmed_context: result.context_snapshot ?? previous.conversation.confirmed_context, context_revision: result.context_revision ?? previous.conversation.context_revision },
        messages: [...previous.messages.filter((item) => item.id !== result.message.id), { ...result.message, run_id: result.run_id, role: "user", content: submission.body.content }],
        runs: [...previous.runs.filter((run) => run.id !== result.run_id), { id: result.run_id, status: "queued", attempt: 1, last_seq: 0, context_snapshot: result.context_snapshot, context_revision: result.context_revision }],
      } : previous);
      setDraft("");
      setUncertainSend(false);
      setScopeChange(undefined);
      submissionRef.current = undefined;
      startStream(result.run_id, 0, conversation, epoch);
    } catch (err) {
      if (!isCurrent(conversation.id, epoch)) return;
      if (err instanceof SupportApiError && err.status === 409) {
        submissionRef.current = undefined;
        setUncertainSend(false);
        const changed = Boolean(submission.body.context_patch);
        setScopeConflict(changed);
        setScopeChange(undefined);
        setError(changed ? "" : "会话状态已变化。正在刷新，请稍后重新发送。");
        await loadSnapshot(conversation, epoch, true);
      } else {
        const uncertain = !(err instanceof SupportApiError) || err.status >= 500;
        if (!uncertain) submissionRef.current = undefined;
        setUncertainSend(uncertain);
        setError(uncertain ? "提交结果尚未确认，请重试发送以核对原提交。问题已保留。" : err instanceof Error ? err.message : "消息发送失败");
        toast.error("消息发送失败，问题已保留");
      }
    } finally { if (isCurrent(conversation.id, epoch)) { sendingRef.current = false; setBusy(false); } }
  }

  async function cancel() {
    const conversation = current;
    const run = snapshotRef.current?.runs.slice().reverse().find((item) => ["queued", "running"].includes(item.status));
    if (!run || !conversation) return;
    const epoch = beginEpoch();
    setBusy(true);
    try {
      await supportApi(`/runs/${run.id}/cancel`, { method: "POST" });
      if (!isCurrent(conversation.id, epoch)) return;
      setSnapshot((previous) => previous ? { ...previous, runs: previous.runs.map((item) => item.id === run.id ? { ...item, status: "cancelled" } : item) } : previous);
    } catch (err) {
      if (isCurrent(conversation.id, epoch)) {
        setError(err instanceof Error ? err.message : "取消失败，请刷新后重试。");
      }
    } finally {
      if (isCurrent(conversation.id, epoch)) setBusy(false);
    }
  }

  async function recover(operation: RecoveryOperation) {
    const conversation = current;
    const view = snapshotRef.current;
    if (!conversation || view?.conversation.id !== conversation.id || busy || sendingRef.current || uncertainSend) return;
    const pending = recoveryRequestRef.current;
    if (pending && (pending.conversationId !== conversation.id || pending.operation !== operation)) return;
    const run = pending ? view.runs.find((item) => item.id === pending.runId) : view.runs.at(-1);
    if (!run) return;
    if (!pending) {
      if (view.runs.some((item) => ["queued", "running"].includes(item.status))) return;
      if (operation === "retry" && !finishedStatuses.includes(run.status)) return;
      if (operation === "resume" && (!["failed", "partial", "timed_out"].includes(run.status) || !Number.isSafeInteger(run.attempt) || run.attempt !== 1)) return;
    }
    const request: RecoveryRequest = pending ?? {
      conversationId: conversation.id, runId: run.id, operation,
      body: { client_request_id: crypto.randomUUID(), ...(operation === "resume" ? { expected_attempt: run.attempt } : {}) },
    };
    const epoch = beginEpoch();
    recoveryRequestRef.current = request;
    setPendingRecovery(request);
    sendingRef.current = true;
    setBusy(true);
    setError("");
    try {
      const accepted = await supportApi<RecoveryAccepted>(`/runs/${request.runId}/${operation}`, { method: "POST", body: JSON.stringify(request.body) });
      if (!isCurrent(conversation.id, epoch)) return;
      if (accepted.conversation_id !== conversation.id || accepted.client_request_id !== request.body.client_request_id || typeof accepted.run_id !== "string" || !accepted.run_id) throw new Error("无法确认执行请求的状态，请重试原操作。");
      if (operation === "resume") {
        if (accepted.run_id !== request.runId || accepted.from_attempt !== request.body.expected_attempt || accepted.target_attempt !== accepted.from_attempt! + 1 || !Number.isSafeInteger(accepted.accepted_seq) || accepted.accepted_seq! < 0) throw new Error("无法确认恢复授权，请重试原操作。");
      } else if (accepted.parent_run_id !== request.runId || accepted.run_id === request.runId) {
        throw new Error("无法确认重新尝试的运行，请重试原操作。");
      }
      // A 202 grants execution; only the persisted snapshot/run.started can
      // establish the actual attempt. Never replay the previous terminal tail.
      const snapshotRequest = ++snapshotRequestRef.current;
      const value = await supportApi<Snapshot>(`/conversations/${conversation.id}/snapshot`);
      if (!isCurrent(conversation.id, epoch) || snapshotRequest !== snapshotRequestRef.current) return;
      const target = value.runs.find((item) => item.id === accepted.run_id);
      const cursor = target?.last_seq;
      if (value.conversation.id !== conversation.id || !target || typeof cursor !== "number" || !Number.isSafeInteger(cursor) || cursor < (operation === "resume" ? accepted.accepted_seq! : 0)) throw new Error("执行请求的会话状态暂未同步，请重试原操作。");
      setSnapshot(value);
      setError(snapshotError(value));
      setTools([]);
      setToolsOpen(false);
      recoveryRequestRef.current = undefined;
      setPendingRecovery(undefined);
      if (["queued", "running"].includes(target.status)) startStream(target.id, cursor, conversation, epoch);
    } catch (err) {
      if (!isCurrent(conversation.id, epoch)) return;
      const uncertain = !(err instanceof SupportApiError) || err.status >= 500;
      if (!uncertain) {
        recoveryRequestRef.current = undefined;
        setPendingRecovery(undefined);
      }
      if (err instanceof SupportApiError && err.status === 409) {
        setError(err.message);
        await loadSnapshot(conversation, epoch, true);
      } else {
        setError(uncertain ? "提交结果尚未确认，请再次点击原操作核对；请求已保留。" : err instanceof Error ? err.message : "执行请求失败");
      }
    } finally {
      if (isCurrent(conversation.id, epoch)) { sendingRef.current = false; setBusy(false); }
    }
  }

  async function uploadDocument(file: File) {
    if (uploadBusy) return;
    setUploadBusy(true);
    setUploadNotice(undefined);
    try {
      const extension = file.name.toLowerCase().split(".").at(-1) || "";
      const mediaType = Object.hasOwn(uploadMediaTypes, extension) ? uploadMediaTypes[extension] : undefined;
      if (!mediaType) throw new Error("请选择 Markdown、TXT、HTML 或 PDF 文档。");
      if (file.size === 0 || file.size > 20 * 1024 * 1024) throw new Error("文档须含有内容，大小不得超过 20 MiB。");
      const idempotencyKey = crypto.randomUUID();
      let job: IngestionJob;
      if (mediaType === "application/pdf") {
        const body = new FormData();
        body.append("file", file);
        job = await supportApi<IngestionJob>("/sources/upload", {
          method: "POST",
          headers: { "Idempotency-Key": idempotencyKey },
          body,
        });
      } else {
        const bytes = await file.arrayBuffer();
        let content: string;
        try {
          content = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
        } catch {
          throw new Error("请选择以 UTF-8 编码保存的文档。");
        }
        if (!content.trim()) throw new Error("文档须含有内容。");
        job = await supportApi<IngestionJob>("/sources", {
          method: "POST",
          headers: { "Idempotency-Key": idempotencyKey },
          body: JSON.stringify({
            uri: "local:" + encodeURIComponent(file.name),
            title: file.name,
            text: content,
            media_type: mediaType,
          }),
        });
      }
      setUploadNotice({ text: `正在解析 ${file.name}` });
      const { source_id, version_id } = job;
      const terminalStatuses = ["ready", "deduplicated", "failed", "cancelled"];
      const maxPolls = mediaType === "application/pdf" ? 90 : 30;
      for (let attempt = 0; attempt < maxPolls && !terminalStatuses.includes(job.status); attempt += 1) {
        job = await supportApi<IngestionJob>(`/ingestions/${job.job_id}`);
        if (!terminalStatuses.includes(job.status) && attempt < maxPolls - 1) {
          await new Promise((resolve) => window.setTimeout(resolve, 1000));
        }
      }
      if (job.status === "failed" || job.status === "cancelled") {
        throw new Error(job.error_code ? `文档解析失败（${job.error_code}）` : "文档解析未完成，请重试。");
      }
      const items = await loadSources();
      const status = items?.find((item) =>
        version_id && item.id === source_id && item.current_version_id === version_id
      )?.retrieval_status;
      setUploadNotice({
        text: terminalStatuses.includes(job.status)
          ? `已导入 ${file.name}${status ? "，" + retrievalLabels[status] : ""}`
          : `已提交 ${file.name}，仍在解析`,
      });
    } catch (err) {
      setUploadNotice({ text: err instanceof Error ? err.message : "文档导入失败", error: true });
    } finally {
      setUploadBusy(false);
    }
  }

  async function refreshSources() {
    setRefreshing(true);
    setUploadNotice(undefined);
    try {
      const items = await loadSources();
      setSourcePreview((preview) => {
        if (!preview) return;
        const source = items?.find((item) => item.id === preview.source.id);
        if (!source || source.current_version_id !== preview.version.id) return;
        return { ...preview, source, version: { ...preview.version, retrieval_status: source.retrieval_status } };
      });
    } catch {
      toast.error("文档状态刷新失败，请稍后重试。");
    } finally {
      setRefreshing(false);
    }
  }

  async function indexSource(preview: SourcePreview) {
    if (indexing || !canIndex(preview)) return;
    setIndexing(true);
    try {
      const { source, version } = preview;
      await supportApi(`/sources/${source.id}/index?expected_version_id=${encodeURIComponent(version.id)}`, { method: "POST" });
    } catch (err) {
      if (err instanceof SupportApiError && err.status === 409) {
        closeSourcePreview();
        toast.warning("文档版本已变更，请重新打开当前版本。");
      } else {
        toast.error(err instanceof Error ? err.message : "向量索引建立失败。");
      }
    } finally {
      await refreshSources();
      setIndexing(false);
    }
  }

  async function openSource(source: Source) {
    setSourceBusy(true);
    setError("");
    try {
      if (originalUrl) {
        URL.revokeObjectURL(originalUrl);
        setOriginalUrl(undefined);
      }
      const versions = await supportApi<SourceVersion[]>(`/sources/${source.id}/versions`);
      const version = versions.find((item) => item.is_current) || versions[0];
      if (!version) throw new Error("资料尚未生成版本");
      const parsed = version.artifacts?.find((item) => item.kind === "parsed");
      if (!parsed) {
        setSourcePreview({ source, version });
        return;
      }
      const result = await supportApi<{ artifact: SourceArtifact; document: SourcePreview["document"] }>(`/sources/${source.id}/artifacts/${parsed.id}`);
      setSourcePreview({ source, version, artifact: result.artifact, document: result.document });
    } catch (err) {
      setError(err instanceof Error ? err.message : "资料预览失败");
    } finally {
      setSourceBusy(false);
    }
  }

  async function openOriginal() {
    if (!sourcePreview) return;
    setSourceBusy(true);
    setError("");
    try {
      const response = await supportFetch(`/sources/${sourcePreview.source.id}/versions/${sourcePreview.version.id}/original`, { method: "GET" });
      if (!response.ok) throw new Error("原始文件读取失败");
      if (originalUrl) URL.revokeObjectURL(originalUrl);
      setOriginalUrl(URL.createObjectURL(await response.blob()));
    } catch (err) {
      setError(err instanceof Error ? err.message : "原始文件读取失败");
    } finally {
      setSourceBusy(false);
    }
  }

  function closeSourcePreview() {
    if (originalUrl) URL.revokeObjectURL(originalUrl);
    setOriginalUrl(undefined);
    setSourcePreview(undefined);
  }

  async function deleteSource(source: Source) {
    if (deletingSourceId) return;
    setDeletingSourceId(source.id);
    setUploadNotice(undefined);
    setError("");
    try {
      await supportApi<{ id: string; deleted: boolean }>(`/sources/${source.id}`, { method: "DELETE" });
      setSources((items) => items.filter((item) => item.id !== source.id));
      setSearchHits((hits) => hits.filter((hit) => hit.uri !== source.uri));
      setConfirmDeleteSourceId(undefined);
      if (sourcePreview?.source.id === source.id) closeSourcePreview();
      setUploadNotice({ text: `已删除 ${source.title}` });
    } catch (err) {
      setUploadNotice({ text: err instanceof Error ? err.message : "删除文档失败", error: true });
    } finally {
      setDeletingSourceId(undefined);
    }
  }

  async function searchSources(value: string) {
    const query = value.trim();
    if (!query) {
      setSearchHits([]);
      return;
    }
    setSearchBusy(true);
    setError("");
    try {
      const versionIds = sources.flatMap((source) =>
        !isBuiltinSample(source.uri) && source.current_version_id ? [source.current_version_id] : []);
      const hits = await supportApi<SearchHit[]>("/search", {
        method: "POST",
        body: JSON.stringify({
          query,
          scheme: "keyword",
          limit: 8,
          ...(sources.some((source) => isBuiltinSample(source.uri)) && versionIds.length <= 100
            ? { version_ids: versionIds }
            : {}),
        }),
      });
      setSearchHits(hits.filter((hit) => !isBuiltinSample(hit.uri)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "检索失败");
    } finally {
      setSearchBusy(false);
    }
  }

  function exportConversation() {
    if (!snapshot) return;
    const markdown = [`# ${snapshot.conversation.title}`, "", ...snapshot.messages.map((item) => `## ${item.role === "user" ? "用户" : "SupportAgent"}\n\n${item.content}\n${item.citations?.map((citation, index) => `\n> [${citation.id || index + 1}] ${citationText(citation)}`).join("") || ""}`)].join("\n");
    const url = URL.createObjectURL(new Blob([markdown], { type: "text/markdown;charset=utf-8" }));
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${snapshot.conversation.title || "support-agent"}.md`;
    anchor.click();
    URL.revokeObjectURL(url);
  }

  async function exportReport(format: "md" | "html") {
    const run = snapshot?.runs.at(-1);
    if (!run || !snapshot || busy || !finishedStatuses.includes(run.status)) {
      toast.warning("没有可导出的已完成运行");
      return;
    }
    const conversationId = snapshot.conversation.id;
    const epoch = epochRef.current;
    setBusy(true);
    try {
      const report = await supportApi<{ markdown: string; html: string }>(`/runs/${run.id}/reports`, {
        method: "POST",
        body: JSON.stringify({ operation_key: `workbench:${run.id}:attempt:${run.attempt ?? 1}:report` }),
      });
      if (!isCurrent(conversationId, epoch)) return;
      const content = format === "md" ? report.markdown : report.html;
      const mime = format === "md" ? "text/markdown;charset=utf-8" : "text/html;charset=utf-8";
      const url = URL.createObjectURL(new Blob([content], { type: mime }));
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${snapshot.conversation.title || "support-report"}.${format}`;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      if (!isCurrent(conversationId, epoch)) return;
      setError(err instanceof Error ? err.message : "报告导出失败");
      toast.error("报告导出失败");
    } finally {
      if (isCurrent(conversationId, epoch)) setBusy(false);
    }
  }

  const activeRun = snapshot?.runs.slice().reverse().find((run) => ["queued", "running"].includes(run.status));
  const { viewportRef, threadRef } = useThreadScroll(snapshot?.conversation.id, searchHits.length > 0);
  // Restored runs may have several drafts or only the question if generation failed.
  const lastMessageByRun = useMemo(
    () => new Map(snapshot?.messages.map(({ run_id, id }) => [run_id, id] as const)), [snapshot?.messages],
  );
  const runsById = useMemo(() => new Map(snapshot?.runs.map((run) => [run.id, run] as const)), [snapshot?.runs]);
  const canEditScope = !busy && !uncertainSend && !activeRun && !pendingRecovery;
  const scopeConversation = current && snapshot?.conversation.id === current.id ? snapshot.conversation : undefined;
  const pendingScope = scopeChange?.context_patch;
  const latestRun = snapshot?.runs.at(-1);
  const canRetry = Boolean(latestRun && finishedStatuses.includes(latestRun.status)) || pendingRecovery?.operation === "retry";
  const canResume = Boolean(latestRun && ["failed", "partial", "timed_out"].includes(latestRun.status) && latestRun.attempt === 1) || pendingRecovery?.operation === "resume";
  const awaitingInput = snapshot?.runs.slice(-1)[0]?.status === "awaiting_input";
  const statusTone = streamStatus === "connected" ? "live" : streamStatus === "reconnecting" ? "warn" : awaitingInput ? "wait" : "idle";
  const statusLabel = streamStatus === "connected" ? "实时连接" : streamStatus === "reconnecting" ? "正在重连" : awaitingInput ? "等待补充信息" : "已停止";
  const emptyThread = (!current || snapshot?.conversation.id === current.id) && !snapshot?.messages.length;
  const promptHome = emptyThread && !activeRun && !error && !searchHits.length;
  const visibleSources = sources.filter((source) => !isBuiltinSample(source.uri))
    .sort((first, second) => first.title.localeCompare(second.title, "zh-CN"));
  return (
    <Layout className={`support-layout${sidebarOpen ? " is-sidebar-open" : ""}`}>
      <div className="support-mobile-bar">
        <div className="support-brand"><BrandMark /><strong>SupportAgent</strong></div>
        <Button
          ref={sidebarToggleRef}
          aria-controls="support-sidebar"
          aria-expanded={sidebarOpen}
          icon={<MenuOutlined />}
          onClick={() => setSidebarOpen((open) => !open)}
        >会话与资料</Button>
      </div>
      <Layout.Sider
        id="support-sidebar"
        width={250}
        className="support-sidebar"
        onKeyDown={(event) => {
          if (event.key === "Escape" && sidebarOpen) closeMobileSidebar();
        }}
      >
        <div className="support-brand">
          <BrandMark />
          <strong>SupportAgent</strong>
        </div>
        <div className="support-sidebar-actions">
          <Button type="text" block aria-label="新建会话" icon={<FormOutlined />} loading={busy} onClick={createConversation}>新建会话</Button>
          <Button
            type="text"
            block
            icon={<UploadOutlined aria-hidden="true" />}
            aria-label="上传文档"
            loading={uploadBusy}
            title="支持 Markdown、TXT、HTML 和 PDF，单份最大 20 MiB"
            onClick={() => uploadInputRef.current?.click()}
          >上传文档</Button>
        </div>
        <input
          ref={uploadInputRef}
          type="file"
          hidden
          aria-label="选择要上传的文档"
          accept=".md,.markdown,.txt,.html,.htm,.pdf"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) void uploadDocument(file);
          }}
        />
        {uploadNotice && <p
          className={`support-upload-notice${uploadNotice.error ? " is-error" : ""}`}
          role={uploadNotice.error ? "alert" : "status"}
        >{uploadNotice.text}</p>}
        <section className="support-search" aria-label="资料检索">
          <Input.Search aria-label="检索资料" placeholder="检索资料" enterButton={<span aria-label="检索"><SearchOutlined aria-hidden="true" /></span>} loading={searchBusy} onSearch={(value) => void searchSources(value)} />
        </section>
        <section className="support-conversations-wrap">
          <div className="support-section-head">
            <h2>会话历史</h2>
          </div>
          <List className="support-conversations" dataSource={conversations} locale={{ emptyText: "还没有会话" }} renderItem={(item) => (
            <List.Item className={current?.id === item.id ? "selected" : ""}>
              {editingConversationId === item.id ? (
                <form className="support-conversation-rename" onSubmit={(event) => { event.preventDefault(); void submitRename(item); }}>
                  <Input
                    size="small"
                    autoFocus
                    maxLength={200}
                    aria-label="编辑会话名称"
                    value={editingTitle}
                    disabled={renameBusy}
                    onChange={(event) => setEditingTitle(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Escape") {
                        event.preventDefault();
                        cancelRename();
                      }
                    }}
                  />
                  <Button type="text" size="small" htmlType="submit" loading={renameBusy} aria-label="保存会话名称" icon={<CheckOutlined />} />
                  <Button type="text" size="small" disabled={renameBusy} aria-label="取消编辑会话名称" icon={<CloseOutlined />} onClick={cancelRename} />
                </form>
              ) : confirmDeleteConversationId === item.id ? (
                <div className="support-confirm-row" role="group" aria-label={`确认删除 ${item.title}`}>
                  <span className="support-confirm-label" title={`删除「${item.title}」？`}>删除此会话？</span>
                  <Button
                    type="primary"
                    danger
                    size="small"
                    loading={deletingConversationId === item.id}
                    aria-label={`确认删除会话 ${item.title}`}
                    onClick={() => void deleteConversation(item)}
                  >确认删除</Button>
                  <Button
                    type="text"
                    size="small"
                    disabled={deletingConversationId === item.id}
                    aria-label="取消删除会话"
                    onClick={() => setConfirmDeleteConversationId(undefined)}
                  >取消</Button>
                </div>
              ) : (
                <div className="support-conversation-row">
                  <button
                    type="button"
                    className="support-conversation-select"
                    title={item.title}
                    aria-current={current?.id === item.id ? "true" : undefined}
                    onClick={() => {
                      setCurrent(item);
                      closeMobileSidebar();
                    }}
                  >
                    <MessageOutlined aria-hidden="true" />
                    <span>{item.title}</span>
                  </button>
                  <button
                    type="button"
                    className="support-conversation-edit"
                    title="重命名会话"
                    aria-label={`重命名 ${item.title}`}
                    onClick={(event) => {
                      event.stopPropagation();
                      startRename(item);
                    }}
                  >
                    <EditOutlined aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    className="support-conversation-delete"
                    title="删除会话"
                    aria-label={`删除会话 ${item.title}`}
                    disabled={deletingConversationId === item.id}
                    onClick={(event) => {
                      event.stopPropagation();
                      setEditingConversationId(undefined);
                      setConfirmDeleteConversationId(item.id);
                    }}
                  >
                    <DeleteOutlined aria-hidden="true" />
                  </button>
                </div>
              )}
            </List.Item>
          )} />
        </section>
        <section className="support-sources" aria-label="文档库">
          <div className="support-section-head">
            <h2>文档库</h2>
            <Button type="text" size="small" title="刷新文档状态" aria-label="刷新文档状态"
              icon={<ReloadOutlined />} loading={refreshing} disabled={sourceBusy || uploadBusy || indexing || !!deletingSourceId}
              onClick={() => void refreshSources()} />
          </div>
          <List dataSource={visibleSources} locale={{ emptyText: "暂无文档" }} loading={sourceBusy} renderItem={(item) => (
            <List.Item>
              {confirmDeleteSourceId === item.id ? (
                <div className="support-confirm-row" role="group" aria-label={`确认删除 ${item.title}`}>
                  <span className="support-confirm-label" title={`删除「${item.title}」？`}>删除此文档？</span>
                  <Button
                    type="primary"
                    danger
                    size="small"
                    loading={deletingSourceId === item.id}
                    aria-label={`确认删除文档 ${item.title}`}
                    onClick={() => void deleteSource(item)}
                  >确认删除</Button>
                  <Button
                    type="text"
                    size="small"
                    disabled={deletingSourceId === item.id}
                    aria-label="取消删除文档"
                    onClick={() => setConfirmDeleteSourceId(undefined)}
                  >取消</Button>
                </div>
              ) : (
                <div className="support-source-row">
                  <button
                    type="button"
                    className="support-source-select"
                    title={item.title}
                    aria-label={item.title}
                    onClick={() => void openSource(item)}
                  >
                    <BookOutlined aria-hidden="true" />
                    <span className="support-source-label">
                      <span>{item.title}</span>
                      {item.retrieval_status && <small>{retrievalLabels[item.retrieval_status]}</small>}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="support-source-delete"
                    title="删除文档"
                    aria-label={`删除 ${item.title}`}
                    disabled={deletingSourceId === item.id}
                    onClick={(event) => {
                      event.stopPropagation();
                      setConfirmDeleteSourceId(item.id);
                    }}
                  >
                    <DeleteOutlined aria-hidden="true" />
                  </button>
                </div>
              )}
            </List.Item>
          )} />
        </section>
      </Layout.Sider>
      <Layout.Content className="support-content">
        <header className="support-header">
          <div className="support-header-title">
            <h1>{(snapshot?.conversation.id === current?.id ? snapshot?.conversation.title : undefined) || conversations.find((item) => item.id === current?.id)?.title || current?.title || "技术支持工作台"}</h1>
          </div>
          <Space wrap size={4} className="support-header-actions">
            {current && <span className={`support-status-pill is-${statusTone}`} role="status">
              <span className="support-status-dot" aria-hidden="true" />
              <span>{statusLabel}</span>
            </span>}
            <Button type="text" aria-label="导出对话" title="导出对话" icon={<DownloadOutlined />} disabled={!snapshot?.messages.length} onClick={exportConversation} />
            <Button type="text" aria-label="下载 Markdown 报告" title="下载 Markdown 报告" aria-busy={busy} disabled={busy || !snapshot?.messages.length} onClick={() => void exportReport("md")}>MD</Button>
            <Button type="text" aria-label="下载 HTML 报告" title="下载 HTML 报告" aria-busy={busy} disabled={busy || !snapshot?.messages.length} onClick={() => void exportReport("html")}>HTML</Button>
            <Button type="text" aria-label="刷新会话" title="刷新会话" icon={<ReloadOutlined />} disabled={!current} onClick={() => { if (current) void loadSnapshot(current); }} />
          </Space>
        </header>
        <div className={`support-sheet-body${promptHome ? " is-prompt-home" : ""}`}>
          <div className="support-sheet-scroll" ref={viewportRef}>
            {error && <Alert className="support-alert" type="error" showIcon closable onClose={() => setError("")} message={error} />}
            {searchHits.length > 0 && (
              <section className="support-search-results" aria-label="检索命中">
                <div className="support-search-results-head">
                  <h2>检索命中（<span className="num">{searchHits.length}</span>）</h2>
                  <Button type="text" size="small" onClick={() => setSearchHits([])}>收起</Button>
                </div>
                {searchHits.map((hit) => <article key={hit.chunk_id}><strong>{hit.title || "资料"}</strong><p>{hit.text}</p><small className="num">{hit.start}:{hit.end}{hit.page ? ` · 第 ${hit.page} 页` : ""}</small></article>)}
              </section>
            )}
            <section className="support-thread" ref={threadRef} aria-label="对话内容">
              {emptyThread && (
                <div className="support-empty-guide">
                  <h2>{current ? "你想了解或排查什么？" : "开始一个技术会话"}</h2>
                  {!current && <Button type="default" icon={<FormOutlined />} aria-label="开始新会话" loading={busy} onClick={createConversation}>新建会话</Button>}
                </div>
              )}
              {snapshot?.messages.map((item) => (
                <MessageRow
                  key={item.id}
                  item={item}
                  run={lastMessageByRun.get(item.run_id) === item.id ? runsById.get(item.run_id) : undefined}
                  onCitations={setCitationOpen}
                />
              ))}
              {tools.length > 0 && <section className="support-tools"><button type="button" className="support-tools-toggle" onClick={() => setToolsOpen((value) => !value)}>工具调用（{tools.length}）{toolsOpen ? " ▲" : " ▼"}</button>{toolsOpen && tools.map((item) => <div key={item.id} className="support-tool"><strong>{item.title}</strong><Tag>{item.status}</Tag><pre>{item.detail}</pre></div>)}</section>}
            </section>
          </div>
          <div className="support-composer-dock">
            <footer className="support-composer">
              {scopeConversation && (scopeStale || pendingScope) && (
                <div className="support-pending-scope">
                  {scopeStale ? <span role="alert">会话状态已变化，请重新确认诊断范围。</span>
                    : <span role="status">待发送 · {pendingScope?.environment_id
                      ? [pendingScope.environment_id, pendingScope.service_id, pendingScope.component_version,
                          pendingScope.time_range && "已选时间范围"].filter(Boolean).join(" / ")
                      : "清除诊断范围"}</span>}
                  <Button size="small" type="text" disabled={!canEditScope}
                    onClick={() => { setScopeChange(undefined); setScopeConflict(false); }}>
                    {scopeStale ? "沿用已保存范围" : "撤销"}
                  </Button>
                </div>
              )}
              <Input.TextArea aria-label="输入问题" variant="borderless" value={draft} readOnly={uncertainSend || busy || Boolean(pendingRecovery)} onChange={(event) => setDraft(event.target.value)} onPressEnter={(event) => { if (!event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(); } }} placeholder={current ? "输入技术问题，或补充诊断线索" : "新建会话后输入问题"} autoSize={{ minRows: 2, maxRows: 5 }} />
              <div className="support-composer-bar">
                {scopeConversation && <Button className="support-scope-trigger" type="text" aria-label="现场诊断"
                  disabled={!canEditScope} aria-haspopup="dialog" onClick={() => setScopeOpen(true)}>
                  现场诊断{scopeConversation.confirmed_context?.environment_id ? " · 已确认" : ""}
                </Button>}
                <span className="support-composer-tip">Enter 发送 · Shift+Enter 换行</span>
                <Space wrap className="support-composer-actions">
                  {canRetry && <Button aria-label="重新尝试" disabled={busy || uncertainSend || (Boolean(activeRun) && !pendingRecovery) || (Boolean(pendingRecovery) && pendingRecovery?.operation !== "retry")} onClick={() => void recover("retry")}>重新尝试</Button>}
                  {canResume && <Button aria-label="继续原运行" disabled={busy || uncertainSend || (Boolean(activeRun) && !pendingRecovery) || (Boolean(pendingRecovery) && pendingRecovery?.operation !== "resume")} onClick={() => void recover("resume")}>继续原运行</Button>}
                  <Button type="text" danger={Boolean(activeRun)} icon={<StopOutlined />} disabled={!activeRun || busy} onClick={cancel} aria-label="取消运行" title="取消运行" />
                  <Button type="primary" shape="circle" className="support-send" icon={<ArrowUpOutlined />} aria-label="发送" title="发送" onClick={send} loading={busy} disabled={!draft.trim() || !current || !snapshot || scopeOpen || scopeStale || Boolean(activeRun) || Boolean(pendingRecovery)} />
                </Space>
              </div>
            </footer>
          </div>
        </div>
      </Layout.Content>
      {scopeOpen && canEditScope && scopeConversation && (
        <Suspense fallback={<span role="status">正在打开现场诊断…</span>}>
          <DiagnosticScope key={scopeConversation.id + ":" + scopeConversation.context_revision}
            saved={scopeConversation.confirmed_context ?? {}}
            pending={scopeStale ? undefined : pendingScope} load={loadEnvironments}
            onClose={() => setScopeOpen(false)}
            onConfirm={(context_patch) => {
              setScopeChange({ context_patch, expected_context_revision: scopeConversation.context_revision ?? 0 });
              setScopeOpen(false);
              setScopeConflict(false);
            }} />
        </Suspense>
      )}
      <Drawer title="引用" width="min(520px, 100vw)" open={citationOpen.length > 0} onClose={() => setCitationOpen([])}>
        <div className="support-citations">{citationOpen.map((citation, index) => (
          <article key={citation.id || index}>
            <strong>{citation.id || `[${index + 1}]`} {citation.title || (citation.kind === "runtime" ? "运行采样" : "来源")}</strong>
            {citation.page ? <small>第 {citation.page} 页</small> : null}
            <blockquote>{citationText(citation)}</blockquote>
            {citation.uri && <a href={citation.uri} target="_blank" rel="noreferrer">打开来源</a>}
          </article>
        ))}</div>
      </Drawer>
      <Drawer title={sourcePreview?.source.title || "资料预览"} width="min(560px, 100vw)" open={Boolean(sourcePreview)} onClose={closeSourcePreview}>
        {sourcePreview && <div className="support-source-preview">
          {sourcePreview.version.retrieval_status ? (
            <Space wrap>
              <Tag color={sourcePreview.version.retrieval_status === "chat_ready" ? "green" : "default"}>
                {retrievalLabels[sourcePreview.version.retrieval_status]}
              </Tag>
              <small>{sourcePreview.version.id}</small>
            </Space>
          ) : (
            <Tag color={sourcePreview.version.status === "ready" ? "green" : "orange"}>{sourcePreview.version.id} · {sourcePreview.version.status}</Tag>
          )}
          <p className="secondary">{sourcePreview.source.uri}</p>
          {canIndex(sourcePreview) && <div className="support-index-action">
            <small>将调用向量模型，可能产生费用。刚上传的文档可先刷新状态。</small>
            <Space>
              <Button size="small" onClick={() => void refreshSources()} disabled={indexing} loading={refreshing}>刷新状态</Button>
              <Button size="small" onClick={() => void indexSource(sourcePreview)} loading={indexing} disabled={refreshing}>
                {sourcePreview.version.retrieval_status === "profile_mismatch" ? "重建向量索引" : "建立向量索引"}
              </Button>
            </Space>
          </div>}
          {sourcePreview.version.artifacts?.some((item) => item.kind === "original") && <Button loading={sourceBusy} onClick={() => void openOriginal()} aria-label="打开原始文件">打开原始文件</Button>}
          {sourcePreview.document?.body ? <pre>{sourcePreview.document.body}</pre> : <Empty description="该版本尚无解析正文" />}
          {originalUrl && sourcePreview.version.artifacts?.find((item) => item.kind === "original")?.media_type === "application/pdf" && <iframe title="原始文件预览" src={originalUrl} className="support-original-preview" />}
          {originalUrl && sourcePreview.version.artifacts?.find((item) => item.kind === "original")?.media_type !== "application/pdf" && <a href={originalUrl} download={`${sourcePreview.source.title || "source"}-original`}>下载原始文件</a>}
        </div>}
      </Drawer>
    </Layout>
  );
}
