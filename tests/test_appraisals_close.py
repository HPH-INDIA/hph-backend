"""Appraisals: closing a sent form. The form becomes Closed, every assignment that is not finalised is locked
(it keeps its stored status and is flagged closed), and only a manager of the project may close it."""
import datetime as dt

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.offshore.models import AppraisalOffshoreShare
from app.extensions import db
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_offshore_review import REVIEW as OFFSHORE_REVIEW, call, open_link, verify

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


# ---- every other write on a closed form ------------------------------------------------------------------

REVIEWER = {"name": "Priya Menon", "email": "priya.menon@example.com"}


@pytest.fixture
def cycle(app, world, sent):  # noqa: F811
    """A second sent form with lead review on, part-way through every step: coder_a with the lead (it reports to
    them), coder_b submitted and shared with two reviewers (one link live, one review submitted), qc with changes
    requested, coder_late finalised. A Write admin is on the project."""
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=users["admin"].id, level="write"))
    db.session.commit()
    manager = sent["manager"]
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Lead-reviewed quarter", "description": None, "leadReview": True,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    names = ("coder_a", "coder_b", "qc", "coder_late")
    status, body = send(manager, form, [users[name] for name in names])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    ids = {name: rows[users[name].id] for name in names}
    for name in names:
        employee = login(app, world, name)
        assert employee.patch(url(ids[name], "/answers"), {"answers": {"q_rate": {"value": 4}}})[0] == 200
        assert employee.post(url(ids[name], "/submit"), {})[0] == 200
    status, body = manager.post(url(ids["qc"], "/changes"), {
        "questions": ["q_rate"], "message": "Say more about your quality.", "dueDate": "2026-12-12"})
    assert status == 200, body
    assert manager.patch(url(ids["coder_late"], "/review"), REVIEW)[0] == 200
    assert manager.post(url(ids["coder_late"], "/finalise"), {})[0] == 200
    shares = {}
    for key, reviewer in (("live", REVIEWER), ("done", {"name": "Arun Iyer", "email": "arun.iyer@example.com"})):
        status, body = manager.post(url(ids["coder_b"], "/offshore-shares"), {
            **reviewer, "sections": [form["sections"][0]["key"]], "expiresInDays": 7})
        assert status == 201, body
        shares[key] = {"id": body["data"]["share"]["id"], "token": body["data"]["link"].rsplit("/review/", 1)[1]}
    done = db.session.get(AppraisalOffshoreShare, shares["done"]["id"])
    done.submitted_at, done.rating, done.strengths = SENT, 4, "Careful audits"
    db.session.commit()
    statuses = {name: db.session.get(AppraisalAssignment, ids[name]).status for name in names}
    assert statuses == {"coder_a": "with_lead", "coder_b": "submitted", "qc": "changes_requested", "coder_late": "finalised"}
    return {"form": form, "ids": ids, "manager": manager, "shares": shares}


def close_cycle(cycle):
    status, body = close(cycle["manager"], cycle["form"]["id"])
    assert status == 200, body


def test_changes_cannot_be_requested_or_resubmitted_once_the_form_is_closed(app, world, cycle):
    close_cycle(cycle)
    status, body = cycle["manager"].post(url(cycle["ids"]["coder_b"], "/changes"), {
        "questions": ["q_rate"], "message": "Say more.", "dueDate": "2026-12-12"})
    assert (status, body["message"]) == (409, "This form is closed, so changes can't be requested.")
    employee = login(app, world, "qc")
    status, body = employee.patch(url(cycle["ids"]["qc"], "/answers"), {"answers": {"q_rate": {"value": 5}}})
    assert (status, body["message"]) == (409, CLOSED)
    status, body = employee.post(url(cycle["ids"]["qc"], "/submit"), {})
    assert (status, body["message"]) == (409, CLOSED)
    assert db.session.get(AppraisalAssignment, cycle["ids"]["qc"]).status == "changes_requested"


def test_the_lead_cannot_save_or_send_their_review_once_the_form_is_closed(app, world, cycle):
    close_cycle(cycle)
    lead = login(app, world, "lead")
    status, body = lead.patch(url(cycle["ids"]["coder_a"], "/review"), {"ratings": {"q_rate": 4}})
    assert (status, body["message"]) == (409, CLOSED)
    status, body = lead.post(url(cycle["ids"]["coder_a"], "/lead-review/send"), {})
    assert (status, body["message"]) == (409, CLOSED)
    assert db.session.get(AppraisalAssignment, cycle["ids"]["coder_a"]).status == "with_lead"


def test_the_manager_cannot_skip_the_lead_review_once_the_form_is_closed(app, world, cycle):
    close_cycle(cycle)
    status, body = cycle["manager"].post(url(cycle["ids"]["coder_a"], "/lead-review/skip"), {"reason": "Lead on leave"})
    assert (status, body["message"]) == (409, CLOSED)
    assert db.session.get(AppraisalAssignment, cycle["ids"]["coder_a"]).status == "with_lead"


