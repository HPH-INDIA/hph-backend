"""Appraisals: questions answered by the manager or by the offshore reviewer. The employee is never asked either; the
manager fills theirs during review (saved with the review, checked before finalising, read-only to admins, hidden from
the lead, shown to the employee once finalised); the offshore reviewer answers theirs on the public review page. Neither
kind is rated or counts in the suggested score."""
import datetime as dt
import json

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.offshore.models import AppraisalOffshoreAnswer
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import User
from tests.test_appraisals_assign_send import PASSWORD, create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_offshore_review import REVIEWER_QUESTION_KEYS, REVIEWER_VIEW_KEYS, call, open_link
from tests.test_appraisals_offshore_share import share, token_of
from tests.test_appraisals_review import SENT, clock  # noqa: F401  (clock is a fixture)

YESNO = {"commentOnNo": True}


def q(key, type_, label, answered_by="employee", mandatory=True, settings=None, condition=None):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": mandatory, "answeredBy": answered_by,
            "weight": 1, "settings": settings or {}, "condition": condition}


QUARTER = [
    q("q_rate", "rating", "Quality of work", settings={"scale": 5}),
    q("q_mgr_ready", "yesno", "Ready for audit work?", "manager", settings=YESNO),
    q("q_mgr_why", "long", "What is missing", "manager", condition={"when": "previousAnswerNo"}),
    q("q_mgr_extra", "short", "Anything else", "manager", mandatory=False),
    q("q_off_seen", "long", "What did you observe first-hand", "offshore"),
]
GROWTH = [
    q("q_next", "long", "What you want to learn next"),
    q("q_off_grade", "rating", "Audit readiness", "offshore", settings={"scale": 5}),
    q("q_off_more", "long", "What would help", "offshore", mandatory=False),
]
EMPLOYEE_ANSWERS = {"q_rate": {"value": 4}, "q_next": "Risk adjustment coding"}
MANAGER_SECRET = "Needs two more audit cycles before sign-off"
COMPLETE = {
    "ratings": {"q_rate": 4, "q_next": 3},
    "comments": {"q_next": "Clear plan."},
    "summary": "A steady quarter.",
    "feedback": [{"kind": "strength", "text": "Owns the audit backlog"}],
}


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def view(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body
    return body["data"]


def save_review(client, assignment_id, review):
    return client.patch(url(assignment_id, "/review"), review)


def write_form(manager, form, sections):
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None, "sections": sections})
    return status, body


@pytest.fixture
def submitted(app, world):  # noqa: F811
    """coder_a has submitted a two-section form holding manager and offshore questions."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    first = form["sections"][0]["key"]
    status, body = write_form(manager, form, [{"key": first, "title": "Your quarter", "questions": QUARTER},
                                              {"key": "s_growth", "title": "Growth", "questions": GROWTH}])
    assert status == 200, body
    users = world["users"]
    assert send(manager, form, [users["coder_a"]])[0] == 200
    assignment_id = AppraisalAssignment.query.filter_by(form_id=form["id"]).one().id
    employee = login(app, world, "coder_a")
    assert employee.patch(url(assignment_id, "/answers"), {"answers": EMPLOYEE_ANSWERS})[0] == 200
    assert employee.post(url(assignment_id, "/submit"), {})[0] == 200
    return {"id": assignment_id, "manager": manager, "employee": employee, "form": form, "first": first, "app": app,
            "world": world}


def grant(world, level):
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"]["admin"].id, level=level))
    db.session.commit()


def super_admin(app, world):
    role = Role.query.join(RoleType).filter(RoleType.code == "super_admin").order_by(Role.id).first()
    token = world["project"].name.split("-")[-1]
    user = User(email=f"asn-{token}-super@example.com", first_name="Asn", last_name=f"super{token}",
                emp_id=f"ASN-{token}-super", role_id=role.id, password_hash=hash_password(PASSWORD), first_login=False)
    db.session.add(user)
    db.session.commit()
    world["users"]["super_admin"] = user
    return login(app, world, "super_admin")


def keys_of(questions):
    return [question["key"] for question in questions]


def lead_review_form(app, world):
    """A lead-review form with manager questions, sent to coder_a, who has submitted; returns the assignment id."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None, "leadReview": True,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUARTER}]})
    assert status == 200, body
    assert send(manager, form, [world["users"]["coder_a"]])[0] == 200
    assignment_id = AppraisalAssignment.query.filter_by(form_id=form["id"]).one().id
    employee = login(app, world, "coder_a")
    assert employee.patch(url(assignment_id, "/answers"), {"answers": {"q_rate": {"value": 4}}})[0] == 200
    assert employee.post(url(assignment_id, "/submit"), {})[0] == 200
    return assignment_id


