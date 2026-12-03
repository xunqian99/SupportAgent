"""Explicit user-confirmed context contracts; omitted and cleared differ."""

from copy import deepcopy
from datetime import UTC, timedelta
from typing import Annotated

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .diagnostic_metadata import CoverageMetadata

ContextIdentifier = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100),
]


class ContextTimeRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since: AwareDatetime
    until: AwareDatetime

    @field_validator("since", "until")
    @classmethod
    def utc(cls, value):
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def bounded_window(self):
        if self.until <= self.since or self.until - self.since > timedelta(hours=1):
            raise ValueError("时间窗必须递增且不超过一小时")
        return self


class ContextPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment_id: ContextIdentifier | None = None
    service_id: ContextIdentifier | None = None
    component_version: ContextIdentifier | None = None
    time_range: ContextTimeRange | None = None


class ContextError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class RegisteredEnvironment(BaseModel):
    """Operator-supplied authorization metadata, without any probe target URL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ContextIdentifier
    title: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
    owner_ids: frozenset[ContextIdentifier] = Field(min_length=1)
    service_ids: frozenset[ContextIdentifier] = frozenset()
    coverage_metadata: CoverageMetadata | None = None

    @model_validator(mode="after")
    def coverage_services_are_registered(self):
        if self.coverage_metadata is not None:
            self.coverage_metadata.validate_services(self.service_ids)
        return self


class EnvironmentCatalog:
    def __init__(self, registrations=()):
        rows = [RegisteredEnvironment.model_validate(item) for item in registrations]
        if len({row.id for row in rows}) != len(rows):
            raise ValueError("环境登记 ID 不得重复")
        self._rows = {row.id: row for row in rows}

    def visible(self, owner_id: str) -> list[dict]:
        return [
            {"id": row.id, "title": row.title, "service_ids": sorted(row.service_ids)}
            for row in sorted(self._rows.values(), key=lambda item: item.id)
            if owner_id in row.owner_ids
        ]

    def validate(self, owner_id: str, context: dict) -> None:
        environment_id = context.get("environment_id")
        service_id = context.get("service_id")
        if service_id and not environment_id:
            raise ContextError("invalid_context", "服务必须属于已确认环境")
        if context.get("component_version") and not service_id:
            raise ContextError("invalid_context", "组件版本必须属于已确认服务")
        if environment_id:
            row = self._rows.get(environment_id)
            if row is None or owner_id not in row.owner_ids:
                raise ContextError("not_found", "环境不存在")
            if service_id and service_id not in row.service_ids:
                raise ContextError("invalid_context", "服务不在已确认环境的登记范围内")

    def coverage_metadata(self, owner_id: str, context: dict) -> dict | None:
        """Return a fresh owner-filtered declaration; legacy UI payload stays."""
        self.validate(owner_id, context)
        row = self._rows.get(context.get("environment_id"))
        if row is None or row.coverage_metadata is None:
            return None
        return row.coverage_metadata.model_dump(mode="json")


def merge_context(current: dict, patch: dict) -> dict:
    """Apply only explicit changes, clearing values whose parent scope changed."""
    merged = deepcopy(current)
    if "environment_id" in patch and patch["environment_id"] != current.get("environment_id"):
        for field in ("service_id", "component_version", "time_range"):
            merged.pop(field, None)
    if "service_id" in patch and patch["service_id"] != merged.get("service_id"):
        merged.pop("component_version", None)
    for field, value in patch.items():
        if value is None:
            merged.pop(field, None)
        else:
            merged[field] = deepcopy(value)
    return merged
