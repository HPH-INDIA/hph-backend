"""Appraisals: the manager asks for changes on picked questions, the employee updates only those and resubmits,
and the manager sees what changed. At most two rounds; earlier answers are never overwritten."""
import base64
import datetime as dt
import json

import pytest

from app.appraisals.answers.models import AppraisalAnswer
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.files.models import AppraisalFile
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.extensions import db
from app.storage_imports import storage
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
NEXT_DAY = SENT + dt.timedelta(days=1)
PDF = b"%PDF-1.7\n" + b"synthetic evidence\n" * 20


def q(key, type_, label, settings=None, mandatory=True):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": mandatory, "answeredBy": "employee",
            "weight": 1, "settings": settings or {}, "condition": None}


QUESTIONS = [
    q("q_best", "long", "Your best work"),
    q("q_rate", "rating", "Quality of work", {"scale": 5}),
    q("q_plan", "short", "Next quarter's plan"),
    q("q_extra", "short", "Anything else", mandatory=False),
    q("q_file", "file", "Certificates", {"kinds": ["pdf"], "maxFiles": 2}, mandatory=False),
]
ANSWERS = {"q_best": "Cleared the audit backlog.", "q_rate": {"value": 4}, "q_plan": "Shadow QA.", "q_extra": "Thanks."}
RATINGS = {"q_best": 4, "q_rate": 4, "q_plan": 3, "q_extra": 3}


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


@pytest.fixture(autouse=True)
def stored(monkeypatch):
    objects = {}
    monkeypatch.setattr(storage, "upload", lambda path, data: objects.__setitem__(path, bytes(data)))
    monkeypatch.setattr(storage, "download", lambda path: objects[path])
    monkeypatch.setattr(storage, "delete", lambda path: objects.pop(path, None))
    return objects


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


