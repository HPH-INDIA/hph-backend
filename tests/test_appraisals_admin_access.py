"""Appraisals: who may make each call on a project's appraisals - the spec's access table, row by row - and admin
comments (who adds them, who sees them, and the event they record).

The matrix below is the contract: one row per kind of call, the callers allowed, and the status an allowed caller
gets. Every other caller must get 403. Add a row here when a new project-scoped endpoint lands.
"""
import base64
import datetime as dt
import json
from collections import namedtuple

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.offshore.models import AppraisalOffshoreShare
from app.appraisals.reviews.models import AppraisalReview
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.storage_imports import storage
from app.users.models import User
from tests.test_appraisals_assign_send import PASSWORD, create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import ANSWERS, COMPLETE, QUESTIONS

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
PDF = b"%PDF-1.7\n" + b"synthetic evidence\n" * 20

# Everyone the table is checked for. The manager runs last, so a call that changes state (finalising) is refused to
# everyone else before the manager makes it.
CALLERS = ("no_grant", "read", "write", "create", "super_admin", "other_manager", "manager")
# Callers a row may add in front of those: the submitted appraisal's lead and its employee.
LEAD_AND_EMPLOYEE = ("lead", "employee")
VIEWERS = {"manager", "read", "write", "create", "super_admin"}
BUILDERS = {"manager", "create"}
MANAGER = {"manager"}
COMMENTERS = {"write", "create"}
NOBODY = set()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(form_services, "india_now", lambda: SENT)


@pytest.fixture(autouse=True)
def stored(monkeypatch):
    """An in-memory stand-in for private storage, so no file leaves the test process."""
    objects = {}
    monkeypatch.setattr(storage, "upload", lambda path, data: objects.__setitem__(path, bytes(data)))
    monkeypatch.setattr(storage, "download", lambda path: objects[path])
    monkeypatch.setattr(storage, "delete", lambda path: objects.pop(path, None))
    return objects


def _add_user(world, name, role, project=None):  # noqa: F811
    token = world["project"].name
    user = User(email=f"adm-{token}-{name}@example.com".lower(), first_name="Adm", last_name=f"{name}{token}",
                emp_id=f"ADM-{token}-{name}", role_id=role.id, project_id=project.id if project else None,
                password_hash=hash_password(PASSWORD), first_login=False, is_active=True)
    db.session.add(user)
    db.session.flush()
    world["users"][name] = user
    return user


@pytest.fixture
def people(app, world):  # noqa: F811
    """The world plus an admin at each level on the project, an admin with no grant and a Super Admin."""
    world["users"]["no_grant"] = world["users"]["admin"]
    for level in ("read", "write", "create"):
        admin = _add_user(world, level, world["roles"]["admin"])
        db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=admin.id, level=level))
    boss = Role.query.join(RoleType).filter(RoleType.code == "super_admin").order_by(Role.id).first()
    _add_user(world, "super_admin", boss)
    db.session.commit()
    return world


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


@pytest.fixture
def scene(app, people):
    """A sent form: coder_a submitted with an attached file, coder_b not started."""
    world = people
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    users = world["users"]
    assert send(manager, form, [users["coder_a"], users["coder_b"]])[0] == 200
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    submitted, pending = rows[users["coder_a"].id], rows[users["coder_b"].id]
    employee = login(app, world, "coder_a")
    status, body = employee.post(url(submitted, "/files"), {
        "questionKey": "q_file", "name": "audit.pdf", "contentType": "application/pdf", "content": base64.b64encode(PDF).decode()})
    assert status == 201, body
    file_ref = body["data"]["file"]
    assert employee.patch(url(submitted, "/answers"), {"answers": {**ANSWERS, "q_file": [file_ref]}})[0] == 200
    assert employee.post(url(submitted, "/submit"), {})[0] == 200
    # The lead is recorded on the submitted appraisal, as if they had reviewed it, so they are its lead in every sense.
    db.session.get(AppraisalAssignment, submitted).lead_id = users["lead"].id
    db.session.commit()
    users["employee"] = users["coder_a"]
    return {"world": world, "manager": manager, "form": form, "submitted": submitted, "pending": pending, "file": file_ref["id"]}


