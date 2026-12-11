"""Appraisals: the demo seed command, ``flask appraisals seed-demo``.

It fills a disposable database with the prototype's fictional people and a sent "Coder quarterly review" with someone
at every status, by driving the real services. It refuses to run without the confirmation flag and a password, on a
configuration that looks like production, or on a database holding appraisal forms it did not create; a second run
changes nothing. Everything is checked through the command's output and the API, signed in as the demo people.
"""
import pytest
from sqlalchemy import func, text

from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications.models import AppraisalNotification
from app.extensions import db
from app.users.models import Project, User
from tests.conftest import ApiClient

PASSWORD = "synthetic-demo-password-42"
CONFIRM = "--confirm-disposable-database"
MANAGER = "lakshmi.manager@example.com"

EXPECTED_STATUSES = {
    "Ananya Rao": "with_lead",
    "Karthik Reddy": "lead_reviewed",
    "Priya Nair": "in_progress",
    "Suresh Kumar": "changes_requested",
    "Divya Menon": "not_started",
    "Rahul Varma": "finalised",
    "Meena Iyer": "not_started",
    "Arjun Das": "submitted",
    "Farhan Ali": "overdue",
    "Neha Joshi": "resubmitted",
    "Vikram Singh": "acknowledged",
}

TABLES = ("appraisal_forms", "appraisal_form_sections", "appraisal_form_questions", "appraisal_assignments",
          "appraisal_answers", "appraisal_reviews", "appraisal_feedback_points", "appraisal_change_requests",
          "appraisal_admin_comments", "appraisal_offshore_shares", "appraisal_offshore_answers",
          "appraisal_project_grants", "appraisal_events", "appraisal_notifications", "roles", "role_features",
          "users", "projects")


def seed(app, *args, env=None):
    result = app.test_cli_runner().invoke(args=["appraisals", "seed-demo", *args], env=env)
    db.session.expire_all()
    return result


def seeded(app):
    result = seed(app, CONFIRM, "--password", PASSWORD)
    assert result.exit_code == 0, result.output
    return result


def signed_in(app, email):
    client = ApiClient(app.test_client())
    status, body = client.login(email, PASSWORD)
    assert status == 200, body
    return client


def snapshot():
    counts = {table: db.session.execute(text(f"SELECT count(*) FROM {table}")).scalar() for table in TABLES}
    hashes = dict(db.session.execute(text("SELECT email, password_hash FROM users WHERE email LIKE '%@example.com'")).all())
    return counts, hashes


def demo_form(client, status):
    project = Project.query.filter_by(name="ORION CODING").one()
    code, body = client.get(f"/api/appraisals/projects/{project.id}/forms?pageSize=100")
    assert code == 200, body
    return [form for form in body["data"]["items"] if form["status"] == status]


def responses(client, form_id):
    code, body = client.get(f"/api/appraisals/forms/{form_id}/assignments?pageSize=100")
    assert code == 200, body
    return {row["name"]: row for row in body["data"]["items"]}


# ---- refusing ------------------------------------------------------------------------------

def test_it_refuses_without_the_confirmation_flag_and_writes_nothing(app):
    before = snapshot()
    result = seed(app, "--password", PASSWORD)
    assert result.exit_code != 0
    assert CONFIRM in result.output
    assert snapshot() == before


def test_it_refuses_without_a_password(app):
    before = snapshot()
    result = seed(app, CONFIRM, env={"APPRAISAL_DEMO_PASSWORD": ""})
    assert result.exit_code != 0
    assert "password" in result.output.lower()
    assert snapshot() == before


def test_it_takes_the_password_from_the_environment(app):
    result = seed(app, CONFIRM, env={"APPRAISAL_DEMO_PASSWORD": PASSWORD})
    assert result.exit_code == 0, result.output
    signed_in(app, MANAGER)


def test_it_refuses_a_database_holding_a_form_it_did_not_create(app):
    project = Project.query.filter_by(name="CODING").one()
    superadmin = User.query.filter_by(emp_id="SUPERADMIN").one()
    db.session.add(AppraisalForm(project_id=project.id, title="Someone's real form", source="blank", fy_start_month=4,
                                 created_by_id=superadmin.id, updated_by_id=superadmin.id))
    db.session.commit()
    before = snapshot()
    result = seed(app, CONFIRM, "--password", PASSWORD)
    assert result.exit_code != 0
    assert "did not create" in result.output
    assert snapshot() == before


@pytest.mark.parametrize("setting, value", [
    ("MAIL_VALIDATE_CONFIG", True),
    ("FRONTEND_LOGIN_URL", "https://portal.example.com/login"),
])
def test_it_refuses_a_configuration_that_looks_like_production(app, monkeypatch, setting, value):
    monkeypatch.setitem(app.config, setting, value)
    before = snapshot()
    result = seed(app, CONFIRM, "--password", PASSWORD)
    assert result.exit_code != 0
    assert "production" in result.output
    assert snapshot() == before


# ---- seeding -------------------------------------------------------------------------------

