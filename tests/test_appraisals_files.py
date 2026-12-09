"""Appraisals: file-upload answers - attaching, removing and downloading evidence, the limits, and who may.

Storage is the one service these tests do not reach for real: the storage adapter's upload, download and
delete are replaced by an in-memory stand-in, so no file leaves the test process.
"""
import base64
import datetime as dt

import pytest

from app.appraisals.answers.models import AppraisalAnswer
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.files.models import AppraisalFile
from app.appraisals.forms import services as form_services
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.storage_imports import storage
from app.users.models import User
from tests.test_appraisals_assign_send import PASSWORD, create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
MB = 1024 * 1024
PDF = b"%PDF-1.7\n" + b"synthetic evidence\n" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
XLSX = b"PK\x03\x04" + b"\x00" * 64


def q(key, type_, settings=None, mandatory=True):
    return {"key": key, "type": type_, "label": f"Question {key}", "helpText": None, "mandatory": mandatory,
            "answeredBy": "employee", "weight": 1, "settings": settings or {}, "condition": None}


QUESTIONS = [
    q("q_evidence", "file", {"kinds": ["pdf", "image"], "maxFiles": 2}),
    q("q_sheet", "file", {"kinds": ["excel"], "maxFiles": 1}, mandatory=False),
    q("q_short", "short", mandatory=False),
]


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


@pytest.fixture(autouse=True)
def stored(monkeypatch):
    """The in-memory stand-in for private storage: {path: bytes}."""
    objects = {}

    def upload(path, data):
        assert path not in objects
        objects[path] = bytes(data)

    def download(path):
        return objects[path]

    def delete(path):
        objects.pop(path, None)

    monkeypatch.setattr(storage, "upload", upload)
    monkeypatch.setattr(storage, "download", download)
    monkeypatch.setattr(storage, "delete", delete)
    return objects


@pytest.fixture
def sent(app, world):  # noqa: F811
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Evidence", "questions": QUESTIONS}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    return {"form": body["data"], "a": rows[users["coder_a"].id], "b": rows[users["coder_b"].id], "manager": manager}


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def attach(client, assignment_id, name="audit.pdf", data=PDF, question="q_evidence", content_type="application/pdf"):
    return client.post(url(assignment_id, "/files"), {
        "questionKey": question, "name": name, "contentType": content_type, "content": base64.b64encode(data).decode()})


def remove(client, file_id):
    return client.delete(f"/api/appraisals/files/{file_id}")


def download(client, file_id):
    return client.get(f"/api/appraisals/files/{file_id}")


def answers(client, assignment_id):
    return client.get(url(assignment_id))[1]["data"]["answers"]


def events(assignment_id, action):
    return AppraisalEvent.query.filter_by(assignment_id=assignment_id, action=action).all()


def submit(client, assignment_id):
    return client.post(url(assignment_id, "/submit"), {})


# ---- attaching -----------------------------------------------------------------

def test_an_attached_file_is_stored_privately_under_its_own_prefix_and_becomes_the_answer(app, world, sent, stored):
    client = login(app, world, "coder_a")
    status, body = attach(client, sent["a"])
    assert status == 201, body
    data = body["data"]
    ref = data["file"]
    assert ref == {"id": ref["id"], "name": "audit.pdf", "contentType": "application/pdf", "size": len(PDF)}
    assert data["answer"] == [ref] and data["status"] == "in_progress" and data["savedAt"] == "2026-12-08T10:00:00+05:30"
    row = db.session.get(AppraisalFile, ref["id"])
    assert row.assignment_id == sent["a"] and row.question.key == "q_evidence"
    assert row.uploaded_by_id == world["users"]["coder_a"].id and row.size_bytes == len(PDF)
    assert row.storage_path.startswith(f"appraisal-files/assignment-{sent['a']}/")
    assert "audit" not in row.storage_path, "the stored name is not the person's file name"
    assert stored == {row.storage_path: PDF}
    assert answers(client, sent["a"]) == {"q_evidence": [ref]}
    assert "url" not in str(body).lower(), "no file has an address"


