export type Plan = {
  goal: string;
  required_points: string[];
  questions: { id: string; question: string }[];
};
export type Research = {
  id: string;
  question: string;
  constraints: string;
  status: string;
  plan: Plan | null;
  plan_version: number;
  clarifications: string[];
  tool_calls: number;
  attempt: number;
  error: string | null;
  metrics: Record<string, unknown>;
  created_at: string;
};
export type RunEvent = {
  id: number;
  kind: string;
  payload: Record<string, unknown>;
};
export type Citation = {
  chunk_id: string;
  version_id: string;
  quote: string;
  start: number;
  end: number;
};
export type Report = {
  conclusion: string;
  constraints: string[];
  tradeoffs: string[];
  conflicts: string[];
  gaps: string[];
  verification: string[];
  information_date: string;
  evidence: Citation[];
};
export type SavedEvidence = {
  chunk_id: string;
  version_id: string;
  text: string;
  body: string;
  section: string;
  page: number | null;
  start: number;
  end: number;
  uri: string;
  title: string;
  fetched_at: string;
};
export type Source = {
  id: string;
  title: string;
  uri: string;
  version_id: string;
  status: string;
  fetched_at: string;
  content_hash: string;
};
export type Configuration = {
  model: string;
  embedding: string;
  dimensions: number;
  reranker: string;
  configured: {
    model: boolean;
    search: boolean;
    github: boolean;
    tracing: boolean;
  };
};
