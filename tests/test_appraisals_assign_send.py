"""Appraisals: the Assign step (roles, people and their flags) and sending a form to the people chosen."""
import datetime as dt
from uuid import uuid4

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm, AppraisalFormQuestion
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType, role_features
from app.users.models import Project, User

PASSWORD = "test-password"
INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
TODAY = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    project = Project(name=f"ASN-{token}")
    other = Project(name=f"ASN-other-{token}")
    db.session.add_all([project, other])
    db.session.flush()
    types = {code: RoleType.query.filter_by(code=code).one() for code in ("admin", "manager", "lead", "employee")}
    roles = {
        "coder": Role(title=f"Coder {token}", role_type_id=types["employee"].id),
        "qc": Role(title=f"QC {token}", role_type_id=types["employee"].id),
        "lead": Role(title=f"Team lead {token}", role_type_id=types["lead"].id),
        "manager": Role(title=f"Manager {token}", role_type_id=types["manager"].id),
        "admin": Role(title=f"Admin {token}", role_type_id=types["admin"].id),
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

    def make(name, role, project_=project, active=True, join=None, last_day=None):
        user = User(email=f"asn-{token}-{name}@example.com", first_name="Asn", last_name=f"{name}{token}",
                    emp_id=f"ASN-{token}-{name}", role_id=roles[role].id,
                    project_id=project_.id if project_ is not None else None, password_hash=password_hash,
                    first_login=False, is_active=active, join_date=join, last_working_day=last_day)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    make("manager", "manager")
    make("lead", "lead", join=dt.date(2024, 4, 1))
    make("coder_a", "coder", join=dt.date(2025, 1, 6))
    make("coder_b", "coder", join=dt.date(2025, 2, 3), last_day=dt.date(2026, 12, 12))
    make("coder_late", "coder", last_day=dt.date(2026, 12, 31))
    make("inactive_coder", "coder", active=False)
    make("qc", "qc", join=dt.date(2025, 7, 1))
    make("elsewhere", "coder", project_=other)
    make("other_manager", "manager", project_=other)
    make("admin", "admin", project_=None)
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


def create_form(client, project):
    status, body = client.post(f"/api/appraisals/projects/{project.id}/forms", {})
    assert status == 201, body
    return body["data"]


def save(client, form, questions=None, **settings):
    if questions is None:
        questions = [{"key": "q_1", "type": "short", "label": "Your best work this quarter"}]
    document = {"title": settings.pop("title", form["title"]), "description": None,
                "sections": [{"key": form["sections"][0]["key"], "title": "Section 1", "questions": questions}],
                **settings}
    status, body = client._write("put", f"/api/appraisals/forms/{form['id']}", document)
    assert status == 200, body
    return body["data"]


def ready_form(client, world, **settings):
    form = create_form(client, world["project"])
    return save(client, form, **settings)


def recipients(client, form):
    return client.get(f"/api/appraisals/forms/{form['id']}/recipients")


def send(client, form, users, roles=()):
    return client.post(f"/api/appraisals/forms/{form['id']}/send",
                       {"roleIds": [role.id for role in roles], "userIds": [user.id for user in users]})


def ids(world, *names):
    return [world["users"][name] for name in names]


# ---- the Assign step ---------------------------------------------------------

def test_the_assign_step_lists_what_a_form_still_needs_before_it_can_be_sent(app, world):
    client = login(app, world, "manager")
    form = save(client, create_form(client, world["project"]),
                questions=[{"key": "q_m", "type": "long", "label": "Manager notes", "answeredBy": "manager"}])
    draft = db.session.get(AppraisalForm, form["id"])
    draft.period_type = draft.period_start = draft.period_end = None
    draft.window_mode = draft.window_days = None
    db.session.commit()
    status, body = recipients(client, form)
    assert status == 200, body
    assert body["data"]["blockers"] == ["Add at least one question for the employee to answer.",
                                        "Choose the period this form covers.",
                                        "Choose how long people have to answer."]
    assert body["data"]["deadline"] is None


def test_a_ready_form_has_no_blockers_and_shows_when_it_would_close(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    data = recipients(client, form)[1]["data"]
    assert data["blockers"] == []
    assert data["deadline"] == "2026-12-18T23:59:00+05:30"


def test_any_type_of_employee_question_counts(app, world):
    client = login(app, world, "manager")
    form = save(client, create_form(client, world["project"]), questions=[])
    draft = db.session.get(AppraisalForm, form["id"])
    db.session.add(AppraisalFormQuestion(form_id=draft.id, section_id=draft.sections[0].id, key="q_rating",
                                         type="rating", label="Rate your quarter", position=0,
                                         settings={"scale": 5}, answered_by="employee"))
    db.session.commit()
    assert recipients(client, form)[1]["data"]["blockers"] == []


def test_a_fixed_window_that_has_already_ended_is_a_blocker(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world, window={"mode": "fixed", "fixedEnd": "2026-12-07T18:00:00"})
    assert recipients(client, form)[1]["data"]["blockers"] == ["The window's end has already passed. Choose a later end."]


def test_the_assign_step_offers_each_employee_and_lead_role_with_its_head_count(app, world):
    client = login(app, world, "manager")
    data = recipients(client, ready_form(client, world))[1]["data"]
    roles = world["roles"]
    assert data["roles"] == sorted([
        {"id": roles["coder"].id, "title": roles["coder"].title, "roleType": "employee", "headCount": 3},
        {"id": roles["qc"].id, "title": roles["qc"].title, "roleType": "employee", "headCount": 1},
        {"id": roles["lead"].id, "title": roles["lead"].title, "roleType": "lead", "headCount": 1},
    ], key=lambda role: role["title"])


def test_the_assign_step_lists_the_projects_active_assignable_people(app, world):
    client = login(app, world, "manager")
    people = recipients(client, ready_form(client, world))[1]["data"]["people"]
    users = world["users"]
    by_id = {person["userId"]: person for person in people}
    assert set(by_id) == {users[name].id for name in ("lead", "coder_a", "coder_b", "coder_late", "qc")}
    assert by_id[users["coder_a"].id] == {
        "userId": users["coder_a"].id, "name": f"Asn {users['coder_a'].last_name}",
        "empId": users["coder_a"].emp_id, "roleId": world["roles"]["coder"].id, "role": world["roles"]["coder"].title,
        "joinDate": "2025-01-06", "lastWorkingDay": None, "leavesBeforeDeadline": False, "alreadyAssigned": False}


def test_someone_whose_last_working_day_is_before_the_deadline_is_flagged(app, world):
    client = login(app, world, "manager")
    people = {person["userId"]: person for person in recipients(client, ready_form(client, world))[1]["data"]["people"]}
    leaving = people[world["users"]["coder_b"].id]
    assert leaving["lastWorkingDay"] == "2026-12-12" and leaving["leavesBeforeDeadline"] is True
    staying = people[world["users"]["coder_late"].id]
    assert staying["lastWorkingDay"] == "2026-12-31" and staying["leavesBeforeDeadline"] is False


def test_someone_already_sent_this_form_family_for_the_same_period_is_flagged(app, world):
    client = login(app, world, "manager")
    first = ready_form(client, world)
    assert send(client, first, ids(world, "coder_a"))[0] == 200
    # A later version in the same family, for the same period.
    second = ready_form(client, world)
    copy = db.session.get(AppraisalForm, second["id"])
    copy.family_id, copy.version = first["id"], 2
    # A form of another family for the same period does not count.
    third = ready_form(client, world)
    db.session.commit()
    flagged = {p["userId"]: p["alreadyAssigned"] for p in recipients(client, second)[1]["data"]["people"]}
    assert flagged[world["users"]["coder_a"].id] is True
    assert flagged[world["users"]["qc"].id] is False
    other = {p["userId"]: p["alreadyAssigned"] for p in recipients(client, third)[1]["data"]["people"]}
    assert other[world["users"]["coder_a"].id] is False


def test_only_a_manager_of_the_project_may_open_the_assign_step(app, world):
    form = ready_form(login(app, world, "manager"), world)
    for name in ("other_manager", "lead", "coder_a", "admin"):
        status, _ = recipients(login(app, world, name), form)
        assert status == 403, name


# ---- sending -----------------------------------------------------------------

def test_sending_creates_one_not_started_assignment_per_person_and_marks_the_form_sent(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    roles = world["roles"]
    status, body = send(client, form, ids(world, "coder_a", "coder_b", "qc"), roles=[roles["coder"]])
    assert status == 200, body
    assert body["message"] == "Sent to 3 people. Window closes 18 Dec 2026."
    data = body["data"]
    assert data["status"] == "sent" and data["sentTo"] == 3
    assert data["sentAt"] == "2026-12-08T10:00:00+05:30"
    assert data["deadline"] == "2026-12-18T23:59:00+05:30"
    assert data["roles"] == [roles["coder"].title]
    sent = db.session.get(AppraisalForm, form["id"])
    db.session.refresh(sent)
    assert sent.sent_by_id == world["users"]["manager"].id
    rows = {row.employee_id: row for row in AppraisalAssignment.query.filter_by(form_id=form["id"]).all()}
    users = world["users"]
    assert set(rows) == {users["coder_a"].id, users["coder_b"].id, users["qc"].id}
    coder = rows[users["coder_a"].id]
    assert (coder.status, coder.answer_version, coder.change_round, coder.project_id) == (
        "not_started", 1, 0, world["project"].id)
    assert coder.deadline == dt.datetime(2026, 12, 18, 23, 59, tzinfo=INDIA)
    assert (coder.role_id, coder.role_title, coder.added_individually) == (roles["coder"].id, roles["coder"].title, False)
    assert rows[users["qc"].id].added_individually is True


def test_a_send_one_second_before_midnight_india_time_counts_from_that_day(app, world, clock):
    clock.now = dt.datetime(2026, 12, 8, 23, 59, 59, tzinfo=INDIA)
    client = login(app, world, "manager")
    form = ready_form(client, world)
    body = send(client, form, ids(world, "coder_a"))[1]
    assert body["data"]["deadline"] == "2026-12-18T23:59:00+05:30"
    assert body["message"] == "Sent to 1 person. Window closes 18 Dec 2026."


def test_a_send_just_after_midnight_india_time_counts_from_the_new_day(app, world, clock):
    # 00:00:30 on 9 Dec in India is still 8 Dec in UTC.
    clock.now = dt.datetime(2026, 12, 8, 18, 30, 30, tzinfo=dt.timezone.utc)
    client = login(app, world, "manager")
    form = ready_form(client, world)
    body = send(client, form, ids(world, "coder_a"))[1]
    assert body["data"]["deadline"] == "2026-12-19T23:59:00+05:30"
    row = AppraisalAssignment.query.filter_by(form_id=form["id"]).one()
    assert row.deadline == dt.datetime(2026, 12, 19, 23, 59, tzinfo=INDIA)


def test_a_fixed_window_closes_at_its_fixed_end(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world, window={"mode": "fixed", "fixedEnd": "2026-12-20T17:30:00"})
    body = send(client, form, ids(world, "coder_a"))[1]
    assert body["data"]["deadline"] == "2026-12-20T17:30:00+05:30"
    assert body["message"] == "Sent to 1 person. Window closes 20 Dec 2026."


def test_sending_records_an_event_with_the_people_window_and_deadline(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    send(client, form, ids(world, "coder_a", "qc"))
    event = AppraisalEvent.query.filter_by(form_id=form["id"], action="form_sent").one()
    assert event.actor_id == world["users"]["manager"].id and event.project_id == world["project"].id
    assert event.details == {"people": 2, "window": {"mode": "days", "days": 10, "fixedEnd": None},
                             "deadline": "2026-12-18T23:59:00+05:30"}


@pytest.mark.parametrize("name", ["elsewhere", "inactive_coder", "manager", "admin"])
def test_the_server_refuses_anyone_who_cannot_be_sent_the_form(app, world, name):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    status, body = send(client, form, ids(world, "coder_a", name))
    assert status == 422, body
    assert world["users"][name].last_name in body["message"]
    assert AppraisalAssignment.query.filter_by(form_id=form["id"]).count() == 0
    assert db.session.get(AppraisalForm, form["id"]).status == "draft"


def test_the_server_refuses_a_person_listed_twice(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    status, body = send(client, form, ids(world, "coder_a", "coder_a"))
    assert status == 422, body


def test_the_server_refuses_someone_already_sent_this_form_family_for_the_period(app, world):
    client = login(app, world, "manager")
    first = ready_form(client, world)
    send(client, first, ids(world, "coder_a"))
    second = ready_form(client, world)
    copy = db.session.get(AppraisalForm, second["id"])
    copy.family_id, copy.version = first["id"], 2
    db.session.commit()
    status, body = send(client, second, ids(world, "coder_a", "qc"))
    assert status == 422, body
    assert "already" in body["message"]


def test_the_server_refuses_to_send_to_nobody(app, world):
    client = login(app, world, "manager")
    status, _ = send(client, ready_form(client, world), [])
    assert status == 422


def test_the_server_refuses_to_send_a_form_with_blockers(app, world):
    client = login(app, world, "manager")
    form = save(client, create_form(client, world["project"]), questions=[])
    status, body = send(client, form, ids(world, "coder_a"))
    assert status == 422, body
    assert body["message"] == "Add at least one question for the employee to answer."


def test_a_role_from_outside_the_assignable_types_is_refused(app, world):
    client = login(app, world, "manager")
    status, _ = send(client, ready_form(client, world), ids(world, "coder_a"), roles=[world["roles"]["manager"]])
    assert status == 422


def test_a_sent_form_cannot_be_saved_sent_again_or_deleted(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    send(client, form, ids(world, "coder_a"))
    document = {"title": "Changed", "description": None,
                "sections": [{"key": form["sections"][0]["key"], "title": "S", "questions": []}]}
    status, _ = client._write("put", f"/api/appraisals/forms/{form['id']}", document)
    assert status == 409
    assert send(client, form, ids(world, "qc"))[0] == 409
    assert client.delete(f"/api/appraisals/forms/{form['id']}")[0] == 409
    assert db.session.get(AppraisalForm, form["id"]).title == form["title"]


def test_only_a_manager_of_the_project_may_send(app, world):
    form = ready_form(login(app, world, "manager"), world)
    for name in ("other_manager", "lead", "coder_a", "admin"):
        status, _ = send(login(app, world, name), form, ids(world, "coder_a"))
        assert status == 403, name
    assert AppraisalAssignment.query.filter_by(form_id=form["id"]).count() == 0


def test_the_forms_list_shows_a_sent_form_with_its_roles_closing_date_and_progress(app, world):
    client = login(app, world, "manager")
    form = ready_form(client, world)
    send(client, form, ids(world, "coder_a", "coder_b", "lead"), roles=[world["roles"]["coder"], world["roles"]["lead"]])
    row = next(item for item in client.get(f"/api/appraisals/projects/{world['project'].id}/forms")[1]["data"]["items"]
               if item["id"] == form["id"])
    assert row["status"] == "sent"
    assert row["roles"] == sorted([world["roles"]["coder"].title, world["roles"]["lead"].title])
    assert row["deadline"] == "2026-12-18T23:59:00+05:30"
    assert row["progress"] == {"submitted": 0, "finalised": 0, "total": 3}
    assert row["canEdit"] is False
    # Someone who has submitted counts towards progress.
    AppraisalAssignment.query.filter_by(form_id=form["id"], employee_id=world["users"]["lead"].id).one().status = "submitted"
    db.session.commit()
    row = next(item for item in client.get(f"/api/appraisals/projects/{world['project'].id}/forms")[1]["data"]["items"]
               if item["id"] == form["id"])
    assert row["progress"] == {"submitted": 1, "finalised": 0, "total": 3}
