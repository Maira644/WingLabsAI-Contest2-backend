"""Detective Mode: study notes turned into a crime-scene investigation.

Flow: create a case from a course, a lesson page or pasted notes, read the evidence, then question each
suspect (a main topic). Right answers unlock clues, wrong answers send the student back to the evidence.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.ratelimit import limit_ai_calls
from app.db.session import get_db
from app.models.user import User
from app.schemas.detective import AnswerIn, AnswerOut, CaseCreateIn, CaseOut, CaseSummaryOut
from app.services import detective_service
from app.services.detective_service import DetectiveError

router = APIRouter(prefix="/detective", tags=["detective"])


@router.post("/cases", response_model=CaseOut)
def create_case(payload: CaseCreateIn, db: Session = Depends(get_db), user: User = Depends(limit_ai_calls)):
    """Open a case from a course, one lesson page of it, or pasted notes. Calling it again for the same
    course or page returns the case that is still open (no new AI call). Can take a few seconds."""
    try:
        return detective_service.create_case(db, user, payload)
    except DetectiveError as exc:
        raise HTTPException(exc.status_code, exc.detail)


@router.get("/cases", response_model=list[CaseSummaryOut])
def my_cases(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return detective_service.list_cases(db, user)


@router.get("/cases/{case_id}", response_model=CaseOut)
def get_case(case_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        return detective_service.get_case(db, user, case_id)
    except DetectiveError as exc:
        raise HTTPException(exc.status_code, exc.detail)


@router.post("/cases/{case_id}/suspects/{suspect_id}/answer", response_model=AnswerOut)
def answer(
    case_id: int,
    suspect_id: int,
    payload: AnswerIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Question a suspect. Right: the clue unlocks. Wrong: you get a hint and the option is crossed off.
    No AI call, so it is instant and not rate limited."""
    try:
        return detective_service.answer(db, user, case_id, suspect_id, payload.selected_index)
    except DetectiveError as exc:
        raise HTTPException(exc.status_code, exc.detail)