def test_the_sent_form_has_someone_at_every_status(app):
    seeded(app)
    manager = signed_in(app, MANAGER)
    [sent] = demo_form(manager, "sent")
    assert sent["title"] == "Coder quarterly review"
    rows = responses(manager, sent["id"])
    assert {name: row["displayStatus"] for name, row in rows.items()} == EXPECTED_STATUSES
    assert {row["role"] for row in rows.values()} == {"Coder", "Lead", "QA analyst"}

    code, body = manager.get(f"/api/appraisals/forms/{sent['id']}")
    assert body["data"]["leadReview"] is True


def test_it_seeds_a_closed_earlier_form_and_a_draft(app):
    seeded(app)
    manager = signed_in(app, MANAGER)
    [closed] = demo_form(manager, "closed")
    [draft] = demo_form(manager, "draft")
    [sent] = demo_form(manager, "sent")
    assert closed["period"]["start"] < sent["period"]["start"]
    assert closed["progress"]["finalised"] >= 1
    assert draft["title"]


def test_the_people_who_reached_a_status_did_so_through_the_application(app):
    """Every status past "not started" has the events the real actions record, and the notices they send."""
    seeded(app)
    actions = {action for (action,) in db.session.query(AppraisalEvent.action).distinct()}
    assert {"form_created", "form_sent", "answers_started", "answers_submitted", "lead_review_sent",
            "lead_review_skipped", "changes_requested", "answers_resubmitted", "appraisal_finalised",
            "appraisal_acknowledged", "admin_comment_added", "offshore_shared", "offshore_link_opened",
            "offshore_code_verified", "offshore_review_submitted", "grant_added", "form_closed"} <= actions
    karthik = User.query.filter_by(email="karthik.coder@example.com").one()
    assert AppraisalNotification.query.filter_by(recipient_id=karthik.id).count() >= 1
    # Karthik's notices are settled (he submitted this quarter's form; last quarter's was closed), the manager's are not.
    code, body = signed_in(app, MANAGER).get("/api/appraisals/notifications")
    assert code == 200
    assert body["data"]["total"] >= 1


def test_karthik_has_an_admin_comment_and_a_submitted_offshore_review_and_arjun_a_pending_link(app):
    seeded(app)
    manager = signed_in(app, MANAGER)
    [sent] = demo_form(manager, "sent")
    rows = responses(manager, sent["id"])

    code, body = manager.get(f"/api/appraisals/assignments/{rows['Karthik Reddy']['id']}")
    assert [comment["text"] for comment in body["data"]["adminComments"]["items"]]
    code, body = manager.get(f"/api/appraisals/assignments/{rows['Karthik Reddy']['id']}/offshore-shares")
    assert [share["status"] for share in body["data"]["items"]] == ["submitted"]
    code, body = manager.get(f"/api/appraisals/assignments/{rows['Arjun Das']['id']}/offshore-shares")
    assert [share["status"] for share in body["data"]["items"]] == ["link_sent"]


def test_each_admin_has_their_level_and_the_super_admin_sees_the_project(app):
    seeded(app)
    project = Project.query.filter_by(name="ORION CODING").one()
    levels = {}
    for email in ("nisha.admin@example.com", "ravi.admin@example.com", "imran.admin@example.com",
                  "pooja.admin@example.com", "demo.superadmin@example.com"):
        code, body = signed_in(app, email).get("/api/appraisals/context")
        assert code == 200, body
        levels[email] = {p["name"]: p["level"] for p in body["data"]["projects"]}.get(project.name, "none")
    assert levels == {"nisha.admin@example.com": "read", "ravi.admin@example.com": "write",
                      "imran.admin@example.com": "create", "pooja.admin@example.com": "none",
                      "demo.superadmin@example.com": "read"}


def test_roles_the_seed_creates_can_reach_appraisals(app):
    seeded(app)
    starter = db.session.execute(text(
        "SELECT feature_id, can_read, can_write FROM role_features rf JOIN roles r ON r.id = rf.role_id "
        "WHERE r.title = 'Employee' ORDER BY feature_id")).all()
    for title in ("Coder", "QA analyst"):
        rows = db.session.execute(text(
            "SELECT feature_id, can_read, can_write FROM role_features rf JOIN roles r ON r.id = rf.role_id "
            "WHERE r.title = :title ORDER BY feature_id"), {"title": title}).all()
        assert rows == starter
    code, body = signed_in(app, "divya.coder@example.com").get("/api/appraisals/my/assignments")
    assert code == 200, body
    assert body["data"]["total"] == 1


def test_it_prints_the_sign_in_emails_and_never_the_password(app):
    result = seeded(app)
    assert MANAGER in result.output
    assert "farhan.qa@example.com" in result.output
    assert PASSWORD not in result.output


def test_the_demo_people_are_fictional(app):
    seeded(app)
    people = User.query.filter(User.email.like("%@example.com"), User.emp_id.like("DEMO-%")).all()
    assert len(people) >= 17
    assert all(person.email.endswith("@example.com") for person in people)


# ---- running twice -------------------------------------------------------------------------

def test_a_second_run_changes_nothing(app):
    seeded(app)
    before = snapshot()
    last_event = db.session.query(func.max(AppraisalEvent.id)).scalar()
    result = seeded(app)
    assert "already" in result.output
    assert snapshot() == before
    assert db.session.query(func.max(AppraisalEvent.id)).scalar() == last_event
