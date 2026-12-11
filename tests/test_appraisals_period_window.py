"""Appraisals: a draft's period, time window and lead-review switch, saved with the draft and checked by the server."""
import datetime as dt
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.appraisals.forms import services as form_services
from app.encryption.passwords import hash_password
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import Project, User

PASSWORD = "test-password"
INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
CASES = json.loads(Path(__file__).with_name("appraisal_rule_cases.json").read_text(encoding="utf-8"))
TODAY = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)


@pytest.fixture
def world(app):
    token = uuid4().hex[:8]
    coding = Project.query.filter_by(name="CODING").one()
    leadless = Project(name=f"APW-{token}")
    db.session.add(leadless)
    db.session.flush()
    roles = {code: Role.query.join(RoleType).filter(RoleType.code == code).first()
             for code in ("manager", "lead", "employee")}
    password_hash = hash_password(PASSWORD)
    users = {}

    def make(name, code, project, active=True):
        user = User(email=f"apw-{token}-{name}@example.com", first_name="Apw", last_name=f"{name}{token}",
                    emp_id=f"APW-{token}-{name}", role_id=roles[code].id, project_id=project.id,
                    password_hash=password_hash, first_login=False, is_active=active)
        db.session.add(user)
        db.session.flush()
        users[name] = user
        return user

    make("manager", "manager", coding)
    make("lead", "lead", coding)
    make("inactive_lead", "lead", coding, active=False)
    make("employee", "employee", coding)
    make("other_manager", "manager", leadless)
    make("leadless_employee", "employee", leadless)
    make("inactive_lead_elsewhere", "lead", leadless, active=False)
    db.session.commit()
    return {"users": users, "coding": coding, "leadless": leadless}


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


def create_form(client, project):
    status, body = client.post(f"/api/appraisals/projects/{project.id}/forms", {})
    assert status == 201, body
    return body["data"]


def save(client, form, **settings):
    document = {"title": form["title"], "description": None,
                "sections": [{"key": form["sections"][0]["key"], "title": "Section 1", "questions": []}], **settings}
    return client._write("put", f"/api/appraisals/forms/{form['id']}", document)


def saved_ok(client, form, **settings):
    status, body = save(client, form, **settings)
    assert status == 200, body
    return body["data"]


def active_leads_in(project):
    return (User.query.join(Role).join(RoleType)
            .filter(User.project_id == project.id, User.is_active.is_(True), RoleType.code == "lead").count())


# ---- a new draft -------------------------------------------------------------

def test_a_new_draft_covers_the_current_quarter_with_a_ten_day_window(app, world):
    form = create_form(login(app, world, "manager"), world["coding"])
    assert form["fyStartMonth"] == 4
    assert form["period"] == {"type": "quarterly", "quarter": 3, "half": None, "fyStartYear": 2026,
                              "start": "2026-10-01", "end": "2026-12-31", "label": "Q3 FY2026-27 (Oct–Dec 2026)"}
    assert form["window"]["mode"] == "days" and form["window"]["days"] == 10 and form["window"]["fixedEnd"] is None
    assert form["window"]["closesIfSentToday"] == "2026-12-18T23:59:00+05:30"
    assert form["leadReview"] is False


def test_the_financial_year_start_month_is_a_server_setting_copied_onto_the_form(app, world):
    client = login(app, world, "manager")
    app.config["APPRAISAL_FY_START_MONTH"] = 1
    try:
        form = create_form(client, world["coding"])
    finally:
        app.config.pop("APPRAISAL_FY_START_MONTH")
    assert form["fyStartMonth"] == 1
    assert form["period"]["label"] == "Q4 FY2026 (Oct–Dec 2026)"
    # Changing the setting later does not move a form that already exists.
    saved = saved_ok(client, form, period={"type": "quarterly", "quarter": 1, "fyStartYear": 2026})
    assert (saved["period"]["start"], saved["period"]["end"]) == ("2026-01-01", "2026-03-31")


# ---- period ------------------------------------------------------------------

def _choice(case_input):
    return {key: value for key, value in case_input.items() if key != "fyStartMonth"}


@pytest.mark.parametrize("case", [case for case in CASES["periodDates"] if case["input"]["fyStartMonth"] == 4],
                         ids=lambda case: case["name"])
def test_the_server_works_out_and_stores_the_period_dates(app, world, case):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    saved_ok(client, form, period=_choice(case["input"]))
    period = client.get(f"/api/appraisals/forms/{form['id']}")[1]["data"]["period"]
    assert (period["start"], period["end"]) == (case["expected"]["start"], case["expected"]["end"])
    assert period["type"] == case["input"]["type"]


