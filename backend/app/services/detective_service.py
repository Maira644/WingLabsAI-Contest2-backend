"""Detective Mode: the AI writes the mystery once, the server runs the investigation.

Gemini is only used to CREATE the case. Checking answers is plain code (no AI call), so playing a case is
instant and costs no Gemini quota. The answers stay on the server until the student has earned them.
"""
import copy
import random

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.course import Course, Module, Page
from app.models.detective import DetectiveCase
from app.models.user import User
from app.prompts import detective as prompts
from app.schemas.detective import (
    AnswerOut, CaseCreateIn, CaseDraft, CaseOut, CaseSummaryOut, EvidenceOut, SolutionOut, SuspectOut,
)
from app.services import ai_service, lab_service, points_service
from app.utils.time import utcnow

# Points: 3 for a suspect cleared on the first try, 2 on the second, 1 after that.
POINTS_BY_TRY = {1: 3, 2: 2}
POINTS_LATE = 1
CLOSE_BONUS = 3       # for closing the case
PERFECT_BONUS = 3     # extra, if the whole case had no wrong answers
PAGE_CHARS = 6000
LIST_LIMIT = 50

HINT_FALLBACK = {
    "english": "Not quite. Go back to evidence E{n} ({title}) and look at it again.",
    "roman_urdu": "Bilkul sahi nahi. Evidence E{n} ({title}) dobara dekhein.",
}


class DetectiveError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


# ---------- building a case ----------
def _safe_hint(hint: str, correct_text: str, fallback: str) -> str:
    """A hint that contains the correct option gives the answer away, so it is replaced."""
    correct = correct_text.strip().lower()
    if len(correct) >= 4 and correct in hint.lower():
        return fallback
    return hint


def _build_payload(draft: CaseDraft, language: str, course_title: str | None) -> dict:
    evidence = [{"id": i, "title": e.title, "fact": e.fact} for i, e in enumerate(draft.evidence, start=1)]
    suspects = []
    for i, s in enumerate(draft.suspects, start=1):
        # Gemini tends to favour certain positions, so the options are shuffled here.
        order = list(range(len(s.options)))
        random.shuffle(order)
        options = [s.options[j] for j in order]
        ev = evidence[s.evidence_ref - 1]
        fallback = HINT_FALLBACK[language].format(n=ev["id"], title=ev["title"])
        suspects.append({
            "id": i, "name": s.name, "codename": s.codename, "profile": s.profile,
            "question": s.question, "options": options, "correct_index": order.index(s.correct_index),
            "explanation": s.explanation, "hint": _safe_hint(s.hint, s.options[s.correct_index], fallback),
            "evidence_ref": ev["id"], "clue": s.clue,
        })
    return {
        "scene": draft.scene, "evidence": evidence, "suspects": suspects,
        "connections": draft.connections, "verdict": draft.verdict, "course_title": course_title,
    }


def _material_for(db: Session, req: CaseCreateIn) -> tuple[str, str, str, Course | None, Page | None]:
    """Returns (source, topic, material, course, page). Needs the database, so it runs before the AI call."""
    course = None
    if req.course_slug:
        course = db.scalar(select(Course).where(Course.slug == req.course_slug, Course.is_published.is_(True)))
        if course is None:
            raise DetectiveError(404, "Course not found")

    if req.notes:
        topic = course.title if course else "My notes"
        return "notes", topic, req.notes, course, None

    page = None
    if req.page_id is not None:
        page = db.scalar(
            select(Page).join(Module, Module.id == Page.module_id)
            .where(Page.id == req.page_id, Module.course_id == course.id)
        )
        if page is None:
            raise DetectiveError(404, "Page not found in this course")
        if not (page.content_md or "").strip():
            raise DetectiveError(422, "This lesson page has no text yet")
        material = f"# {course.title}\n### {page.title}\n{page.content_md.strip()[:PAGE_CHARS]}"
        return "page", f"{course.title}: {page.title}", material, course, page

    if not any((p.content_md or "").strip() for _, p in lab_service._pages(course)):
        raise DetectiveError(422, "This course has no lessons yet")
    return "course", course.title, lab_service._material(course), course, None


def create_case(db: Session, user: User, req: CaseCreateIn) -> CaseOut:
    source, topic, material, course, page = _material_for(db, req)
    course_id = course.id if course else None
    page_id = page.id if page else None

    # Lock the user so a double click cannot create two cases (PostgreSQL; ignored by SQLite).
    db.execute(select(User.id).where(User.id == user.id).with_for_update())

    if source != "notes":
        # Pressing Start again returns the same open case, so there is no second AI call and no re-rolling.
        existing = db.scalar(select(DetectiveCase).where(
            DetectiveCase.user_id == user.id, DetectiveCase.course_id == course_id,
            DetectiveCase.page_id == page_id,  # noqa: E711 (None compares as IS NULL)
            DetectiveCase.source == source, DetectiveCase.status == "open",
        ).order_by(DetectiveCase.id.desc()))
        if existing is not None:
            return _case_out(existing)

    draft = ai_service.generate_json(
        prompts.case_prompt(topic, material, req.language), CaseDraft, system=prompts.SYSTEM, temperature=0.9,
    )
    payload = _build_payload(draft, req.language, course.title if course else None)

    # Points are for studying the course, not for farming: pasted notes are practice, and each course
    # (or page) pays out once.
    points_enabled = False
    if source != "notes":
        paid_before = db.scalar(select(DetectiveCase.id).where(
            DetectiveCase.user_id == user.id, DetectiveCase.course_id == course_id,
            DetectiveCase.page_id == page_id,  # noqa: E711
            DetectiveCase.points_enabled.is_(True),
        ).limit(1))
        points_enabled = paid_before is None

    case = DetectiveCase(
        user_id=user.id, course_id=course_id, page_id=page_id, source=source, language=req.language,
        title=draft.title[:200], payload=payload,
        progress={str(s["id"]): {"solved": False, "wrong": []} for s in payload["suspects"]},
        points_enabled=points_enabled,
    )
    db.add(case)
    db.commit()
    db.refresh(case)
    return _case_out(case)


