"""Appraisals: per-project admin grants, set by a Super Admin on the Access screen."""
from uuid import uuid4

import pytest

from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import Project, User

PASSWORD = "test-password"
GRANTS = "/api/appraisals/grants"
CONTEXT = "/api/appraisals/context"


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    coding = Project.query.filter_by(name="CODING").one()
    rcm = Project.query.filter_by(name="RCM").one()
    roles = {code: Role.query.join(RoleType).filter(RoleType.code == code).first()
             for code in ("super_admin", "admin", "manager", "lead", "employee")}
    password_hash = hash_password(PASSWORD)
    users = {}

    def make(name, role_type, project=None, reports_to=None, active=True):
        user = User(email=f"apg-{token}-{name}@example.com", first_name="Apg", last_name=f"{name}{token}",
                    emp_id=f"APG-{token}-{name}", role_id=roles[role_type].id,
                    project_id=project.id if project else None,
                    reports_to_id=reports_to.id if reports_to else None,
                    password_hash=password_hash, first_login=False, is_active=active)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    manager = make("manager", "manager", coding)
    lead = make("lead", "lead", coding, manager)
    make("employee", "employee", coding, lead)
    make("admin", "admin")
    make("admin2", "admin")
    make("inactive_admin", "admin", active=False)
    make("super_admin", "super_admin")
    make("super_admin2", "super_admin")
    db.session.commit()
    return {"users": users, "coding": coding, "rcm": rcm}


def login(app, user):
    from tests.conftest import ApiClient
    client = ApiClient(app.test_client())
    status, _ = client.login(user.email, PASSWORD)
    assert status == 200
    return client


def as_user(app, world, name):
    return login(app, world["users"][name])


def listed(app, world, project, by="super_admin"):
    status, body = as_user(app, world, by).get(f"{GRANTS}?projectId={project.id}")
    assert status == 200, body
    return {item["userId"]: item for item in body["data"]["items"]}


def set_level(client, project, user, level):
    return client.patch(GRANTS, {"projectId": project.id, "userId": user.id, "level": level})


# ---- listing -----------------------------------------------------------------

def test_lists_every_active_admin_with_no_level_before_any_grant(app, world):
    users = world["users"]
    items = listed(app, world, world["coding"])
    admin = items[users["admin"].id]
    assert admin == {"userId": users["admin"].id, "name": users["admin"].first_name + " " + users["admin"].last_name,
                     "email": users["admin"].email, "empId": users["admin"].emp_id, "level": "none"}
    assert items[users["admin2"].id]["level"] == "none"
    for name in ("inactive_admin", "manager", "lead", "employee", "super_admin"):
        assert users[name].id not in items


# ---- setting, changing and removing ------------------------------------------

def test_setting_a_level_saves_it_and_returns_the_servers_message(app, world):
    users, coding = world["users"], world["coding"]
    status, body = set_level(as_user(app, world, "super_admin"), coding, users["admin"], "write")
    assert status == 200, body
    assert body["message"] == f"{users['admin'].first_name} {users['admin'].last_name} now has Write on CODING."
    assert body["data"]["userId"] == users["admin"].id and body["data"]["level"] == "write"
    assert listed(app, world, coding)[users["admin"].id]["level"] == "write"
    assert listed(app, world, world["rcm"])[users["admin"].id]["level"] == "none"


def test_setting_a_level_again_updates_the_one_grant(app, world):
    from app.appraisals.context.models import ProjectGrant
    users, coding = world["users"], world["coding"]
    client = as_user(app, world, "super_admin")
    assert set_level(client, coding, users["admin"], "read")[0] == 200
    status, body = set_level(client, coding, users["admin"], "create")
    assert status == 200, body
    assert listed(app, world, coding)[users["admin"].id]["level"] == "create"
    assert ProjectGrant.query.filter_by(project_id=coding.id, admin_id=users["admin"].id).count() == 1


def test_choosing_none_removes_the_grant(app, world):
    from app.appraisals.context.models import ProjectGrant
    users, coding = world["users"], world["coding"]
    client = as_user(app, world, "super_admin")
    assert set_level(client, coding, users["admin"], "read")[0] == 200
    status, body = set_level(client, coding, users["admin"], "none")
    assert status == 200, body
    assert body["message"] == f"{users['admin'].first_name} {users['admin'].last_name} no longer has access to CODING."
    assert body["data"]["level"] == "none"
    assert listed(app, world, coding)[users["admin"].id]["level"] == "none"
    assert ProjectGrant.query.filter_by(project_id=coding.id, admin_id=users["admin"].id).count() == 0


def test_any_super_admin_can_manage_grants(app, world):
    users = world["users"]
    status, body = set_level(as_user(app, world, "super_admin2"), world["coding"], users["admin"], "read")
    assert status == 200, body


# ---- who may hold a grant ----------------------------------------------------

@pytest.mark.parametrize("name", ["manager", "lead", "employee", "super_admin2", "inactive_admin"])
def test_only_an_active_admin_can_hold_a_grant(app, world, name):
    from app.appraisals.context.models import ProjectGrant
    status, body = set_level(as_user(app, world, "super_admin"), world["coding"], world["users"][name], "read")
    assert status == 422, body
    assert body["message"] == "Only an active admin can hold appraisal access."
    assert ProjectGrant.query.filter_by(admin_id=world["users"][name].id).count() == 0