def _choice_for_label(case_input):
    start = dt.date.fromisoformat(case_input["start"])
    fy_year = start.year if start.month >= 4 else start.year - 1
    months_in = (start.month - 4) % 12
    return {"quarterly": {"type": "quarterly", "quarter": months_in // 3 + 1, "fyStartYear": fy_year},
            "half": {"type": "half", "half": months_in // 6 + 1, "fyStartYear": fy_year},
            "annual": {"type": "annual", "fyStartYear": fy_year},
            "custom": {"type": "custom", "start": case_input["start"], "end": case_input["end"]}}[case_input["type"]]


@pytest.mark.parametrize("case", [case for case in CASES["periodLabel"] if case["input"]["fyStartMonth"] == 4],
                         ids=lambda case: case["name"])
def test_the_saved_period_carries_its_label_in_the_form_and_the_forms_list(app, world, case):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    saved = saved_ok(client, form, period=_choice_for_label(case["input"]))
    assert saved["period"]["label"] == case["expected"]
    listed = client.get(f"/api/appraisals/projects/{world['coding'].id}/forms")[1]["data"]["items"]
    assert next(item for item in listed if item["id"] == form["id"])["period"]["label"] == case["expected"]


def test_a_quarter_reloads_as_the_quarter_and_year_chosen(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    saved_ok(client, form, period={"type": "half", "half": 2, "fyStartYear": 2027})
    period = client.get(f"/api/appraisals/forms/{form['id']}")[1]["data"]["period"]
    assert (period["half"], period["quarter"], period["fyStartYear"]) == (2, None, 2027)


def test_a_custom_period_cannot_end_before_it_starts(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    status, body = save(client, form, period={"type": "custom", "start": "2026-11-30", "end": "2026-09-01"})
    assert status == 422, body
    assert body["data"]["errors"]["period"]["end"] == ["The end date can't be before the start date."]
    # A one-day period is fine.
    assert save(client, form, period={"type": "custom", "start": "2026-11-30", "end": "2026-11-30"})[0] == 200


@pytest.mark.parametrize("period, field", [
    ({"type": "quarterly", "fyStartYear": 2026}, "quarter"),
    ({"type": "quarterly", "quarter": 5, "fyStartYear": 2026}, "quarter"),
    ({"type": "half", "fyStartYear": 2026}, "half"),
    ({"type": "annual"}, "fyStartYear"),
    ({"type": "custom", "start": "2026-09-01"}, "end"),
    ({"type": "weekly"}, "type"),
])
def test_each_period_type_asks_for_its_own_fields(app, world, period, field):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    status, body = save(client, form, period=period)
    assert status == 422, body
    assert field in body["data"]["errors"]["period"]


def test_a_document_without_settings_leaves_them_as_they_were(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    saved_ok(client, form, period={"type": "annual", "fyStartYear": 2027}, window={"mode": "days", "days": 7})
    saved = saved_ok(client, form)
    assert saved["period"]["label"] == "Annual FY2027-28 (Apr 2027–Mar 2028)"
    assert saved["window"]["days"] == 7


# ---- time window -------------------------------------------------------------

@pytest.mark.parametrize("case", CASES["deadline"], ids=lambda case: case["name"])
def test_the_closing_notice_follows_the_deadline_rule(app, world, clock, case):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    clock.now = dt.datetime.fromisoformat(case["input"]["sentAt"])
    saved = saved_ok(client, form, window=case["input"]["window"])
    assert dt.datetime.fromisoformat(saved["window"]["closesIfSentToday"]) == dt.datetime.fromisoformat(case["expected"])


def test_a_window_can_be_any_number_of_days_or_a_fixed_end(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    saved = saved_ok(client, form, window={"mode": "days", "days": 21})
    assert (saved["window"]["mode"], saved["window"]["days"], saved["window"]["fixedEnd"]) == ("days", 21, None)
    saved = saved_ok(client, form, window={"mode": "fixed", "fixedEnd": "2026-12-20T18:00:00+05:30"})
    assert saved["window"]["mode"] == "fixed" and saved["window"]["days"] is None
    assert dt.datetime.fromisoformat(saved["window"]["fixedEnd"]) == dt.datetime(2026, 12, 20, 18, 0, tzinfo=INDIA)


def test_a_fixed_end_without_a_zone_is_india_time(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    saved = saved_ok(client, form, window={"mode": "fixed", "fixedEnd": "2026-12-20T18:00:00"})
    assert dt.datetime.fromisoformat(saved["window"]["fixedEnd"]) == dt.datetime(2026, 12, 20, 18, 0, tzinfo=INDIA)


@pytest.mark.parametrize("window, field, message", [
    ({"mode": "days", "days": 0}, "days", "Enter at least 1 day."),
    ({"mode": "days"}, "days", "Enter at least 1 day."),
    ({"mode": "fixed"}, "fixedEnd", "Choose the end date and time."),
])
def test_a_window_needs_at_least_one_day_or_an_end(app, world, window, field, message):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    status, body = save(client, form, window=window)
    assert status == 422, body
    assert body["data"]["errors"]["window"][field] == [message]


# ---- lead review -------------------------------------------------------------

def test_the_form_says_how_many_active_leads_the_project_has_and_lead_review_can_be_turned_on(app, world):
    client = login(app, world, "manager")
    form = create_form(client, world["coding"])
    assert form["activeLeads"] == active_leads_in(world["coding"]) >= 1
    saved = saved_ok(client, form, leadReview=True)
    assert saved["leadReview"] is True
    assert saved_ok(client, form, leadReview=False)["leadReview"] is False


def test_without_an_active_lead_the_server_will_not_turn_lead_review_on(app, world):
    client = login(app, world, "other_manager")
    form = create_form(client, world["leadless"])
    assert form["activeLeads"] == 0
    status, body = save(client, form, leadReview=True)
    assert status == 422, body
    assert body["data"]["errors"]["leadReview"] == ["No one in this project has a lead role, so every review goes straight to the manager."]
    assert saved_ok(client, form, leadReview=False)["leadReview"] is False


# ---- access ------------------------------------------------------------------

def test_another_projects_manager_cannot_change_the_period(app, world):
    form = create_form(login(app, world, "manager"), world["coding"])
    status, _ = save(login(app, world, "other_manager"), form, period={"type": "annual", "fyStartYear": 2026})
    assert status == 403
