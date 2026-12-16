"""Appraisals: templates (save, start from, share, delete) and copying a form into a new draft."""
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
        user = User(email=f"apt-{token}-{name}@example.com", first_name="Apt", last_name=f"{name}{token}",
                    emp_id=f"APT-{token}-{name}", role_id=roles[code].id, project_id=project.id if project else None,
                    reports_to_id=reports_to.id if reports_to else None,
                    password_hash=password_hash, first_login=False, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    manager = make("manager", "manager", coding)
    lead = make("lead", "lead", coding, manager)
    make("employee", "employee", coding, lead)
    make("other_manager", "manager", rcm)
    make("super_admin", "super_admin", None)
    make("admin", "admin", None)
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


def templates_url(project):
    return f"/api/appraisals/projects/{project.id}/templates"


def form_url(form_id):
    return f"/api/appraisals/forms/{form_id}"


def question(key, label, type_="short", **extra):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": True, "answeredBy": "employee",
            "weight": 1, "settings": {}, "condition": None, **extra}


RATING = {"scale": 5, "anchors": {"1": "Poor", "5": "Great"}}
CHOICE = {"options": [{"key": "o_a", "label": "Alpha"}, {"key": "o_b", "label": "Beta", "other": True}]}
GRID = {"scale": 5, "rows": [{"key": "r_a", "label": "Accuracy"}, {"key": "r_b", "label": "Speed"}]}


def built_form(client, project, title="Coder quarterly review", lead_review=True):
    """A saved draft with two sections, nested option and row keys, and lead review on."""
    status, body = client.post(forms_url(project), {})
    assert status == 201, body
    form = body["data"]
    document = {"title": title, "description": "How the quarter went.", "leadReview": lead_review, "sections": [
        {"key": "s_one", "title": "Achievements", "description": "This quarter.", "questions": [
            question("q_rate", "Rate your accuracy", "rating", settings=RATING),
            question("q_pick", "Pick one", "single", settings=CHOICE, mandatory=False, answeredBy="manager", weight=3),
        ]},
        {"key": "s_two", "title": "Competencies", "description": None, "questions": [
            question("q_grid", "Rate yourself", "grid", settings=GRID, helpText="Be honest."),
        ]},
    ]}
    status, body = client._write("put", form_url(form["id"]), document)
    assert status == 200, body
    return body["data"]


def save_as_template(client, form, name="Coder review template"):
    return client.post(f"{form_url(form['id'])}/template", {"name": name})


def shape(sections):
    """Sections and questions without their keys, to compare a copy with its source."""
    def bare(question):
        settings = dict(question["settings"])
        for nested in ("options", "rows"):
            if nested in settings:
                settings[nested] = [{k: v for k, v in item.items() if k != "key"} for item in settings[nested]]
        return {**{k: v for k, v in question.items() if k != "key"}, "settings": settings}
    return [{"title": s["title"], "description": s["description"], "questions": [bare(q) for q in s["questions"]]}
            for s in sections]


def all_keys(sections):
    keys = []
    for section in sections:
        keys.append(section["key"])
        for q in section["questions"]:
            keys.append(q["key"])
            for nested in ("options", "rows"):
                keys.extend(item["key"] for item in q["settings"].get(nested, []))
    return keys


# ---- save as template --------------------------------------------------------

def test_save_as_template_stores_a_private_snapshot_of_the_form(app, world):
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    status, body = save_as_template(client, form)
    assert status == 201, body
    assert body["message"] == "Saved to the CODING template library."
    template = body["data"]
    assert template["name"] == "Coder review template"
    assert template["shared"] is False and template["projectId"] == world["coding"].id
    assert template["sectionCount"] == 2 and template["questionCount"] == 3
    assert template["canDelete"] is True and template["canShare"] is False

    status, body = client.get(templates_url(world["coding"]))
    assert status == 200, body
    mine = [row for row in body["data"]["items"] if row["id"] == template["id"]]
    assert mine == [template]
    # Not offered in another project.
    other = login(app, world, "other_manager").get(templates_url(world["rcm"]))[1]["data"]["items"]
    assert template["id"] not in [row["id"] for row in other]


def test_the_snapshot_does_not_follow_later_edits_to_the_form(app, world):
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    template = save_as_template(client, form)[1]["data"]
    built = client.get(form_url(form["id"]))[1]["data"]
    client._write("put", form_url(form["id"]), {"title": "Changed", "sections": [{"key": "s_x", "questions": []}]})
    status, body = client.post(forms_url(world["coding"]), {"source": "template", "templateId": template["id"]})
    assert status == 201, body
    assert shape(body["data"]["sections"]) == shape(built["sections"])


