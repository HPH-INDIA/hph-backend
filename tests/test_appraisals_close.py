"""Appraisals: closing a sent form. The form becomes Closed, every assignment that is not finalised is locked
(it keeps its stored status and is flagged closed), and only a manager of the project may close it."""
import datetime as dt

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.extensions import db
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
QUESTIONS = [{"key": "q_rate", "type": "rating", "label": "Quality of work", "helpText": None, "mandatory": True,
              "answeredBy": "employee", "weight": 1, "settings": {"scale": 5}, "condition": None}]
REVIEW = {"ratings": {"q_rate": 4}, "summary": "A steady quarter.", "overallRating": 4,
          "feedback": [{"kind": "strength", "text": "Owns the audit backlog"}]}
CLOSED = "This form is closed, so this appraisal can no longer be changed."


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def close(client, form_id):
    return client.post(f"/api/appraisals/forms/{form_id}/close", {})


@pytest.fixture
def sent(app, world):  # noqa: F811
    """A sent form: coder_a finalised, coder_b submitted, qc not started."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"], users["qc"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    ids = {name: rows[users[name].id] for name in ("coder_a", "coder_b", "qc")}
    for name in ("coder_a", "coder_b"):
        employee = login(app, world, name)
        assert employee.patch(url(ids[name], "/answers"), {"answers": {"q_rate": {"value": 4}}})[0] == 200
        assert employee.post(url(ids[name], "/submit"), {})[0] == 200
    assert manager.patch(url(ids["coder_a"], "/review"), REVIEW)[0] == 200
    status, body = manager.post(url(ids["coder_a"], "/finalise"), {})
    assert status == 200, body
    return {"form": form, "ids": ids, "manager": manager}


def view(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body
    return body["data"]


def summary(client, world, form_id):
    status, body = client.get(f"/api/appraisals/projects/{world['project'].id}/forms")
    assert status == 200, body
    return next(item for item in body["data"]["items"] if item["id"] == form_id)


# ---- closing -----------------------------------------------------------------------

def test_the_manager_closes_a_sent_form_and_the_list_shows_how_many_were_finalised(app, world, sent, clock):
    form_id = sent["form"]["id"]
    assert summary(sent["manager"], world, form_id)["canClose"] is True
    clock.now = SENT + dt.timedelta(days=20)
    status, body = close(sent["manager"], form_id)
    assert status == 200, body
    assert body["message"] == "Form closed. 1 of 3 appraisals finalised; the other 2 are locked."
    shown = summary(sent["manager"], world, form_id)
    assert shown["status"] == "closed" and shown["canClose"] is False
    assert shown["closedAt"] == "2026-12-28T10:00:00+05:30"
    assert shown["progress"] == {"submitted": 2, "finalised": 1, "total": 3}


def test_closing_records_an_event_with_the_counts(app, world, sent):
    form_id = sent["form"]["id"]
    assert close(sent["manager"], form_id)[0] == 200
    event = AppraisalEvent.query.filter_by(form_id=form_id, action="form_closed").one()
    assert event.actor_id == world["users"]["manager"].id
    assert event.details == {"finalised": 1, "locked": 2, "total": 3}


def test_a_form_is_closed_once_and_only_after_it_is_sent(app, world, sent):
    assert close(sent["manager"], sent["form"]["id"])[0] == 200
    status, body = close(sent["manager"], sent["form"]["id"])
    assert (status, body["message"]) == (409, "This form is already closed.")
    draft = create_form(sent["manager"], world["project"])
    assert summary(sent["manager"], world, draft["id"])["canClose"] is False
    status, body = close(sent["manager"], draft["id"])
    assert (status, body["message"]) == (409, "Only a sent form can be closed.")


@pytest.mark.parametrize("name, level", [("admin", "create"), ("lead", None), ("other_manager", None), ("coder_a", None)])
def test_only_a_manager_of_the_project_can_close_it_whatever_an_admins_grant(app, world, sent, name, level):
    if level:
        db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"][name].id, level=level))
        db.session.commit()
    client = login(app, world, name)
    assert close(client, sent["form"]["id"])[0] == 403
    assert db.session.get(AppraisalAssignment, sent["ids"]["qc"]).form.status == "sent"
    if level:
        assert summary(client, world, sent["form"]["id"])["canClose"] is False


# ---- the locks ---------------------------------------------------------------------

def test_the_employee_cannot_save_or_submit_once_the_form_is_closed(app, world, sent):
    assert close(sent["manager"], sent["form"]["id"])[0] == 200
    employee = login(app, world, "qc")
    qc = sent["ids"]["qc"]
    status, body = employee.patch(url(qc, "/answers"), {"answers": {"q_rate": {"value": 3}}})
    assert (status, body["message"]) == (409, CLOSED)
    status, body = employee.post(url(qc, "/submit"), {})
    assert (status, body["message"]) == (409, CLOSED)
    data = view(employee, qc)
    assert (data["status"], data["closed"], data["canEdit"], data["openQuestions"]) == ("not_started", True, False, [])


def test_the_manager_cannot_review_or_finalise_once_the_form_is_closed(app, world, sent):
    assert close(sent["manager"], sent["form"]["id"])[0] == 200
    coder_b = sent["ids"]["coder_b"]
    status, body = sent["manager"].patch(url(coder_b, "/review"), REVIEW)
    assert (status, body["message"]) == (409, CLOSED)
    status, body = sent["manager"].post(url(coder_b, "/finalise"), {})
    assert (status, body["message"]) == (409, CLOSED)
    data = view(sent["manager"], coder_b)
    assert (data["status"], data["closed"], data["canReview"]) == ("submitted", True, False)


def test_reminders_extensions_and_sending_are_refused_on_a_closed_form(app, world, sent):
    form_id = sent["form"]["id"]
    assert close(sent["manager"], form_id)[0] == 200
    manager = sent["manager"]
    assert manager.post(f"/api/appraisals/forms/{form_id}/reminders", {})[0] == 409
    status, _ = manager.post(f"/api/appraisals/forms/{form_id}/deadline-extensions", {
        "everyone": True, "deadline": "2027-01-10T18:00:00", "reason": "More time"})
    assert status == 409
    assert send(manager, sent["form"], [world["users"]["coder_late"]])[0] == 409


def test_responses_keep_their_status_and_are_flagged_closed_with_no_actions(app, world, sent):
    form_id = sent["form"]["id"]
    assert close(sent["manager"], form_id)[0] == 200
    status, body = sent["manager"].get(f"/api/appraisals/forms/{form_id}/assignments")
    assert status == 200, body
    rows = {row["id"]: row for row in body["data"]["items"]}
    ids = sent["ids"]
    assert [rows[ids[name]]["status"] for name in ("coder_a", "coder_b", "qc")] == ["finalised", "submitted", "not_started"]
    assert all(row["closed"] and not row["canReview"] and not row["canRemind"] for row in rows.values())
    assert body["data"]["canManageDeadlines"] is False


def test_the_employees_list_flags_a_closed_appraisal(app, world, sent):
    employee = login(app, world, "qc")
    status, body = employee.get("/api/appraisals/my/assignments")
    assert status == 200 and body["data"]["items"][0]["closed"] is False
    assert close(sent["manager"], sent["form"]["id"])[0] == 200
    status, body = employee.get("/api/appraisals/my/assignments")
    item = body["data"]["items"][0]
    assert (item["status"], item["closed"]) == ("not_started", True)


def test_a_finalised_appraisal_still_shows_its_result_to_the_employee_after_closing(app, world, sent):
    assert close(sent["manager"], sent["form"]["id"])[0] == 200
    data = view(login(app, world, "coder_a"), sent["ids"]["coder_a"])
    assert (data["status"], data["closed"]) == ("finalised", True)
    assert data["review"]["overallRating"] == 4
