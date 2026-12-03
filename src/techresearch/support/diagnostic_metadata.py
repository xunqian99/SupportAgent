"""Public diagnostic capabilities; independent of context and probe clients."""

import unicodedata
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

PublicIdentifier = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
ToolName = Literal[
    "get_service_health", "get_queue_status", "get_worker_status",
    "check_database_connection", "get_recent_logs", "get_dependency_status",
]
SERVICE_TOOLS = frozenset({"get_service_health", "get_recent_logs"})
ENVIRONMENT_TOOLS = frozenset({"get_worker_status", "check_database_connection"})


def _public_text(value):
    if value != value.strip() or any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("公开标识或说明不能含首尾空白或控制字符")
    return value


def _unique(values):
    if len(values) != len(set(values)):
        raise ValueError("公开标识不能重复")
    return values


class ProbeCapability(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    id: PublicIdentifier
    tool_name: ToolName
    subject: PublicIdentifier | None
    vantage: PublicIdentifier
    description: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=500)]

    @field_validator("id", "subject", "vantage", "description")
    @classmethod
    def bounded_public_text(cls, value):
        return None if value is None else _public_text(value)

    @model_validator(mode="after")
    def subject_matches_tool(self):
        if (self.tool_name in ENVIRONMENT_TOOLS) != (self.subject is None):
            raise ValueError("环境工具不接受主体，其他工具必须声明固定主体")
        return self


class DiagnosticProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    id: PublicIdentifier
    title: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=200)]
    service_ids: list[PublicIdentifier] = Field(default_factory=list, max_length=32)
    required_capability_ids: list[PublicIdentifier] = Field(default_factory=list, max_length=32)
    requires_document_retrieval: bool

    @field_validator("id", "title")
    @classmethod
    def clean_text(cls, value):
        return _public_text(value)

    @field_validator("service_ids", "required_capability_ids")
    @classmethod
    def unique_clean_identifiers(cls, values):
        for value in values:
            _public_text(value)
        return _unique(values)

    @model_validator(mode="after")
    def has_evidence_requirement(self):
        if not self.required_capability_ids and not self.requires_document_retrieval:
            raise ValueError("诊断profile必须声明至少一项取证要求")
        return self


class CoverageMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    schema_version: Literal["diagnostic-coverage-v1"] = "diagnostic-coverage-v1"
    capabilities: list[ProbeCapability] = Field(min_length=1, max_length=32)
    profiles: list[DiagnosticProfile] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def valid_references(self):
        _unique([capability.id for capability in self.capabilities])
        selectors = [(capability.tool_name, capability.subject) for capability in self.capabilities]
        if len(set(selectors)) != len(selectors):
            raise ValueError("同一工具和主体选择器不能声明多份能力或不同视角")
        _unique([profile.id for profile in self.profiles])
        capabilities = {capability.id: capability for capability in self.capabilities}
        for profile in self.profiles:
            if not set(profile.required_capability_ids) <= capabilities.keys():
                raise ValueError("profile引用了不存在的探针能力")
            for identifier in profile.required_capability_ids:
                capability = capabilities[identifier]
                if capability.tool_name in SERVICE_TOOLS and capability.subject not in profile.service_ids:
                    raise ValueError("profile引用的服务探针超出其公开服务范围")
        return self

    def validate_services(self, service_ids):
        """Validate declarations against operator authorization, without calls."""
        allowed = set(service_ids)
        if any(capability.tool_name in SERVICE_TOOLS and capability.subject not in allowed
               for capability in self.capabilities):
            raise ValueError("公开服务探针不在环境登记范围内")
        if any(not set(profile.service_ids) <= allowed for profile in self.profiles):
            raise ValueError("公开profile服务不在环境登记范围内")
        return self