# ---- the employee is never asked -----------------------------------------------------------

def test_the_employee_fill_page_holds_only_employee_questions(app, world, submitted):
    data = view(submitted["employee"], submitted["id"])
    assert [keys_of(section["questions"]) for section in data["sections"]] == [["q_rate"], ["q_next"]]
    assert "managerAnswers" not in data
    text = json.dumps(data)
    for label in ("Ready for audit work?", "What did you observe first-hand", "Audit readiness"):
        assert label not in text


def test_the_employee_cannot_save_a_manager_or_offshore_answer(app, world):
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    assert write_form(manager, form, [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUARTER}])[0] == 200
    assert send(manager, form, [world["users"]["coder_a"]])[0] == 200
    assignment_id = AppraisalAssignment.query.filter_by(form_id=form["id"]).one().id
    employee = login(app, world, "coder_a")
    status, body = employee.patch(url(assignment_id, "/answers"), {"answers": {"q_mgr_ready": {"value": "yes"},
                                                                              "q_off_seen": "Seen"}})
    assert status == 422
    assert body["data"]["errors"] == {"q_mgr_ready": ["This question is not on your form."],
                                      "q_off_seen": ["This question is not on your form."]}
    # Mandatory manager and offshore questions never stop the employee submitting.
    assert employee.patch(url(assignment_id, "/answers"), {"answers": {"q_rate": {"value": 3}}})[0] == 200
    assert employee.post(url(assignment_id, "/submit"), {})[0] == 200


# ---- the manager fills theirs during review ----------------------------------------------------

def test_the_manager_sees_their_questions_in_their_sections_and_none_is_rated(app, world, submitted):
    data = view(submitted["manager"], submitted["id"])
    assert data["managerAnswers"]["answers"] == {}
    assert [(question["section"], question["key"]) for question in data["managerAnswers"]["questions"]] == [
        (submitted["first"], "q_mgr_ready"), (submitted["first"], "q_mgr_why"), (submitted["first"], "q_mgr_extra")]
    first = data["managerAnswers"]["questions"][0]
    assert first["label"] == "Ready for audit work?" and first["mandatory"] is True and first["settings"] == YESNO
    # The employee's sections are unchanged and only employee questions are rating items.
    assert [keys_of(section["questions"]) for section in data["sections"]] == [["q_rate"], ["q_next"]]
    unrated = next(check for check in data["finaliseChecks"] if check["code"] == "unrated")
    assert unrated["keys"] == ["q_rate", "q_next"]


def test_manager_answers_save_with_the_review_and_read_back(app, world, submitted, clock):
    clock.now = SENT + dt.timedelta(hours=1)
    status, body = save_review(submitted["manager"], submitted["id"],
                               {"answers": {"q_mgr_ready": {"value": "no", "comment": "Not yet"}, "q_mgr_why": MANAGER_SECRET}})
    assert status == 200, body
    assert body["message"] == "" and body["data"]["savedAt"] == "2026-12-08T11:00:00+05:30"
    data = view(submitted["manager"], submitted["id"])
    assert data["managerAnswers"]["answers"] == {"q_mgr_ready": {"value": "no", "comment": "Not yet"},
                                                 "q_mgr_why": MANAGER_SECRET}
    # Null clears one; the others are kept.
    assert save_review(submitted["manager"], submitted["id"], {"answers": {"q_mgr_why": None}})[0] == 200
    assert view(submitted["manager"], submitted["id"])["managerAnswers"]["answers"] == {
        "q_mgr_ready": {"value": "no", "comment": "Not yet"}}
    # The employee's answers are untouched.
    assert data["answers"] == EMPLOYEE_ANSWERS


