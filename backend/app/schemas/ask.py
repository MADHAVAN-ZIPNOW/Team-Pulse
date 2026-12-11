from __future__ import annotations

from typing import Annotated, Any

from pydantic import ConfigDict, Field, StringConstraints, model_validator
from pydantic.alias_generators import to_camel

from .common import CamelModel, NameStr, OrgStr

QuestionStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30000)]


class HistoryTurn(CamelModel):
    role: Annotated[str, StringConstraints(pattern=r"^(user|assistant)$")]
    text: Annotated[str, StringConstraints(max_length=3000)]


class AskRequest(CamelModel):
    """Ask about a pull request (repository + pullRequestId), a repository, or the whole project."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)

    organization: OrgStr
    project: NameStr | None = None
    repository: NameStr | None = None
    pull_request_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    question: QuestionStr
    model: str | None = Field(default=None, max_length=64)  # one of the ids from GET /api/claude/models
    history: list[HistoryTurn] = Field(default_factory=list, max_length=12)  # the conversation so far, so short follow-ups make sense
    uploads: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{16,40}$")]] = Field(default_factory=list, max_length=3)  # ids from POST /api/uploads
    progress_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{8,64}$")  # lets the chat show live progress
    source: str | None = Field(default=None, pattern=r"^(sheet|azure|teampulse|checklist|tracker|general)$")  # where the answer should come from (decided when the question was understood)

    @model_validator(mode="after")
    def _pr_needs_repository(self) -> "AskRequest":
        if self.pull_request_id is not None and not self.repository:
            raise ValueError("repository is required when pullRequestId is given")
        return self


class AskResponse(CamelModel):
    answer: str
    pull_request_id: int | None = None
    files_analyzed: int = 0
    files_total: int = 0
    context_truncated: bool = False
    proposal: dict | None = None  # what Claude understood, to confirm before it is written (launch checklist)


class ChecklistItemWrite(CamelModel):
    product: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    item: int = Field(ge=1, le=1000)
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


class ChecklistApply(CamelModel):
    """What the person confirmed in the chat: product columns to add and the cells to write."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)
    add: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]] = Field(default_factory=list, max_length=10)
    updates: list[ChecklistItemWrite] = Field(default_factory=list, max_length=200)