def test_each_kind_is_accepted_by_its_extension_and_its_content(app, world, sent):
    client = login(app, world, "coder_a")
    assert attach(client, sent["a"], "photo.PNG", PNG, content_type="")[1]["data"]["file"]["contentType"] == "image/png"
    status, body = attach(client, sent["a"], "hours.xlsx", XLSX, question="q_sheet", content_type="application/octet-stream")
    assert status == 201, body
    assert body["data"]["file"]["contentType"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.mark.parametrize("name,data,question,message", [
    ("hours.xlsx", XLSX, "q_evidence", "Attach a PDF or image file."),
    ("notes.txt", b"plain text", "q_evidence", "Attach a PDF or image file."),
    ("audit.pdf", PNG, "q_evidence", "This file's contents don't match its type. Attach a PDF or image file."),
    ("audit.pdf", PDF, "q_sheet", "Attach an Excel file."),
    ("empty.pdf", b"", "q_evidence", "This file is empty."),
])
def test_a_file_of_a_kind_the_question_does_not_allow_is_refused(app, world, sent, stored, name, data, question, message):
    status, body = attach(login(app, world, "coder_a"), sent["a"], name, data, question=question)
    assert status == 422, body
    assert body["message"] == message
    assert stored == {} and AppraisalFile.query.count() == 0


def test_a_file_over_10_mb_is_refused_and_one_of_exactly_10_mb_is_taken(app, world, sent, stored):
    client = login(app, world, "coder_a")
    status, body = attach(client, sent["a"], "big.pdf", PDF + b"\x00" * (10 * MB - len(PDF) + 1))
    assert status == 422, body
    assert body["message"] == "This file is larger than 10 MB."
    assert stored == {}
    assert attach(client, sent["a"], "limit.pdf", PDF + b"\x00" * (10 * MB - len(PDF)))[0] == 201


def test_a_file_beyond_the_questions_maximum_is_refused(app, world, sent, stored):
    client = login(app, world, "coder_a")
    assert attach(client, sent["a"], "one.pdf")[0] == 201
    assert attach(client, sent["a"], "two.pdf")[0] == 201
    status, body = attach(client, sent["a"], "three.pdf")
    assert status == 422, body
    assert body["message"] == "This question takes up to 2 files. Remove one to attach another."
    assert len(stored) == 2 and len(answers(client, sent["a"])["q_evidence"]) == 2


def test_a_question_that_is_not_a_file_question_on_the_form_is_refused(app, world, sent):
    client = login(app, world, "coder_a")
    for question in ("q_short", "q_unknown"):
        status, body = attach(client, sent["a"], question=question)
        assert status == 422, body


def test_content_that_is_not_base64_is_refused(app, world, sent):
    client = login(app, world, "coder_a")
    status, body = client.post(url(sent["a"], "/files"), {"questionKey": "q_evidence", "name": "a.pdf", "content": "not base64!"})
    assert status == 422, body


def test_without_storage_configured_attaching_says_so_and_the_rest_of_the_form_still_saves(app, world, sent, monkeypatch):
    monkeypatch.undo()  # the real storage adapter, with no storage set up
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    monkeypatch.setitem(app.config, "SUPABASE_URL", "")
    monkeypatch.setitem(app.config, "SUPABASE_STORAGE_SECRET_KEY", "")
    client = login(app, world, "coder_a")
    status, body = attach(client, sent["a"])
    assert status == 503, body
    assert body["message"] == "File storage is not set up on this server, so files can't be attached yet. Your other answers still save."
    assert AppraisalFile.query.count() == 0
    assert client.patch(url(sent["a"], "/answers"), {"answers": {"q_short": "Still saves"}})[0] == 200


def test_attaching_is_refused_once_submitted_or_past_the_deadline(app, world, sent, clock):
    client = login(app, world, "coder_a")
    attach(client, sent["a"])
    assert submit(client, sent["a"])[0] == 200
    assert attach(client, sent["a"], "late.pdf")[0] == 409
    clock.now = dt.datetime(2026, 12, 19, 0, 0, tzinfo=INDIA)
    assert attach(login(app, world, "coder_b"), sent["b"])[0] == 409


# ---- answered and submitted -----------------------------------------------------

def test_a_mandatory_file_question_counts_as_answered_once_it_has_a_file(app, world, sent):
    client = login(app, world, "coder_a")
    status, body = submit(client, sent["a"])
    assert status == 422, body
    assert body["data"]["errors"] == {"q_evidence": ["This question is mandatory."]}
    attach(client, sent["a"])
    status, body = submit(client, sent["a"])
    assert status == 200, body


def test_a_saved_file_answer_must_refer_to_files_attached_to_that_question(app, world, sent):
    client = login(app, world, "coder_a")
    ref = attach(client, sent["a"])[1]["data"]["file"]
    other = attach(login(app, world, "coder_b"), sent["b"])[1]["data"]["file"]
    for value in ([{"name": "audit.pdf"}], [other], [ref, ref], "audit.pdf"):
        status, body = client.patch(url(sent["a"], "/answers"), {"answers": {"q_evidence": value}})
        assert status == 422, (value, body)
    status, body = client.patch(url(sent["a"], "/answers"), {"answers": {"q_evidence": [{"id": ref["id"]}]}})
    assert status == 200, body
    assert answers(client, sent["a"]) == {"q_evidence": [ref]}, "the reference is stored in full"


# ---- removing --------------------------------------------------------------------

def test_a_file_removed_before_submission_is_gone(app, world, sent, stored):
    client = login(app, world, "coder_a")
    first = attach(client, sent["a"], "one.pdf")[1]["data"]["file"]
    second = attach(client, sent["a"], "two.pdf")[1]["data"]["file"]
    status, body = remove(client, first["id"])
    assert status == 200, body
    assert body["data"]["answer"] == [second]
    assert answers(client, sent["a"]) == {"q_evidence": [second]}
    assert db.session.get(AppraisalFile, first["id"]) is None and len(stored) == 1
    status, body = remove(client, second["id"])
    assert status == 200 and body["data"]["answer"] == []
    assert answers(client, sent["a"]) == {}


def test_only_the_assignee_removes_and_only_while_the_question_is_editable(app, world, sent):
    client = login(app, world, "coder_a")
    ref = attach(client, sent["a"])[1]["data"]["file"]
    assert remove(login(app, world, "coder_b"), ref["id"])[0] == 403
    assert remove(sent["manager"], ref["id"])[0] == 403
    assert remove(client, ref["id"] + 100000)[0] == 404
    submit(client, sent["a"])
    assert remove(client, ref["id"])[0] == 409


def test_a_file_in_a_submitted_version_is_kept_when_a_later_version_drops_it(app, world, sent, stored):
    client = login(app, world, "coder_a")
    ref = attach(client, sent["a"])[1]["data"]["file"]
    submit(client, sent["a"])
    # A later version open for editing, as a change request makes one.
    assignment = db.session.get(AppraisalAssignment, sent["a"])
    assignment.answer_version, assignment.status = 2, "in_progress"
    db.session.commit()
    status, body = remove(client, ref["id"])
    assert status == 200, body
    assert body["data"]["answer"] == []
    assert db.session.get(AppraisalFile, ref["id"]) is not None and len(stored) == 1
    version_1 = AppraisalAnswer.query.filter_by(assignment_id=sent["a"], version=1).one()
    assert version_1.value == [ref]
    assert events(sent["a"], "file_removed")[0].details["kept"] is True
    # The manager still opens it from the submitted version.
    assignment.status = "changes_requested"
    db.session.commit()
    assert download(sent["manager"], ref["id"])[0] == 200


# ---- downloading -------------------------------------------------------------------

def test_the_assignee_downloads_their_file_inside_the_encrypted_body(app, world, sent):
    client = login(app, world, "coder_a")
    ref = attach(client, sent["a"])[1]["data"]["file"]
    status, body = download(client, ref["id"])
    assert status == 200, body
    assert body["data"] == {**ref, "content": base64.b64encode(PDF).decode()}
    raw = client.client.get(f"/api/appraisals/files/{ref['id']}")
    assert raw.mimetype == "application/octet-stream" and b"PDF" not in raw.get_data()


@pytest.fixture
def viewers(app, world):
    """A Super Admin, and the world's admin with a Read grant on the project."""
    role = Role.query.join(RoleType).filter(RoleType.code == "super_admin").order_by(Role.id).first()
    token = world["project"].name
    boss = User(email=f"files-{token}-super@example.com".lower(), first_name="Files", last_name="Super", emp_id=f"F-{token}-S",
                role_id=role.id, password_hash=hash_password(PASSWORD), first_login=False, is_active=True)
    db.session.add(boss)
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"]["admin"].id, level="read"))
    db.session.commit()
    world["users"]["super_admin"] = boss
    return world


def test_after_submission_whoever_may_see_the_answer_downloads_it_and_nobody_else(app, viewers, sent):
    world = viewers
    employee = login(app, world, "coder_a")
    ref = attach(employee, sent["a"])[1]["data"]["file"]
    for name in ("manager", "admin", "super_admin", "lead", "coder_b", "other_manager"):
        assert download(login(app, world, name), ref["id"])[0] == 403, f"{name} before submission"
    submit(employee, sent["a"])
    for name in ("manager", "admin", "super_admin"):
        status, body = download(login(app, world, name), ref["id"])
        assert status == 200 and body["data"]["name"] == "audit.pdf", name
    for name in ("lead", "coder_b", "other_manager"):
        assert download(login(app, world, name), ref["id"])[0] == 403, name
    assert download(employee, ref["id"] + 100000)[0] == 404


def test_upload_removal_and_download_each_record_an_event(app, world, sent):
    client = login(app, world, "coder_a")
    first = attach(client, sent["a"], "one.pdf")[1]["data"]["file"]
    download(client, first["id"])
    remove(client, first["id"])
    (uploaded,) = events(sent["a"], "file_uploaded")
    assert uploaded.actor_id == world["users"]["coder_a"].id and uploaded.ip_address is not None
    assert uploaded.details == {"fileId": first["id"], "name": "one.pdf", "questionKey": "q_evidence", "size": len(PDF),
                                "contentType": "application/pdf", "version": 1}
    (downloaded,) = events(sent["a"], "file_downloaded")
    assert downloaded.details == {"fileId": first["id"], "name": "one.pdf", "questionKey": "q_evidence"}
    (removed,) = events(sent["a"], "file_removed")
    assert removed.details == {"fileId": first["id"], "name": "one.pdf", "questionKey": "q_evidence", "version": 1, "kept": False}
    assert len(events(sent["a"], "answers_started")) == 1, "the first attachment starts the appraisal"
