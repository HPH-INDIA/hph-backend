"""Appraisals: a sent form's responses list (counts, filter tabs, role filter, search and paging)
and the manager's "waiting for review" badge.

Nobody can submit through the API yet, so each test puts assignments into the status it needs
directly in the database.
"""
import datetime as dt
from uuid import uuid4

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.forms import services as form_services
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType, role_features
from app.users.models import Project, User

PASSWORD = "test-password"
INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
TODAY = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
SUBMITTED_AT = dt.datetime(2026, 12, 9, 11, 30, tzinfo=INDIA)

# One person per stored status, named after it.
STATUSES = ("not_started", "in_progress", "submitted", "with_lead", "lead_reviewed", "changes_requested",
            "resubmitted", "finalised", "acknowledged")
NOT_SUBMITTED = {"not_started", "in_progress"}


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    project = Project(name=f"RSP-{token}")
    other = Project(name=f"RSP-other-{token}")
    db.session.add_all([project, other])
    db.session.flush()
    types = {code: RoleType.query.filter_by(code=code).one()
             for code in ("super_admin", "admin", "manager", "lead", "employee")}
    roles = {
        "coder": Role(title=f"Coder {token}", role_type_id=types["employee"].id),
        "qc": Role(title=f"QC {token}", role_type_id=types["employee"].id),
        "lead": Role(title=f"Team lead {token}", role_type_id=types["lead"].id),
        "manager": Role(title=f"Manager {token}", role_type_id=types["manager"].id),
        "admin": Role(title=f"Admin {token}", role_type_id=types["admin"].id),
        "super_admin": Role(title=f"Super admin {token}", role_type_id=types["super_admin"].id),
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

    def make(name, role, project_=project, first="Rsp"):
        user = User(email=f"rsp-{token}-{name}@example.com", first_name=first, last_name=f"{name}{token}",
                    emp_id=f"RSP-{token}-{name}", role_id=roles[role].id,
                    project_id=project_.id if project_ is not None else None, password_hash=password_hash,
                    first_login=False, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    make("manager", "manager")
    make("second_manager", "manager")
    make("lead", "lead")
    for status in STATUSES:
        make(status, "coder")
    make("qc", "qc", first="Quinn")
    make("other_manager", "manager", project_=other)
    make("admin", "admin", project_=None)
    make("super_admin", "super_admin", project_=None)
    db.session.add(ProjectGrant(project_id=project.id, admin_id=users["admin"].id, level="create"))
    db.session.commit()
    return {"users": users, "roles": roles, "project": project, "other": other, "token": token}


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


def sent_form(client, world, people):
    """A form sent (10-day window, closing 18 Dec 2026) to `people`, by name."""
    status, body = client.post(f"/api/appraisals/projects/{world['project'].id}/forms", {})
    assert status == 201, body
    form = body["data"]
    document = {"title": "Coder quarterly review", "description": None,
                "sections": [{"key": form["sections"][0]["key"], "title": "Section 1",
                              "questions": [{"key": "q_1", "type": "short", "label": "Your best work"}]}]}
    status, body = client._write("put", f"/api/appraisals/forms/{form['id']}", document)
    assert status == 200, body
    status, body = client.post(f"/api/appraisals/forms/{form['id']}/send",
                               {"roleIds": [], "userIds": [world["users"][name].id for name in people]})
    assert status == 200, body
    return body["data"]


def set_statuses(form, world, statuses):
    """Put each named person's assignment into a status; anyone past "not submitted" gets a submission time."""
    for name, status in statuses.items():
        assignment = AppraisalAssignment.query.filter_by(form_id=form["id"],
                                                         employee_id=world["users"][name].id).one()
        assignment.status = status
        if status not in NOT_SUBMITTED:
            assignment.first_submitted_at = assignment.latest_submitted_at = SUBMITTED_AT
    db.session.commit()


def every_status_form(client, world):
    form = sent_form(client, world, [*STATUSES, "qc"])
    set_statuses(form, world, {status: status for status in STATUSES} | {"qc": "submitted"})
    return form


def responses(client, form, query=""):
    status, body = client.get(f"/api/appraisals/forms/{form['id']}/assignments{query}")
    assert status == 200, body
    return body["data"]


def names(data, world):
    by_id = {user.id: name for name, user in world["users"].items()}
    return [by_id[row["employeeId"]] for row in data["items"]]


# ---- counts ------------------------------------------------------------------

def test_counts_cover_every_status(app, world):
    client = login(app, world, "manager")
    data = responses(client, every_status_form(client, world))
    assert data["counts"] == {"sent": 10, "notSubmitted": 2, "waitingForReview": 4, "changesRequested": 1,
                              "finalised": 2, "withLead": 1, "sentToManager": 4}


# The tiles a lead sees on "My team's reviews"; every person sent the form is in exactly one.
LEAD_TILES = ("notSubmitted", "withLead", "sentToManager", "changesRequested", "finalised")


def test_a_leads_tiles_count_every_person_of_their_team_once(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    lead = world["users"]["lead"]
    for assignment in AppraisalAssignment.query.filter_by(form_id=form["id"]):
        assignment.lead_id = lead.id
    db.session.commit()
    data = responses(login(app, world, "lead"), form)
    assert data["asLead"] is True
    counts = data["counts"]
    assert counts["sent"] == 10
    assert sum(counts[tile] for tile in LEAD_TILES) == counts["sent"]
    # Past the lead and not finalised or back with the employee: submitted, lead reviewed and resubmitted.
    assert counts["sentToManager"] == 4


def test_a_form_nobody_has_answered_counts_everyone_as_not_submitted(app, world):
    client = login(app, world, "manager")
    data = responses(client, sent_form(client, world, ["not_started", "in_progress", "qc"]))
    assert data["counts"] == {"sent": 3, "notSubmitted": 3, "waitingForReview": 0, "changesRequested": 0,
                              "finalised": 0, "withLead": 0, "sentToManager": 0}


# ---- filter tabs -------------------------------------------------------------

@pytest.mark.parametrize("tab, expected", [
    ("all", {*STATUSES, "qc"}),
    ("review", {"submitted", "lead_reviewed", "resubmitted", "qc"}),
    ("pending", {"not_started", "in_progress"}),
    ("changes", {"changes_requested"}),
    ("finalised", {"finalised", "acknowledged"}),
])
def test_each_tab_lists_the_people_in_it(app, world, tab, expected):
    client = login(app, world, "manager")
    data = responses(client, every_status_form(client, world), f"?filter={tab}")
    assert set(names(data, world)) == expected
    assert data["total"] == len(expected)


def test_each_tile_matches_its_tab(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    counts = responses(client, form)["counts"]
    for tab, tile in (("all", "sent"), ("pending", "notSubmitted"), ("review", "waitingForReview"),
                      ("changes", "changesRequested"), ("finalised", "finalised")):
        assert responses(client, form, f"?filter={tab}")["total"] == counts[tile], tab


def test_an_unknown_tab_is_refused(app, world):
    client = login(app, world, "manager")
    form = sent_form(client, world, ["qc"])
    status, body = client.get(f"/api/appraisals/forms/{form['id']}/assignments?filter=everyone")
    assert status == 422, body


# ---- role filter and search --------------------------------------------------

def test_the_role_filter_narrows_rows_and_counts(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    data = responses(client, form, f"?roleId={world['roles']['qc'].id}")
    assert names(data, world) == ["qc"]
    assert data["counts"] == {"sent": 1, "notSubmitted": 0, "waitingForReview": 1, "changesRequested": 0,
                              "finalised": 0, "withLead": 0, "sentToManager": 1}


def test_the_role_filter_offers_each_role_on_the_form(app, world):
    client = login(app, world, "manager")
    data = responses(client, every_status_form(client, world))
    roles = world["roles"]
    assert data["roles"] == sorted([{"id": roles["coder"].id, "title": roles["coder"].title},
                                    {"id": roles["qc"].id, "title": roles["qc"].title}],
                                   key=lambda role: role["title"])


def test_search_matches_part_of_a_name_in_any_case(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    data = responses(client, form, "?search=qUINN")
    assert names(data, world) == ["qc"]
    assert data["counts"]["sent"] == 1


def test_search_matches_the_full_name(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    data = responses(client, form, f"?search=Rsp%20finalised{world['token']}")
    assert names(data, world) == ["finalised"]


def test_search_matches_an_employee_id(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    data = responses(client, form, f"?search=RSP-{world['token']}-with_lead")
    assert names(data, world) == ["with_lead"]


def test_tab_role_and_search_combine_and_counts_follow_role_and_search(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    data = responses(client, form, f"?filter=finalised&roleId={world['roles']['coder'].id}&search=ack")
    assert names(data, world) == ["acknowledged"]
    assert data["counts"] == {"sent": 1, "notSubmitted": 0, "waitingForReview": 0, "changesRequested": 0,
                              "finalised": 1, "withLead": 0, "sentToManager": 0}


def test_a_filter_with_nobody_in_it_is_empty(app, world):
    client = login(app, world, "manager")
    form = sent_form(client, world, ["not_started"])
    data = responses(client, form, "?filter=finalised")
    assert data["items"] == [] and data["total"] == 0


# ---- paging ------------------------------------------------------------------

def test_rows_are_paged_by_name(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    everyone = names(responses(client, form), world)
    first = responses(client, form, "?page=1&pageSize=4")
    second = responses(client, form, "?page=2&pageSize=4")
    third = responses(client, form, "?page=3&pageSize=4")
    assert (first["page"], first["pageSize"], first["total"]) == (1, 4, 10)
    assert names(first, world) + names(second, world) + names(third, world) == everyone
    assert len(names(third, world)) == 2
    assert third["counts"]["sent"] == 10


def test_rows_are_ordered_by_name(app, world):
    client = login(app, world, "manager")
    rows = responses(client, every_status_form(client, world))["items"]
    assert [row["name"] for row in rows] == sorted(row["name"] for row in rows)


# ---- each row ----------------------------------------------------------------

def test_a_row_shows_the_person_role_status_and_submission(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    rows = {row["employeeId"]: row for row in responses(client, form)["items"]}
    coder = world["users"]["submitted"]
    row = rows[coder.id]
    assignment = AppraisalAssignment.query.filter_by(form_id=form["id"], employee_id=coder.id).one()
    assert row == {
        "id": assignment.id, "employeeId": coder.id, "name": f"Rsp submitted{world['token']}", "empId": coder.emp_id,
        "roleId": world["roles"]["coder"].id, "role": world["roles"]["coder"].title,
        "status": "submitted", "displayStatus": "submitted", "submittedAt": "2026-12-09T11:30:00+05:30",
        "deadline": "2026-12-18T23:59:00+05:30", "canOpen": True, "canReview": True, "canRemind": False, "lead": None,
        "offshore": {"in": 0, "sent": 0}, "closed": False, "employeeChange": None,
    }
    waiting = rows[world["users"]["not_started"].id]
    assert waiting["submittedAt"] is None and waiting["canOpen"] is False and waiting["canReview"] is False


def test_review_is_offered_only_for_responses_waiting_on_the_manager(app, world):
    client = login(app, world, "manager")
    by_id = {user.id: name for name, user in world["users"].items()}
    rows = responses(client, every_status_form(client, world))["items"]
    review = {by_id[row["employeeId"]] for row in rows if row["canReview"]}
    open_ = {by_id[row["employeeId"]] for row in rows if row["canOpen"] and not row["canReview"]}
    assert review == {"submitted", "lead_reviewed", "resubmitted", "qc"}
    assert open_ == {"with_lead", "changes_requested", "finalised", "acknowledged"}


def test_once_the_deadline_passes_unsubmitted_and_reopened_rows_show_overdue(app, world, clock):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    clock.now = dt.datetime(2026, 12, 19, 0, 1, tzinfo=INDIA)
    rows = {row["employeeId"]: row for row in responses(client, form)["items"]}
    shown = {name: rows[world["users"][name].id]["displayStatus"] for name in STATUSES}
    assert shown == {status: "overdue" if status in ("not_started", "in_progress", "changes_requested") else status
                     for status in STATUSES}
    assert rows[world["users"]["in_progress"].id]["status"] == "in_progress"


def test_on_the_deadline_itself_nothing_is_overdue(app, world, clock):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    clock.now = dt.datetime(2026, 12, 18, 23, 59, tzinfo=INDIA)
    rows = responses(client, form)["items"]
    assert all(row["displayStatus"] == row["status"] for row in rows)


def test_overdue_people_still_count_as_not_submitted(app, world, clock):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    clock.now = dt.datetime(2026, 12, 20, tzinfo=INDIA)
    data = responses(client, form, "?filter=pending")
    assert set(names(data, world)) == {"not_started", "in_progress"}
    assert data["counts"]["notSubmitted"] == 2


# ---- who may see it ----------------------------------------------------------

def test_a_second_manager_of_the_project_sees_the_list(app, world):
    form = every_status_form(login(app, world, "manager"), world)
    assert responses(login(app, world, "second_manager"), form)["total"] == 10


@pytest.mark.parametrize("name", ["other_manager", "submitted"])
def test_anyone_without_access_to_the_project_is_refused(app, world, name):
    form = sent_form(login(app, world, "manager"), world, ["submitted"])
    status, body = login(app, world, name).get(f"/api/appraisals/forms/{form['id']}/assignments")
    assert status == 403, body


def test_a_lead_of_the_project_gets_only_their_team_which_here_is_nobody(app, world):
    form = sent_form(login(app, world, "manager"), world, ["submitted"])
    data = responses(login(app, world, "lead"), form)
    assert data["asLead"] is True and data["items"] == [] and data["counts"]["sent"] == 0


def test_an_unknown_form_is_not_found(app, world):
    status, body = login(app, world, "manager").get("/api/appraisals/forms/0/assignments")
    assert status == 404, body


# ---- the sidebar badge -------------------------------------------------------

def badges(client):
    status, body = client.get("/api/appraisals/context")
    assert status == 200, body
    return body["data"]["badges"]


def test_the_managers_badge_counts_responses_waiting_for_review_across_sent_forms(app, world):
    client = login(app, world, "manager")
    every_status_form(client, world)
    second = sent_form(client, world, ["qc", "lead"])
    set_statuses(second, world, {"qc": "resubmitted", "lead": "with_lead"})
    assert badges(client)["reviewsWaiting"] == 5
    assert badges(login(app, world, "second_manager"))["reviewsWaiting"] == 5


def test_the_badge_is_zero_for_another_projects_manager_and_for_non_managers(app, world):
    every_status_form(login(app, world, "manager"), world)
    for name in ("other_manager", "lead", "admin", "super_admin", "submitted"):
        assert badges(login(app, world, name))["reviewsWaiting"] == 0, name


def test_a_closed_form_does_not_count_towards_the_badge(app, world):
    client = login(app, world, "manager")
    form = every_status_form(client, world)
    from app.appraisals.forms.models import AppraisalForm
    db.session.get(AppraisalForm, form["id"]).status = "closed"
    db.session.commit()
    assert badges(client)["reviewsWaiting"] == 0