def test_an_admin_cannot_add_a_comment_once_the_form_is_closed(app, world, cycle):
    close_cycle(cycle)
    status, body = login(app, world, "admin").post(url(cycle["ids"]["coder_b"], "/admin-comments"), {"text": "Checked."})
    assert (status, body["message"]) == (409, CLOSED)


def test_no_offshore_link_can_be_shared_or_resent_once_the_form_is_closed(app, world, cycle):
    close_cycle(cycle)
    status, body = cycle["manager"].post(url(cycle["ids"]["coder_b"], "/offshore-shares"), {
        **REVIEWER, "sections": [cycle["form"]["sections"][0]["key"]], "expiresInDays": 7})
    assert (status, body["message"]) == (409, CLOSED)
    status, body = cycle["manager"].post(f"/api/appraisals/offshore-shares/{cycle['shares']['live']['id']}/resend", {})
    assert (status, body["message"]) == (409, CLOSED)


def test_closing_revokes_every_unsubmitted_share_as_closed_by_the_system(app, world, cycle):
    close_cycle(cycle)
    db.session.expire_all()
    live = db.session.get(AppraisalOffshoreShare, cycle["shares"]["live"]["id"])
    done = db.session.get(AppraisalOffshoreShare, cycle["shares"]["done"]["id"])
    assert live.revoked_at is not None and live.revoked_reason == "form_closed"
    assert done.revoked_at is None and done.submitted_at is not None
    (event,) = AppraisalEvent.query.filter_by(assignment_id=cycle["ids"]["coder_b"], action="offshore_revoked").all()
    assert (event.actor_id, event.actor_kind) == (None, "system")
    assert event.details == {"shareId": live.id, "reviewerName": REVIEWER["name"], "reviewerEmail": REVIEWER["email"],
                             "reason": "form_closed"}
    status, body = cycle["manager"].get(url(cycle["ids"]["coder_b"], "/offshore-shares"))
    assert status == 200, body
    assert {item["id"]: item["status"] for item in body["data"]["items"]} == {live.id: "revoked", done.id: "submitted"}


def test_the_reviewer_cannot_submit_on_a_closed_form_because_the_link_was_revoked(app, world, cycle):
    token = cycle["shares"]["live"]["token"]
    _, _, code = open_link(app, token)
    status, body = verify(app, token, code)
    assert status == 200, body
    secret = body["data"]["secret"]
    close_cycle(cycle)
    status, body = call(app, "submit", {"token": token, "secret": secret, **OFFSHORE_REVIEW})
    assert (status, body["data"]) == (409, {"state": "revoked"})
    db.session.expire_all()
    assert db.session.get(AppraisalOffshoreShare, cycle["shares"]["live"]["id"]).submitted_at is None


def test_a_finalised_appraisal_can_still_be_acknowledged_after_closing(app, world, cycle):
    close_cycle(cycle)
    employee = login(app, world, "coder_late")
    assert view(employee, cycle["ids"]["coder_late"])["canAcknowledge"] is True
    status, body = employee.post(url(cycle["ids"]["coder_late"], "/acknowledge"), {"comment": "Thanks."})
    assert status == 200, body
    assert db.session.get(AppraisalAssignment, cycle["ids"]["coder_late"]).status == "acknowledged"


def test_the_history_shows_the_close_and_the_links_it_revoked(app, world, cycle):
    close_cycle(cycle)
    status, body = cycle["manager"].get(url(cycle["ids"]["coder_b"], "/history"))
    assert status == 200, body
    newest = body["data"]["items"][:2]
    assert {item["action"] for item in newest} == {"form_closed", "offshore_revoked"}
    closed = next(item for item in newest if item["action"] == "form_closed")
    assert closed["details"] == {"finalised": 1, "locked": 3, "total": 4}
    revoked = next(item for item in newest if item["action"] == "offshore_revoked")
    assert revoked["actor"]["kind"] == "system" and revoked["details"]["reason"] == "form_closed"


def test_a_closed_form_offers_none_of_the_refused_actions(app, world, cycle):
    close_cycle(cycle)
    with_lead = view(cycle["manager"], cycle["ids"]["coder_a"])
    assert (with_lead["canSkipLead"], with_lead["canRequestChanges"], with_lead["canReview"]) == (False, False, False)
    status, body = cycle["manager"].get(url(cycle["ids"]["coder_b"], "/offshore-shares"))
    assert status == 200, body
    assert body["data"]["canShare"] is False
    assert not any(item["canResend"] or item["canRevoke"] for item in body["data"]["items"])
    assert view(login(app, world, "admin"), cycle["ids"]["coder_b"])["adminComments"]["canComment"] is False