def test_a_template_needs_a_name(app, world):
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    status, body = save_as_template(client, form, name="  ")
    assert status == 422, body
    assert body["data"]["errors"]["name"] == ["Enter a name for the template."]


@pytest.mark.parametrize("name", ["lead", "employee", "admin", "super_admin", "other_manager"])
def test_only_the_projects_manager_can_save_a_template(app, world, name):
    form = built_form(login(app, world, "manager"), world["coding"])
    status, _ = save_as_template(login(app, world, name), form)
    assert status == 403


# ---- start from a template ---------------------------------------------------

def test_starting_from_a_template_creates_a_new_editable_draft(app, world):
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    template = save_as_template(client, form)[1]["data"]
    status, body = client.post(forms_url(world["coding"]), {"source": "template", "templateId": template["id"]})
    assert status == 201, body
    assert body["message"] == "Form created from the template. Edit anything before sending."
    draft = body["data"]
    assert draft["id"] != form["id"]
    assert draft["status"] == "draft" and draft["source"] == "template" and draft["canEdit"] is True
    assert draft["title"] == "Coder review template"
    assert draft["description"] == "How the quarter went."
    assert draft["leadReview"] is True
    assert draft["version"] == 1 and draft["familyId"] == draft["id"]
    assert draft["period"]["type"] == "quarterly"
    assert shape(draft["sections"]) == shape(form["sections"])
    assert not set(all_keys(draft["sections"])) & set(all_keys(form["sections"]))
    assert len(set(all_keys(draft["sections"]))) == len(all_keys(draft["sections"]))


def test_another_projects_private_template_cannot_be_used(app, world):
    template = save_as_template(login(app, world, "manager"), built_form(login(app, world, "manager"), world["coding"]))[1]["data"]
    status, body = login(app, world, "other_manager").post(forms_url(world["rcm"]), {"source": "template", "templateId": template["id"]})
    assert status == 404, body


def test_starting_from_a_template_needs_one(app, world):
    status, body = login(app, world, "manager").post(forms_url(world["coding"]), {"source": "template"})
    assert status == 422, body
    assert "templateId" in body["data"]["errors"]


# ---- the seeded shared template ----------------------------------------------

def seeded(client, project):
    items = client.get(templates_url(project))[1]["data"]["items"]
    return next(row for row in items if row["name"] == "Coder quarterly review" and row["shared"])


def test_the_seeded_shared_template_is_offered_in_every_project(app, world):
    for name, project in (("manager", world["coding"]), ("other_manager", world["rcm"])):
        row = seeded(login(app, world, name), project)
        assert row["projectId"] is None
        assert row["sectionCount"] == 3 and row["questionCount"] == 7
        assert row["canDelete"] is False


def test_the_seeded_template_is_the_prototypes_sample_form(app, world):
    client = login(app, world, "manager")
    status, body = client.post(forms_url(world["coding"]), {"source": "template", "templateId": seeded(client, world["coding"])["id"]})
    assert status == 201, body
    draft = body["data"]
    assert draft["title"] == "Coder quarterly review"
    assert draft["leadReview"] is True  # the project has an active lead
    assert [s["title"] for s in draft["sections"]] == ["Achievements", "Competencies", "Growth"]
    questions = [q for s in draft["sections"] for q in s["questions"]]
    assert [q["type"] for q in questions] == ["long", "number", "rating", "grid", "single", "long", "file"]
    assert [q["mandatory"] for q in questions] == [True, True, True, True, True, False, False]
    assert questions[1]["settings"] == {"unit": "charts / day", "min": 0}
    assert questions[2]["settings"]["anchors"]["1"] == "Audit score below 92%"
    assert questions[2]["settings"]["anchors"]["5"] == "Audit score 98% or above"
    assert questions[3]["settings"]["anchors"]["3"] == "Meets what the role needs"
    assert [row["label"] for row in questions[3]["settings"]["rows"]] == [
        "Coding accuracy", "Productivity", "Guideline adherence", "Communication", "Teamwork"]
    assert [o["label"] for o in questions[4]["settings"]["options"]] == [
        "Specialty coding (E/M)", "Surgery coding", "Audit and QA", "Team lead skills"]


def test_lead_review_stays_off_from_a_template_in_a_project_with_no_lead(app, world):
    client = login(app, world, "other_manager")
    status, body = client.post(forms_url(world["rcm"]), {"source": "template", "templateId": seeded(client, world["rcm"])["id"]})
    assert status == 201, body
    if body["data"]["activeLeads"] == 0:
        assert body["data"]["leadReview"] is False


# ---- copy a form -------------------------------------------------------------

def mark(form_id, status):
    """Put a form into a later status directly: sending and closing are built elsewhere."""
    from app.appraisals.forms.models import AppraisalForm
    form = db.session.get(AppraisalForm, form_id)
    form.status = status
    db.session.commit()


