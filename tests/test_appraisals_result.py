"""Appraisals: the employee's result once the manager finalises (what they see at each status, listed by the keys
allowed rather than the keys forbidden, so a new field leaking to the employee fails here), and acknowledging it."""
import datetime as dt
import json

import pytest

from app.appraisals import access
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.extensions import db
from tests.test_appraisals_assign_send import login, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import (COMPLETE, SENT, clock, finalise, save_review, set_status,  # noqa: F401
                                          submitted, url, view)

# What the employee's read of their own assignment may contain. Anything else is a leak.
EMPLOYEE_KEYS = {"id", "formId", "title", "period", "sentBy", "sentAt", "deadline", "daysLeft", "daysLeftLabel", "overdue",
                 "status", "submittedAt", "finalisedAt", "overallRating", "acknowledgedAt", "form", "sections", "answers",
                 "savedAt", "answerVersion", "canEdit", "openQuestions", "canAcknowledge", "acknowledgement",
                 # while changes are requested: the request's round, message, due time and reopened questions
                 "changeRequest",
                 # whether the form is closed
                 "closed"}
# Once finalised the manager's review is added, with only these parts.
EMPLOYEE_REVIEW_KEYS = {"ratings", "comments", "summary", "overallRating", "feedback", "savedAt", "finalisedAt", "finalisedBy"}
# Once finalised (and acknowledged) the manager's answers to manager-answered questions are added too; never before.
FINALISED_KEYS = EMPLOYEE_KEYS | {"review", "managerAnswers"}
FEEDBACK_KEYS = {"kind", "text", "dueDate"}
LIST_KEYS = {"id", "formId", "title", "period", "sentBy", "sentAt", "deadline", "daysLeft", "daysLeftLabel", "overdue",
             "status", "submittedAt", "finalisedAt", "overallRating", "acknowledgedAt", "closed"}
PRIVATE_REASON = "Private reason for the overall"
REVIEW = {**COMPLETE, "overallRating": 4, "overallReason": PRIVATE_REASON,
          "feedback": [*COMPLETE["feedback"], {"kind": "improvement", "text": "Speed on long charts"},
                       {"kind": "action", "text": "Shadow QA twice a month", "dueDate": "2027-01-15"}]}


@pytest.fixture
def finalised(submitted, clock):  # noqa: F811
    assert save_review(submitted["manager"], submitted["id"], REVIEW)[0] == 200
    clock.now = SENT + dt.timedelta(days=1)
    assert finalise(submitted["manager"], submitted["id"])[0] == 200
    return submitted


def acknowledge(client, assignment_id, body=None):
    return client.post(url(assignment_id, "/acknowledge"), {} if body is None else body)


def my_list_item(client, assignment_id):
    status, body = client.get("/api/appraisals/my/assignments")
    assert status == 200, body
    return next(item for item in body["data"]["items"] if item["id"] == assignment_id)


# ---- what the employee sees at each status -------------------------------------------

@pytest.mark.parametrize("stored", ["not_started", "in_progress", "submitted", "with_lead", "lead_reviewed",
                                    "changes_requested", "resubmitted"])
def test_before_finalisation_the_employee_reads_only_their_own_answers(app, world, finalised, stored):
    set_status(finalised["id"], stored)
    data = view(finalised["employee"], finalised["id"])
    assert set(data) <= EMPLOYEE_KEYS, set(data) - EMPLOYEE_KEYS
    assert (data["overallRating"], data["finalisedAt"], data["acknowledgement"], data["canAcknowledge"]) == (None, None, None, False)
    text = json.dumps(data)
    for secret in (REVIEW["summary"], PRIVATE_REASON, "Owns the audit backlog", "A clear step up this quarter.",
                   COMPLETE["answers"]["q_notes"]):
        assert secret not in text, (stored, secret)
    item = my_list_item(finalised["employee"], finalised["id"])
    assert set(item) <= LIST_KEYS and item["overallRating"] is None and item["finalisedAt"] is None


def test_once_finalised_the_employee_reads_the_managers_review_and_nothing_else(app, world, finalised):
    data = view(finalised["employee"], finalised["id"])
    assert set(data) <= FINALISED_KEYS, set(data) - FINALISED_KEYS
    assert data["managerAnswers"]["answers"] == COMPLETE["answers"]
    assert set(data["review"]) <= EMPLOYEE_REVIEW_KEYS, set(data["review"]) - EMPLOYEE_REVIEW_KEYS
    assert all(set(point) <= FEEDBACK_KEYS for point in data["review"]["feedback"])
    review = data["review"]
    assert review["ratings"] == COMPLETE["ratings"] and review["comments"] == COMPLETE["comments"]
    assert review["summary"] == COMPLETE["summary"] and review["overallRating"] == 4
    assert review["feedback"][2] == {"kind": "action", "text": "Shadow QA twice a month", "dueDate": "2027-01-15"}
    assert review["finalisedBy"] == f"Asn {world['users']['manager'].last_name}"
    assert PRIVATE_REASON not in json.dumps(data)
    assert data["status"] == "finalised" and data["canAcknowledge"] is True and data["acknowledgement"] is None
    assert data["finalisedAt"] == "2026-12-09T10:00:00+05:30" and data["overallRating"] == 4


def test_my_appraisals_shows_the_finalised_date_and_overall_rating(app, world, finalised):
    item = my_list_item(finalised["employee"], finalised["id"])
    assert set(item) <= LIST_KEYS
    assert (item["status"], item["finalisedAt"], item["overallRating"], item["acknowledgedAt"]) == (
        "finalised", "2026-12-09T10:00:00+05:30", 4, None)