def test_unknown_user_is_a_validation_error(app, world):
    client = as_user(app, world, "super_admin")
    status, body = client.patch(GRANTS, {"projectId": world["coding"].id, "userId": 0, "level": "read"})
    assert status == 422, body


def test_unknown_level_is_a_validation_error(app, world):
    status, body = set_level(as_user(app, world, "super_admin"), world["coding"], world["users"]["admin"], "owner")
    assert status == 422, body
    assert "level" in body["data"]["errors"]


def test_unknown_project_is_not_found(app, world):
    client = as_user(app, world, "super_admin")
    assert client.get(f"{GRANTS}?projectId=0")[0] == 404
    assert client.patch(GRANTS, {"projectId": 0, "userId": world["users"]["admin"].id, "level": "read"})[0] == 404


# ---- who may list or change grants -------------------------------------------

@pytest.mark.parametrize("name", ["admin", "manager", "lead", "employee"])
def test_only_a_super_admin_can_list_or_change_grants(app, world, name):
    from app.appraisals.context.models import ProjectGrant
    client = as_user(app, world, name)
    coding = world["coding"]
    status, body = client.get(f"{GRANTS}?projectId={coding.id}")
    assert status == 403, body
    status, body = set_level(client, coding, world["users"]["admin"], "create")
    assert status == 403, body
    assert ProjectGrant.query.filter_by(admin_id=world["users"]["admin"].id).count() == 0


# ---- the admin's context -----------------------------------------------------

def context_projects(app, world, name):
    status, body = as_user(app, world, name).get(CONTEXT)
    assert status == 200, body
    return body["data"]["projects"]


def test_admin_context_lists_exactly_their_granted_projects_with_levels(app, world):
    users, coding, rcm = world["users"], world["coding"], world["rcm"]
    client = as_user(app, world, "super_admin")
    assert set_level(client, rcm, users["admin"], "read")[0] == 200
    assert set_level(client, coding, users["admin"], "create")[0] == 200
    assert set_level(client, rcm, users["admin2"], "write")[0] == 200
    assert context_projects(app, world, "admin") == [
        {"id": coding.id, "name": "CODING", "level": "create"},
        {"id": rcm.id, "name": "RCM", "level": "read"},
    ]
    assert context_projects(app, world, "admin2") == [{"id": rcm.id, "name": "RCM", "level": "write"}]


def test_admin_context_reflects_a_change_straight_away(app, world):
    users, coding = world["users"], world["coding"]
    client = as_user(app, world, "super_admin")
    admin = as_user(app, world, "admin")
    assert set_level(client, coding, users["admin"], "read")[0] == 200
    assert admin.get(CONTEXT)[1]["data"]["projects"] == [{"id": coding.id, "name": "CODING", "level": "read"}]
    assert set_level(client, coding, users["admin"], "write")[0] == 200
    assert admin.get(CONTEXT)[1]["data"]["projects"] == [{"id": coding.id, "name": "CODING", "level": "write"}]
    assert set_level(client, coding, users["admin"], "none")[0] == 200
    assert admin.get(CONTEXT)[1]["data"]["projects"] == []


# ---- events ------------------------------------------------------------------

def grant_events(admin):
    from app.appraisals.events.models import AppraisalEvent
    return [event for event in AppraisalEvent.query.order_by(AppraisalEvent.id).all()
            if (event.details or {}).get("adminId") == admin.id]


def test_grant_change_and_removal_each_record_an_event(app, world):
    users, coding = world["users"], world["coding"]
    client = as_user(app, world, "super_admin")
    for level in ("read", "create", "none"):
        assert set_level(client, coding, users["admin"], level)[0] == 200
    events = grant_events(users["admin"])
    assert [(event.action, event.details["before"], event.details["after"]) for event in events] == [
        ("grant_added", "none", "read"),
        ("grant_changed", "read", "create"),
        ("grant_removed", "create", "none"),
    ]
    for event in events:
        assert event.project_id == coding.id
        assert event.actor_kind == "user" and event.actor_id == users["super_admin"].id
        assert event.ip_address == "127.0.0.1"
        assert event.created_at is not None
        assert event.form_id is None and event.assignment_id is None


def test_setting_the_same_level_again_records_nothing(app, world):
    users, coding = world["users"], world["coding"]
    client = as_user(app, world, "super_admin")
    assert set_level(client, coding, users["admin"], "write")[0] == 200
    assert set_level(client, coding, users["admin"], "write")[0] == 200
    assert set_level(client, coding, users["admin2"], "none")[0] == 200
    assert [event.action for event in grant_events(users["admin"])] == ["grant_added"]
    assert grant_events(users["admin2"]) == []


def test_refused_and_rejected_calls_record_nothing(app, world):
    users, coding = world["users"], world["coding"]
    assert set_level(as_user(app, world, "manager"), coding, users["admin"], "read")[0] == 403
    assert set_level(as_user(app, world, "super_admin"), coding, users["lead"], "read")[0] == 422
    assert grant_events(users["admin"]) == [] and grant_events(users["lead"]) == []