# ---------- reading a case ----------
def _suspect_out(s: dict, state: dict) -> SuspectOut:
    solved = state["solved"]
    # Built field by field so correct_index (and the hint) can never leak.
    return SuspectOut(
        id=s["id"], name=s["name"], codename=s["codename"], profile=s["profile"],
        status="cleared" if solved else "open", question=s["question"], options=s["options"],
        eliminated_options=sorted(state["wrong"]),
        clue=s["clue"] if solved else None, explanation=s["explanation"] if solved else None,
    )


def _case_out(case: DetectiveCase) -> CaseOut:
    p = case.payload
    suspects = [_suspect_out(s, case.progress[str(s["id"])]) for s in p["suspects"]]
    closed = case.status == "closed"
    return CaseOut(
        case_id=case.id, title=case.title, scene=p["scene"], language=case.language, source=case.source,
        course_title=p.get("course_title"), status=case.status, points_enabled=case.points_enabled,
        evidence=[EvidenceOut(**e) for e in p["evidence"]], suspects=suspects,
        solved_count=sum(1 for s in suspects if s.status == "cleared"), total_suspects=len(suspects),
        mistakes=case.mistakes, points_awarded=case.points_awarded,
        solution=SolutionOut(connections=p["connections"], verdict=p["verdict"]) if closed else None,
        created_at=case.created_at, finished_at=case.finished_at,
    )


def _own_case(db: Session, user_id: int, case_id: int, lock: bool = False) -> DetectiveCase:
    query = select(DetectiveCase).where(DetectiveCase.id == case_id, DetectiveCase.user_id == user_id)
    case = db.scalar(query.with_for_update() if lock else query)
    if case is None:
        raise DetectiveError(404, "Case not found")
    return case


def get_case(db: Session, user: User, case_id: int) -> CaseOut:
    return _case_out(_own_case(db, user.id, case_id))


def list_cases(db: Session, user: User) -> list[CaseSummaryOut]:
    rows = db.scalars(
        select(DetectiveCase).where(DetectiveCase.user_id == user.id)
        .order_by(DetectiveCase.id.desc()).limit(LIST_LIMIT)
    ).all()
    out = []
    for c in rows:
        solved = sum(1 for v in c.progress.values() if v["solved"])
        out.append(CaseSummaryOut(
            case_id=c.id, title=c.title, source=c.source, course_title=c.payload.get("course_title"),
            status=c.status, solved_count=solved, total_suspects=len(c.progress), mistakes=c.mistakes,
            points_awarded=c.points_awarded, created_at=c.created_at,
        ))
    return out


# ---------- playing a case ----------
def answer(db: Session, user: User, case_id: int, suspect_id: int, selected_index: int) -> AnswerOut:
    # The case row is locked, so two simultaneous correct answers can never award points twice.
    case = _own_case(db, user.id, case_id, lock=True)
    if case.status == "closed":
        raise DetectiveError(409, "This case is closed")
    suspect = next((s for s in case.payload["suspects"] if s["id"] == suspect_id), None)
    if suspect is None:
        raise DetectiveError(404, "Suspect not found")

    progress = copy.deepcopy(case.progress)  # a new object, so SQLAlchemy sees the JSON change
    state = progress[str(suspect_id)]
    if state["solved"]:
        raise DetectiveError(409, "This suspect is already cleared")
    if selected_index in state["wrong"]:
        raise DetectiveError(409, "You already crossed this option off")

    earned = 0
    correct = selected_index == suspect["correct_index"]
    if correct:
        state["solved"] = True
        if case.points_enabled:
            earned = POINTS_BY_TRY.get(len(state["wrong"]) + 1, POINTS_LATE)
        if all(v["solved"] for v in progress.values()):
            case.status = "closed"
            case.finished_at = utcnow()
            if case.points_enabled:
                earned += CLOSE_BONUS + (PERFECT_BONUS if case.mistakes == 0 else 0)
        if earned:
            points_service.award_points(db, user, earned, "detective", ref_id=case.id)
            case.points_awarded += earned
    else:
        state["wrong"].append(selected_index)
        case.mistakes += 1

    case.progress = progress
    db.commit()
    db.refresh(case)
    db.refresh(user)

    ev = next(e for e in case.payload["evidence"] if e["id"] == suspect["evidence_ref"])
    return AnswerOut(
        correct=correct, suspect_id=suspect_id, case_closed=case.status == "closed",
        points_awarded=earned, total_points=user.total_points,
        hint=None if correct else suspect["hint"],
        evidence_ref=None if correct else ev["id"], evidence_title=None if correct else ev["title"],
        explanation=suspect["explanation"] if correct else None, clue=suspect["clue"] if correct else None,
        case=_case_out(case),
    )
