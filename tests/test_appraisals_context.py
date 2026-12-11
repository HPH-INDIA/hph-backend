"""Appraisals: the feature seed and the context call that tells the browser what each person can do."""
from uuid import uuid4

import pytest

from app.encryption.passwords import hash_password
from app.extensions import db
from app.features.models import Feature
from app.roles.models import Role, RoleType, role_features
from app.users.models import Project, User

PASSWORD = "test-password"
CONTEXT = "/api/appraisals/context"


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    coding = Project.query.filter_by(name="CODING").one()
    roles = {code: Role.query.join(RoleType).filter(RoleType.code == code).first()
             for code in ("super_admin", "admin", "manager", "lead", "employee", "client")}
    password_hash = hash_password(PASSWORD)
    users = {}

    def make(name, role_id, project, reports_to=None):
        user = User(email=f"apr-{token}-{name}@example.com", first_name="Apr", last_name=f"{name}{token}",
                    emp_id=f"APR-{token}-{name}", role_id=role_id, project_id=project.id if project else None,
                    reports_to_id=reports_to.id if reports_to else None,
                    password_hash=password_hash, first_login=False, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    manager = make("manager", roles["manager"].id, coding)
    lead = make("lead", roles["lead"].id, coding, manager)
    make("employee", roles["employee"].id, coding, lead)
    make("admin", roles["admin"].id, None)
    make("super_admin", roles["super_admin"].id, None)
    if roles["client"] is None:
        roles["client"] = Role(role_type_id=RoleType.query.filter_by(code="client").one().id, title=f"Client {token}")
        db.session.add(roles["client"])
    no_feature_role = Role(role_type_id=roles["manager"].role_type_id, title=f"Manager without appraisals {token}")
    db.session.add(no_feature_role)
    db.session.flush()
    make("client", roles["client"].id, coding)
    make("manager_without_feature", no_feature_role.id, coding)
    db.session.commit()
    return {"users": users, "coding": coding}


def login(app, user):
    from tests.conftest import ApiClient
    client = ApiClient(app.test_client())
    status, _ = client.login(user.email, PASSWORD)
    assert status == 200
    return client


def context_for(app, world, name):
    status, body = login(app, world["users"][name]).get(CONTEXT)
    assert status == 200, body
    return body["data"]


def project_entry(project, level):
    return {"id": project.id, "name": project.name, "level": level}


NO_BADGES = {"reviewsWaiting": 0, "formsToFill": 0, "unreadNotices": 0}


# ---- feature seed ------------------------------------------------------------

def test_feature_is_seeded_for_every_role_type_except_client(app):
    feature = Feature.query.filter_by(codename="appraisals").one()
    assert feature.title == "Project appraisal" and feature.active
    rows = db.session.execute(
        db.select(RoleType.code, role_features.c.can_read, role_features.c.can_write)
        .select_from(role_features).join(Role, Role.id == role_features.c.role_id)
        .join(RoleType, RoleType.id == Role.role_type_id).where(role_features.c.feature_id == feature.id)).all()
    granted = {code for code, can_read, can_write in rows if can_read and can_write}
    assert granted == {"super_admin", "admin", "manager", "lead", "employee"}
    assert all(code != "client" for code, _, _ in rows)


# ---- context: what each role type gets ---------------------------------------

def test_manager_gets_their_project_with_full_control(app, world):
    data = context_for(app, world, "manager")
    assert data["roleType"] == "manager"
    assert data["projects"] == [project_entry(world["coding"], "manager")]
    assert data["reviewsAsLead"] is False
    assert data["mayHaveOwnAssignments"] is False
    assert data["canManageGrants"] is False
    assert data["badges"] == NO_BADGES


def test_lead_gets_their_project_and_reviews_as_lead(app, world):
    data = context_for(app, world, "lead")
    assert data["projects"] == [project_entry(world["coding"], "lead")]
    assert data["reviewsAsLead"] is True
    assert data["mayHaveOwnAssignments"] is True
    assert data["canManageGrants"] is False
    assert data["badges"] == NO_BADGES


def test_employee_may_have_assignments_of_their_own(app, world):
    data = context_for(app, world, "employee")
    assert data["projects"] == []
    assert data["reviewsAsLead"] is False
    assert data["mayHaveOwnAssignments"] is True
    assert data["canManageGrants"] is False
    assert data["badges"] == NO_BADGES


def test_super_admin_reads_every_project_and_manages_grants(app, world):
    data = context_for(app, world, "super_admin")
    expected = [project_entry(project, "read") for project in Project.query.order_by(Project.name, Project.id).all()]
    assert len(expected) >= 2
    assert data["projects"] == expected
    assert data["canManageGrants"] is True
    assert data["reviewsAsLead"] is False and data["mayHaveOwnAssignments"] is False
    assert data["badges"] == NO_BADGES


def test_admin_without_grants_gets_no_projects(app, world):
    data = context_for(app, world, "admin")
    assert data["roleType"] == "admin"
    assert data["projects"] == []
    assert data["canManageGrants"] is False
    assert data["reviewsAsLead"] is False and data["mayHaveOwnAssignments"] is False
    assert data["badges"] == NO_BADGES


# ---- context: who is refused -------------------------------------------------

def test_client_is_refused(app, world):
    status, body = login(app, world["users"]["client"]).get(CONTEXT)
    assert status == 403, body


def test_role_without_the_feature_is_refused(app, world):
    status, body = login(app, world["users"]["manager_without_feature"]).get(CONTEXT)
    assert status == 403, body


def test_signed_out_caller_is_refused(app):
    from tests.conftest import ApiClient
    status, _ = ApiClient(app.test_client()).get(CONTEXT)
    assert status == 401
