"""Appraisals: the project sheet (one row per employee of a form, for the Excel export) and the export log the browser
calls when it saves a sheet as a PDF or an Excel file. Who may do either: a manager of the project, an admin with any
grant and a Super Admin; never a lead or an employee."""
import datetime as dt
from uuid import uuid4

import pytest
from sqlalchemy import event as sa_event

from app.appraisals.assignments.models import FINALISED, IN_PROGRESS, SUBMITTED, AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.offshore.models import AppraisalOffshoreShare
from app.appraisals.reviews.models import AppraisalReview
from app.encryption.passwords import hash_password
from app.extensions import db
from app.users.models import User
from tests.test_appraisals_assign_send import PASSWORD, create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import ANSWERS, COMPLETE, QUESTIONS, clock, url  # noqa: F401  (clock is a fixture)


def sheet(client, form_id):
    return client.get(f"/api/appraisals/forms/{form_id}/sheet")


def export(client, body):
    return client.post("/api/appraisals/exports", body)


@pytest.fixture
def finalised(app, world):  # noqa: F811
    """coder_a submitted (reporting to the lead, lead review off) and was finalised; coder_b has not started."""
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    db.session.commit()
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    assert send(manager, form, [users["coder_a"], users["coder_b"]])[0] == 200
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    done, pending = rows[users["coder_a"].id], rows[users["coder_b"].id]
    employee = login(app, world, "coder_a")
    assert employee.patch(url(done, "/answers"), {"answers": ANSWERS})[0] == 200
    assert employee.post(url(done, "/submit"), {})[0] == 200
    assert manager.patch(url(done, "/review"), {**COMPLETE, "overallRating": 4})[0] == 200
    assert manager.post(url(done, "/finalise"), {})[0] == 200
    db.session.add(_share(done, submitted=True))
    db.session.add(_share(done, submitted=False))
    db.session.commit()
    return {"form": form, "done": done, "pending": pending, "manager": manager}


def _share(assignment_id, submitted):
    moment = dt.datetime(2026, 12, 8, 11, 0, tzinfo=dt.timezone.utc)
    return AppraisalOffshoreShare(assignment_id=assignment_id, reviewer_name="Sheet Reviewer",
                                  reviewer_email=f"{uuid4().hex[:8]}@example.com", token_hash=uuid4().hex * 2,
                                  sections=[], sent_at=moment, expires_at=moment + dt.timedelta(days=7),
                                  submitted_at=moment if submitted else None)


def _name(user):
    return f"{user.first_name} {user.last_name}"


# ---- the project sheet -----------------------------------------------------------------------------------------------

def test_the_sheet_has_one_row_per_employee_with_status_dates_scores_and_reviewers(app, world, finalised):
    users = world["users"]
    status, body = sheet(finalised["manager"], finalised["form"]["id"])
    assert status == 200, body
    data = body["data"]
    assert data["form"]["id"] == finalised["form"]["id"] and data["form"]["title"] == "Coder quarterly review"
    assert data["form"]["period"]
    assert data["total"] == 2
    done, pending = data["items"]  # by name: coder_a before coder_b
    assert done == {
        "id": finalised["done"], "name": _name(users["coder_a"]), "empId": users["coder_a"].emp_id,
        "role": world["roles"]["coder"].title, "lead": None, "status": FINALISED, "displayStatus": FINALISED,
        "submittedAt": "2026-12-08T10:00:00+05:30", "finalisedAt": "2026-12-08T10:00:00+05:30",
        # (4 + 3×2 + 4 + 3 + 4) ÷ 6 = 3.5
        "suggestedScore": 3.5, "overallRating": 4, "finalisedBy": _name(users["manager"]), "offshoreIn": 1,
        "employeeChange": None,
    }
    assert pending == {
        "id": finalised["pending"], "name": _name(users["coder_b"]), "empId": users["coder_b"].emp_id,
        "role": world["roles"]["coder"].title, "lead": None, "status": "not_started", "displayStatus": "not_started",
        "submittedAt": None, "finalisedAt": None, "suggestedScore": None, "overallRating": None, "finalisedBy": None,
        "offshoreIn": 0, "employeeChange": None,
    }


