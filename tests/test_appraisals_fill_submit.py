"""Appraisals: My appraisals - the list, opening one, saving answers as a draft and submitting, and who may do it."""
import datetime as dt

import pytest

from app.appraisals.answers.models import AppraisalAnswer
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.extensions import db
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
DEADLINE = "2026-12-18T23:59:00+05:30"
OPTIONS = [{"key": "o_1", "label": "Coding"}, {"key": "o_2", "label": "Auditing"}, {"key": "o_3", "label": "Other", "other": True}]


def q(key, type_, settings=None, mandatory=True, answered_by="employee", label=None):
    return {"key": key, "type": type_, "label": label or f"Question {key}", "helpText": f"Help for {key}",
            "mandatory": mandatory, "answeredBy": answered_by, "weight": 1, "settings": settings or {}, "condition": None}


QUESTIONS = [
    q("q_short", "short", {"maxLength": 50}),
    q("q_long", "long", {"minLength": 10, "maxLength": 200}),
    q("q_single", "single", {"options": OPTIONS}),
    q("q_multi", "multi", {"options": OPTIONS, "minPicks": 2, "maxPicks": 2}),
    q("q_drop", "dropdown", {"options": OPTIONS[:2]}),
    q("q_rating", "rating", {"scale": 5, "anchors": {"5": "Sets the standard"}, "allowComment": True}),
    q("q_grid", "grid", {"rows": [{"key": "r_1", "label": "Accuracy"}, {"key": "r_2", "label": "Speed"}], "scale": 3}),
    q("q_yesno", "yesno", {"commentOnNo": True}),
    q("q_number", "number", {"min": 0, "max": 400, "decimals": 1}),
    q("q_date", "date", {"earliest": "2026-10-01", "latest": "2026-12-31"}),
    q("q_goal", "goal"),
    q("q_file", "file", {"kinds": ["pdf"], "maxFiles": 2}, mandatory=False),
    q("q_optional", "short", mandatory=False),
    q("q_plain", "rating", {"scale": 3}, mandatory=False),
    q("q_manager", "long", answered_by="manager"),
]

FULL_ANSWERS = {
    "q_short": "Cleared the backlog",
    "q_long": "Took over audits for two new coders.",
    "q_single": {"key": "o_3", "otherText": "Training"},
    "q_multi": {"keys": ["o_1", "o_2"]},
    "q_drop": "o_2",
    "q_rating": {"value": 4, "comment": "Steady quarter"},
    "q_grid": {"r_1": 3, "r_2": 2},
    "q_yesno": {"value": "no", "comment": "Not yet"},
    "q_number": 96.5,
    "q_date": "2026-11-30",
    "q_goal": {"goal": "Cut rework", "target": "Under 2%", "achieved": "1.6%", "selfRating": 4},
}


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


