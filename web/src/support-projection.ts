import type { SupportRunEvent } from "./support-stream";

export type ConfirmedContext = {
  environment_id?: string;
  service_id?: string;
  component_version?: string;
  time_range?: { since: string; until: string };
};

export type SupportingQuote = { quote: string; start: number; end: number };

export type Citation = {
  id?: string;
  title?: string;
  quote?: string;
  supporting_quotes?: SupportingQuote[];
  page?: number | null;
  start?: number;
  end?: number;
  uri?: string;
  kind?: string;
  observation_id?: string;
  environment_id?: string;
  observed_at?: string;
  tool_name?: string;
};

export type Message = {
  id: string;
  conversation_id?: string;
  run_id: string;
  role: "user" | "assistant";
  content: string;
  client_message_id?: string;
  status?: string;
  revision?: number;
  created_at?: string;
  citations?: Citation[];
  superseded_by?: string;
};

export type RunError = { type?: string; message?: string; code?: string };

type AttemptMetrics = {
  attempt: number;
  elapsed_ms: number;
  model_calls: number;
  reported_tokens: number;
  unknown_usage_calls: number;
  cache_hits: number;
  cache_misses: number;
  cache_errors: number;
  cache_disabled: number;
  strategies: { direct: number; rewrite: number; split: number };
};

export type Run = {
  id: string;
  conversation_id?: string;
  status: string;
  attempt?: number;
  tool_calls?: number;
  metrics?: AttemptMetrics;
  parent_run_id?: string | null;
  last_seq?: number;
  error?: RunError;
  gaps?: string[];
  context_snapshot?: ConfirmedContext;
  context_revision?: number;
  created_at?: string;
  updated_at?: string;
};

export type Snapshot = {
  conversation: { id: string; title: string; confirmed_context?: ConfirmedContext; context_revision?: number };
  messages: Message[];
  runs: Run[];
};

export type ProjectionResult = {
  snapshot: Snapshot;
  accepted: boolean;
  terminal: boolean;
  error?: string;
};

const TERMINAL_STATUS: Record<string, string> = {
  "run.completed": "completed",
  "run.partial": "partial",
  "run.failed": "failed",
  "run.cancelled": "cancelled",
  "run.timed_out": "timed_out",
  "run.awaiting_input": "awaiting_input",
};
const TERMINAL_RUNS = new Set(Object.values(TERMINAL_STATUS));

function positiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