def test_a_draft_overall_rating_is_not_on_the_sheet_until_it_is_finalised(app, world, finalised):
    assignment = db.session.get(AppraisalAssignment, finalised["done"])
    assignment.status, assignment.finalised_at, assignment.finalised_by_id = SUBMITTED, None, None
    db.session.commit()
    row = sheet(finalised["manager"], finalised["form"]["id"])[1]["data"]["items"][0]
    assert (row["status"], row["overallRating"], row["finalisedAt"], row["finalisedBy"]) == (SUBMITTED, None, None, None)


def test_the_lead_column_names_the_recorded_lead_or_the_lead_someone_reports_to(app, world, finalised):
    users = world["users"]
    form = db.session.get(AppraisalAssignment, finalised["pending"]).form
    form.lead_review = True
    users["coder_b"].reports_to_id = users["lead"].id
    db.session.get(AppraisalAssignment, finalised["done"]).lead_id = users["lead"].id
    db.session.commit()
    rows = sheet(finalised["manager"], finalised["form"]["id"])[1]["data"]["items"]
    assert [row["lead"] for row in rows] == [_name(users["lead"])] * 2


@pytest.mark.parametrize("level", ["read", "write", "create"])
def test_an_admin_with_any_grant_and_a_super_admin_get_the_sheet(app, world, finalised, level):
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"]["admin"].id, level=level))
    db.session.commit()
    status, body = sheet(login(app, world, "admin"), finalised["form"]["id"])
    assert status == 200, body
    assert body["data"]["total"] == 2


@pytest.mark.parametrize("name", ["lead", "coder_a", "admin", "other_manager"])
def test_a_lead_an_employee_an_admin_without_a_grant_and_another_project_are_refused_the_sheet(app, world, finalised, name):
    status, body = sheet(login(app, world, name), finalised["form"]["id"])
    assert status == 403, body


def test_an_unknown_form_has_no_sheet(app, world, finalised):
    assert sheet(finalised["manager"], 0)[0] == 404


# ---- a fixed number of queries ---------------------------------------------------------------------------------------

def seed_rows(world, form_id, count):
    """`count` more people on the form in every state the sheet reads: a recorded lead, someone reporting to a lead,
    a finalised one with a manager review and a finaliser, and offshore shares."""
    form_assignment = AppraisalAssignment.query.filter_by(form_id=form_id).first()
    password_hash = hash_password(PASSWORD)
    moment = dt.datetime(2026, 12, 8, 4, 30, tzinfo=dt.timezone.utc)

    def person_with(role, reports_to=None):
        token = uuid4().hex[:8]
        person = User(email=f"sheet-{token}@example.com", first_name="Sheet", last_name=f"Person{token}",
                      emp_id=f"SHEET-{token}", role_id=world["roles"][role].id, project_id=world["project"].id,
                      password_hash=password_hash, first_login=False, is_active=True, reports_to_id=reports_to)
        db.session.add(person)
        db.session.flush()
        return person

    for index in range(count):
        # each person has a lead of their own, so nothing is shared through the session's identity map
        own_lead = person_with("lead")
        person = person_with("coder", own_lead.id)
        kind = index % 3
        assignment = AppraisalAssignment(
            form_id=form_id, project_id=world["project"].id, employee_id=person.id, role_id=world["roles"]["coder"].id,
            role_title=world["roles"]["coder"].title, deadline=form_assignment.deadline,
            status=(IN_PROGRESS, SUBMITTED, FINALISED)[kind],
            first_submitted_at=moment if kind else None, latest_submitted_at=moment if kind else None,
            lead_id=own_lead.id if kind == 1 else None,
            finalised_at=moment if kind == 2 else None, finalised_by_id=own_lead.id if kind == 2 else None)
        db.session.add(assignment)
        db.session.flush()
        if kind == 2:
            db.session.add(AppraisalReview(assignment_id=assignment.id, kind="manager", ratings={}, comments={},
                                           overall_rating=3, suggested_score=3.25))
            db.session.add(_share(assignment.id, submitted=True))
    db.session.commit()


def queries_for(client, form_id):
    statements = []
    listener = lambda *args: statements.append(args[2])  # noqa: E731
    sa_event.listen(db.engine, "before_cursor_execute", listener)
    try:
        status, body = sheet(client, form_id)
    finally:
        sa_event.remove(db.engine, "before_cursor_execute", listener)
    assert status == 200, body
    return len(statements), body["data"]["total"]