def test_a_manager_answer_of_the_wrong_shape_or_for_another_question_is_refused(app, world, submitted):
    status, body = save_review(submitted["manager"], submitted["id"], {"answers": {
        "q_mgr_ready": {"value": "maybe"}, "q_rate": {"value": 3}, "q_off_seen": "Seen", "q_unknown": "x"}})
    assert status == 422, body
    errors = body["data"]["errors"]
    assert set(errors) == {"answers.q_mgr_ready", "answers.q_rate", "answers.q_off_seen", "answers.q_unknown"}
    assert errors["answers.q_rate"] == ["This is not a question for the manager on this form."]
    assert view(submitted["manager"], submitted["id"])["managerAnswers"]["answers"] == {}


def test_a_mandatory_manager_question_left_empty_is_a_finalise_check(app, world, submitted):
    manager = submitted["manager"]
    assert save_review(manager, submitted["id"], COMPLETE)[0] == 200
    checks = view(manager, submitted["id"])["finaliseChecks"]
    assert checks == [{"code": "manager_questions", "keys": ["q_mgr_ready"],
                       "message": "Answer the mandatory manager question “Ready for audit work?”."}]
    status, body = manager.post(url(submitted["id"], "/finalise"), {})
    assert status == 422 and [check["code"] for check in body["data"]["checks"]] == ["manager_questions"]
    # "No" shows the conditional follow-up, which is mandatory too.
    assert save_review(manager, submitted["id"], {"answers": {"q_mgr_ready": {"value": "no"}}})[0] == 200
    [check] = view(manager, submitted["id"])["finaliseChecks"]
    assert check["keys"] == ["q_mgr_why"] and check["message"] == "Answer the mandatory manager question “What is missing”."
    # "Yes" hides it, so nothing is left; the optional question never counts.
    assert save_review(manager, submitted["id"], {"answers": {"q_mgr_ready": {"value": "yes"}}})[0] == 200
    assert view(manager, submitted["id"])["finaliseChecks"] == []
    status, body = manager.post(url(submitted["id"], "/finalise"), {})
    assert status == 200, body


def test_manager_answers_change_neither_rating_items_nor_the_suggested_score(app, world, submitted):
    manager = submitted["manager"]
    assert save_review(manager, submitted["id"], {**COMPLETE, "answers": {"q_mgr_ready": {"value": "yes"}}})[0] == 200
    data = view(manager, submitted["id"])
    # Two rated items, 4 and 3, each at weight 1.
    assert data["review"]["suggestedScore"] == 3.5
    status, body = save_review(manager, submitted["id"], {"ratings": {"q_mgr_ready": 5, "q_off_grade": 5}})
    assert status == 422 and set(body["data"]["errors"]) == {"ratings.q_mgr_ready", "ratings.q_off_grade"}


@pytest.mark.parametrize("stored", ["changes_requested", "finalised", "acknowledged"])
def test_manager_answers_lock_with_the_review(app, world, submitted, stored):
    assignment = db.session.get(AppraisalAssignment, submitted["id"])
    assignment.status = stored
    db.session.commit()
    status, body = save_review(submitted["manager"], submitted["id"], {"answers": {"q_mgr_ready": {"value": "yes"}}})
    assert status == 409, body


def test_a_lead_review_cannot_carry_manager_answers(app, world):
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    db.session.commit()
    assignment_id = lead_review_form(app, world)
    status, body = save_review(login(app, world, "lead"), assignment_id, {"answers": {"q_mgr_extra": "From the lead"}})
    assert status == 422 and body["data"]["errors"] == {"answers": ["A lead review has no answers to manager questions."]}


# ---- who sees them ---------------------------------------------------------------------------

def test_admins_with_any_grant_and_the_super_admin_read_them_but_cannot_save(app, world, submitted):
    assert save_review(submitted["manager"], submitted["id"], {"answers": {"q_mgr_why": MANAGER_SECRET}})[0] == 200
    grant(world, "read")
    admin = login(app, world, "admin")
    for client in (admin, super_admin(app, world)):
        data = view(client, submitted["id"])
        assert data["managerAnswers"]["answers"] == {"q_mgr_why": MANAGER_SECRET} and data["canReview"] is False
        assert save_review(client, submitted["id"], {"answers": {"q_mgr_why": "Changed"}})[0] == 403
    assert view(submitted["manager"], submitted["id"])["managerAnswers"]["answers"] == {"q_mgr_why": MANAGER_SECRET}


