"""Local, bounded input contracts for the six read-only diagnostic tools."""

from pydantic import (
    AnyHttpUrl,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
)

from .context import ContextIdentifier


class MCPConnection(BaseModel):
    """Operator-only connection metadata; credentials never enter public dumps."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    environment_id: ContextIdentifier
    url: AnyHttpUrl
    token: SecretStr = Field(exclude=True, repr=False)

    @field_validator("url")
    @classmethod
    def fixed_endpoint(cls, value):
        if value.username or value.password or value.query or value.fragment:
            raise ValueError("MCP URL 不允许用户信息、查询参数或片段")
        return value

    @field_validator("token")
    @classmethod
    def valid_token(cls, value):
        token = value.get_secret_value()
        if not token.strip() or "\r" in token or "\n" in token:
            raise ValueError("MCP token 必须为非空单行凭据")
        return value


class EnvironmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    environment_id: ContextIdentifier


class ServiceInput(EnvironmentInput):
    service_id: ContextIdentifier


class QueueInput(EnvironmentInput):
    queue_name: ContextIdentifier


class DependencyInput(EnvironmentInput):
    dependency_id: ContextIdentifier


class LogsInput(ServiceInput):
    since: AwareDatetime
    until: AwareDatetime
    limit: int = Field(default=50, ge=1, le=200)


TOOL_ARGUMENTS = {
    "get_service_health": ServiceInput,
    "get_queue_status": QueueInput,
    "get_worker_status": EnvironmentInput,
    "check_database_connection": EnvironmentInput,
    "get_recent_logs": LogsInput,
    "get_dependency_status": DependencyInput,
}


def tool_schemas() -> dict:
    return {name: model.model_json_schema() for name, model in TOOL_ARGUMENTS.items()}