# ---- acknowledging ---------------------------------------------------------------------

def test_acknowledging_sets_the_status_date_and_comment_and_records_an_event(app, world, finalised, clock):
    clock.now = SENT + dt.timedelta(days=2)
    status, body = acknowledge(finalised["employee"], finalised["id"], {"comment": "  Thanks, agreed on the speed goal.  "})
    assert status == 200, body
    assert body["message"] == "Acknowledged. Your manager has been notified."
    data = body["data"]
    assert data["status"] == "acknowledged" and data["canAcknowledge"] is False
    assert data["acknowledgement"] == {"at": "2026-12-10T10:00:00+05:30", "comment": "Thanks, agreed on the speed goal."}
    assert data["acknowledgedAt"] == "2026-12-10T10:00:00+05:30"
    assert set(data) <= FINALISED_KEYS
    assert data["managerAnswers"]["answers"] == COMPLETE["answers"]
    assert data["review"]["summary"] == COMPLETE["summary"]
    event = AppraisalEvent.query.filter_by(assignment_id=finalised["id"], action="appraisal_acknowledged").one()
    assert event.actor_id == world["users"]["coder_a"].id
    assert event.details == {"comment": "Thanks, agreed on the speed goal."}
    assert my_list_item(finalised["employee"], finalised["id"])["acknowledgedAt"] == "2026-12-10T10:00:00+05:30"


def test_the_comment_is_optional(app, world, finalised):
    for body in (None, {"comment": None}):
        set_status(finalised["id"], "finalised")
        status, reply = acknowledge(finalised["employee"], finalised["id"], body)
        assert status == 200, reply
        assert reply["data"]["acknowledgement"]["comment"] is None
    assert acknowledge(finalised["employee"], finalised["id"], {"comment": "   "})[0] == 409  # already acknowledged
    stored = db.session.get(AppraisalAssignment, finalised["id"])
    db.session.refresh(stored)
    assert stored.acknowledgement_comment is None


def test_a_blank_comment_is_kept_as_none_and_a_long_one_is_refused(app, world, finalised):
    status, body = acknowledge(finalised["employee"], finalised["id"], {"comment": "x" * 5001})
    assert status == 422, body
    assert "comment" in json.dumps(body)
    status, body = acknowledge(finalised["employee"], finalised["id"], {"comment": "   "})
    assert status == 200, body
    assert body["data"]["acknowledgement"]["comment"] is None


def test_after_acknowledging_the_appraisal_is_read_only_for_everyone(app, world, finalised):
    assert acknowledge(finalised["employee"], finalised["id"])[0] == 200
    assert acknowledge(finalised["employee"], finalised["id"])[0] == 409
    assert save_review(finalised["manager"], finalised["id"], {"ratings": {"q_rate": 1}})[0] == 409
    assert finalise(finalised["manager"], finalised["id"])[0] == 409
    assert finalised["employee"].patch(url(finalised["id"], "/answers"), {"answers": {"q_best": "Changed"}})[0] == 409
    assert finalised["employee"].post(url(finalised["id"], "/submit"), {})[0] == 409
    manager_view = view(finalised["manager"], finalised["id"])
    assert manager_view["canReview"] is False
    employee_view = view(finalised["employee"], finalised["id"])
    assert employee_view["canEdit"] is False and employee_view["canAcknowledge"] is False


@pytest.mark.parametrize("stored", ["submitted", "with_lead", "lead_reviewed", "resubmitted", "changes_requested", "in_progress"])
def test_acknowledging_is_refused_before_finalisation(app, world, submitted, stored):
    set_status(submitted["id"], stored)
    status, body = acknowledge(submitted["employee"], submitted["id"])
    assert status == 409, body
    assert db.session.get(AppraisalAssignment, submitted["id"]).acknowledged_at is None


@pytest.mark.parametrize("name", ["manager", "coder_b", "lead", "other_manager", "admin"])
def test_only_the_assignee_may_acknowledge(app, world, finalised, name):
    status, body = acknowledge(login(app, world, name), finalised["id"])
    assert status == 403, body
    assert db.session.get(AppraisalAssignment, finalised["id"]).status == "finalised"


def test_acknowledging_an_unknown_appraisal_is_not_found(app, world, finalised):
    assert acknowledge(finalised["employee"], 999_999_999)[0] == 404


def test_the_rule_for_acknowledging_now_is_one_function(app, world, finalised):
    assignment = db.session.get(AppraisalAssignment, finalised["id"])
    coder, manager = world["users"]["coder_a"], world["users"]["manager"]
    assert access.may_acknowledge(coder, assignment) is True
    assert access.may_acknowledge(manager, assignment) is False
    assignment.status = "acknowledged"
    assert access.may_acknowledge(coder, assignment) is False
    db.session.rollback()


# ---- what the manager sees --------------------------------------------------------------

def test_the_managers_review_shows_that_the_employee_acknowledged_when_and_their_comment(app, world, finalised, clock):
    assert view(finalised["manager"], finalised["id"])["acknowledgement"] is None
    clock.now = SENT + dt.timedelta(days=3)
    acknowledge(finalised["employee"], finalised["id"], {"comment": "Read it, will work on speed."})
    data = view(finalised["manager"], finalised["id"])
    assert data["status"] == "acknowledged"
    assert data["acknowledgement"] == {"at": "2026-12-11T10:00:00+05:30", "comment": "Read it, will work on speed."}
    assert "canAcknowledge" not in data or data["canAcknowledge"] is False