@pytest.fixture
def sent(app, world):  # noqa: F811
    """A form with one question of each type, sent to coder_a and coder_b by the manager."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS[:7]},
                     {"key": "s_more", "title": "Goals and evidence", "questions": QUESTIONS[7:]}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    return {"form": body["data"], "a": rows[users["coder_a"].id], "b": rows[users["coder_b"].id], "manager": manager}


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def save_answers(client, assignment_id, answers):
    return client.patch(url(assignment_id, "/answers"), {"answers": answers})


def submit(client, assignment_id):
    return client.post(url(assignment_id, "/submit"), {})


def events(assignment_id, action):
    return AppraisalEvent.query.filter_by(assignment_id=assignment_id, action=action).all()


# ---- My appraisals -------------------------------------------------------------

def test_my_appraisals_lists_the_persons_assignments_with_who_sent_them_and_the_days_left(app, world, sent):
    client = login(app, world, "coder_a")
    status, body = client.get("/api/appraisals/my/assignments")
    assert status == 200, body
    manager = world["users"]["manager"]
    assert body["data"]["total"] == 1
    item = body["data"]["items"][0]
    assert item == {
        "id": sent["a"], "formId": sent["form"]["id"], "title": "Coder quarterly review",
        "period": sent["form"]["period"]["label"], "sentBy": f"Asn {manager.last_name}",
        "sentAt": "2026-12-08T10:00:00+05:30", "deadline": DEADLINE, "daysLeft": 10, "daysLeftLabel": "10 days left",
        "status": "not_started", "overdue": False, "submittedAt": None, "closed": False,
        "finalisedAt": None, "overallRating": None, "acknowledgedAt": None,
    }


def test_days_left_counts_calendar_days_in_india_time_and_reads_due_today_on_the_last_day(app, world, sent, clock):
    client = login(app, world, "coder_a")
    clock.now = dt.datetime(2026, 12, 18, 9, 0, tzinfo=INDIA)
    item = client.get("/api/appraisals/my/assignments")[1]["data"]["items"][0]
    assert (item["daysLeft"], item["daysLeftLabel"]) == (0, "Due today")
    # Already the 18th in India while it is still the 17th in UTC.
    clock.now = dt.datetime(2026, 12, 17, 20, 0, tzinfo=dt.timezone.utc)
    assert client.get("/api/appraisals/my/assignments")[1]["data"]["items"][0]["daysLeft"] == 0


def test_someone_with_no_assignments_gets_an_empty_list(app, world, sent):
    status, body = login(app, world, "qc").get("/api/appraisals/my/assignments")
    assert status == 200 and body["data"]["items"] == [] and body["data"]["total"] == 0


def test_the_employee_sees_statuses_past_submission_folded_into_submitted(app, world, sent):
    assignment = db.session.get(AppraisalAssignment, sent["a"])
    for stored in ("with_lead", "lead_reviewed", "resubmitted"):
        assignment.status = stored
        db.session.commit()
        item = login(app, world, "coder_a").get("/api/appraisals/my/assignments")[1]["data"]["items"][0]
        assert item["status"] == "submitted", stored


def test_an_open_assignment_past_its_deadline_shows_as_overdue(app, world, sent, clock):
    clock.now = dt.datetime(2026, 12, 19, 0, 5, tzinfo=INDIA)
    item = login(app, world, "coder_a").get("/api/appraisals/my/assignments")[1]["data"]["items"][0]
    assert item["overdue"] is True and item["daysLeftLabel"] == "Overdue"


# ---- opening one ---------------------------------------------------------------

def test_the_assignee_opens_their_form_with_only_the_employee_questions_by_section(app, world, sent):
    status, body = login(app, world, "coder_a").get(url(sent["a"]))
    assert status == 200, body
    data = body["data"]
    assert data["id"] == sent["a"] and data["status"] == "not_started" and data["canEdit"] is True
    assert data["form"]["title"] == "Coder quarterly review" and data["form"]["period"] == sent["form"]["period"]["label"]
    assert [section["title"] for section in data["sections"]] == ["Your quarter", "Goals and evidence"]
    keys = [question["key"] for section in data["sections"] for question in section["questions"]]
    assert keys == [question["key"] for question in QUESTIONS if question["answeredBy"] == "employee"]
    assert data["sections"][0]["questions"][0]["helpText"] == "Help for q_short"
    assert data["answers"] == {} and data["savedAt"] is None
    assert data["deadline"] == DEADLINE and data["daysLeft"] == 10


# ---- saving --------------------------------------------------------------------

def test_saving_answers_keeps_them_and_moves_the_assignment_to_in_progress(app, world, sent, clock):
    client = login(app, world, "coder_a")
    clock.now = dt.datetime(2026, 12, 9, 11, 30, tzinfo=INDIA)
    status, body = save_answers(client, sent["a"], {"q_short": "Cleared the backlog", "q_rating": {"value": 4}})
    assert status == 200, body
    assert body["message"] == ""
    assert body["data"] == {"savedAt": "2026-12-09T11:30:00+05:30", "status": "in_progress"}
    data = client.get(url(sent["a"]))[1]["data"]
    assert data["status"] == "in_progress"
    assert data["answers"] == {"q_short": "Cleared the backlog", "q_rating": {"value": 4}}
    assert data["savedAt"] == "2026-12-09T11:30:00+05:30"


def test_a_save_is_partial_and_the_last_write_wins_per_question(app, world, sent):
    client = login(app, world, "coder_a")
    assert save_answers(client, sent["a"], {"q_short": "First", "q_drop": "o_1"})[0] == 200
    assert save_answers(client, sent["a"], {"q_short": "Second"})[0] == 200
    assert save_answers(client, sent["a"], {"q_drop": None})[0] == 200
    assert client.get(url(sent["a"]))[1]["data"]["answers"] == {"q_short": "Second"}
    rows = AppraisalAnswer.query.filter_by(assignment_id=sent["a"]).all()
    assert {row.version for row in rows} == {1}


def test_every_type_of_answer_can_be_saved_and_read_back(app, world, sent):
    client = login(app, world, "coder_a")
    status, body = save_answers(client, sent["a"], FULL_ANSWERS)
    assert status == 200, body
    assert client.get(url(sent["a"]))[1]["data"]["answers"] == FULL_ANSWERS


def test_partial_drafts_of_a_grid_a_goal_and_a_rating_comment_are_kept(app, world, sent):
    client = login(app, world, "coder_a")
    partial = {"q_grid": {"r_1": 2}, "q_goal": {"goal": "Cut rework"}, "q_rating": {"comment": "Thinking"}, "q_long": ""}
    assert save_answers(client, sent["a"], partial)[0] == 200
    assert client.get(url(sent["a"]))[1]["data"]["answers"] == partial


def test_the_first_saved_answer_records_one_event(app, world, sent):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], {"q_short": "One"})
    save_answers(client, sent["a"], {"q_short": "Two"})
    started = events(sent["a"], "answers_started")
    assert len(started) == 1
    assert started[0].actor_id == world["users"]["coder_a"].id and started[0].details == {"version": 1}


@pytest.mark.parametrize("key,value", [
    ("q_short", 42),
    ("q_short", "x" * 51),
    ("q_long", "y" * 201),
    ("q_single", "o_1"),
    ("q_single", {"key": "o_9"}),
    ("q_single", {"key": "o_1", "otherText": "Only with Other"}),
    ("q_multi", {"keys": ["o_1", "o_1"]}),
    ("q_multi", {"keys": ["o_1", "o_2", "o_3"]}),
    ("q_multi", {"keys": ["o_9"]}),
    ("q_multi", {"keys": ["o_1"], "otherText": "No Other picked"}),
    ("q_drop", "o_3"),
    ("q_drop", {"key": "o_1"}),
    ("q_rating", {"value": 6}),
    ("q_rating", {"value": 0}),
    ("q_rating", {"value": 2.5}),
    ("q_rating", {"value": True}),
    ("q_rating", 4),
    ("q_plain", {"value": 2, "comment": "This rating takes no comment"}),
    ("q_grid", {"r_1": 4}),
    ("q_grid", {"r_9": 1}),
    ("q_yesno", {"value": "maybe"}),
    ("q_yesno", {"value": "yes", "comment": "Only on No"}),
    ("q_number", "12"),
    ("q_number", 401),
    ("q_number", -1),
    ("q_number", 1.25),
    ("q_number", True),
    ("q_date", "30/11/2026"),
    ("q_date", "2026-09-30"),
    ("q_date", "2027-01-01"),
    ("q_goal", {"goal": "x", "extra": "y"}),
    ("q_goal", {"goal": "x", "selfRating": 6}),
    ("q_goal", "Cut rework"),
    ("q_file", [{"name": "audit.pdf"}]),
])
def test_an_answer_of_the_wrong_shape_is_refused_at_its_question(app, world, sent, key, value):
    client = login(app, world, "coder_a")
    status, body = save_answers(client, sent["a"], {key: value, "q_optional": "Fine"})
    assert status == 422, body
    assert list(body["data"]["errors"]) == [key]
    assert client.get(url(sent["a"]))[1]["data"]["answers"] == {}, "nothing in a refused save is kept"


def test_a_question_that_is_not_on_the_employees_form_is_refused(app, world, sent):
    client = login(app, world, "coder_a")
    for key in ("q_manager", "q_unknown"):
        status, body = save_answers(client, sent["a"], {key: "Something"})
        assert status == 422, body
        assert body["data"]["errors"] == {key: ["This question is not on your form."]}


# ---- submitting ----------------------------------------------------------------

def test_submit_lists_each_unanswered_mandatory_question_with_its_wording(app, world, sent):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], {**FULL_ANSWERS, "q_multi": {"keys": ["o_1"]}, "q_long": "Too short", "q_grid": {"r_1": 1}})
    save_answers(client, sent["a"], {"q_goal": None})
    status, body = submit(client, sent["a"])
    assert status == 422, body
    assert body["message"] == "Answer 4 mandatory questions to submit."
    assert body["data"]["errors"] == {
        "q_long": ["This question is mandatory. Write at least 10 characters."],
        "q_multi": ["This question is mandatory. Pick at least 2."],
        "q_grid": ["This question is mandatory."],
        "q_goal": ["This question is mandatory."],
    }
    assert db.session.get(AppraisalAssignment, sent["a"]).status == "in_progress"


def test_an_unanswered_optional_question_does_not_block_submission(app, world, sent):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], FULL_ANSWERS)
    status, body = submit(client, sent["a"])
    assert status == 200, body


def test_submitting_makes_the_assignment_submitted_and_read_only(app, world, sent, clock):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], FULL_ANSWERS)
    clock.now = dt.datetime(2026, 12, 10, 16, 0, tzinfo=INDIA)
    status, body = submit(client, sent["a"])
    assert status == 200, body
    assert body["message"] == "Submitted. Your manager has been notified."
    data = body["data"]
    assert data["status"] == "submitted" and data["canEdit"] is False and data["submittedAt"] == "2026-12-10T16:00:00+05:30"
    assert data["answers"] == FULL_ANSWERS
    assignment = db.session.get(AppraisalAssignment, sent["a"])
    assert assignment.first_submitted_at is not None and assignment.latest_submitted_at == assignment.first_submitted_at
    submitted = events(sent["a"], "answers_submitted")
    assert len(submitted) == 1 and submitted[0].details == {"version": 1, "status": "submitted"}


def test_submitting_freezes_the_answers_as_version_1(app, world, sent):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], FULL_ANSWERS)
    submit(client, sent["a"])
    status, body = save_answers(client, sent["a"], {"q_short": "Changed my mind"})
    assert status == 409, body
    assert submit(client, sent["a"])[0] == 409
    rows = AppraisalAnswer.query.filter_by(assignment_id=sent["a"]).all()
    assert {row.version for row in rows} == {1}
    assert {row.question.key: row.value for row in rows} == FULL_ANSWERS
    assert db.session.get(AppraisalAssignment, sent["a"]).answer_version == 1


def test_a_submission_with_no_saves_still_needs_the_mandatory_answers(app, world, sent):
    status, body = submit(login(app, world, "coder_a"), sent["a"])
    assert status == 422
    assert len(body["data"]["errors"]) == 11


# ---- the deadline ----------------------------------------------------------------

def test_saves_and_submits_are_refused_after_the_deadline(app, world, sent, clock):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], FULL_ANSWERS)
    clock.now = dt.datetime(2026, 12, 19, 0, 0, tzinfo=INDIA)
    status, body = save_answers(client, sent["a"], {"q_short": "Late"})
    assert status == 409 and body["message"] == "The deadline has passed, so this appraisal can no longer be changed."
    assert submit(client, sent["a"])[0] == 409
    data = client.get(url(sent["a"]))[1]["data"]
    assert data["canEdit"] is False and data["overdue"] is True


def test_the_last_minute_before_the_deadline_still_counts(app, world, sent, clock):
    client = login(app, world, "coder_a")
    save_answers(client, sent["a"], FULL_ANSWERS)
    clock.now = dt.datetime(2026, 12, 18, 23, 59, tzinfo=INDIA)
    assert submit(client, sent["a"])[0] == 200


# ---- who may ----------------------------------------------------------------------

def test_another_employee_cannot_open_save_or_submit_someone_elses_assignment(app, world, sent):
    client = login(app, world, "coder_b")
    assert client.get(url(sent["a"]))[0] == 403
    assert save_answers(client, sent["a"], {"q_short": "Mine now"})[0] == 403
    assert submit(client, sent["a"])[0] == 403


def test_an_unknown_assignment_is_not_found(app, world, sent):
    assert login(app, world, "coder_a").get(url(sent["a"] + 100000))[0] == 404


def test_the_manager_sees_no_answers_before_submission_and_cannot_write_them(app, world, sent):
    employee = login(app, world, "coder_a")
    save_answers(employee, sent["a"], {"q_short": "A private draft"})
    manager = sent["manager"]
    status, body = manager.get(url(sent["a"]))
    assert status == 200, body
    assert body["data"]["answers"] is None and body["data"]["savedAt"] is None and body["data"]["canEdit"] is False
    assert "A private draft" not in str(body)
    assert save_answers(manager, sent["a"], {"q_short": "Written by the manager"})[0] == 403
    assert submit(manager, sent["a"])[0] == 403


def test_the_manager_sees_the_answers_once_submitted(app, world, sent):
    employee = login(app, world, "coder_a")
    save_answers(employee, sent["a"], FULL_ANSWERS)
    submit(employee, sent["a"])
    body = sent["manager"].get(url(sent["a"]))[1]
    assert body["data"]["answers"] == FULL_ANSWERS and body["data"]["status"] == "submitted"


@pytest.mark.parametrize("name", ["other_manager", "admin", "lead"])
def test_people_outside_the_assignment_are_refused(app, world, sent, name):
    client = login(app, world, name)
    assert client.get(url(sent["a"]))[0] == 403
    assert save_answers(client, sent["a"], {"q_short": "x"})[0] == 403
    assert submit(client, sent["a"])[0] == 403
