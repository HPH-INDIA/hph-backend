"""Appraisals: sharing one submitted appraisal with an offshore reviewer (the sender's side) - creating a share with
its own emailed link, listing shares with their status, resending, revoking, and the revoke that finalising does."""
import datetime as dt
import hashlib
import json

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.offshore.models import AppraisalOffshoreShare
from app.extensions import db, mail
from app.mailing.models import EmailLog
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
QUESTIONS_A = [{"key": "q_best", "type": "long", "label": "Your best work this quarter", "mandatory": True,
                "answeredBy": "employee"}]
QUESTIONS_B = [{"key": "q_next", "type": "long", "label": "What you want to learn next", "mandatory": True,
                "answeredBy": "employee"}]
ANSWERS = {"q_best": "A private answer about the audit backlog", "q_next": "Risk adjustment coding"}
REVIEWER = {"name": "Priya Menon", "email": "priya.menon@example.com"}
COMPLETE_REVIEW = {
    "ratings": {"q_best": 4, "q_next": 4},
    "summary": "A steady quarter.",
    "feedback": [{"kind": "strength", "text": "Owns the audit backlog"}],
}


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


@pytest.fixture
def submitted(app, world):  # noqa: F811
    """A two-section form sent to coder_a (who has submitted) and coder_b (who has not started)."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    first = form["sections"][0]["key"]
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": first, "title": "Your quarter", "questions": QUESTIONS_A},
                     {"key": "s_growth", "title": "Growth", "questions": QUESTIONS_B}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    employee = login(app, world, "coder_a")
    assert employee.patch(url(rows[users["coder_a"].id], "/answers"), {"answers": ANSWERS})[0] == 200
    assert employee.post(url(rows[users["coder_a"].id], "/submit"), {})[0] == 200
    return {"id": rows[users["coder_a"].id], "pending": rows[users["coder_b"].id], "manager": manager,
            "employee": employee, "form": form, "sections": [first, "s_growth"]}


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def share(client, assignment_id, chosen, **body):
    return client.post(url(assignment_id, "/offshore-shares"),
                       {**REVIEWER, "sections": chosen, "expiresInDays": 7, **body})


def shares(client, assignment_id):
    return client.get(url(assignment_id, "/offshore-shares"))


def resend(client, share_id):
    return client.post(f"/api/appraisals/offshore-shares/{share_id}/resend", {})


def revoke(client, share_id):
    return client.post(f"/api/appraisals/offshore-shares/{share_id}/revoke", {})


def token_of(link):
    return link.rsplit("/review/", 1)[1]


def hashed(token):
    return hashlib.sha256(token.encode()).hexdigest()


def events(assignment_id, action):
    return AppraisalEvent.query.filter_by(assignment_id=assignment_id, action=action).order_by(AppraisalEvent.id).all()


def grant(world, level):
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"]["admin"].id, level=level))
    db.session.commit()


def set_status(assignment_id, status):
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    assignment.status = status
    db.session.commit()


def stored(share_id):
    db.session.expire_all()
    return db.session.get(AppraisalOffshoreShare, share_id)


# ---- creating a share ------------------------------------------------------------------

def test_the_manager_shares_a_submitted_appraisal_and_only_a_hash_of_the_token_is_stored(app, world, submitted):
    with mail.record_messages() as outbox:
        status, body = share(submitted["manager"], submitted["id"], submitted["sections"])
    assert status == 201, body
    assert body["message"] == "Link sent to Priya Menon."
    data = body["data"]
    link = data["link"]
    assert link.startswith("http://localhost:5173/review/")
    token = token_of(link)
    # 256 random bits, URL-safe.
    assert len(token) >= 43
    item = data["share"]
    assert item == {
        "id": item["id"], "name": "Priya Menon", "email": "priya.menon@example.com", "sections": submitted["sections"],
        "sentAt": "2026-12-08T10:00:00+05:30", "expiresAt": "2026-12-15T10:00:00+05:30", "status": "link_sent",
        "openedAt": None, "submittedAt": None, "revokedAt": None,
        "sharedBy": f"Asn {world['users']['manager'].last_name}", "canResend": True, "canRevoke": True, "review": None}
    row = stored(item["id"])
    assert row.token_hash == hashed(token)
    assert token not in json.dumps({column.name: str(getattr(row, column.name)) for column in row.__table__.columns})
    [message] = outbox
    assert message.recipients == ["priya.menon@example.com"]


def test_the_link_email_carries_the_link_and_no_appraisal_content(app, world, submitted):
    email = f"reviewer-{submitted['id']}@example.com"
    with mail.record_messages() as outbox:
        _, body = share(submitted["manager"], submitted["id"], submitted["sections"], email=email)
    [message] = outbox
    link = body["data"]["link"]
    for text in (message.body, message.html):
        assert link in text and "15 Dec 2026" in text
        for private in (ANSWERS["q_best"], "Your best work this quarter", "Coder quarterly review", "Your quarter",
                        world["users"]["coder_a"].last_name, world["users"]["coder_a"].emp_id):
            assert private not in text
    [logged] = EmailLog.query.filter_by(recipient=email).all()
    assert logged.template_name == "appraisal_offshore_link"


@pytest.mark.parametrize("days, expires", [(3, "2026-12-11T10:00:00+05:30"), (14, "2026-12-22T10:00:00+05:30")])
def test_the_link_expires_after_the_days_chosen(app, world, submitted, days, expires):
    status, body = share(submitted["manager"], submitted["id"], submitted["sections"], expiresInDays=days)
    assert status == 201, body
    assert body["data"]["share"]["expiresAt"] == expires


@pytest.mark.parametrize("change, field, message", [
    ({"name": "  "}, "name", "Enter the reviewer’s name."),
    ({"email": "not-an-email"}, "email", "Enter a valid email address, like name@company.com."),
    ({"email": ""}, "email", "Enter a valid email address, like name@company.com."),
    ({"sections": []}, "sections", "Share at least one section."),
    ({"sections": ["s_unknown"]}, "sections", "Share sections of this form only."),
    ({"expiresInDays": 5}, "expiresInDays", "Choose 3, 7 or 14 days."),
])
def test_each_missing_or_wrong_field_has_its_own_message(app, world, submitted, change, field, message):
    with mail.record_messages() as outbox:
        status, body = share(submitted["manager"], submitted["id"], submitted["sections"], **change)
    assert status == 422, body
    assert body["data"]["errors"][field] == [message]
    assert outbox == [] and AppraisalOffshoreShare.query.count() == 0


def test_a_share_can_show_some_sections_only(app, world, submitted):
    status, body = share(submitted["manager"], submitted["id"], [submitted["sections"][1]])
    assert status == 201, body
    assert body["data"]["share"]["sections"] == ["s_growth"]


def test_several_reviewers_each_get_their_own_link(app, world, submitted):
    first = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]
    second = share(submitted["manager"], submitted["id"], submitted["sections"], name="Arun Iyer",
                   email="arun.iyer@example.com")[1]["data"]
    assert first["link"] != second["link"]
    status, body = shares(submitted["manager"], submitted["id"])
    assert status == 200, body
    assert [item["email"] for item in body["data"]["items"]] == ["priya.menon@example.com", "arun.iyer@example.com"]
    assert body["data"]["total"] == 2 and body["data"]["canShare"] is True and body["data"]["canManage"] is True


def test_sharing_is_refused_before_the_employee_submits(app, world, submitted):
    status, body = share(submitted["manager"], submitted["pending"], submitted["sections"])
    assert status == 409 and body["message"] == "This appraisal can be shared once the employee has submitted it."


@pytest.mark.parametrize("status_", ["finalised", "acknowledged"])
def test_sharing_is_refused_after_finalisation(app, world, submitted, status_):
    set_status(submitted["id"], status_)
    status, body = share(submitted["manager"], submitted["id"], submitted["sections"])
    assert status == 409 and body["message"] == "This appraisal is finalised, so it can no longer be shared."
    listed = shares(submitted["manager"], submitted["id"])[1]["data"]
    assert listed["canShare"] is False and listed["canManage"] is True


@pytest.mark.parametrize("status_", ["with_lead", "lead_reviewed", "changes_requested", "resubmitted"])
def test_any_submitted_status_before_finalising_can_be_shared(app, world, submitted, status_):
    set_status(submitted["id"], status_)
    assert share(submitted["manager"], submitted["id"], submitted["sections"])[0] == 201


def test_sharing_records_an_event(app, world, submitted):
    item = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]["share"]
    [event] = events(submitted["id"], "offshore_shared")
    assert event.actor_id == world["users"]["manager"].id and event.ip_address
    assert event.form_id == submitted["form"]["id"] and event.project_id == world["project"].id
    assert event.details == {"shareId": item["id"], "reviewerName": "Priya Menon", "reviewerEmail": "priya.menon@example.com",
                             "sections": submitted["sections"], "expiresAt": "2026-12-15T10:00:00+05:30"}


# ---- who may share and who may see -------------------------------------------------------

@pytest.mark.parametrize("level", ["read", "write"])
def test_an_admin_with_read_or_write_sees_the_shares_but_cannot_share(app, world, submitted, level):
    share(submitted["manager"], submitted["id"], submitted["sections"])
    grant(world, level)
    admin = login(app, world, "admin")
    status, body = shares(admin, submitted["id"])
    assert status == 200, body
    assert body["data"]["canShare"] is False and body["data"]["canManage"] is False and body["data"]["total"] == 1
    item = body["data"]["items"][0]
    assert item["canResend"] is False and item["canRevoke"] is False
    assert share(admin, submitted["id"], submitted["sections"])[0] == 403
    assert resend(admin, item["id"])[0] == 403 and revoke(admin, item["id"])[0] == 403


def test_the_assignment_view_says_who_may_see_offshore_reviews(app, world, submitted):
    assert submitted["manager"].get(url(submitted["id"]))[1]["data"]["canSeeOffshoreReviews"] is True
    assert "canSeeOffshoreReviews" not in submitted["employee"].get(url(submitted["id"]))[1]["data"]


def test_the_employee_a_lead_and_another_project_cannot_see_or_share(app, world, submitted):
    item = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]["share"]
    for name in ("coder_a", "lead", "other_manager"):
        client = submitted["employee"] if name == "coder_a" else login(app, world, name)
        assert shares(client, submitted["id"])[0] == 403, name
        assert share(client, submitted["id"], submitted["sections"])[0] == 403, name
        assert resend(client, item["id"])[0] == 403, name
        assert revoke(client, item["id"])[0] == 403, name
    assert shares(submitted["manager"], 999999)[0] == 404
    assert resend(submitted["manager"], 999999)[0] == 404


# ---- statuses ----------------------------------------------------------------------------

def test_the_list_shows_opened_submitted_and_expired_statuses(app, world, submitted, clock):
    ids = [share(submitted["manager"], submitted["id"], submitted["sections"], email=f"r{n}@example.com")[1]["data"]["share"]["id"]
           for n in range(3)]
    stored(ids[0]).opened_at = SENT
    db.session.commit()
    row = stored(ids[1])
    row.opened_at, row.submitted_at = SENT, SENT
    row.rating, row.strengths, row.improvements, row.recommendation = 4, "Thorough", "Speed", "continue_current_role"
    db.session.commit()
    items = {item["id"]: item for item in shares(submitted["manager"], submitted["id"])[1]["data"]["items"]}
    assert items[ids[0]]["status"] == "opened" and items[ids[0]]["openedAt"] == "2026-12-08T10:00:00+05:30"
    assert items[ids[1]]["status"] == "submitted"
    assert items[ids[1]]["canResend"] is False and items[ids[1]]["canRevoke"] is False
    assert items[ids[1]]["review"] == {"rating": 4, "strengths": "Thorough", "improvements": "Speed",
                                       "recommendation": "continue_current_role"}
    assert items[ids[2]]["status"] == "link_sent"

    clock.now = SENT + dt.timedelta(days=7, seconds=1)
    items = {item["id"]: item for item in shares(submitted["manager"], submitted["id"])[1]["data"]["items"]}
    assert items[ids[0]]["status"] == "expired" and items[ids[2]]["status"] == "expired"
    assert items[ids[1]]["status"] == "submitted"
    assert items[ids[2]]["canResend"] is False and items[ids[2]]["canRevoke"] is False


# ---- resending and revoking ----------------------------------------------------------------

def test_resend_emails_a_new_link_and_the_old_one_stops_working(app, world, submitted, clock):
    first = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]
    row = stored(first["share"]["id"])
    row.opened_at = SENT
    db.session.commit()
    clock.now = SENT + dt.timedelta(hours=3)
    with mail.record_messages() as outbox:
        status, body = resend(submitted["manager"], first["share"]["id"])
    assert status == 200, body
    assert body["message"] == "New link sent to priya.menon@example.com. The old link no longer works."
    new_link = body["data"]["link"]
    assert new_link != first["link"]
    [message] = outbox
    assert new_link in message.body and first["link"] not in message.body
    row = stored(first["share"]["id"])
    assert row.token_hash == hashed(token_of(new_link))
    # Nothing answers to the old token any more.
    assert AppraisalOffshoreShare.query.filter_by(token_hash=hashed(token_of(first["link"]))).count() == 0
    # A new link starts over: not opened yet, and sent now; the expiry stays.
    assert body["data"]["share"]["status"] == "link_sent"
    assert body["data"]["share"]["sentAt"] == "2026-12-08T13:00:00+05:30"
    assert body["data"]["share"]["expiresAt"] == "2026-12-15T10:00:00+05:30"
    [event] = events(submitted["id"], "offshore_link_resent")
    assert event.actor_id == world["users"]["manager"].id
    assert event.details == {"shareId": first["share"]["id"], "reviewerName": "Priya Menon", "reviewerEmail": "priya.menon@example.com"}


def test_revoke_ends_the_link(app, world, submitted, clock):
    item = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]["share"]
    clock.now = SENT + dt.timedelta(hours=1)
    status, body = revoke(submitted["manager"], item["id"])
    assert status == 200, body
    assert body["message"] == "Link revoked."
    assert body["data"]["share"]["status"] == "revoked"
    assert body["data"]["share"]["revokedAt"] == "2026-12-08T11:00:00+05:30"
    assert body["data"]["share"]["canResend"] is False and body["data"]["share"]["canRevoke"] is False
    [event] = events(submitted["id"], "offshore_revoked")
    assert event.actor_id == world["users"]["manager"].id
    assert event.details == {"shareId": item["id"], "reviewerName": "Priya Menon", "reviewerEmail": "priya.menon@example.com",
                             "reason": "revoked"}
    assert revoke(submitted["manager"], item["id"])[0] == 409
    assert resend(submitted["manager"], item["id"])[0] == 409


def test_a_submitted_or_expired_link_cannot_be_resent_or_revoked(app, world, submitted, clock):
    item = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]["share"]
    clock.now = SENT + dt.timedelta(days=8)
    status, body = resend(submitted["manager"], item["id"])
    assert status == 409 and body["message"] == "This link has expired."
    assert revoke(submitted["manager"], item["id"])[0] == 409
    clock.now = SENT
    stored(item["id"]).submitted_at = SENT
    db.session.commit()
    status, body = revoke(submitted["manager"], item["id"])
    assert status == 409 and body["message"] == "This review has already been submitted."


# ---- finalising --------------------------------------------------------------------------

def test_finalising_revokes_every_share_not_yet_submitted(app, world, submitted, clock):
    pending = share(submitted["manager"], submitted["id"], submitted["sections"])[1]["data"]["share"]
    done = share(submitted["manager"], submitted["id"], submitted["sections"], email="done@example.com")[1]["data"]["share"]
    stored(done["id"]).submitted_at = SENT
    db.session.commit()
    assert submitted["manager"].patch(url(submitted["id"], "/review"), COMPLETE_REVIEW)[0] == 200
    clock.now = SENT + dt.timedelta(days=1)
    status, body = submitted["manager"].post(url(submitted["id"], "/finalise"), {})
    assert status == 200, body
    items = {item["id"]: item for item in shares(submitted["manager"], submitted["id"])[1]["data"]["items"]}
    assert items[pending["id"]]["status"] == "revoked" and items[pending["id"]]["revokedAt"] == "2026-12-09T10:00:00+05:30"
    assert items[done["id"]]["status"] == "submitted"
    [event] = events(submitted["id"], "offshore_revoked")
    assert event.actor_kind == "system" and event.actor_id is None
    assert event.details == {"shareId": pending["id"], "reviewerName": "Priya Menon", "reviewerEmail": "priya.menon@example.com",
                             "reason": "finalised"}


# ---- the Responses column ------------------------------------------------------------------

def test_responses_show_how_many_offshore_reviews_are_in_out_of_those_sent(app, world, submitted):
    ids = [share(submitted["manager"], submitted["id"], submitted["sections"], email=f"r{n}@example.com")[1]["data"]["share"]["id"]
           for n in range(3)]
    stored(ids[0]).submitted_at = SENT
    db.session.commit()
    revoke(submitted["manager"], ids[1])
    status, body = submitted["manager"].get(f"/api/appraisals/forms/{submitted['form']['id']}/assignments")
    assert status == 200, body
    rows = {row["id"]: row for row in body["data"]["items"]}
    assert rows[submitted["id"]]["offshore"] == {"in": 1, "sent": 3}
    assert rows[submitted["pending"]]["offshore"] == {"in": 0, "sent": 0}
