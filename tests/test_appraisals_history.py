"""Appraisals: the history of one appraisal, filtered for who is reading it, and the view events recorded when a
response is opened."""
import pytest

from app.appraisals.events import services as events
from app.appraisals.events.models import AppraisalEvent
from app.extensions import db
from tests.test_appraisals_assign_send import login, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import (  # noqa: F401  (clock and submitted are fixtures)
    COMPLETE, clock, finalise, grant, save_review, submitted, url)


def history(client, assignment_id):
    return client.get(url(assignment_id, "/history"))


def items(client, assignment_id):
    status, body = history(client, assignment_id)
    assert status == 200, body
    return body["data"]["items"]


def actions(client, assignment_id):
    return [item["action"] for item in items(client, assignment_id)]


def name(world, who):
    user = world["users"][who]
    return f"{user.first_name} {user.last_name}"


def add_event(assignment_id, action, actor=None, **kwargs):
    from app.appraisals.assignments.models import AppraisalAssignment
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    events.record(action, actor, project=assignment.project_id, form=assignment.form_id, assignment=assignment,
                  ip_address="10.0.0.9", **kwargs)
    db.session.commit()


# ---- what the manager sees -----------------------------------------------------------------

def test_the_manager_sees_what_happened_newest_first_with_who_and_when(app, world, submitted):
    data = items(submitted["manager"], submitted["id"])
    assert [item["action"] for item in data] == ["answers_submitted", "answers_started", "form_sent"]
    submitted_row, _, sent = data
    assert submitted_row["actor"] == {"kind": "user", "name": name(world, "coder_a")}
    assert submitted_row["details"] == {"version": 1, "status": "submitted"}
    assert sent["actor"] == {"kind": "user", "name": name(world, "manager")}
    assert sent["details"]["people"] == 2 and sent["details"]["deadline"]
    assert all(item["at"] and item["id"] for item in data)


def test_admin_and_offshore_entries_are_in_the_full_history_and_an_offshore_reviewer_is_named(app, world, submitted):
    add_event(submitted["id"], "admin_comment_added", world["users"]["admin"])
    add_event(submitted["id"], "offshore_review_submitted", actor_email="j.miller@example.com",
              details={"reviewerName": "J. Miller"})
    data = items(submitted["manager"], submitted["id"])
    assert [item["action"] for item in data][:2] == ["offshore_review_submitted", "admin_comment_added"]
    assert data[0]["actor"] == {"kind": "offshore", "name": "J. Miller"}
    assert data[1]["actor"] == {"kind": "user", "name": name(world, "admin")}


def test_an_offshore_reviewer_without_a_recorded_name_is_shown_by_email(app, world, submitted):
    add_event(submitted["id"], "offshore_link_opened", actor_email="j.miller@example.com")
    actor = items(submitted["manager"], submitted["id"])[0]["actor"]
    assert actor == {"kind": "offshore", "name": "j.miller@example.com"}


def test_a_system_action_has_no_actor_name(app, world, submitted):
    add_event(submitted["id"], "reminder_sent", details={"trigger": "schedule"})
    assert items(submitted["manager"], submitted["id"])[0]["actor"] == {"kind": "system", "name": None}


@pytest.mark.parametrize("level", ["read", "write", "create"])
def test_an_admin_with_any_grant_sees_the_full_history(app, world, submitted, level):
    grant(world, level)
    add_event(submitted["id"], "admin_comment_added", world["users"]["admin"])
    assert actions(login(app, world, "admin"), submitted["id"])[0] == "admin_comment_added"


def test_the_employees_lead_sees_the_history_without_admin_or_offshore_entries(app, world, submitted):
    coder = world["users"]["coder_a"]
    coder.reports_to_id = world["users"]["lead"].id
    db.session.commit()
    add_event(submitted["id"], "admin_comment_added", world["users"]["admin"])
    add_event(submitted["id"], "offshore_shared", world["users"]["manager"], details={"reviewerName": "J. Miller"})
    add_event(submitted["id"], "offshore_review_submitted", actor_email="j.miller@example.com")
    add_event(submitted["id"], "lead_review_sent", world["users"]["lead"])
    add_event(submitted["id"], "something_new", world["users"]["manager"])
    lead = login(app, world, "lead")
    assert actions(lead, submitted["id"]) == ["lead_review_sent", "answers_submitted", "answers_started", "form_sent"]
    # A full viewer sees the unclassified action too.
    assert actions(submitted["manager"], submitted["id"])[0] == "something_new"


def make_lead(world):
    coder = world["users"]["coder_a"]
    coder.reports_to_id = world["users"]["lead"].id
    db.session.commit()


def test_the_employees_lead_never_receives_the_managers_overall_rating_or_suggested_score(app, world, submitted):
    make_lead(world)
    save_review(submitted["manager"], submitted["id"], {**COMPLETE, "overallRating": 4})
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 200, body
    lead_items = items(login(app, world, "lead"), submitted["id"])
    finalised = next(item for item in lead_items if item["action"] == "appraisal_finalised")
    assert finalised["details"] == {}
    # The manager still reads them.
    manager_finalised = items(submitted["manager"], submitted["id"])[0]
    assert set(manager_finalised["details"]) == {"overallRating", "suggestedScore"}


