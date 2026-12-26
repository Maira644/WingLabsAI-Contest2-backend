"""Tests for Detective Mode (study notes turned into a crime investigation). Gemini is always faked."""
import pytest
from pydantic import ValidationError

from app.models.course import Page
from app.models.detective import DetectiveCase
from app.schemas.detective import CaseDraft, EvidenceDraft, SuspectDraft
from app.services import ai_service
from app.services import detective_service as service
from tests.conftest import all_page_ids, make_user

BASE = "/api/v1/detective"
NOTES = "Lift is the upward force on a wing. Drag slows the plane down. Thrust pushes it forward. " * 3


def _suspect(name, options, correct, ref, hint=None):
    return SuspectDraft(
        name=name, codename=f"The {name} Ghost", profile=f"{name} was seen near the hangar.",
        question=f"Which option describes {name}?", options=options, correct_index=correct,
        explanation=f"{options[correct]} is right because of the evidence.",
        hint=hint or f"Look closer at evidence number {ref}.", evidence_ref=ref, clue=f"Clue from {name}: someone is connected.",
    )


def make_draft() -> CaseDraft:
    return CaseDraft(
        title="The Case of the Silent Engine",
        scene="The hangar is dark and the engine has gone silent. Someone left a note on the wing.",
        evidence=[
            EvidenceDraft(title="Lift fact", fact="Lift is the upward force that holds the plane in the air."),
            EvidenceDraft(title="Drag fact", fact="Drag is the force that slows the plane down."),
            EvidenceDraft(title="Thrust fact", fact="Thrust is the forward force made by the engine."),
        ],
        suspects=[
            _suspect("Lift", ["Weight", "Upward force", "Friction", "Spin"], 1, 1),
            _suspect("Drag", ["Speeds up", "Pushes forward", "Slows the plane", "Lifts"], 2, 2),
            _suspect("Thrust", ["Forward force", "Gravity", "Noise", "Heat"], 0, 3),
        ],
        connections=["All three forces act together on the plane."],
        verdict="Case closed: the forces balanced out and the engine was never the culprit.",
    )


class DetectiveAI:
    def __init__(self, other=None):
        self.draft = make_draft()
        self.prompts: list[str] = []
        self.fail = False
        self.other = other  # the shared FakeAI, for anything that is not a detective case (e.g. building a course)

    def json(self, prompt, schema, system=None, temperature=0.8):
        if schema is not CaseDraft:
            return self.other(prompt, schema, system, temperature)
        if self.fail:
            raise ai_service.AIServiceError("fake outage")
        self.prompts.append(prompt)
        return self.draft


@pytest.fixture
def ai(fake_ai, monkeypatch):
    g = DetectiveAI(other=fake_ai.json)
    monkeypatch.setattr(ai_service, "generate_json", g.json)
    monkeypatch.setattr(service.random, "shuffle", lambda items: None)  # keep option order, so tests know the answers
    return g


def create(client, headers, **body):
    body.setdefault("course_slug", "fake-course")
    return client.post(f"{BASE}/cases", json=body, headers=headers)


def create_ok(client, headers, **body) -> dict:
    r = create(client, headers, **body)
    assert r.status_code == 200, r.text
    return r.json()


def answer(client, headers, case_id, suspect_id, index):
    return client.post(f"{BASE}/cases/{case_id}/suspects/{suspect_id}/answer", json={"selected_index": index}, headers=headers)


# right option for suspects 1, 2, 3 (options are not shuffled in these tests)
RIGHT = {1: 1, 2: 2, 3: 0}


def solve_all(client, headers, case_id):
    last = None
    for sid, idx in RIGHT.items():
        last = answer(client, headers, case_id, sid, idx)
        assert last.status_code == 200, last.text
    return last.json()


def points(client, headers) -> int:
    return client.get("/api/v1/profile", headers=headers).json()["total_points"]


