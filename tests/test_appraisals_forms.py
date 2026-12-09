"""Appraisals: drafting a form - create, save the whole document, reload, list, delete, and who may do it."""
from uuid import uuid4

import pytest

from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import Project, User

PASSWORD = "test-password"


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    coding = Project.query.filter_by(name="CODING").one()
    rcm = Project.query.filter_by(name="RCM").one()
    roles = {code: Role.query.join(RoleType).filter(RoleType.code == code).first()
             for code in ("super_admin", "admin", "manager", "lead", "employee")}
    password_hash = hash_password(PASSWORD)
    users = {}

    def make(name, code, project, reports_to=None):
        user = User(email=f"apf-{token}-{name}@example.com", first_name="Apf", last_name=f"{name}{token}",
                    emp_id=f"APF-{token}-{name}", role_id=roles[code].id, project_id=project.id if project else None,
                    reports_to_id=reports_to.id if reports_to else None,
                    password_hash=password_hash, first_login=False, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    manager = make("manager", "manager", coding)
    make("second_manager", "manager", coding)
    lead = make("lead", "lead", coding, manager)
    make("employee", "employee", coding, lead)
    make("other_manager", "manager", rcm)
    make("super_admin", "super_admin", None)
    make("admin_reader", "admin", None)
    make("admin_without_grant", "admin", None)
    db.session.commit()
    return {"users": users, "coding": coding, "rcm": rcm}


def login(app, world, name):
    from tests.conftest import ApiClient
    client = ApiClient(app.test_client())
    status, _ = client.login(world["users"][name].email, PASSWORD)
    assert status == 200
    return client


def forms_url(project):
    return f"/api/appraisals/projects/{project.id}/forms"


def create_form(client, project):
    status, body = client.post(forms_url(project), {})
    assert status == 201, body
    return body["data"]


# ---- create ------------------------------------------------------------------

def test_new_blank_form_is_an_untitled_draft_with_one_section(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    assert form["title"] == "Untitled appraisal form"
    assert form["status"] == "draft"
    assert form["source"] == "blank"
    assert form["projectId"] == world["coding"].id
    assert form["version"] == 1
    assert form["canEdit"] is True and form["canDelete"] is True
    assert len(form["sections"]) == 1
    section = form["sections"][0]
    assert section["title"] == "Section 1" and section["questions"] == []
    assert section["key"]


def test_a_new_draft_reopens_as_created(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    status, body = client.get(f"/api/appraisals/forms/{form['id']}")
    assert status == 200, body
    assert body["data"] == form


def form_url(form):
    return f"/api/appraisals/forms/{form['id']}"


def save(client, form, document):
    return client._write("put", form_url(form), document)


def question(key, label, type_="short", **extra):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": True, "answeredBy": "employee",
            "weight": 1, "settings": {}, "condition": None, **extra}


def document_for(form, sections):
    return {"title": "Coder quarterly review", "description": "How the quarter went.", "sections": sections}


# ---- save and reload ---------------------------------------------------------

def test_a_saved_draft_reloads_with_the_same_order_and_keys(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    first_key = form["sections"][0]["key"]
    sections = [
        {"key": first_key, "title": "Performance", "description": None, "questions": [
            question("q_b", "What went well?", "long", helpText="Think about the whole quarter."),
            question("q_a", "Your best chart this quarter", mandatory=False, answeredBy="manager"),
        ]},
        {"key": "s_growth", "title": "Growth", "description": "Looking ahead.", "questions": [
            question("q_c", "Where do you want to grow?", "long", answeredBy="offshore"),
        ]},
    ]
    status, body = save(client, form, document_for(form, sections))
    assert status == 200, body
    assert body["message"] == "Draft saved."

    status, body = client.get(form_url(form))
    assert status == 200, body
    reloaded = body["data"]
    assert reloaded["title"] == "Coder quarterly review"
    assert reloaded["description"] == "How the quarter went."
    assert [section["key"] for section in reloaded["sections"]] == [first_key, "s_growth"]
    assert [section["title"] for section in reloaded["sections"]] == ["Performance", "Growth"]
    assert reloaded["sections"][1]["description"] == "Looking ahead."
    assert reloaded["sections"][0]["questions"] == sections[0]["questions"]
    assert reloaded["sections"][1]["questions"] == sections[1]["questions"]


def test_saving_again_matches_by_key_and_drops_what_was_removed(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    first_key = form["sections"][0]["key"]
    save(client, form, document_for(form, [
        {"key": first_key, "title": "One", "questions": [question("q_1", "First"), question("q_2", "Second")]},
        {"key": "s_two", "title": "Two", "questions": [question("q_3", "Third")]},
    ]))
    status, body = save(client, form, document_for(form, [
        {"key": first_key, "title": "One renamed", "questions": [question("q_2", "Second, renamed"), question("q_4", "Fourth")]},
    ]))
    assert status == 200, body
    sections = client.get(form_url(form))[1]["data"]["sections"]
    assert [section["key"] for section in sections] == [first_key]
    assert sections[0]["title"] == "One renamed"
    assert [(q["key"], q["label"]) for q in sections[0]["questions"]] == [("q_2", "Second, renamed"), ("q_4", "Fourth")]


# ---- validation --------------------------------------------------------------

def test_a_blank_title_and_a_blank_label_come_back_as_field_errors(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    status, body = save(client, form, {"title": "  ", "sections": [
        {"key": form["sections"][0]["key"], "title": "One", "questions": [question("q_1", "Fine"), question("q_2", " ")]},
    ]})
    assert status == 422, body
    errors = body["data"]["errors"]
    assert errors["title"] == ["Enter a form title."]
    assert errors["sections"]["0"]["questions"]["1"]["label"] == ["Enter the question."]
    assert "0" not in errors["sections"]["0"]["questions"]
    assert client.get(form_url(form))[1]["data"]["title"] == "Untitled appraisal form"


def test_a_form_needs_at_least_one_section_and_unique_keys(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    assert save(client, form, {"title": "T", "sections": []})[0] == 422
    status, body = save(client, form, {"title": "T", "sections": [
        {"key": "s_1", "questions": [question("q_1", "A")]}, {"key": "s_2", "questions": [question("q_1", "B")]}]})
    assert status == 422, body


def test_a_question_keeps_its_key_when_it_moves_to_another_section(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    first_key = form["sections"][0]["key"]
    save(client, form, document_for(form, [
        {"key": first_key, "title": "One", "questions": [question("q_1", "Moves")]},
        {"key": "s_two", "title": "Two", "questions": []},
    ]))
    status, body = save(client, form, document_for(form, [
        {"key": "s_two", "title": "Two", "questions": [question("q_1", "Moves")]},
    ]))
    assert status == 200, body
    sections = client.get(form_url(form))[1]["data"]["sections"]
    assert [(s["key"], [q["key"] for q in s["questions"]]) for s in sections] == [("s_two", ["q_1"])]


def test_a_reorder_across_sections_comes_back_in_the_new_order(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    first_key = form["sections"][0]["key"]
    save(client, form, document_for(form, [
        {"key": first_key, "title": "One", "questions": [question("q_1", "A"), question("q_2", "B"), question("q_3", "C")]},
        {"key": "s_two", "title": "Two", "questions": [question("q_4", "D"), question("q_5", "E")]},
    ]))
    status, body = save(client, form, document_for(form, [
        {"key": "s_two", "title": "Two", "questions": [question("q_4", "D"), question("q_1", "A"), question("q_5", "E")]},
        {"key": first_key, "title": "One", "questions": [question("q_3", "C"), question("q_2", "B")]},
    ]))
    assert status == 200, body
    sections = client.get(form_url(form))[1]["data"]["sections"]
    assert [(s["key"], [q["key"] for q in s["questions"]]) for s in sections] == [
        ("s_two", ["q_4", "q_1", "q_5"]), (first_key, ["q_3", "q_2"])]


def test_question_types_the_builder_cannot_save_yet_are_refused(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    status, body = save(client, form, document_for(form, [
        {"key": "s_1", "questions": [question("q_1", "Rate yourself", "rating")]}]))
    assert status == 422, body


# ---- list and delete ---------------------------------------------------------

def test_the_forms_list_shows_the_projects_forms(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    create_form(login(app, world, "other_manager"), world["rcm"])
    status, body = client.get(forms_url(world["coding"]))
    assert status == 200, body
    data = body["data"]
    assert data["canCreate"] is True
    assert data["total"] == 1 and data["page"] == 1 and data["pageSize"] == 25
    row = data["items"][0]
    assert row["id"] == form["id"]
    assert row["title"] == "Untitled appraisal form" and row["status"] == "draft"
    assert row["period"] == {"type": None, "start": None, "end": None}
    assert row["roles"] == [] and row["deadline"] is None and row["progress"] is None
    assert row["canEdit"] is True and row["canDelete"] is True


def test_the_forms_list_filters_by_status(app, world):
    client = login(app, world, "manager")
    create_form(client, world["coding"])
    assert client.get(forms_url(world["coding"]) + "?status=sent")[1]["data"]["total"] == 0
    assert client.get(forms_url(world["coding"]) + "?status=draft")[1]["data"]["total"] == 1


def test_a_draft_can_be_deleted(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    save(client, form, document_for(form, [{"key": "s_1", "questions": [question("q_1", "A")]}]))
    status, body = client.delete(form_url(form))
    assert status == 200, body
    assert body["message"] == "Draft deleted."
    assert client.get(form_url(form))[0] == 404
    assert client.get(forms_url(world["coding"]))[1]["data"]["total"] == 0


# ---- events ------------------------------------------------------------------

def form_events(form):
    from app.appraisals.events.models import AppraisalEvent
    return AppraisalEvent.query.filter_by(form_id=form["id"]).order_by(AppraisalEvent.id).all()


def assert_recorded_by_manager(event, world):
    assert event.project_id == world["coding"].id
    assert event.actor_kind == "user" and event.actor_id == world["users"]["manager"].id
    assert event.ip_address == "127.0.0.1"
    assert event.created_at is not None


def test_creating_a_form_records_an_event(app, world):
    form = create_form(login(app, world, "manager"), world["coding"])
    events = form_events(form)
    assert [event.action for event in events] == ["form_created"]
    assert_recorded_by_manager(events[0], world)


def test_deleting_a_draft_records_an_event_that_outlives_it(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    assert client.delete(form_url(form))[0] == 200
    events = form_events(form)
    assert [event.action for event in events] == ["form_created", "draft_deleted"]
    assert_recorded_by_manager(events[1], world)


def test_a_form_that_is_no_longer_a_draft_cannot_be_saved_or_deleted(app, world):
    from app.appraisals.forms.models import AppraisalForm
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    db.session.get(AppraisalForm, form["id"]).status = "sent"
    db.session.commit()
    assert save(client, form, document_for(form, form["sections"]))[0] == 409
    assert client.delete(form_url(form))[0] == 409
    fetched = client.get(form_url(form))[1]["data"]
    assert fetched["canEdit"] is False and fetched["canDelete"] is False


def test_a_second_manager_of_the_project_works_on_the_same_drafts(app, world):
    form = create_form(login(app, world, "manager"), world["coding"])
    client = login(app, world, "second_manager")
    assert save(client, form, document_for(form, form["sections"]))[0] == 200
    assert client.delete(form_url(form))[0] == 200


# ---- who may do it -----------------------------------------------------------

@pytest.mark.parametrize("name", ["lead", "employee", "other_manager"])
def test_only_a_manager_of_the_project_may_create_edit_or_delete(app, world, name):
    form = create_form(login(app, world, "manager"), world["coding"])
    client = login(app, world, name)
    assert client.post(forms_url(world["coding"]), {})[0] == 403
    assert save(client, form, document_for(form, form["sections"]))[0] == 403
    assert client.delete(form_url(form))[0] == 403
    assert client.get(form_url(form))[0] == 403
    assert client.get(forms_url(world["coding"]))[0] == 403
    assert login(app, world, "manager").get(form_url(form))[1]["data"]["title"] == "Untitled appraisal form"


def test_a_super_admin_reads_forms_but_cannot_build_them(app, world):
    form = create_form(login(app, world, "manager"), world["coding"])
    client = login(app, world, "super_admin")
    status, body = client.get(forms_url(world["coding"]))
    assert status == 200, body
    assert body["data"]["canCreate"] is False
    assert body["data"]["items"][0]["canEdit"] is False and body["data"]["items"][0]["canDelete"] is False
    assert client.get(form_url(form))[0] == 200
    assert client.post(forms_url(world["coding"]), {})[0] == 403
    assert save(client, form, document_for(form, form["sections"]))[0] == 403
    assert client.delete(form_url(form))[0] == 403


def test_unknown_forms_and_projects_are_not_found(app, world):
    client = login(app, world, "manager")
    assert client.get("/api/appraisals/forms/999999999")[0] == 404
    assert client.get("/api/appraisals/projects/999999999/forms")[0] == 404


def test_an_admin_with_a_grant_reads_forms_and_one_without_is_refused(app, world):
    from app.appraisals.context.models import ProjectGrant
    db.session.add(ProjectGrant(project_id=world["coding"].id, admin_id=world["users"]["admin_reader"].id, level="create"))
    db.session.commit()
    form = create_form(login(app, world, "manager"), world["coding"])
    reader = login(app, world, "admin_reader")
    status, body = reader.get(forms_url(world["coding"]))
    assert status == 200, body
    assert body["data"]["canCreate"] is False
    assert reader.get(form_url(form))[0] == 200
    assert reader.post(forms_url(world["coding"]), {})[0] == 403
    assert save(reader, form, document_for(form, form["sections"]))[0] == 403
    assert reader.get(forms_url(world["rcm"]))[0] == 403
    outsider = login(app, world, "admin_without_grant")
    assert outsider.get(forms_url(world["coding"]))[0] == 403
    assert outsider.get(form_url(form))[0] == 403
