"""Appraisals: conditional questions. A question may show only when the rating directly before it is 1 or 2, or only
when the Yes / No directly before it is No. The draft save refuses a condition that does not fit; a hidden question is
never required at submission and never rated."""
import datetime as dt
import json

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.forms import services as form_services
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
LOW, NO = {"when": "previousRatingLow"}, {"when": "previousAnswerNo"}


def q(key, type_, label=None, condition=None, settings=None, mandatory=True, answered_by="employee"):
    if settings is None:
        settings = {"scale": 5} if type_ == "rating" else {}
    return {"key": key, "type": type_, "label": label or key, "helpText": None, "mandatory": mandatory,
            "answeredBy": answered_by, "weight": 1, "settings": settings, "condition": condition}


# A rating with a follow-up shown on 1 or 2, then a Yes / No with a follow-up shown on No. Both follow-ups are mandatory.
QUESTIONS = [
    q("q_rate", "rating", "Quality of work", settings={"scale": 10}),
    q("q_why", "long", "What got in the way?", condition=LOW),
    q("q_goal", "yesno", "Did you meet your goal?"),
    q("q_miss", "short", "What was missing?", condition=NO),
]


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(form_services, "india_now", lambda: SENT)


def put(client, form, sections):
    return client._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": f"s_{index}", "title": f"Section {index}", "questions": questions}
                     for index, questions in enumerate(sections)]})


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


@pytest.fixture
def sent(app, world):  # noqa: F811
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = put(manager, form, [QUESTIONS])
    assert status == 200, body
    coder = world["users"]["coder_a"]
    status, body = send(manager, form, [coder])
    assert status == 200, body
    assignment = AppraisalAssignment.query.filter_by(form_id=form["id"], employee_id=coder.id).one()
    return {"id": assignment.id, "manager": manager, "employee": login(app, world, "coder_a")}


def answer(sent, answers):
    status, body = sent["employee"].patch(url(sent["id"], "/answers"), {"answers": answers})
    assert status == 200, body


def submit(sent):
    return sent["employee"].post(url(sent["id"], "/submit"), {})


# ---- saving a condition in the builder ---------------------------------------------------

def test_a_condition_that_fits_the_question_before_is_saved_and_read_back(app, world):
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = put(manager, form, [QUESTIONS])
    assert status == 200, body
    saved = [question["condition"] for question in body["data"]["sections"][0]["questions"]]
    assert saved == [None, LOW, None, NO]


@pytest.mark.parametrize("sections, where, message", [
    ([[q("q_1", "long", condition=LOW)]], "0.questions.0", "first question"),
    ([[q("q_1", "rating")], [q("q_2", "long", condition=LOW)]], "1.questions.0", "first question"),
    ([[q("q_1", "yesno"), q("q_2", "long", condition=LOW)]], "0.questions.1", "rating"),
    ([[q("q_1", "rating"), q("q_2", "long", condition=NO)]], "0.questions.1", "Yes / No"),
    ([[q("q_1", "short"), q("q_2", "long", condition=NO)]], "0.questions.1", "Yes / No"),
    ([[q("q_1", "rating", answered_by="manager"), q("q_2", "long", condition=LOW)]], "0.questions.1", "same person"),
    ([[q("q_1", "rating"), q("q_2", "long", condition={"when": "previousRatingHigh"})]], "0.questions.1", "Choose"),
    ([[q("q_1", "rating"), q("q_2", "long", condition={"when": "previousRatingLow", "extra": 1})]], "0.questions.1", "Choose"),
])
def test_the_server_refuses_a_condition_that_does_not_fit_at_that_question(app, world, sections, where, message):
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = put(manager, form, sections)
    assert status == 422, body
    section, _, question = where.split(".")
    errors = body["data"]["errors"]["sections"][section]["questions"][question]["condition"]
    assert message in errors[0], errors


# ---- submitting ---------------------------------------------------------------------------

def test_a_hidden_mandatory_question_is_not_needed_to_submit(app, world, sent):
    answer(sent, {"q_rate": {"value": 3}, "q_goal": {"value": "yes"}})
    status, body = submit(sent)
    assert status == 200, body


def test_a_shown_conditional_question_is_mandatory_at_submission(app, world, sent):
    # A raw 2 on the ten-point scale shows the follow-up; No shows the other.
    answer(sent, {"q_rate": {"value": 2}, "q_goal": {"value": "no"}})
    status, body = submit(sent)
    assert status == 422, body
    assert sorted(body["data"]["errors"]) == ["q_miss", "q_why"]
    answer(sent, {"q_why": "Two people left the team.", "q_miss": "Test data"})
    status, body = submit(sent)
    assert status == 200, body


def test_an_answer_left_behind_on_a_question_that_hid_again_does_not_count(app, world, sent):
    answer(sent, {"q_rate": {"value": 1}, "q_why": "Short-staffed", "q_goal": {"value": "yes"}})
    answer(sent, {"q_rate": {"value": 7}})
    assert submit(sent)[0] == 200
    data = sent["manager"].get(url(sent["id"]))[1]["data"]
    unrated = next(check for check in data["finaliseChecks"] if check["code"] == "unrated")
    assert unrated["keys"] == ["q_rate", "q_goal"]


# ---- reviewing ----------------------------------------------------------------------------

def test_a_hidden_question_is_not_rated_and_a_shown_one_is(app, world, sent):
    answer(sent, {"q_rate": {"value": 2}, "q_why": "Short-staffed", "q_goal": {"value": "yes"}})
    assert submit(sent)[0] == 200
    manager = sent["manager"]
    data = manager.get(url(sent["id"]))[1]["data"]
    unrated = next(check for check in data["finaliseChecks"] if check["code"] == "unrated")
    assert unrated["keys"] == ["q_rate", "q_why", "q_goal"]

    status, body = manager.patch(url(sent["id"], "/review"), {"ratings": {"q_miss": 3}})
    assert status == 422 and "ratings.q_miss" in json.dumps(body)

    status, body = manager.patch(url(sent["id"], "/review"), {"ratings": {"q_rate": 2, "q_why": 4, "q_goal": 3}})
    assert status == 200, body
    review = manager.get(url(sent["id"]))[1]["data"]["review"]
    assert review["suggestedScore"] == pytest.approx(3.0)