def test_a_lead_never_sees_the_manager_answers(app, world):
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    db.session.commit()
    manager = login(app, world, "manager")
    assignment_id = lead_review_form(app, world)
    assert save_review(manager, assignment_id, {"answers": {"q_mgr_why": MANAGER_SECRET}})[0] == 200
    data = view(login(app, world, "lead"), assignment_id)
    assert data["status"] == "with_lead"
    assert "managerAnswers" not in data and data["answers"] == {"q_rate": {"value": 4}}
    assert MANAGER_SECRET not in json.dumps(data)


def test_the_employee_sees_them_only_once_finalised(app, world, submitted, clock):
    manager = submitted["manager"]
    assert save_review(manager, submitted["id"], {**COMPLETE, "answers": {"q_mgr_ready": {"value": "no"},
                                                                         "q_mgr_why": MANAGER_SECRET}})[0] == 200
    before = view(submitted["employee"], submitted["id"])
    assert "managerAnswers" not in before and MANAGER_SECRET not in json.dumps(before)
    assert manager.post(url(submitted["id"], "/finalise"), {})[0] == 200
    after = view(submitted["employee"], submitted["id"])
    assert after["managerAnswers"]["answers"] == {"q_mgr_ready": {"value": "no"}, "q_mgr_why": MANAGER_SECRET}
    assert keys_of(after["managerAnswers"]["questions"]) == ["q_mgr_ready", "q_mgr_why", "q_mgr_extra"]
    # Their own answers are still only theirs.
    assert after["answers"] == EMPLOYEE_ANSWERS


# ---- offshore questions on the public review page ---------------------------------------------

REVIEW = {"rating": 4, "strengths": "Careful, well-reasoned audits", "improvements": None, "recommendation": None}
OFFSHORE_ANSWERS = {"q_off_seen": "Two audits shadowed", "q_off_grade": {"value": 4}}


@pytest.fixture
def shared(submitted):
    """coder_a's appraisal shared with one reviewer, with only the second section ticked."""
    status, body = share(submitted["manager"], submitted["id"], ["s_growth"])
    assert status == 201, body
    token = token_of(body["data"]["link"])
    _, _, code = open_link(submitted["app"], token)
    status, body = call(submitted["app"], "verify", {"token": token, "code": code})
    assert status == 200, body
    return {**submitted, "token": token, "secret": body["data"]["secret"]}


def reviewer(shared, name, **body):
    return call(shared["app"], name, {"token": shared["token"], "secret": shared["secret"], **body})


def test_the_reviewer_reads_offshore_questions_from_every_section_and_nothing_else_new(app, shared):
    status, body = reviewer(shared, "view")
    assert status == 200, body
    data = body["data"]
    # The shared section shows the employee's question only; the reviewer's own questions come from both sections.
    assert [keys_of(section["questions"]) for section in data["sections"]] == [["q_next"]]
    assert set(data) == REVIEWER_VIEW_KEYS
    assert keys_of(data["reviewerQuestions"]) == ["q_off_seen", "q_off_grade", "q_off_more"]
    assert all(set(question) == REVIEWER_QUESTION_KEYS for question in data["reviewerQuestions"])
    assert data["reviewerQuestions"][0]["section"] == shared["first"]
    text = json.dumps(data)
    for private in ("Ready for audit work?", "Quality of work", "Your quarter"):
        assert private not in text, private