def test_the_sheet_takes_the_same_number_of_queries_however_many_rows_it_has(app, world, finalised):
    form_id = finalised["form"]["id"]
    db.session.get(AppraisalAssignment, finalised["done"]).form.lead_review = True  # the lead column reads who people report to
    seed_rows(world, form_id, 3)
    small, small_total = queries_for(finalised["manager"], form_id)
    seed_rows(world, form_id, 12)
    large, large_total = queries_for(finalised["manager"], form_id)
    assert (small_total, large_total) == (5, 17)
    assert large == small


# ---- the export log --------------------------------------------------------------------------------------------------

def logged(action):
    return AppraisalEvent.query.filter_by(action=action).order_by(AppraisalEvent.id).all()


def test_printing_an_employee_sheet_records_who_what_when_and_from_where(app, world, finalised):
    status, body = export(finalised["manager"], {"sheet": "employee", "assignmentId": finalised["done"]})
    assert status == 201, body
    assert body["message"] == ""
    [event] = logged("employee_sheet_exported")
    assert event.actor_id == world["users"]["manager"].id and event.actor_kind == "user"
    assert (event.project_id, event.form_id, event.assignment_id) == (
        world["project"].id, finalised["form"]["id"], finalised["done"])
    assert event.details == {"format": "pdf", "employeeId": world["users"]["coder_a"].id,
                             "employeeName": _name(world["users"]["coder_a"])}
    assert event.ip_address == "127.0.0.1" and event.created_at is not None


def test_exporting_the_project_sheet_records_the_form_and_how_many_rows(app, world, finalised):
    status, body = export(finalised["manager"], {"sheet": "project", "formId": finalised["form"]["id"]})
    assert status == 201, body
    [event] = logged("project_sheet_exported")
    assert event.actor_id == world["users"]["manager"].id
    assert (event.project_id, event.form_id, event.assignment_id) == (world["project"].id, finalised["form"]["id"], None)
    assert event.details == {"format": "excel", "rows": 2}
    assert event.ip_address == "127.0.0.1"


@pytest.mark.parametrize("name", ["lead", "coder_a", "admin", "other_manager"])
def test_a_lead_an_employee_and_anyone_without_access_cannot_log_an_export(app, world, finalised, name):
    db.session.get(AppraisalAssignment, finalised["done"]).lead_id = world["users"]["lead"].id
    db.session.commit()
    client = login(app, world, name)
    assert export(client, {"sheet": "employee", "assignmentId": finalised["done"]})[0] == 403
    assert export(client, {"sheet": "project", "formId": finalised["form"]["id"]})[0] == 403
    assert logged("employee_sheet_exported") == [] and logged("project_sheet_exported") == []


def test_a_super_admin_may_log_an_export(app, world, finalised):
    from app.roles.models import Role, RoleType
    boss = Role.query.join(RoleType).filter(RoleType.code == "super_admin").order_by(Role.id).first()
    world["users"]["admin"].role_id = boss.id
    db.session.commit()
    assert export(login(app, world, "admin"), {"sheet": "employee", "assignmentId": finalised["done"]})[0] == 201


@pytest.mark.parametrize("body, field", [
    ({"sheet": "employee"}, "assignmentId"),
    ({"sheet": "project"}, "formId"),
    ({"sheet": "everything", "formId": 1}, "sheet"),
])
def test_an_export_must_say_which_sheet(app, world, finalised, body, field):
    status, result = export(finalised["manager"], body)
    assert status == 422, result
    assert field in result["data"]["errors"]


def test_exporting_an_unknown_sheet_is_not_found(app, world, finalised):
    assert export(finalised["manager"], {"sheet": "employee", "assignmentId": 0})[0] == 404
    assert export(finalised["manager"], {"sheet": "project", "formId": 0})[0] == 404


def test_exports_are_kept_for_the_audit_trail_but_never_shown_in_the_history(app, world, finalised):
    assert export(finalised["manager"], {"sheet": "employee", "assignmentId": finalised["done"]})[0] == 201
    assert export(finalised["manager"], {"sheet": "project", "formId": finalised["form"]["id"]})[0] == 201
    status, body = finalised["manager"].get(url(finalised["done"], "/history"))
    assert status == 200, body
    shown = {item["action"] for item in body["data"]["items"]}
    assert "appraisal_finalised" in shown
    assert not shown & {"employee_sheet_exported", "project_sheet_exported"}