# ---------- creating a case ----------
def test_create_from_course_has_no_answers(client, auth, course, ai):
    case = create_ok(client, auth)
    assert case["title"] == "The Case of the Silent Engine"
    assert case["status"] == "open" and case["source"] == "course" and case["points_enabled"] is True
    assert case["total_suspects"] == 3 and case["solved_count"] == 0 and case["solution"] is None
    assert len(case["evidence"]) == 3
    for s in case["suspects"]:
        assert s["status"] == "open" and len(s["options"]) == 4 and s["eliminated_options"] == []
        assert s["clue"] is None and s["explanation"] is None
    raw = client.get(f"{BASE}/cases/{case['case_id']}", headers=auth).text
    for secret in ("correct_index", "hint", "connections", "verdict", "Clue from"):
        assert secret not in raw


def test_requires_login(client, course, ai):
    assert client.post(f"{BASE}/cases", json={"course_slug": "fake-course"}).status_code == 401
    assert client.get(f"{BASE}/cases").status_code == 401
    assert client.get(f"{BASE}/cases/1").status_code == 401


def test_same_course_returns_the_open_case_without_new_ai_call(client, auth, course, ai):
    first = create_ok(client, auth)
    second = create_ok(client, auth)
    assert first["case_id"] == second["case_id"]
    assert len(ai.prompts) == 1


def test_prompt_uses_course_material_and_language(client, auth, course, ai):
    create_ok(client, auth, language="roman_urdu")
    assert "Roman Urdu" in ai.prompts[0]
    assert "Fake Course" in ai.prompts[0]


def test_create_from_page(client, auth, course, db, ai):
    page_id = all_page_ids(client)[0]
    title = db.get(Page, page_id).title
    case = create_ok(client, auth, page_id=page_id)
    assert case["source"] == "page" and title in ai.prompts[0]
    # a page case and a whole-course case are different cases
    whole = create_ok(client, auth)
    assert whole["case_id"] != case["case_id"] and whole["source"] == "course"


def test_create_from_notes_is_practice_without_points(client, auth, ai):
    case = create_ok(client, auth, course_slug=None, notes=NOTES)
    assert case["source"] == "notes" and case["points_enabled"] is False and case["course_title"] is None
    assert "Lift is the upward force" in ai.prompts[0]
    # every paste is a new case
    assert create_ok(client, auth, course_slug=None, notes=NOTES)["case_id"] != case["case_id"]


def test_input_validation(client, auth, course, ai):
    assert create(client, auth, course_slug=None).status_code == 422          # nothing to build from
    assert create(client, auth, course_slug=None, notes="too short").status_code == 422
    assert create(client, auth, course_slug=None, page_id=1).status_code == 422
    assert create(client, auth, language="klingon").status_code == 422
    assert ai.prompts == []


def test_unknown_course_or_page_is_404(client, auth, course, ai):
    assert create(client, auth, course_slug="nope").status_code == 404
    assert create(client, auth, page_id=999999).status_code == 404


def test_page_of_another_course_is_404(client, auth, course, db, ai):
    from app.services import notes_service

    other, _ = notes_service.generate_course(db, "Other Course", num_modules=1, pages_per_module=1)
    other_page = db.query(Page).filter(Page.module_id == other.modules[0].id).first()
    assert create(client, auth, page_id=other_page.id).status_code == 404


def test_course_without_lessons_is_422(client, auth, db, ai):
    from app.models.course import Course

    db.add(Course(slug="empty-course", title="Empty", description="", is_published=True))
    db.commit()
    assert create(client, auth, course_slug="empty-course").status_code == 422
    assert ai.prompts == []


def test_ai_outage_is_503_and_saves_nothing(client, auth, course, db, ai):
    ai.fail = True
    r = create(client, auth)
    assert r.status_code == 503
    assert db.query(DetectiveCase).count() == 0