# Every detail key each action records, as a full viewer receives it.
FULL_DETAIL_KEYS = {
    "form_sent": {"people", "window", "deadline", "scheduledFor", "skipped"},
    "form_closed": {"finalised", "locked", "total"},
    "answers_started": {"version"},
    "answers_submitted": {"version", "status"},
    "answers_resubmitted": {"version", "round", "status"},
    "reminder_sent": {"trigger", "daysBefore", "dueDate", "round"},
    "deadline_extended": {"oldDeadline", "newDeadline", "reason", "everyone"},
    "changes_requested": {"round", "questions", "questionKeys", "dueAt", "version"},
    "lead_review_sent": {"leadId", "rated"},
    "lead_review_skipped": {"leadId", "reason"},
    "appraisal_finalised": {"overallRating", "suggestedScore"},
    "appraisal_acknowledged": {"comment"},
    "admin_comment_added": {"commentId", "level"},
    "offshore_shared": {"shareId", "reviewerName", "reviewerEmail", "sections", "expiresAt"},
    "offshore_link_resent": {"shareId", "reviewerName", "reviewerEmail"},
    "offshore_revoked": {"shareId", "reviewerName", "reviewerEmail", "reason"},
    "offshore_reminder_sent": {"shareId", "reviewerName", "reviewerEmail", "expiresAt"},
    "offshore_link_opened": {"shareId", "reviewerName"},
    "offshore_code_resent": {"shareId", "reviewerName"},
    "offshore_code_failed": {"shareId", "reviewerName", "attempts"},
    "offshore_link_locked": {"shareId", "reviewerName", "lockedUntil"},
    "offshore_code_verified": {"shareId", "reviewerName"},
    "offshore_review_submitted": {"shareId", "reviewerName", "rating"},
}

# Exactly the detail keys a lead receives for each action in their history. Nothing of the manager's review
# (overall rating, suggested score), nor the employee's reply to it, nor names of people outside the lead's team,
# nor counts across the whole form.
LEAD_DETAIL_KEYS = {
    "form_sent": {"people", "window", "deadline", "scheduledFor"},
    "form_closed": set(),
    "answers_started": {"version"},
    "answers_submitted": {"version", "status"},
    "answers_resubmitted": {"version", "round", "status"},
    "reminder_sent": {"trigger", "daysBefore", "dueDate", "round"},
    "deadline_extended": {"oldDeadline", "newDeadline", "reason", "everyone"},
    "changes_requested": {"round", "questions", "questionKeys", "dueAt", "version"},
    "lead_review_sent": {"leadId", "rated"},
    "lead_review_skipped": {"leadId", "reason"},
    "appraisal_finalised": set(),
    "appraisal_acknowledged": set(),
}


def _every_key(action):
    return {key: 1 for key in FULL_DETAIL_KEYS[action] | {"somethingUnlisted"}}


def _received(client, assignment_id):
    received = {}
    for item in items(client, assignment_id):  # newest first: the events added by the test
        received.setdefault(item["action"], set(item["details"]))
    return received


def test_each_action_carries_to_a_lead_exactly_the_detail_keys_listed_for_a_lead(app, world, submitted):
    make_lead(world)
    for action in FULL_DETAIL_KEYS:
        add_event(submitted["id"], action, world["users"]["manager"], details=_every_key(action))
    assert _received(login(app, world, "lead"), submitted["id"]) == LEAD_DETAIL_KEYS


def test_each_action_carries_to_a_full_viewer_only_its_listed_detail_keys(app, world, submitted):
    for action in FULL_DETAIL_KEYS:
        add_event(submitted["id"], action, world["users"]["manager"], details=_every_key(action))
    add_event(submitted["id"], "something_new", world["users"]["manager"], details={"secret": 1})
    received = _received(submitted["manager"], submitted["id"])
    assert received.pop("something_new") == set()
    assert received == FULL_DETAIL_KEYS


def test_the_lead_fixed_on_the_assignment_reads_its_history(app, world, submitted):
    from app.appraisals.assignments.models import AppraisalAssignment
    db.session.get(AppraisalAssignment, submitted["id"]).lead_id = world["users"]["lead"].id
    db.session.commit()
    assert history(login(app, world, "lead"), submitted["id"])[0] == 200


def test_a_lead_who_is_not_the_employees_lead_has_no_history(app, world, submitted):
    assert history(login(app, world, "lead"), submitted["id"])[0] == 403


@pytest.mark.parametrize("who", ["coder_a", "coder_b", "other_manager", "admin", "elsewhere"])
def test_the_employee_and_anyone_without_access_are_refused_the_history(app, world, submitted, who):
    assert history(login(app, world, who), submitted["id"])[0] == 403


def test_an_unknown_appraisal_has_no_history(app, world, submitted):
    assert history(submitted["manager"], 987654321)[0] == 404


def test_view_events_and_file_reads_are_never_in_the_history(app, world, submitted):
    add_event(submitted["id"], "response_viewed", world["users"]["manager"])
    add_event(submitted["id"], "file_downloaded", world["users"]["manager"])
    assert actions(submitted["manager"], submitted["id"]) == ["answers_submitted", "answers_started", "form_sent"]