function nonemptyId(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function currentMetrics(run: Run, value: unknown = run.metrics): AttemptMetrics | undefined {
  if (!TERMINAL_RUNS.has(run.status) || !record(value) || !record(value.strategies)
      || !positiveInteger(value.attempt) || value.attempt !== run.attempt) return;
  const { attempt, elapsed_ms, model_calls, reported_tokens, unknown_usage_calls,
    cache_hits, cache_misses, cache_errors, cache_disabled } = value;
  const { direct, rewrite, split } = value.strategies;
  const count = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;
  if (!count(elapsed_ms) || !count(model_calls) || !count(reported_tokens)
      || !count(unknown_usage_calls) || unknown_usage_calls > model_calls
      || !count(cache_hits) || !count(cache_misses) || !count(cache_errors) || !count(cache_disabled)
      || !count(direct) || !count(rewrite) || !count(split)) return;
  return { attempt, elapsed_ms, model_calls, reported_tokens, unknown_usage_calls,
    cache_hits, cache_misses, cache_errors, cache_disabled, strategies: { direct, rewrite, split } };
}

function replaceMessage(messages: Message[], message: Message): Message[] {
  return messages.some((item) => item.id === message.id)
    ? messages.map((item) => item.id === message.id ? message : item)
    : [...messages, message];
}

function freshMessage(snapshot: Snapshot, runId: string, id: string): Message {
  // These values describe the new persisted assistant identified by the event.
  // Its client_message_id and creation time remain opaque until a fresh snapshot.
  return {
    id, conversation_id: snapshot.conversation.id, run_id: runId,
    role: "assistant", content: "", status: "streaming", revision: 1,
  };
}

/**
 * Project one accepted run envelope without effects or mutation of prior state.
 * `terminal` ends the event's target run, never a message or another subscription.
 * A new seq with a stale message revision still advances that run's cursor while
 * preserving the newer message; rejected scope/attempt/payloads leave it intact.
 */
export function projectSupportEvent(snapshot: Snapshot, event: SupportRunEvent): ProjectionResult {
  const reject = (): ProjectionResult => ({ snapshot, accepted: false, terminal: false });
  if (!nonemptyId(event.run_id) || !positiveInteger(event.seq) || !record(event.payload)) return reject();
  const runIndex = snapshot.runs.findIndex((item) => item.id === event.run_id);
  if (runIndex < 0) return reject();
  const run = snapshot.runs[runIndex];
  const cursor = run.last_seq ?? 0;
  const attempt = run.attempt ?? 1;
  if (!Number.isSafeInteger(cursor) || cursor < 0 || event.seq <= cursor || !positiveInteger(attempt)) return reject();
  const payload = event.payload;
  const incomingAttempt = event.attempt ?? (
    event.type === "run.started" && positiveInteger(payload.attempt) ? payload.attempt : attempt
  );
  if (!positiveInteger(incomingAttempt) || incomingAttempt < attempt) return reject();
  if (incomingAttempt > attempt && event.type !== "run.started") return reject();
  if (event.type === "run.started" && payload.attempt !== undefined && payload.attempt !== incomingAttempt) return reject();
  if (TERMINAL_RUNS.has(run.status) && event.type !== "run.resume_requested" && !(event.type === "run.started" && incomingAttempt > attempt)) return reject();

  let messages = snapshot.messages;
  const nextRun: Run = { ...run, last_seq: event.seq };
  delete nextRun.metrics;
  delete nextRun.gaps;
  let error: string | undefined;

  if (event.type === "message.superseded") {
    const oldId = payload.message_id;
    const replacementId = payload.replacement_message_id;
    const revision = payload.revision;
    if (!nonemptyId(oldId) || !nonemptyId(replacementId) || oldId === replacementId || !positiveInteger(revision)) return reject();
    const old = messages.find((item) => item.id === oldId);
    const replacement = messages.find((item) => item.id === replacementId);
    if (!old || old.run_id !== run.id || old.role !== "assistant" || old.status === "completed") return reject();
    if (revision < (old.revision ?? 1) || (old.superseded_by && old.superseded_by !== replacementId)) return reject();
    if (replacement && (replacement.run_id !== run.id || replacement.role !== "assistant")) return reject();
    messages = replaceMessage(messages, { ...old, status: "partial", revision, superseded_by: replacementId });
    if (!replacement) messages = [...messages, freshMessage(snapshot, run.id, replacementId)];
  } else if (["message.delta", "message.finalized", "message.partial"].includes(event.type)) {
    const messageId = payload.message_id;
    const revision = payload.revision;
    if (!nonemptyId(messageId) || !positiveInteger(revision) || typeof payload.text !== "string") return reject();
    const existing = messages.find((item) => item.id === messageId);
    if (existing && (existing.run_id !== run.id || existing.role !== "assistant")) return reject();
    const oldRevision = existing?.revision ?? 1;
    if (existing && (existing.status === "completed" || existing.status === "partial" || existing.superseded_by)) {
      if (event.type === "message.delta" || revision > oldRevision) return reject();
    }
    if (!existing || revision > oldRevision) {
      if ("citations" in payload && (!Array.isArray(payload.citations) || !payload.citations.every(record))) return reject();
      const base = existing ?? freshMessage(snapshot, run.id, messageId);
      const citations = "citations" in payload
        ? (payload.citations as Citation[]).map((item) => ({ ...item }))
        : base.citations;
      messages = replaceMessage(messages, {
        ...base,
        content: event.type === "message.delta" ? base.content + payload.text : payload.text,
        status: event.type === "message.delta" ? "streaming" : event.type === "message.finalized" ? "completed" : "partial",
        revision,
        ...(citations === undefined ? {} : { citations }),
      });
    }
  }

  if (event.type === "run.started") {
    nextRun.status = "running";
    nextRun.attempt = incomingAttempt;
    delete nextRun.error;
  } else if (event.type === "run.resume_requested") {
    if (payload.from_attempt !== attempt || payload.target_attempt !== attempt + 1) return reject();
    nextRun.status = "queued";
    delete nextRun.error;
  } else if (event.type === "run.queued" && run.status === "queued") {
    delete nextRun.error;
  }

  const terminalStatus = TERMINAL_STATUS[event.type];
  if (terminalStatus) {
    nextRun.status = terminalStatus;
    const metrics = currentMetrics(nextRun, payload.metrics);
    if (metrics) nextRun.metrics = metrics;
    if (terminalStatus === "failed" || terminalStatus === "timed_out") {
      const timedOut = terminalStatus === "timed_out";
      nextRun.error = {
        type: typeof payload.error === "string" ? payload.error : timedOut ? "TimeoutError" : "UnknownError",
        message: typeof payload.message === "string" ? payload.message : timedOut ? "后台运行超时" : "后台运行失败",
        ...(typeof payload.code === "string" ? { code: payload.code } : {}),
      };
      error = `${timedOut ? "运行超时" : "运行失败"}：${nextRun.error.type}：${nextRun.error.message}`;
    } else {
      delete nextRun.error;
    }
    if (terminalStatus === "partial" && Array.isArray(payload.gaps)) {
      const gaps = payload.gaps.filter((item): item is string => typeof item === "string" && item.length > 0);
      if (gaps.length > 0) nextRun.gaps = gaps;
    }
  }
  if (typeof payload.tool_calls === "number" && Number.isSafeInteger(payload.tool_calls) && payload.tool_calls >= 0) {
    nextRun.tool_calls = Math.max(nextRun.tool_calls ?? 0, payload.tool_calls);
  }
  return {
    snapshot: { ...snapshot, messages, runs: snapshot.runs.map((item, index) => index === runIndex ? nextRun : item) },
    accepted: true,
    terminal: terminalStatus !== undefined,
    ...(error === undefined ? {} : { error }),
  };
}