# ---------- the AI's draft is checked ----------
def test_draft_rejects_bad_evidence_ref_and_duplicate_options():
    bad_ref = make_draft().model_dump()
    bad_ref["suspects"][0]["evidence_ref"] = 7
    with pytest.raises(ValidationError):
        CaseDraft(**bad_ref)
    dup = make_draft().model_dump()
    dup["suspects"][0]["options"] = ["Same", "same", "Other", "More"]
    with pytest.raises(ValidationError):
        CaseDraft(**dup)


def test_options_are_shuffled_and_the_answer_follows(client, auth, course, db, monkeypatch, fake_ai):
    g = DetectiveAI(other=fake_ai.json)
    monkeypatch.setattr(ai_service, "generate_json", g.json)  # real shuffle this time
    case = create_ok(client, auth)
    row = db.get(DetectiveCase, case["case_id"])
    for s in row.payload["suspects"]:
        original = next(x for x in g.draft.suspects if x.name == s["name"])
        assert sorted(s["options"]) == sorted(original.options)
        assert s["options"][s["correct_index"]] == original.options[original.correct_index]


def test_hint_that_names_the_answer_is_replaced(client, auth, course, ai):
    ai.draft.suspects[0].hint = "It is definitely an Upward force, trust me."
    case = create_ok(client, auth)
    r = answer(client, auth, case["case_id"], 1, 0).json()
    assert "upward force" not in r["hint"].lower()
    assert "E1" in r["hint"]


# ---------- answering ----------
def test_wrong_answer_gives_hint_and_crosses_option_off(client, auth, course, ai):
    case = create_ok(client, auth)
    r = answer(client, auth, case["case_id"], 1, 0)
    assert r.status_code == 200
    body = r.json()
    assert body["correct"] is False and body["points_awarded"] == 0 and body["case_closed"] is False
    assert body["hint"] and body["evidence_ref"] == 1 and body["evidence_title"] == "Lift fact"
    assert body["explanation"] is None and body["clue"] is None
    assert body["case"]["mistakes"] == 1
    assert body["case"]["suspects"][0]["eliminated_options"] == [0]
    assert body["case"]["suspects"][0]["status"] == "open"


def test_same_wrong_option_twice_is_409(client, auth, course, ai):
    case = create_ok(client, auth)
    assert answer(client, auth, case["case_id"], 1, 0).status_code == 200
    assert answer(client, auth, case["case_id"], 1, 0).status_code == 409
    assert client.get(f"{BASE}/cases/{case['case_id']}", headers=auth).json()["mistakes"] == 1


def test_correct_answer_unlocks_clue_and_awards_points(client, auth, course, ai):
    case = create_ok(client, auth)
    body = answer(client, auth, case["case_id"], 1, 1).json()
    assert body["correct"] is True and body["points_awarded"] == 3 and body["total_points"] == 3
    assert body["clue"] == "Clue from Lift: someone is connected." and "right because" in body["explanation"]
    assert body["hint"] is None and body["case"]["solved_count"] == 1
    cleared = body["case"]["suspects"][0]
    assert cleared["status"] == "cleared" and cleared["clue"] and cleared["explanation"]
    assert body["case"]["suspects"][1]["clue"] is None
    assert points(client, auth) == 3


def test_points_drop_with_each_wrong_try(client, auth, course, ai):
    case = create_ok(client, auth)
    answer(client, auth, case["case_id"], 1, 0)
    assert answer(client, auth, case["case_id"], 1, 1).json()["points_awarded"] == 2   # second try
    answer(client, auth, case["case_id"], 2, 0)
    answer(client, auth, case["case_id"], 2, 1)
    assert answer(client, auth, case["case_id"], 2, 2).json()["points_awarded"] == 1   # third try