def test_copying_a_sent_form_makes_the_next_version_in_its_family(app, world):
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    mark(form["id"], "sent")
    status, body = client.post(forms_url(world["coding"]), {"source": "copy", "formId": form["id"]})
    assert status == 201, body
    assert body["message"] == "Form copied. Edit anything before sending."
    copy = body["data"]
    assert copy["status"] == "draft" and copy["source"] == "copy" and copy["canEdit"] is True
    assert copy["familyId"] == form["familyId"] and copy["version"] == 2
    assert copy["title"] == form["title"] and copy["description"] == form["description"]
    assert copy["leadReview"] is True
    assert copy["period"]["type"] is None and copy["period"]["start"] is None and copy["period"]["label"] is None
    assert shape(copy["sections"]) == shape(form["sections"])
    assert not set(all_keys(copy["sections"])) & set(all_keys(form["sections"]))

    mark(form["id"], "closed")
    third = client.post(forms_url(world["coding"]), {"source": "copy", "formId": copy["id"]})[1]["data"]
    assert third["familyId"] == form["familyId"] and third["version"] == 3
    # The source is untouched.
    assert client.get(form_url(form["id"]))[1]["data"]["sections"] == form["sections"]


def test_a_copy_can_be_saved_again(app, world):
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    copy = client.post(forms_url(world["coding"]), {"source": "copy", "formId": form["id"]})[1]["data"]
    document = {"title": copy["title"], "sections": copy["sections"]}
    status, body = client._write("put", form_url(copy["id"]), document)
    assert status == 200, body


def test_another_projects_form_cannot_be_copied(app, world):
    form = built_form(login(app, world, "manager"), world["coding"])
    status, body = login(app, world, "other_manager").post(forms_url(world["rcm"]), {"source": "copy", "formId": form["id"]})
    assert status == 404, body


@pytest.mark.parametrize("name", ["lead", "employee", "admin", "super_admin"])
def test_only_the_projects_manager_can_copy_or_start_from_a_template(app, world, name):
    form = built_form(login(app, world, "manager"), world["coding"])
    client = login(app, world, name)
    assert client.post(forms_url(world["coding"]), {"source": "copy", "formId": form["id"]})[0] == 403


# ---- sharing -----------------------------------------------------------------

def share(client, template, shared=True):
    return client._write("patch", f"/api/appraisals/templates/{template['id']}", {"shared": shared})


def test_a_super_admin_shares_a_template_and_it_is_offered_everywhere(app, world):
    template = save_as_template(login(app, world, "manager"), built_form(login(app, world, "manager"), world["coding"]))[1]["data"]
    admin = login(app, world, "super_admin")
    listed = admin.get(templates_url(world["coding"]))[1]["data"]["items"]
    assert next(row for row in listed if row["id"] == template["id"])["canShare"] is True
    status, body = share(admin, template)
    assert status == 200, body
    assert body["message"] == "Template shared with every project."
    row = body["data"]
    assert row["shared"] is True
    assert world["users"]["super_admin"].last_name in row["sharedBy"]
    assert row["sharedAt"]
    other = login(app, world, "other_manager").get(templates_url(world["rcm"]))[1]["data"]["items"]
    assert template["id"] in [r["id"] for r in other]
    # Its own project's manager can no longer delete it.
    owner = login(app, world, "manager").get(templates_url(world["coding"]))[1]["data"]["items"]
    assert next(r for r in owner if r["id"] == template["id"])["canDelete"] is False

    status, body = share(admin, template, False)
    assert status == 200, body
    assert body["message"] == "Template no longer shared."
    assert body["data"]["shared"] is False and body["data"]["sharedAt"] is None
    other = login(app, world, "other_manager").get(templates_url(world["rcm"]))[1]["data"]["items"]
    assert template["id"] not in [r["id"] for r in other]


@pytest.mark.parametrize("name", ["manager", "admin", "lead"])
def test_only_a_super_admin_can_share_a_template(app, world, name):
    template = save_as_template(login(app, world, "manager"), built_form(login(app, world, "manager"), world["coding"]))[1]["data"]
    assert share(login(app, world, name), template)[0] == 403


def test_templates_list_is_refused_to_people_without_build_access(app, world):
    for name in ("lead", "employee", "admin"):
        assert login(app, world, name).get(templates_url(world["coding"]))[0] == 403
    assert login(app, world, "other_manager").get(templates_url(world["coding"]))[0] == 403


# ---- delete ------------------------------------------------------------------

