from functools import lru_cache
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .support.context import RegisteredEnvironment
from .support.diagnostic_contracts import MCPConnection


def compose_stream_parameters(config) -> dict:
    enabled = getattr(config, "support_compose_thinking", False)
    if type(enabled) is not bool:
        raise ValueError("正文思考开关必须是布尔值")
    return {"enable_thinking": True, "thinking_budget": 1024} if enabled else {"enable_thinking": False}


def decision_response_mode(config) -> str:
    enabled = getattr(config, "support_decision_json_schema", False)
    if type(enabled) is not bool:
        raise ValueError("动作schema开关必须是布尔值")
    return "json_schema" if enabled else "json_object"


class ApprovedFAQ(BaseModel):
    """Explicit approval for one immutable answer chunk and its allowed questions."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    owner_id: str = Field(min_length=1, max_length=128)
    chunk_id: str = Field(min_length=1, max_length=128)
    questions: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(min_length=1, max_length=20)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+psycopg://research:research@127.0.0.1:55433/research"
    redis_url: str = "redis://localhost:56380/0"
    dashscope_api_key: str = ""
    tavily_api_key: str = ""
    github_personal_access_token: str = ""
    github_mcp_command: str = "github-mcp-server"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = "https://cloud.langfuse.com"
    model_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    rerank_url: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    chat_model: str = "qwen-plus"
    support_quality_mode: bool = False
    support_compose_thinking: bool = False
    support_decision_json_schema: bool = False
    support_retrieval_scheme: Literal["hybrid", "hybrid_rerank", "auto"] = "hybrid"
    support_query_planning: bool = True
    support_rag_pipeline: Literal[
        "semantic", "semantic_review", "semantic_review_full", "semantic_review_parent",
        "semantic_v4", "semantic_v3", "semantic_v2", "semantic_v1", "legacy"
    ] = "semantic"
    support_chunk_policy: Literal["section_window_v1", "parent_child_v1", "block_v1"] = "section_window_v1"
    support_faq_entries: list[ApprovedFAQ] = Field(default_factory=list, max_length=500, repr=False)
    support_faq_cache_ttl_seconds: int = Field(default=0, ge=0, le=86400)
    support_partial_guidance: bool = True
    support_status_shortcut: bool = True
    support_repeat_guard: bool = True
    support_grounded_answers: bool = True
    support_answer_review: Literal["off", "rules", "model"] = "rules"
    support_query_cache_ttl_seconds: int = Field(default=0, ge=0, le=86400)
    embedding_model: str = "text-embedding-v4"
    embedding_dimensions: int = Field(default=1024, ge=1024, le=1024)
    rerank_model: str = "qwen3-rerank"
    allowed_domains: list[str] = [
        "postgresql.org",
        "github.com",
        "raw.githubusercontent.com",
        "docs.celeryq.dev",
        "docs.langchain.com",
        "redis.io",
        "redis.readthedocs.io",
        "docs.temporal.io",
        "qdrant.tech",
        "milvus.io",
        "docs.tavily.com",
        "help.aliyun.com",
        "docs.sqlalchemy.org",
        "docs.python.org",
    ]
    data_dir: str = "data/raw"
    fetch_dns_doh: str = ""
    max_tool_calls: int = 20
    max_seconds: int = 300
    max_followups: int = 2
    max_concurrency: int = 2
    cors_origins: list[str] = ["http://localhost:15173", "http://127.0.0.1:15173"]
    support_environments: list[RegisteredEnvironment] = Field(default_factory=list)
    support_mcp_connections: list[MCPConnection] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_support_environments(self):
        ids = [row.id for row in self.support_environments]
        if len(set(ids)) != len(ids):
            raise ValueError("环境登记 ID 不得重复")
        connections = [row.environment_id for row in self.support_mcp_connections]
        if len(set(connections)) != len(connections) or not set(connections).issubset(ids):
            raise ValueError("MCP 连接必须唯一并指向已登记环境")
        return self

    def public_config(self) -> dict:
        return {
            "model": self.chat_model,
            "embedding": self.embedding_model,
            "dimensions": self.embedding_dimensions,
            "reranker": self.rerank_model,
            "region": "北京",
            "thinking": False,
            "compose_thinking": self.support_compose_thinking,
            "decision_json_schema": self.support_decision_json_schema,
            "configured": {
                "model": bool(self.dashscope_api_key),
                "search": bool(self.tavily_api_key),
                "github": bool(self.github_personal_access_token),
                "tracing": bool(self.langfuse_public_key and self.langfuse_secret_key),
                "diagnostic_mcp": bool(self.support_mcp_connections),
            },
        }


def support_chat_settings(config: Settings) -> Settings:
    """Resolve the opt-in chat preset without mutating shared or indexing settings."""
    if getattr(config, "support_quality_mode", False) is not True:
        return config
    return config.model_copy(update={
        "chat_model": "qwen4-max",
        "support_decision_json_schema": True,
        "support_compose_thinking": True,
        "support_retrieval_scheme": "hybrid_rerank",
        "support_query_planning": True,
        "support_grounded_answers": True,
    })


@lru_cache
def settings() -> Settings:
    return Settings()