def test_another_forms_events_and_form_wide_events_that_are_not_about_the_appraisal_stay_out(app, world, submitted):
    from app.appraisals.assignments.models import AppraisalAssignment
    assignment = db.session.get(AppraisalAssignment, submitted["id"])
    events.record("template_created", world["users"]["manager"], project=assignment.project_id, form=assignment.form_id)
    events.record("form_closed", world["users"]["manager"], project=assignment.project_id, form=assignment.form_id)
    events.record("form_sent", world["users"]["manager"], project=assignment.project_id, form=assignment.form_id + 1000)
    events.record("reminder_sent", world["users"]["manager"], project=assignment.project_id, form=assignment.form_id,
                  assignment=submitted["pending"])
    db.session.commit()
    assert actions(submitted["manager"], submitted["id"]) == ["form_closed", "answers_submitted", "answers_started",
                                                              "form_sent"]


# ---- view events ---------------------------------------------------------------------------

def views(assignment_id):
    return AppraisalEvent.query.filter_by(assignment_id=assignment_id, action="response_viewed").order_by(
        AppraisalEvent.id).all()


def open_response(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body


@pytest.fixture
def super_admin(app, world):  # noqa: F811
    from app.roles.models import Role, RoleType
    from app.users.models import User
    role = Role.query.join(RoleType).filter(RoleType.code == "super_admin").order_by(Role.id).first()
    coder = world["users"]["coder_a"]
    user = User(email=coder.email.replace("coder_a", "super"), first_name="Asn", last_name="super",
                emp_id=coder.emp_id.replace("coder_a", "super"), role_id=role.id, password_hash=coder.password_hash,
                first_login=False, is_active=True)
    db.session.add(user)
    db.session.commit()
    world["users"]["super"] = user
    return user


def test_opening_a_response_as_the_manager_records_a_view_with_actor_time_and_ip(app, world, submitted):
    open_response(submitted["manager"], submitted["id"])
    (event,) = views(submitted["id"])
    assert event.actor_id == world["users"]["manager"].id and event.actor_kind == "user"
    assert event.ip_address == "127.0.0.1" and event.created_at is not None
    assert event.form_id == submitted["form"]["id"] and event.project_id == world["project"].id
    # Each opening is its own event.
    open_response(submitted["manager"], submitted["id"])
    assert len(views(submitted["id"])) == 2


def test_opening_a_response_as_an_admin_or_super_admin_records_a_view(app, world, submitted, super_admin):
    grant(world, "read")
    open_response(login(app, world, "admin"), submitted["id"])
    open_response(login(app, world, "super"), submitted["id"])
    assert [event.actor_id for event in views(submitted["id"])] == [world["users"]["admin"].id, super_admin.id]


def test_the_employee_reading_their_own_appraisal_records_no_view(app, world, submitted):
    open_response(submitted["employee"], submitted["id"])
    assert views(submitted["id"]) == []


def test_a_refused_read_records_no_view(app, world, submitted):
    assert login(app, world, "other_manager").get(url(submitted["id"]))[0] == 403
    assert views(submitted["id"]) == []


def test_finalising_records_no_view_although_it_returns_the_appraisal(app, world, submitted):
    save_review(submitted["manager"], submitted["id"], {**COMPLETE, "overallRating": 4})
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 200, body
    assert views(submitted["id"]) == []


# ---- events cannot be changed or removed ---------------------------------------------------

def test_the_application_refuses_to_change_or_remove_an_event(app, world, submitted):
    event = AppraisalEvent.query.filter_by(assignment_id=submitted["id"]).first()
    original = event.action
    event.action = "something_else"
    with pytest.raises(RuntimeError, match="append-only"):
        db.session.commit()
    db.session.rollback()
    db.session.delete(db.session.get(AppraisalEvent, event.id))
    with pytest.raises(RuntimeError, match="append-only"):
        db.session.commit()
    db.session.rollback()
    assert db.session.get(AppraisalEvent, event.id).action == original


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_the_history_cannot_be_written_through_the_api(app, world, submitted, method):
    before = AppraisalEvent.query.filter_by(assignment_id=submitted["id"]).count()
    client = submitted["manager"]
    status, _ = client.delete(url(submitted["id"], "/history")) if method == "delete" else \
        client._write(method, url(submitted["id"], "/history"), {"items": []})
    assert status == 405
    assert AppraisalEvent.query.filter_by(assignment_id=submitted["id"]).count() == before


def test_where_the_application_role_exists_it_may_only_read_and_add_events(app):
    exists = db.session.execute(db.text("SELECT 1 FROM pg_roles WHERE rolname = 'hph_app'")).scalar()
    if not exists:
        pytest.skip("No hph_app role in this database; the migration grants only when it exists.")
    query = db.text("SELECT has_table_privilege('hph_app', 'public.appraisal_events', :privilege)")
    granted = {privilege: db.session.execute(query, {"privilege": privilege}).scalar()
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")}
    assert granted == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False, "TRUNCATE": False}