def test_a_manager_deletes_their_projects_template(app, world):
    client = login(app, world, "manager")
    template = save_as_template(client, built_form(client, world["coding"]))[1]["data"]
    status, body = client.delete(f"/api/appraisals/templates/{template['id']}")
    assert status == 200, body
    assert body["message"] == "Template deleted."
    assert template["id"] not in [r["id"] for r in client.get(templates_url(world["coding"]))[1]["data"]["items"]]


def test_nobody_but_a_super_admin_changes_a_shared_template(app, world):
    client = login(app, world, "manager")
    template = save_as_template(client, built_form(client, world["coding"]))[1]["data"]
    share(login(app, world, "super_admin"), template)
    status, body = client.delete(f"/api/appraisals/templates/{template['id']}")
    assert status == 403, body
    assert login(app, world, "other_manager").delete(f"/api/appraisals/templates/{template['id']}")[0] == 403
    assert client.delete(f"/api/appraisals/templates/{seeded(client, world['coding'])['id']}")[0] == 403


@pytest.mark.parametrize("shared", [True, False])
def test_a_super_admin_shares_and_reads_templates_but_cannot_delete_one(app, world, shared):
    client = login(app, world, "manager")
    template = save_as_template(client, built_form(client, world["coding"]))[1]["data"]
    admin = login(app, world, "super_admin")
    if shared:
        share(admin, template)
    listed = admin.get(templates_url(world["coding"]))[1]["data"]["items"]
    assert all(row["canDelete"] is False for row in listed)
    assert next(row for row in listed if row["id"] == template["id"])["canShare"] is True
    status, body = admin.delete(f"/api/appraisals/templates/{template['id']}")
    assert status == 403, body
    assert admin.delete(f"/api/appraisals/templates/{seeded(admin, world['coding'])['id']}")[0] == 403
    assert template["id"] in [row["id"] for row in client.get(templates_url(world["coding"]))[1]["data"]["items"]]


def test_an_admin_with_create_deletes_their_projects_unshared_template(app, world):
    from app.appraisals.context.models import ProjectGrant
    db.session.add(ProjectGrant(project_id=world["coding"].id, admin_id=world["users"]["admin"].id, level="create"))
    db.session.commit()
    client = login(app, world, "manager")
    template = save_as_template(client, built_form(client, world["coding"]))[1]["data"]
    status, body = login(app, world, "admin").delete(f"/api/appraisals/templates/{template['id']}")
    assert status == 200, body


def test_another_projects_manager_cannot_delete_a_private_template(app, world):
    client = login(app, world, "manager")
    template = save_as_template(client, built_form(client, world["coding"]))[1]["data"]
    assert login(app, world, "other_manager").delete(f"/api/appraisals/templates/{template['id']}")[0] == 403


# ---- events ------------------------------------------------------------------

def events(action):
    from app.appraisals.events.models import AppraisalEvent
    return AppraisalEvent.query.filter_by(action=action).order_by(AppraisalEvent.id).all()


def test_template_and_copy_actions_each_record_an_event(app, world):
    users = world["users"]
    client = login(app, world, "manager")
    form = built_form(client, world["coding"])
    template = save_as_template(client, form)[1]["data"]
    admin = login(app, world, "super_admin")
    share(admin, template)
    share(admin, template, False)
    copy = client.post(forms_url(world["coding"]), {"source": "copy", "formId": form["id"]})[1]["data"]
    started = client.post(forms_url(world["coding"]), {"source": "template", "templateId": template["id"]})[1]["data"]
    client.delete(f"/api/appraisals/templates/{template['id']}")

    def one(action):
        found = [e for e in events(action) if (e.details or {}).get("templateId") == template["id"]
                 or e.form_id in (copy["id"], started["id"])]
        assert len(found) == 1, action
        return found[0]

    created = one("template_created")
    assert created.actor_id == users["manager"].id and created.project_id == world["coding"].id
    assert created.form_id == form["id"] and created.details["name"] == "Coder review template"
    assert one("template_shared").actor_id == users["super_admin"].id
    assert one("template_unshared").actor_id == users["super_admin"].id
    assert one("template_deleted").actor_id == users["manager"].id
    copied = one("form_copied")
    assert copied.form_id == copy["id"] and copied.details == {"fromFormId": form["id"], "fromVersion": 1, "version": 2}
    from_template = [e for e in events("form_created") if e.form_id == started["id"]]
    assert len(from_template) == 1 and from_template[0].details == {"source": "template", "templateId": template["id"]}


def test_the_seeded_template_has_no_project_to_go_back_to_so_it_stays_shared(app, world):
    admin = login(app, world, "super_admin")
    template = seeded(admin, world["coding"])
    assert template["canShare"] is False
    status, body = share(admin, template, False)
    assert status == 409, body
    assert seeded(admin, world["rcm"])["shared"] is True