# ---- what each call does (preparing with the manager when it needs something fresh) ---------------------------------

def _project(scene):
    return scene["world"]["project"].id


def _ready_form(scene):
    """A fresh draft with one employee question, ready to send."""
    manager = scene["manager"]
    form = create_form(manager, scene["world"]["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", _document(form))
    assert status == 200, body
    return form


def _document(form):
    return {"title": form["title"], "description": None, "sections": [{"key": form["sections"][0]["key"], "title": "Section 1",
            "questions": [{"key": "q_1", "type": "short", "label": "Your best work this quarter"}]}]}


def _late(scene):
    return [scene["world"]["users"]["coder_late"].id]


def _template(scene):
    status, body = scene["manager"].post(f"/api/appraisals/forms/{_ready_form(scene)['id']}/template", {"name": "Access template"})
    assert status == 201, body
    return body["data"]["id"]


def _scheduled(scene):
    form = _ready_form(scene)
    status, body = scene["manager"].post(f"/api/appraisals/forms/{form['id']}/schedule",
                                         {"roleIds": [], "userIds": _late(scene), "sendAt": "2026-12-15T09:00:00"})
    assert status == 200, body
    return form


def _finalise(scene, client):
    assert scene["manager"].patch(url(scene["submitted"], "/review"), COMPLETE)[0] == 200
    return client.post(url(scene["submitted"], "/finalise"), {})


def _request_changes(scene, client):
    return client.post(url(scene["submitted"], "/changes"), {"questions": ["q_best"], "message": "Add numbers.", "dueDate": "2026-12-12"})


def _share(scene, client):
    return client.post(url(scene["submitted"], "/offshore-shares"), {
        "name": "Priya Menon", "email": "priya.menon@example.com", "sections": [scene["form"]["sections"][0]["key"]], "expiresInDays": 7})


def _fresh_share(scene):
    status, body = _share(scene, scene["manager"])
    assert status == 201, body
    return body["data"]["share"]["id"]


# `also`: callers checked before the usual ones (who must be refused unless listed in `allowed`).
Row = namedtuple("Row", "call allowed ok also", defaults=((),))

MATRIX = {
    "list forms": Row(lambda s, c: c.get(f"/api/appraisals/projects/{_project(s)}/forms"), VIEWERS, 200),
    "read a form": Row(lambda s, c: c.get(f"/api/appraisals/forms/{s['form']['id']}"), VIEWERS, 200),
    "create a draft": Row(lambda s, c: c.post(f"/api/appraisals/projects/{_project(s)}/forms", {}), BUILDERS, 201),
    "save a draft": Row(lambda s, c: (lambda f: c._write("put", f"/api/appraisals/forms/{f['id']}", _document(f)))(_ready_form(s)),
                        BUILDERS, 200),
    "delete a draft": Row(lambda s, c: c.delete(f"/api/appraisals/forms/{_ready_form(s)['id']}"), BUILDERS, 200),
    "list templates": Row(lambda s, c: c.get(f"/api/appraisals/projects/{_project(s)}/templates"), BUILDERS | {"super_admin"}, 200),
    "save as template": Row(lambda s, c: c.post(f"/api/appraisals/forms/{_ready_form(s)['id']}/template", {"name": "Mine"}), BUILDERS, 201),
    # A Super Admin may delete any template.
    "delete a template": Row(lambda s, c: c.delete(f"/api/appraisals/templates/{_template(s)}"), BUILDERS | {"super_admin"}, 200),
    "recipients": Row(lambda s, c: c.get(f"/api/appraisals/forms/{_ready_form(s)['id']}/recipients"), BUILDERS, 200),
    "send": Row(lambda s, c: c.post(f"/api/appraisals/forms/{_ready_form(s)['id']}/send", {"roleIds": [], "userIds": _late(s)}),
                BUILDERS, 200),
    "schedule": Row(lambda s, c: c.post(f"/api/appraisals/forms/{_ready_form(s)['id']}/schedule",
                                        {"roleIds": [], "userIds": _late(s), "sendAt": "2026-12-15T09:00:00"}), BUILDERS, 200),
    "cancel a schedule": Row(lambda s, c: c.delete(f"/api/appraisals/forms/{_scheduled(s)['id']}/schedule"), BUILDERS, 200),
    "responses list": Row(lambda s, c: c.get(f"/api/appraisals/forms/{s['form']['id']}/assignments"), VIEWERS, 200),
    "read an assignment": Row(lambda s, c: c.get(url(s["submitted"])), VIEWERS, 200),
    "save a manager review": Row(lambda s, c: c.patch(url(s["submitted"], "/review"), {"ratings": {"q_rate": 4}}), MANAGER, 200),
    "finalise": Row(_finalise, MANAGER, 200),
    "people to extend": Row(lambda s, c: c.get(f"/api/appraisals/forms/{s['form']['id']}/deadline-extensions"), MANAGER, 200),
    "extend a deadline": Row(lambda s, c: c.post(f"/api/appraisals/forms/{s['form']['id']}/deadline-extensions",
                                                 {"everyone": True, "deadline": "2026-12-22T18:00:00+05:30", "reason": "Leave"}),
                             MANAGER, 200),
    "remind": Row(lambda s, c: c.post(f"/api/appraisals/forms/{s['form']['id']}/reminders", {}), MANAGER, 200),
    "download a file": Row(lambda s, c: c.get(f"/api/appraisals/files/{s['file']}"), VIEWERS, 200),
    "request changes": Row(_request_changes, MANAGER, 200, LEAD_AND_EMPLOYEE),
    "share with an offshore reviewer": Row(_share, BUILDERS, 201, LEAD_AND_EMPLOYEE),
    "resend an offshore link": Row(lambda s, c: c.post(f"/api/appraisals/offshore-shares/{_fresh_share(s)}/resend", {}),
                                   BUILDERS, 200, LEAD_AND_EMPLOYEE),
    "revoke an offshore link": Row(lambda s, c: c.post(f"/api/appraisals/offshore-shares/{_fresh_share(s)}/revoke", {}),
                                   BUILDERS, 200, LEAD_AND_EMPLOYEE),
    "list offshore shares": Row(lambda s, c: c.get(url(s["submitted"], "/offshore-shares")), VIEWERS, 200, LEAD_AND_EMPLOYEE),
    "add an admin comment": Row(lambda s, c: c.post(url(s["submitted"], "/admin-comments"), {"text": "Checked with QA."}),
                                COMMENTERS, 201),
    "project sheet": Row(lambda s, c: c.get(f"/api/appraisals/forms/{s['form']['id']}/sheet"), VIEWERS, 200),
    "log a PDF export": Row(lambda s, c: c.post("/api/appraisals/exports", {"sheet": "employee", "assignmentId": s["submitted"]}),
                            VIEWERS, 201),
    "log an Excel export": Row(lambda s, c: c.post("/api/appraisals/exports", {"sheet": "project", "formId": s["form"]["id"]}),
                               VIEWERS, 201),
    # The assignee's own calls: nobody else, at any level.
    "save answers": Row(lambda s, c: c.patch(url(s["pending"], "/answers"), {"answers": {"q_best": "Mine"}}), NOBODY, 200),
    "submit": Row(lambda s, c: c.post(url(s["pending"], "/submit"), {}), NOBODY, 200),
}


@pytest.mark.parametrize("call", list(MATRIX))
def test_each_caller_is_allowed_or_refused_exactly_as_the_access_table_says(app, scene, call):
    row = MATRIX[call]
    outcomes = {}
    callers = (*row.also, *CALLERS)
    for name in callers:
        status, body = row.call(scene, login(app, scene["world"], name))
        outcomes[name] = status
    assert outcomes == {name: row.ok if name in row.allowed else 403 for name in callers}


# ---- admin comments ----------------------------------------------------------------------------------------------------

def comment(client, assignment_id, text="Checked the audit sample with QA."):
    return client.post(url(assignment_id, "/admin-comments"), {"text": text})


def comments_of(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body
    return body["data"].get("adminComments")


def test_an_admin_with_write_adds_a_comment_shown_with_their_name_level_and_time(app, scene):
    world = scene["world"]
    status, body = comment(login(app, world, "write"), scene["submitted"])
    assert status == 201, body
    assert body["data"] == {"id": body["data"]["id"], "author": f"Adm write{world['project'].name}", "level": "write",
                            "text": "Checked the audit sample with QA.", "createdAt": "2026-12-08T10:00:00+05:30"}
    listed = comments_of(scene["manager"], scene["submitted"])
    assert listed["items"] == [body["data"]]


def test_comments_are_listed_oldest_first_and_say_who_may_add_one(app, scene):
    world = scene["world"]
    comment(login(app, world, "write"), scene["submitted"], "First")
    comment(login(app, world, "create"), scene["submitted"], "Second")
    expected_can = {"manager": False, "read": False, "write": True, "create": True, "super_admin": False}
    for name, can in expected_can.items():
        listed = comments_of(login(app, world, name), scene["submitted"])
        assert [item["text"] for item in listed["items"]] == ["First", "Second"], name
        assert [item["level"] for item in listed["items"]] == ["write", "create"], name
        assert listed["canComment"] is can, name


def test_admin_comments_are_never_shown_to_the_employee(app, scene):
    world = scene["world"]
    comment(login(app, world, "write"), scene["submitted"], "Admin-only remark")
    employee = login(app, world, "coder_a")
    status, body = employee.get(url(scene["submitted"]))
    assert status == 200, body
    assert "adminComments" not in body["data"]
    assert "Admin-only remark" not in json.dumps(body)
    assert "Admin-only remark" not in json.dumps(employee.get("/api/appraisals/my/assignments")[1])


@pytest.mark.parametrize("text", ["", "   "])
def test_a_blank_comment_is_refused_at_its_field(app, scene, text):
    status, body = comment(login(app, scene["world"], "write"), scene["submitted"], text)
    assert status == 422, body
    assert body["data"]["errors"]["text"]


def test_adding_a_comment_records_an_event(app, scene):
    world = scene["world"]
    created = comment(login(app, world, "create"), scene["submitted"])[1]["data"]
    event = AppraisalEvent.query.filter_by(assignment_id=scene["submitted"], action="admin_comment_added").one()
    assert event.actor_id == world["users"]["create"].id
    assert event.project_id == world["project"].id and event.form_id == scene["form"]["id"]
    assert event.details == {"commentId": created["id"], "level": "create"}


def test_an_unknown_assignment_is_not_found(app, scene):
    assert comment(login(app, scene["world"], "write"), 0)[0] == 404


# ---- what an admin reads ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["read", "write", "create", "super_admin"])
def test_an_admin_reads_what_the_manager_sees_including_the_draft_review_but_cannot_review(app, scene, name):
    assert scene["manager"].patch(url(scene["submitted"], "/review"), COMPLETE)[0] == 200
    status, body = login(app, scene["world"], name).get(url(scene["submitted"]))
    assert status == 200, body
    data = body["data"]
    assert data["answers"]["q_best"] == ANSWERS["q_best"]
    assert data["review"]["ratings"] == COMPLETE["ratings"] and data["review"]["summary"] == COMPLETE["summary"]
    assert data["canReview"] is False and data["canEdit"] is False


@pytest.mark.parametrize("name, can_create", [("read", False), ("write", False), ("create", True), ("super_admin", False)])
def test_the_forms_list_says_whether_the_caller_may_build_forms(app, scene, name, can_create):
    status, body = login(app, scene["world"], name).get(f"/api/appraisals/projects/{_project(scene)}/forms")
    assert status == 200, body
    assert body["data"]["canCreate"] is can_create
    sent = next(item for item in body["data"]["items"] if item["id"] == scene["form"]["id"])
    assert sent["canSend"] is False


@pytest.mark.parametrize("name", ["read", "write", "create", "super_admin"])
def test_an_admin_sees_the_responses_list_without_review_or_deadline_actions(app, scene, name):
    status, body = login(app, scene["world"], name).get(f"/api/appraisals/forms/{scene['form']['id']}/assignments")
    assert status == 200, body
    assert body["data"]["canManageDeadlines"] is False
    assert all(row["canReview"] is False and row["canRemind"] is False for row in body["data"]["items"])


def test_an_admin_with_grants_on_two_projects_works_in_each_and_nowhere_else(app, scene):
    world = scene["world"]
    db.session.add(ProjectGrant(project_id=world["other"].id, admin_id=world["users"]["read"].id, level="create"))
    db.session.commit()
    reader = login(app, world, "read")
    levels = {project["id"]: project["level"] for project in reader.get("/api/appraisals/context")[1]["data"]["projects"]}
    assert levels == {world["project"].id: "read", world["other"].id: "create"}
    assert reader.post(f"/api/appraisals/projects/{world['other'].id}/forms", {})[0] == 201
    assert reader.post(f"/api/appraisals/projects/{world['project'].id}/forms", {})[0] == 403


def test_with_read_an_admin_sees_the_leads_review_offshore_reviews_history_and_admin_comments_all_read_only(app, scene):
    world = scene["world"]
    submitted = scene["submitted"]
    # The lead has sent their review, a reviewer has submitted theirs and a Write admin has commented.
    assignment = db.session.get(AppraisalAssignment, submitted)
    assignment.status = "lead_reviewed"
    db.session.add(AppraisalReview(assignment_id=submitted, kind="lead", reviewer_id=world["users"]["lead"].id,
                                   ratings={"q_rate": 4}, comments={"q_rate": "Lead's note on quality"},
                                   summary="Lead's summary", sent_at=SENT, saved_at=SENT))
    share_id = _fresh_share(scene)
    share = db.session.get(AppraisalOffshoreShare, share_id)
    share.submitted_at, share.rating, share.strengths = SENT, 4, "Careful audits"
    db.session.commit()
    assert comment(login(app, world, "write"), submitted, "Checked with QA.")[0] == 201

    reader = login(app, world, "read")
    status, body = reader.get(url(submitted))
    assert status == 200, body
    data = body["data"]
    assert data["lead"]["status"] == "sent"
    assert (data["lead"]["ratings"], data["lead"]["comments"], data["lead"]["summary"]) == (
        {"q_rate": 4}, {"q_rate": "Lead's note on quality"}, "Lead's summary")
    assert data["canSeeOffshoreReviews"] is True
    assert [item["text"] for item in data["adminComments"]["items"]] == ["Checked with QA."]
    assert (data["canReview"], data["canRequestChanges"], data["canSkipLead"], data["adminComments"]["canComment"]) == (
        False, False, False, False)

    status, body = reader.get(url(submitted, "/offshore-shares"))
    assert status == 200, body
    (listed,) = body["data"]["items"]
    assert listed["review"]["strengths"] == "Careful audits"
    assert (body["data"]["canShare"], body["data"]["canManage"], listed["canResend"], listed["canRevoke"]) == (False, False, False, False)

    status, body = reader.get(url(submitted, "/history"))
    assert status == 200, body
    actions = [item["action"] for item in body["data"]["items"]]
    assert {"admin_comment_added", "offshore_shared", "answers_submitted"} <= set(actions)

    # Read-only: every write is refused.
    assert comment(reader, submitted)[0] == 403
    assert _share(scene, reader)[0] == 403
    assert _request_changes(scene, reader)[0] == 403
    assert reader.patch(url(submitted, "/review"), {"ratings": {"q_rate": 2}})[0] == 403
