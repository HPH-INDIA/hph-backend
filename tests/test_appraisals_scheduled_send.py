"""Appraisals: scheduling a send for later, cancelling it, sending a scheduled form now, and the scheduled send job."""
import datetime as dt
from uuid import uuid4

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType, role_features
from app.users.models import Project, User

PASSWORD = "test-password"
INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
TODAY = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
LATER = "2026-12-15T09:00:00"


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    project = Project(name=f"SCH-{token}")
    other = Project(name=f"SCH-other-{token}")
    db.session.add_all([project, other])
    db.session.flush()
    types = {code: RoleType.query.filter_by(code=code).one() for code in ("admin", "manager", "lead", "employee")}
    roles = {
        "coder": Role(title=f"Coder {token}", role_type_id=types["employee"].id),
        "qc": Role(title=f"QC {token}", role_type_id=types["employee"].id),
        "manager": Role(title=f"Manager {token}", role_type_id=types["manager"].id),
    }
    db.session.add_all(roles.values())
    db.session.flush()
    for role in roles.values():
        # Each new role gets the feature permissions of the seeded role of its type.
        seeded = Role.query.filter_by(role_type_id=role.role_type_id).order_by(Role.id).first()
        db.session.execute(role_features.insert().from_select(
            ["role_id", "feature_id", "can_read", "can_write"],
            db.select(db.literal(role.id), role_features.c.feature_id, role_features.c.can_read,
                      role_features.c.can_write).where(role_features.c.role_id == seeded.id)))
    password_hash = hash_password(PASSWORD)
    users = {}

    def make(name, role, project_=project):
        user = User(email=f"sch-{token}-{name}@example.com", first_name="Sch", last_name=f"{name}{token}",
                    emp_id=f"SCH-{token}-{name}", role_id=roles[role].id, project_id=project_.id,
                    password_hash=password_hash, first_login=False, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    make("manager", "manager")
    make("coder_a", "coder")
    make("coder_b", "coder")
    make("coder_c", "coder")
    make("qc", "qc")
    make("other_manager", "manager", project_=other)
    db.session.commit()
    return {"users": users, "roles": roles, "project": project, "other": other}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The server's "now" in India time; tests move it by setting clock.now."""
    class Clock:
        now = TODAY
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


def login(app, world, name):
    from tests.conftest import ApiClient
    client = ApiClient(app.test_client())
    status, _ = client.login(world["users"][name].email, PASSWORD)
    assert status == 200
    return client


def ready_form(client, world, **settings):
    status, body = client.post(f"/api/appraisals/projects/{world['project'].id}/forms", {})
    assert status == 201, body
    form = body["data"]
    document = {"title": form["title"], "description": None,
                "sections": [{"key": form["sections"][0]["key"], "title": "Section 1", "questions": [
                    {"key": "q_1", "type": "short", "label": "Your best work this quarter"}]}],
                **settings}
    status, body = client._write("put", f"/api/appraisals/forms/{form['id']}", document)
    assert status == 200, body
    return body["data"]


def people(world, *names):
    return [world["users"][name].id for name in names]


def schedule(client, form, user_ids, roles=(), send_at=LATER):
    return client.post(f"/api/appraisals/forms/{form['id']}/schedule",
                       {"roleIds": [role.id for role in roles], "userIds": user_ids, "sendAt": send_at})


def cancel(client, form):
    return client.delete(f"/api/appraisals/forms/{form['id']}/schedule")


def send(client, form, user_ids, roles=()):
    return client.post(f"/api/appraisals/forms/{form['id']}/send",
                       {"roleIds": [role.id for role in roles], "userIds": user_ids})


def run_job(app):
    result = app.test_cli_runner().invoke(args=["appraisals", "send-scheduled"])
    assert result.exit_code == 0, result.output
    return result.output


def stored(form):
    db.session.expire_all()
    return db.session.get(AppraisalForm, form["id"])


def assignments(form):
    return AppraisalAssignment.query.filter_by(form_id=form["id"]).all()


def scheduled_form(app, world, *names, roles=None):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    status, body = schedule(client, form, people(world, *names), roles=roles or [world["roles"]["coder"]])
    assert status == 200, body
    return client, form


# ---- scheduling ----------------------------------------------------------------

def test_scheduling_saves_the_send_time_roles_and_people_and_marks_the_form_scheduled(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    coder = world["roles"]["coder"]
    status, body = schedule(client, form, people(world, "coder_a", "qc"), roles=[coder])
    assert status == 200, body
    assert body["message"] == "Scheduled to send to 2 people on 15 Dec 2026 at 09:00."
    data = body["data"]
    assert data["status"] == "scheduled"
    assert data["scheduledSendAt"] == "2026-12-15T09:00:00+05:30"
    assert data["roles"] == [coder.title]
    assert data["sentAt"] is None and data["deadline"] is None
    assert AppraisalAssignment.query.filter_by(form_id=form["id"]).count() == 0
    form_row = stored(form)
    assert form_row.chosen_roles == [coder.id]
    assert form_row.draft_people == people(world, "coder_a", "qc")


def test_the_send_time_must_be_in_the_future(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    status, body = schedule(client, form, people(world, "coder_a"), send_at="2026-12-08T09:59:00")
    assert status == 422, body
    assert body["data"]["errors"] == {"sendAt": ["Choose a send time in the future."]}
    assert stored(form).status == "draft"


def test_scheduling_uses_the_same_recipient_rules_as_sending(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    status, body = schedule(client, form, people(world, "coder_a", "other_manager"))
    assert status == 422, body
    assert world["users"]["other_manager"].last_name in body["message"]
    assert schedule(client, form, [])[0] == 422
    assert stored(form).status == "draft"


def test_a_fixed_window_that_ends_before_the_send_time_cannot_be_scheduled(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world, window={"mode": "fixed", "fixedEnd": "2026-12-12T17:30:00"})
    status, body = schedule(client, form, people(world, "coder_a"))
    assert status == 422, body
    assert "The window's end has already passed" in body["message"]


def test_a_scheduled_form_shows_its_send_time_in_the_forms_list_and_cannot_be_edited_or_deleted(app, world):
    client, form = scheduled_form(app, world, "coder_a")
    status, body = client.get(f"/api/appraisals/projects/{world['project'].id}/forms")
    assert status == 200, body
    row = next(item for item in body["data"]["items"] if item["id"] == form["id"])
    assert (row["status"], row["scheduledSendAt"]) == ("scheduled", "2026-12-15T09:00:00+05:30")
    assert (row["canEdit"], row["canDelete"], row["canSend"]) == (False, False, True)
    document = {"title": "Changed", "description": None,
                "sections": [{"key": form["sections"][0]["key"], "title": "Section 1", "questions": []}]}
    assert client._write("put", f"/api/appraisals/forms/{form['id']}", document)[0] == 409
    assert client.delete(f"/api/appraisals/forms/{form['id']}")[0] == 409
    assert stored(form).title != "Changed"


def test_a_scheduled_form_cannot_be_scheduled_again(app, world):
    client, form = scheduled_form(app, world, "coder_a")
    status, body = schedule(client, form, people(world, "coder_a"), send_at="2026-12-16T09:00:00")
    assert status == 409, body
    assert stored(form).scheduled_send_at == dt.datetime(2026, 12, 15, 9, 0, tzinfo=INDIA)


def test_scheduling_records_an_event(app, world):
    _, form = scheduled_form(app, world, "coder_a", "coder_b")
    event = AppraisalEvent.query.filter_by(form_id=form["id"], action="form_scheduled").one()
    assert event.actor_id == world["users"]["manager"].id and event.project_id == world["project"].id
    assert event.details == {"people": 2, "sendAt": "2026-12-15T09:00:00+05:30"}


def test_only_a_manager_of_the_project_may_schedule_or_cancel(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    outsider = login(app, world, "other_manager")
    assert schedule(outsider, form, people(world, "coder_a"))[0] == 403
    assert schedule(client, form, people(world, "coder_a"))[0] == 200
    assert cancel(outsider, form)[0] == 403
    assert stored(form).status == "scheduled"


# ---- the saved choice on the Assign step ------------------------------------------

def test_the_assign_step_returns_the_saved_roles_and_people(app, world):
    client, form = scheduled_form(app, world, "coder_a", "qc")
    status, body = client.get(f"/api/appraisals/forms/{form['id']}/recipients")
    assert status == 200, body
    assert body["data"]["saved"] == {"roleIds": [world["roles"]["coder"].id], "userIds": people(world, "coder_a", "qc")}
    fresh = ready_form(client, world)
    assert client.get(f"/api/appraisals/forms/{fresh['id']}/recipients")[1]["data"]["saved"] is None


# ---- cancelling ----------------------------------------------------------------

def test_cancelling_returns_the_form_to_draft_with_its_roles_and_people_kept(app, world):
    client, form = scheduled_form(app, world, "coder_a", "qc")
    status, body = cancel(client, form)
    assert status == 200, body
    assert body["message"] == "Schedule cancelled. The form is a draft again."
    assert (body["data"]["status"], body["data"]["scheduledSendAt"], body["data"]["canEdit"]) == ("draft", None, True)
    form_row = stored(form)
    assert form_row.chosen_roles == [world["roles"]["coder"].id]
    assert form_row.draft_people == people(world, "coder_a", "qc")
    event = AppraisalEvent.query.filter_by(form_id=form["id"], action="form_schedule_cancelled").one()
    assert event.actor_id == world["users"]["manager"].id
    assert event.details == {"sendAt": "2026-12-15T09:00:00+05:30"}
    assert cancel(client, form)[0] == 409


def test_a_cancelled_schedule_does_not_send(app, world, clock):
    client, form = scheduled_form(app, world, "coder_a")
    cancel(client, form)
    clock.now = dt.datetime(2026, 12, 15, 9, 5, tzinfo=INDIA)
    run_job(app)
    assert stored(form).status == "draft" and assignments(form) == []


# ---- send now ------------------------------------------------------------------

def test_send_now_sends_a_scheduled_form_straight_away(app, world, clock):
    client, form = scheduled_form(app, world, "coder_a")
    status, body = send(client, form, people(world, "coder_a", "coder_b"), roles=[world["roles"]["coder"]])
    assert status == 200, body
    assert body["data"]["status"] == "sent" and body["data"]["sentTo"] == 2
    assert body["data"]["deadline"] == "2026-12-18T23:59:00+05:30"
    assert body["data"]["scheduledSendAt"] is None
    clock.now = dt.datetime(2026, 12, 15, 9, 5, tzinfo=INDIA)
    run_job(app)
    assert len(assignments(form)) == 2


# ---- the scheduled send --------------------------------------------------------

def test_nothing_is_sent_before_the_scheduled_time(app, world, clock):
    _, form = scheduled_form(app, world, "coder_a")
    clock.now = dt.datetime(2026, 12, 15, 8, 59, tzinfo=INDIA)
    assert "No scheduled forms are due." in run_job(app)
    assert stored(form).status == "scheduled" and assignments(form) == []


def test_at_the_scheduled_time_the_form_goes_to_the_saved_people(app, world, clock):
    _, form = scheduled_form(app, world, "coder_a", "qc")
    clock.now = dt.datetime(2026, 12, 15, 9, 0, tzinfo=INDIA)
    output = run_job(app)
    assert "Sent 1 scheduled form." in output
    form_row = stored(form)
    assert form_row.status == "sent"
    assert form_row.sent_at == dt.datetime(2026, 12, 15, 9, 0, tzinfo=INDIA)
    assert form_row.sent_by_id == world["users"]["manager"].id
    rows = {row.employee_id: row for row in assignments(form)}
    assert set(rows) == set(people(world, "coder_a", "qc"))
    assert rows[world["users"]["qc"].id].added_individually is True
    assert rows[world["users"]["coder_a"].id].added_individually is False
    assert {row.status for row in rows.values()} == {"not_started"}


def test_the_deadline_counts_from_the_scheduled_send_date(app, world, clock):
    _, form = scheduled_form(app, world, "coder_a")
    # The job runs late, the next day; the window still counts from the 15th.
    clock.now = dt.datetime(2026, 12, 16, 0, 10, tzinfo=INDIA)
    run_job(app)
    form_row = stored(form)
    assert form_row.deadline == dt.datetime(2026, 12, 25, 23, 59, tzinfo=INDIA)
    assert assignments(form)[0].deadline == dt.datetime(2026, 12, 25, 23, 59, tzinfo=INDIA)


def test_people_who_became_inactive_or_left_the_project_are_skipped_and_named(app, world, clock):
    _, form = scheduled_form(app, world, "coder_a", "coder_b", "coder_c")
    users = world["users"]
    users["coder_b"].is_active = False
    users["coder_c"].project_id = world["other"].id
    db.session.commit()
    clock.now = dt.datetime(2026, 12, 15, 9, 1, tzinfo=INDIA)
    run_job(app)
    assert [row.employee_id for row in assignments(form)] == [users["coder_a"].id]
    event = AppraisalEvent.query.filter_by(form_id=form["id"], action="form_sent").one()
    assert event.actor_id is None and event.actor_email is None
    assert event.details == {
        "people": 1, "window": {"mode": "days", "days": 10, "fixedEnd": None}, "deadline": "2026-12-25T23:59:00+05:30",
        "scheduledFor": "2026-12-15T09:00:00+05:30",
        "skipped": [{"userId": users["coder_b"].id, "name": f"Sch {users['coder_b'].last_name}", "reason": "inactive"},
                    {"userId": users["coder_c"].id, "name": f"Sch {users['coder_c'].last_name}",
                     "reason": "left the project"}],
    }


def test_when_nobody_on_the_saved_list_can_still_get_it_the_form_returns_to_draft(app, world, clock):
    _, form = scheduled_form(app, world, "coder_a")
    world["users"]["coder_a"].is_active = False
    db.session.commit()
    clock.now = dt.datetime(2026, 12, 15, 9, 1, tzinfo=INDIA)
    output = run_job(app)
    assert "Could not send 1 scheduled form." in output
    form_row = stored(form)
    assert (form_row.status, form_row.scheduled_send_at) == ("draft", None)
    assert form_row.draft_people == people(world, "coder_a")
    assert assignments(form) == []
    event = AppraisalEvent.query.filter_by(form_id=form["id"], action="scheduled_send_failed").one()
    assert event.actor_id is None
    assert event.details["reason"] == "Nobody on the saved list can still be sent the form."


def test_running_the_job_twice_sends_the_form_once(app, world, clock):
    _, form = scheduled_form(app, world, "coder_a", "coder_b")
    clock.now = dt.datetime(2026, 12, 15, 9, 5, tzinfo=INDIA)
    assert "Sent 1 scheduled form." in run_job(app)
    assert "No scheduled forms are due." in run_job(app)
    assert len(assignments(form)) == 2
    assert AppraisalEvent.query.filter_by(form_id=form["id"], action="form_sent").count() == 1


def test_the_job_is_a_celery_task_on_the_beat_schedule(app):
    from app.appraisals.jobs import tasks  # noqa: F401
    from app.extensions import celery
    assert "appraisals.send_scheduled_forms" in celery.tasks
    assert any(entry["task"] == "appraisals.send_scheduled_forms" for entry in celery.conf.beat_schedule.values())


def test_the_celery_task_sends_due_forms(app, world, clock):
    from app.appraisals.jobs.tasks import send_scheduled_forms_task
    _, form = scheduled_form(app, world, "coder_a")
    clock.now = dt.datetime(2026, 12, 15, 9, 5, tzinfo=INDIA)
    send_scheduled_forms_task.apply()
    assert stored(form).status == "sent" and len(assignments(form)) == 1