def test_mandatory_offshore_questions_must_be_answered_to_submit(app, shared):
    status, body = reviewer(shared, "submit", **REVIEW, answers={"q_off_seen": "  "})
    assert status == 422, body
    assert body["data"]["errors"] == {"answers.q_off_seen": ["This question is mandatory."],
                                      "answers.q_off_grade": ["This question is mandatory."]}
    status, body = reviewer(shared, "submit", **REVIEW, answers={**OFFSHORE_ANSWERS, "q_mgr_ready": {"value": "yes"},
                                                                 "q_off_more": 12})
    assert status == 422, body
    assert set(body["data"]["errors"]) == {"answers.q_mgr_ready", "answers.q_off_more"}
    # Nothing was stored, and the link still works.
    assert AppraisalOffshoreAnswer.query.count() == 0
    status, body = reviewer(shared, "submit", **REVIEW, answers=OFFSHORE_ANSWERS)
    assert status == 200, body


def test_the_reviewer_answers_are_stored_with_the_share_and_shown_with_their_review(app, shared):
    assert reviewer(shared, "submit", **REVIEW, answers={**OFFSHORE_ANSWERS, "q_off_more": "More shadowing"})[0] == 200
    status, body = shared["manager"].get(url(shared["id"], "/offshore-shares"))
    [item] = body["data"]["items"]
    stored = {row.question.key: row.value for row in AppraisalOffshoreAnswer.query.filter_by(share_id=item["id"])}
    assert stored == {**OFFSHORE_ANSWERS, "q_off_more": "More shadowing"}
    answers = item["review"]["answers"]
    assert [(entry["question"]["key"], entry["value"]) for entry in answers] == [
        ("q_off_seen", "Two audits shadowed"), ("q_off_grade", {"value": 4}), ("q_off_more", "More shadowing")]
    assert answers[0]["question"]["label"] == "What did you observe first-hand"
    # The reviewer's rating question is not a rating item of the manager's review.
    unrated = next(check for check in view(shared["manager"], shared["id"])["finaliseChecks"] if check["code"] == "unrated")
    assert unrated["keys"] == ["q_rate", "q_next"]


# ---- a file question is only ever the employee's -----------------------------------------------

@pytest.mark.parametrize("answered_by", ["manager", "offshore"])
def test_a_file_question_can_only_be_answered_by_the_employee(app, world, answered_by):
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = write_form(manager, form, [{"key": form["sections"][0]["key"], "title": "S", "questions": [
        q("q_file", "file", "Evidence", answered_by, settings={"kinds": ["pdf"], "maxFiles": 1})]}])
    assert status == 422, body
    assert body["data"]["errors"]["sections"]["0"]["questions"]["0"]["answeredBy"] == [
        "Only the employee can answer a file upload question."]


# ---- a form with no such questions behaves as before -------------------------------------------

def test_a_form_without_manager_or_offshore_questions_adds_nothing(app, world, clock):
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    employee_only = [question for question in QUARTER + GROWTH if question["answeredBy"] == "employee"]
    assert write_form(manager, form, [{"key": form["sections"][0]["key"], "title": "S", "questions": employee_only}])[0] == 200
    assert send(manager, form, [world["users"]["coder_a"]])[0] == 200
    assignment_id = AppraisalAssignment.query.filter_by(form_id=form["id"]).one().id
    employee = login(app, world, "coder_a")
    assert employee.patch(url(assignment_id, "/answers"), {"answers": EMPLOYEE_ANSWERS})[0] == 200
    assert employee.post(url(assignment_id, "/submit"), {})[0] == 200
    assert "managerAnswers" not in view(manager, assignment_id)
    assert save_review(manager, assignment_id, COMPLETE)[0] == 200
    assert view(manager, assignment_id)["finaliseChecks"] == []
    status, body = share(manager, assignment_id, [form["sections"][0]["key"]])
    token = token_of(body["data"]["link"])
    _, _, code = open_link(app, token)
    secret = call(app, "verify", {"token": token, "code": code})[1]["data"]["secret"]
    status, body = call(app, "view", {"token": token, "secret": secret})
    assert "reviewerQuestions" not in body["data"]
    assert call(app, "submit", {"token": token, "secret": secret, **REVIEW})[0] == 200
    [item] = manager.get(url(assignment_id, "/offshore-shares"))[1]["data"]["items"]
    assert set(item["review"]) == {"rating", "strengths", "improvements", "recommendation"}
    assert manager.post(url(assignment_id, "/finalise"), {})[0] == 200
    assert "managerAnswers" not in view(employee, assignment_id)
