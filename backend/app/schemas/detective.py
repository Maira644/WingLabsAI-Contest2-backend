"""Detective Mode: what the client sends, what it gets back, and the JSON shape Gemini must return."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.ai import Language

MIN_NOTES = 80
MAX_NOTES = 6000


# ---------- requests ----------
class CaseCreateIn(BaseModel):
    """Build a case from a whole course, one lesson page of it, or the student's own pasted notes."""

    course_slug: str | None = Field(default=None, max_length=120)
    page_id: int | None = Field(default=None, gt=0)
    notes: str | None = None
    language: Language = "english"

    @field_validator("course_slug", "notes", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    # Too much text is shortened, not rejected, so a long paste never breaks the screen.
    @field_validator("notes", mode="after")
    @classmethod
    def _cut_notes(cls, v):
        return v[:MAX_NOTES] if v else v

    @model_validator(mode="after")
    def _check_source(self):
        if self.notes is None and self.course_slug is None:
            raise ValueError("Send a course_slug or paste your notes")
        if self.notes is not None and len(self.notes) < MIN_NOTES:
            raise ValueError(f"Notes must be at least {MIN_NOTES} characters")
        if self.page_id is not None and self.course_slug is None:
            raise ValueError("page_id needs a course_slug")
        return self


class AnswerIn(BaseModel):
    selected_index: int = Field(ge=0, le=3)


# ---------- responses ----------
class EvidenceOut(BaseModel):
    id: int
    title: str
    fact: str


class SuspectOut(BaseModel):
    id: int
    name: str
    codename: str
    profile: str
    status: Literal["open", "cleared"]
    question: str
    options: list[str]
    eliminated_options: list[int]       # options already crossed off after wrong guesses
    clue: str | None = None             # only once the suspect is cleared
    explanation: str | None = None      # only once the suspect is cleared


class SolutionOut(BaseModel):
    connections: list[str]
    verdict: str


class CaseOut(BaseModel):
    case_id: int
    title: str
    scene: str
    language: str
    source: Literal["course", "page", "notes"]
    course_title: str | None
    status: Literal["open", "closed"]
    points_enabled: bool
    evidence: list[EvidenceOut]
    suspects: list[SuspectOut]
    solved_count: int
    total_suspects: int
    mistakes: int
    points_awarded: int
    solution: SolutionOut | None = None  # only once the case is closed
    created_at: datetime
    finished_at: datetime | None = None


class CaseSummaryOut(BaseModel):
    case_id: int
    title: str
    source: str
    course_title: str | None
    status: str
    solved_count: int
    total_suspects: int
    mistakes: int
    points_awarded: int
    created_at: datetime


class AnswerOut(BaseModel):
    correct: bool
    suspect_id: int
    case_closed: bool
    points_awarded: int                 # points earned by THIS answer
    total_points: int
    # wrong answer
    hint: str | None = None
    evidence_ref: int | None = None
    evidence_title: str | None = None
    # correct answer
    explanation: str | None = None
    clue: str | None = None
    case: CaseOut


# ---------- the JSON shape Gemini must return ----------
class EvidenceDraft(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    fact: str = Field(min_length=8, max_length=800)


class SuspectDraft(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    codename: str = Field(min_length=2, max_length=120)
    profile: str = Field(min_length=5, max_length=400)
    question: str = Field(min_length=8, max_length=600)
    options: list[str] = Field(min_length=4, max_length=4)
    correct_index: int = Field(ge=0, le=3)
    explanation: str = Field(min_length=5, max_length=800)
    hint: str = Field(min_length=5, max_length=500)
    evidence_ref: int = Field(ge=1, le=8, description="1-based number of the evidence item that holds the answer")
    clue: str = Field(min_length=5, max_length=500)

    @field_validator("options")
    @classmethod
    def _distinct_options(cls, v: list[str]):
        cleaned = [o.strip() for o in v]
        if any(not o for o in cleaned):
            raise ValueError("options must not be empty")
        if len({o.lower() for o in cleaned}) != len(cleaned):
            raise ValueError("options must all be different")
        return cleaned


class CaseDraft(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    scene: str = Field(min_length=20, max_length=1500)
    evidence: list[EvidenceDraft] = Field(min_length=3, max_length=8)
    suspects: list[SuspectDraft] = Field(min_length=3, max_length=5)
    connections: list[str] = Field(min_length=1, max_length=4)
    verdict: str = Field(min_length=5, max_length=600)

    @model_validator(mode="after")
    def _refs_exist(self):
        for s in self.suspects:
            if s.evidence_ref > len(self.evidence):
                raise ValueError("evidence_ref must point to an existing evidence item")
        return self
