"""Bounded lab business input shared by API and fixed HTTP dependency."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator


class LabTextInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, StringConstraints(strict=True, max_length=2000)]

    @field_validator("text")
    @classmethod
    def usable_text(cls, value):
        if not value.strip() or "\x00" in value:
            raise ValueError("文本必须非空且不含NUL")
        return value


class TaskInput(LabTextInput):
    request_id: UUID


class WorkInput(LabTextInput):
    task_id: UUID