@pytest.fixture
def submitted(app, world):  # noqa: F811
    """coder_a has submitted version 1; coder_b has not started."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    employee = login(app, world, "coder_a")
    assert employee.patch(url(rows[users["coder_a"].id], "/answers"), {"answers": ANSWERS})[0] == 200
    assert employee.post(url(rows[users["coder_a"].id], "/submit"), {})[0] == 200
    return {"id": rows[users["coder_a"].id], "pending": rows[users["coder_b"].id], "manager": manager, "employee": employee,
            "form": form}


def request_changes(client, assignment_id, questions=("q_best",), message="Add numbers to your best work.",
                    due="2026-12-12"):
    return client.post(url(assignment_id, "/changes"), {"questions": list(questions), "message": message, "dueDate": due})


def view(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body
    return body["data"]


def save(client, assignment_id, answers):
    return client.patch(url(assignment_id, "/answers"), {"answers": answers})


def resubmit(client, assignment_id):
    return client.post(url(assignment_id, "/submit"), {})


def assignment(assignment_id):
    row = db.session.get(AppraisalAssignment, assignment_id)
    db.session.refresh(row)
    return row


def events(assignment_id, action):
    return AppraisalEvent.query.filter_by(assignment_id=assignment_id, action=action).order_by(AppraisalEvent.id).all()


def one_round(submitted, questions=("q_best",), answers=None):
    """Request changes on `questions`, save `answers` and resubmit."""
    assert request_changes(submitted["manager"], submitted["id"], questions)[0] == 200
    status, body = save(submitted["employee"], submitted["id"], answers or {"q_best": "Cleared 312 charts; rework down to 4%."})
    assert status == 200, body
    status, body = resubmit(submitted["employee"], submitted["id"])
    assert status == 200, body


# ---- requesting changes ------------------------------------------------------------------

def test_requesting_changes_reopens_the_assignment_moves_its_deadline_and_raises_its_version(app, world, submitted, clock):
    clock.now = NEXT_DAY
    status, body = request_changes(submitted["manager"], submitted["id"], ["q_best", "q_plan"])
    assert status == 200, body
    assert body["message"] == f"Asn {world['users']['coder_a'].last_name} has been asked to update 2 questions."
    row = assignment(submitted["id"])
    assert row.status == "changes_requested"
    assert row.deadline == dt.datetime(2026, 12, 12, 23, 59, tzinfo=INDIA)
    assert (row.answer_version, row.change_round) == (2, 1)
    data = body["data"]
    assert data["status"] == "changes_requested"
    assert data["changeRequest"] == {
        "round": 1, "questions": ["q_best", "q_plan"], "message": "Add numbers to your best work.",
        "dueAt": "2026-12-12T23:59:00+05:30", "requestedAt": "2026-12-09T10:00:00+05:30",
        "requestedBy": f"Asn {world['users']['manager'].last_name}", "resolvedAt": None}
    assert data["changeRounds"] == {"used": 1, "limit": 2}
    assert data["canRequestChanges"] is False
    # The manager still reads the submitted version while the employee works on the next.
    assert data["answers"] == ANSWERS


def test_requesting_changes_records_an_event_with_the_number_of_questions_and_the_due_date(app, world, submitted):
    request_changes(submitted["manager"], submitted["id"], ["q_best", "q_plan"])
    [event] = events(submitted["id"], "changes_requested")
    assert event.actor_id == world["users"]["manager"].id
    assert event.details == {"round": 1, "questions": 2, "questionKeys": ["q_best", "q_plan"],
                             "dueAt": "2026-12-12T23:59:00+05:30", "version": 2}


@pytest.mark.parametrize("payload, field", [
    ({"questions": [], "message": "Fix it", "dueDate": "2026-12-12"}, "questions"),
    ({"questions": ["q_best"], "message": "   ", "dueDate": "2026-12-12"}, "message"),
    ({"questions": ["q_unknown"], "message": "Fix it", "dueDate": "2026-12-12"}, "questions"),
    ({"questions": ["q_best"], "message": "Fix it", "dueDate": "2026-12-07"}, "dueDate"),
])
def test_a_request_needs_a_question_of_the_form_a_message_and_a_due_date_not_in_the_past(app, world, submitted, payload, field):
    status, body = submitted["manager"].post(url(submitted["id"], "/changes"), payload)
    assert status == 422, body
    assert field in json.dumps(body)
    assert assignment(submitted["id"]).status == "submitted"
    assert events(submitted["id"], "changes_requested") == []


def test_a_due_date_of_today_is_accepted_and_closes_at_the_end_of_the_day(app, world, submitted):
    assert request_changes(submitted["manager"], submitted["id"], due="2026-12-08")[0] == 200
    assert assignment(submitted["id"]).deadline == dt.datetime(2026, 12, 8, 23, 59, tzinfo=INDIA)


@pytest.mark.parametrize("name", ["coder_a", "admin", "other_manager", "lead"])
def test_only_a_manager_of_the_project_may_request_changes(app, world, submitted, name):
    status, body = request_changes(login(app, world, name), submitted["id"])
    assert status == 403, body
    assert assignment(submitted["id"]).status == "submitted"


@pytest.mark.parametrize("status_", ["not_started", "in_progress", "with_lead", "changes_requested", "finalised"])
def test_changes_can_be_requested_only_while_the_response_waits_for_the_manager(app, world, submitted, status_):
    row = assignment(submitted["id"])
    row.status = status_
    db.session.commit()
    status, body = request_changes(submitted["manager"], submitted["id"])
    assert status == 409, body


def test_changes_cannot_be_requested_on_a_closed_form(app, world, submitted):
    db.session.get(AppraisalForm, submitted["form"]["id"]).status = "closed"
    db.session.commit()
    status, body = request_changes(submitted["manager"], submitted["id"])
    assert status == 409, body
    assert body["message"] == "This form is closed, so changes can't be requested."
    assert view(submitted["manager"], submitted["id"])["canRequestChanges"] is False


# ---- the employee's side -------------------------------------------------------------------

def test_the_employee_sees_the_note_and_only_the_reopened_questions_are_open(app, world, submitted, clock):
    clock.now = NEXT_DAY
    request_changes(submitted["manager"], submitted["id"], ["q_best", "q_extra"])
    data = view(submitted["employee"], submitted["id"])
    assert data["status"] == "changes_requested"
    assert data["canEdit"] is True
    assert data["openQuestions"] == ["q_best", "q_extra"]
    assert data["answerVersion"] == 2
    assert data["changeRequest"]["message"] == "Add numbers to your best work."
    assert data["changeRequest"]["dueAt"] == "2026-12-12T23:59:00+05:30"
    assert data["answers"] == ANSWERS, "the answers in force carry over to the new version"
    assert data["deadline"] == "2026-12-12T23:59:00+05:30" and data["daysLeft"] == 3
    [mine] = view_list(submitted["employee"])
    assert mine["status"] == "changes_requested"


def view_list(client):
    status, body = client.get("/api/appraisals/my/assignments")
    assert status == 200, body
    return body["data"]["items"]


def test_only_reopened_questions_can_be_saved_and_they_are_saved_at_the_new_version(app, world, submitted):
    request_changes(submitted["manager"], submitted["id"], ["q_best"])
    status, body = save(submitted["employee"], submitted["id"], {"q_plan": "Something else"})
    assert status == 422, body
    assert "q_plan" in body["data"]["errors"]
    status, body = save(submitted["employee"], submitted["id"], {"q_best": "Cleared 312 charts."})
    assert status == 200, body
    rows = {(row.question.key, row.version): row.value for row in AppraisalAnswer.query.filter_by(assignment_id=submitted["id"])}
    assert rows[("q_best", 1)] == ANSWERS["q_best"], "the submitted version is never overwritten"
    assert rows[("q_best", 2)] == "Cleared 312 charts."
    assert ("q_plan", 2) not in rows
    # The manager still sees version 1 until the employee resubmits.
    assert view(submitted["manager"], submitted["id"])["answers"]["q_best"] == ANSWERS["q_best"]


def test_a_cleared_reopened_answer_hides_the_earlier_one(app, world, submitted):
    request_changes(submitted["manager"], submitted["id"], ["q_extra"])
    assert save(submitted["employee"], submitted["id"], {"q_extra": None})[0] == 200
    assert "q_extra" not in view(submitted["employee"], submitted["id"])["answers"]
    assert resubmit(submitted["employee"], submitted["id"])[0] == 200
    assert "q_extra" not in view(submitted["manager"], submitted["id"])["answers"]


def test_resubmitting_checks_only_the_reopened_mandatory_questions(app, world, submitted):
    # A mandatory question that was not reopened is left as it was; clearing a reopened one blocks the resubmission.
    request_changes(submitted["manager"], submitted["id"], ["q_best", "q_extra"])
    save(submitted["employee"], submitted["id"], {"q_best": None, "q_extra": None})
    status, body = resubmit(submitted["employee"], submitted["id"])
    assert status == 422, body
    assert list(body["data"]["errors"]) == ["q_best"]
    assert body["message"] == "Answer 1 mandatory question to submit."


def test_resubmitting_returns_the_response_to_the_manager_with_the_next_version(app, world, submitted, clock):
    request_changes(submitted["manager"], submitted["id"], ["q_best"])
    clock.now = NEXT_DAY
    save(submitted["employee"], submitted["id"], {"q_best": "Cleared 312 charts."})
    status, body = resubmit(submitted["employee"], submitted["id"])
    assert status == 200, body
    assert body["data"]["status"] == "submitted", "the employee sees every stage after submitting as Submitted"
    assert body["data"]["canEdit"] is False
    row = assignment(submitted["id"])
    assert row.status == "resubmitted"
    assert row.lead_id is None, "a resubmission goes to the manager, never back to the lead"
    assert row.latest_submitted_at == NEXT_DAY and row.first_submitted_at == SENT
    manager_view = view(submitted["manager"], submitted["id"])
    assert manager_view["answerVersion"] == 2
    assert manager_view["answers"] == {**ANSWERS, "q_best": "Cleared 312 charts."}
    assert manager_view["previousAnswers"] == ANSWERS
    assert manager_view["changeRequest"]["resolvedAt"] == "2026-12-09T10:00:00+05:30"
    assert manager_view["canReview"] is True and manager_view["canRequestChanges"] is True
    [event] = events(submitted["id"], "answers_resubmitted")
    assert event.details == {"version": 2, "round": 1, "status": "resubmitted"}
    # The employee cannot change it again until the manager asks.
    assert save(submitted["employee"], submitted["id"], {"q_best": "Again"})[0] == 409


def test_every_versions_value_can_still_be_read_after_later_ones(app, world, submitted):
    one_round(submitted, answers={"q_best": "Version 2 text"})
    one_round(submitted, answers={"q_best": "Version 3 text"})
    rows = {row.version: row.value for row in AppraisalAnswer.query.filter_by(assignment_id=submitted["id"])
            if row.question.key == "q_best"}
    assert rows == {1: ANSWERS["q_best"], 2: "Version 2 text", 3: "Version 3 text"}
    data = view(submitted["manager"], submitted["id"])
    assert data["answerVersion"] == 3
    assert data["answers"]["q_best"] == "Version 3 text"
    assert data["previousAnswers"]["q_best"] == "Version 2 text"


# ---- the manager's side while changes are pending ----------------------------------------------

def test_the_review_is_locked_while_changes_are_pending_and_kept_across_rounds(app, world, submitted):
    manager = submitted["manager"]
    status, body = manager.patch(url(submitted["id"], "/review"), {"ratings": RATINGS, "comments": {"q_best": "Good"}})
    assert status == 200, body
    request_changes(manager, submitted["id"])
    data = view(manager, submitted["id"])
    assert data["canReview"] is False
    assert manager.patch(url(submitted["id"], "/review"), {"ratings": {"q_best": 5}})[0] == 409
    assert manager.post(url(submitted["id"], "/finalise"), {})[0] == 409
    save(submitted["employee"], submitted["id"], {"q_best": "Updated"})
    resubmit(submitted["employee"], submitted["id"])
    review = view(manager, submitted["id"])["review"]
    assert review["ratings"] == RATINGS and review["comments"] == {"q_best": "Good"}


# ---- the round limit -------------------------------------------------------------------------

def test_after_two_rounds_request_changes_is_refused(app, world, submitted):
    one_round(submitted)
    one_round(submitted)
    data = view(submitted["manager"], submitted["id"])
    assert data["changeRounds"] == {"used": 2, "limit": 2}
    assert data["canRequestChanges"] is False
    assert data["requestChangesBlocked"] == "Changes have been requested twice, the most allowed. Finalise the appraisal instead."
    status, body = request_changes(submitted["manager"], submitted["id"])
    assert status == 409, body
    assert body["message"] == data["requestChangesBlocked"]
    assert assignment(submitted["id"]).change_round == 2


def test_the_blocked_reason_while_with_the_lead(app, world, submitted):
    row = assignment(submitted["id"])
    row.status = "with_lead"
    db.session.commit()
    data = view(submitted["manager"], submitted["id"])
    assert data["canRequestChanges"] is False
    assert data["requestChangesBlocked"] == "You can request changes once the lead sends their review."


# ---- the deadline ---------------------------------------------------------------------------

def test_a_change_request_past_its_due_time_locks_and_an_extension_reopens_it(app, world, submitted, clock):
    request_changes(submitted["manager"], submitted["id"], due="2026-12-10")
    clock.now = dt.datetime(2026, 12, 11, 0, 1, tzinfo=INDIA)
    status, body = save(submitted["employee"], submitted["id"], {"q_best": "Late"})
    assert status == 409, body
    assert body["message"] == "The deadline has passed, so this appraisal can no longer be changed."
    assert resubmit(submitted["employee"], submitted["id"])[0] == 409
    data = view(submitted["employee"], submitted["id"])
    assert data["overdue"] is True and data["canEdit"] is False and data["openQuestions"] == []

    status, body = submitted["manager"].post(f"/api/appraisals/forms/{submitted['form']['id']}/deadline-extensions", {
        "assignmentIds": [submitted["id"]], "deadline": "2026-12-14T18:00", "reason": "More time for the numbers"})
    assert status == 200, body
    assert save(submitted["employee"], submitted["id"], {"q_best": "On time now"})[0] == 200
    assert view(submitted["employee"], submitted["id"])["openQuestions"] == ["q_best"]
    assert resubmit(submitted["employee"], submitted["id"])[0] == 200
    assert assignment(submitted["id"]).status == "resubmitted"


# ---- files -----------------------------------------------------------------------------------

def test_a_file_in_a_submitted_version_survives_being_dropped_in_a_later_version(app, world, submitted, stored):
    # Round one: the employee attaches a file and resubmits it as version 2.
    request_changes(submitted["manager"], submitted["id"], ["q_file"])
    status, body = submitted["employee"].post(url(submitted["id"], "/files"), {
        "questionKey": "q_file", "name": "cert.pdf", "contentType": "application/pdf",
        "content": base64.b64encode(PDF).decode()})
    assert status == 201, body
    file_id = body["data"]["file"]["id"]
    assert resubmit(submitted["employee"], submitted["id"])[0] == 200
    # Round two: the employee drops it from version 3.
    request_changes(submitted["manager"], submitted["id"], ["q_file"])
    status, body = submitted["employee"].delete(f"/api/appraisals/files/{file_id}")
    assert status == 200, body
    assert body["data"]["answer"] == []
    row = db.session.get(AppraisalFile, file_id)
    assert row is not None and stored == {row.storage_path: PDF}
    [removed] = events(submitted["id"], "file_removed")
    assert removed.details["kept"] is True and removed.details["version"] == 3
    assert resubmit(submitted["employee"], submitted["id"])[0] == 200
    data = view(submitted["manager"], submitted["id"])
    assert "q_file" not in data["answers"]
    assert data["previousAnswers"]["q_file"][0]["id"] == file_id
    # The manager can still open the file version 2 referred to.
    assert submitted["manager"].get(f"/api/appraisals/files/{file_id}")[0] == 200
