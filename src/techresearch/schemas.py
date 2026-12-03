from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Evidence(BaseModel):
    chunk_id: str
    version_id: str
    quote: str = Field(min_length=1, max_length=3000)
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class SubQuestion(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    question: str = Field(min_length=1, max_length=1000)


class Plan(BaseModel):
    goal: str = Field(min_length=1, max_length=2000)
    required_points: list[str] = Field(min_length=1, max_length=10)
    questions: list[SubQuestion] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def distinct_ids(self):
        if len({q.id for q in self.questions}) != len(self.questions):
            raise ValueError("子问题编号不能重复")
        return self


class PlanDecision(BaseModel):
    clarifications: list[str] = Field(default_factory=list, max_length=3)
    plan: Plan | None = None

    @model_validator(mode="after")
    def exclusive(self):
        if bool(self.clarifications) == bool(self.plan):
            raise ValueError("返回追问或研究计划之一")
        return self


class ToolSelection(BaseModel):
    tools: list[Literal["local", "web", "github"]] = Field(min_length=1, max_length=3)
    query: str = Field(min_length=1, max_length=1000)
    repository: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    path: str = "README.md"


class Finding(BaseModel):
    summary: str
    evidence: list[Evidence] = Field(default_factory=list, max_length=16)
    covered_points: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class FollowupPlan(BaseModel):
    questions: list[SubQuestion] = Field(min_length=1, max_length=3)


class ReportDraft(BaseModel):
    conclusion: str
    constraints: list[str] = Field(default_factory=list)
    tradeoffs: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list, max_length=40)
    covered_points: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)
    information_date: str