def test_solving_everything_closes_the_case_with_bonus(client, auth, course, ai):
    case = create_ok(client, auth)
    final = solve_all(client, auth, case["case_id"])
    assert final["case_closed"] is True
    # 3 suspects x 3 points + close bonus 3 + perfect bonus 3
    assert final["points_awarded"] == 3 + 3 + 3 and final["case"]["points_awarded"] == 9 + 6
    assert final["case"]["status"] == "closed" and final["case"]["finished_at"]
    assert final["case"]["solution"] == {
        "connections": ["All three forces act together on the plane."],
        "verdict": "Case closed: the forces balanced out and the engine was never the culprit.",
    }
    assert points(client, auth) == 15


def test_no_perfect_bonus_after_a_mistake(client, auth, course, ai):
    case = create_ok(client, auth)
    answer(client, auth, case["case_id"], 3, 1)               # one wrong answer
    final = solve_all(client, auth, case["case_id"])
    # suspects: 3 + 3 + 2 (second try on suspect 3) + close bonus 3, no perfect bonus
    assert final["case"]["points_awarded"] == 3 + 3 + 2 + 3


def test_cannot_answer_a_closed_case_or_a_cleared_suspect(client, auth, course, ai):
    case = create_ok(client, auth)
    assert answer(client, auth, case["case_id"], 1, 1).status_code == 200
    assert answer(client, auth, case["case_id"], 1, 1).status_code == 409      # already cleared
    answer(client, auth, case["case_id"], 2, 2)
    answer(client, auth, case["case_id"], 3, 0)
    assert answer(client, auth, case["case_id"], 2, 0).status_code == 409      # case is closed
    assert points(client, auth) == 15                                          # nothing extra was paid


def test_unknown_suspect_and_bad_index(client, auth, course, ai):
    case = create_ok(client, auth)
    assert answer(client, auth, case["case_id"], 99, 0).status_code == 404
    assert answer(client, auth, case["case_id"], 1, 4).status_code == 422
    assert answer(client, auth, case["case_id"], 1, -1).status_code == 422


def test_answering_needs_no_ai_call(client, auth, course, ai):
    case = create_ok(client, auth)
    solve_all(client, auth, case["case_id"])
    assert len(ai.prompts) == 1


# ---------- points rules ----------
def test_notes_case_pays_no_points(client, auth, ai):
    case = create_ok(client, auth, course_slug=None, notes=NOTES)
    final = solve_all(client, auth, case["case_id"])
    assert final["case_closed"] is True and final["case"]["points_awarded"] == 0
    assert points(client, auth) == 0


def test_a_course_pays_only_once(client, auth, course, ai):
    first = create_ok(client, auth)
    solve_all(client, auth, first["case_id"])
    assert points(client, auth) == 15
    again = create_ok(client, auth)                              # the first case is closed, so this is new
    assert again["case_id"] != first["case_id"] and again["points_enabled"] is False
    solve_all(client, auth, again["case_id"])
    assert points(client, auth) == 15


# ---------- privacy and listing ----------
def test_other_users_cannot_see_or_answer_my_case(client, auth, auth2, course, ai):
    case = create_ok(client, auth)
    assert client.get(f"{BASE}/cases/{case['case_id']}", headers=auth2).status_code == 404
    assert answer(client, auth2, case["case_id"], 1, 1).status_code == 404
    assert client.get(f"{BASE}/cases", headers=auth2).json() == []
    # and they get their own case for the same course
    assert create_ok(client, auth2)["case_id"] != case["case_id"]


def test_list_cases_summary(client, auth, course, ai):
    case = create_ok(client, auth)
    create_ok(client, auth, course_slug=None, notes=NOTES)
    answer(client, auth, case["case_id"], 1, 1)
    rows = client.get(f"{BASE}/cases", headers=auth).json()
    assert [r["source"] for r in rows] == ["notes", "course"]          # newest first
    course_row = rows[1]
    assert course_row["solved_count"] == 1 and course_row["total_suspects"] == 3
    assert course_row["course_title"] == "Fake Course" and course_row["points_awarded"] == 3
    assert "payload" not in course_row


def test_unknown_case_is_404(client, auth, ai):
    assert client.get(f"{BASE}/cases/12345", headers=auth).status_code == 404
