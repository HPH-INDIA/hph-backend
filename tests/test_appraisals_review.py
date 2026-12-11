"""Appraisals: the manager's review of a submitted response (ratings, comments, feedback points, overall rating),
saved as a draft the employee cannot see, and finalising it once the finalise checks pass."""
import datetime as dt
import json

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.reviews.models import AppraisalReview
from app.extensions import db
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
ROWS = [{"key": "r_1", "label": "Accuracy"}, {"key": "r_2", "label": "Speed"}, {"key": "r_3", "label": "Teamwork"}]


def q(key, type_, label, weight=1, settings=None, answered_by="employee", mandatory=True):
    return {"key": key, "type": type_, "label": label, "helpText": None, "mandatory": mandatory, "answeredBy": answered_by,
            "weight": weight, "settings": settings or {}, "condition": None}


# The spec's worked example: a rating at weight 1, a text answer at weight 2 and a three-row grid at weight 1.
QUESTIONS = [
    q("q_rate", "rating", "Quality of work", 1, {"scale": 10}),
    q("q_best", "long", "Your best work", 2),
    q("q_grid", "grid", "Skills", 1, {"rows": ROWS, "scale": 5}),
    q("q_file", "file", "Certificates", 1, {"kinds": ["pdf"], "maxFiles": 2}, mandatory=False),
    q("q_notes", "long", "Manager notes", 1, answered_by="manager"),
]
ANSWERS = {"q_rate": {"value": 8}, "q_best": "Cleared the audit backlog.", "q_grid": {"r_1": 4, "r_2": 2, "r_3": 5}}
# Spec example ratings: (5 + 2 × 3 + 4 + 4 + 5) ÷ 6 = 4.0.
SPEC_RATINGS = {"q_rate": 5, "q_best": 3, "q_grid:r_1": 4, "q_grid:r_2": 4, "q_grid:r_3": 5}
COMPLETE = {
    "ratings": {"q_rate": 4, "q_best": 3, "q_grid:r_1": 4, "q_grid:r_2": 3, "q_grid:r_3": 4},
    "comments": {"q_best": "A clear step up this quarter."},
    "summary": "A steady quarter with real ownership of audits.",
    "feedback": [{"kind": "strength", "text": "Owns the audit backlog"}],
    # the form's mandatory manager-answered question
    "answers": {"q_notes": "Ready to mentor a new coder."},
}
SECRET_COMMENT = "Manager-only remark about speed"


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


@pytest.fixture
def submitted(app, world):  # noqa: F811
    """coder_a has submitted; coder_b has not started."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    employee = login(app, world, "coder_a")
    assert employee.patch(url(rows[users["coder_a"].id], "/answers"), {"answers": ANSWERS})[0] == 200
    assert employee.post(url(rows[users["coder_a"].id], "/submit"), {})[0] == 200
    return {"id": rows[users["coder_a"].id], "pending": rows[users["coder_b"].id], "manager": manager, "employee": employee,
            "form": form}


def url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def save_review(client, assignment_id, review):
    return client.patch(url(assignment_id, "/review"), review)


def finalise(client, assignment_id):
    return client.post(url(assignment_id, "/finalise"), {})


def view(client, assignment_id):
    status, body = client.get(url(assignment_id))
    assert status == 200, body
    return body["data"]


def set_status(assignment_id, status):
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    assignment.status = status
    db.session.commit()


def check_codes(body):
    return [check["code"] for check in body["data"]["checks"]]


def grant(world, level):
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"]["admin"].id, level=level))
    db.session.commit()


# ---- opening a response ----------------------------------------------------------------

def test_the_manager_opens_a_submitted_response_with_who_it_is_and_an_empty_review(app, world, submitted):
    data = view(submitted["manager"], submitted["id"])
    coder = world["users"]["coder_a"]
    assert data["employee"] == {"id": coder.id, "name": f"Asn {coder.last_name}", "empId": coder.emp_id,
                                "role": world["roles"]["coder"].title}
    assert data["status"] == "submitted" and data["submittedAt"] == "2026-12-08T10:00:00+05:30"
    assert data["answers"] == ANSWERS
    assert data["canReview"] is True
    assert data["review"] == {"ratings": {}, "comments": {}, "summary": None, "overallRating": None, "overallReason": None,
                              "feedback": [], "suggestedScore": None, "savedAt": None, "finalisedAt": None, "finalisedBy": None}
    assert [check["code"] for check in data["finaliseChecks"]] == ["unrated", "overall_rating", "overall_comment", "feedback",
                                                                  "manager_questions"]
    # Every employee question except the file upload is rated; each grid row on its own.
    assert data["finaliseChecks"][0]["keys"] == ["q_rate", "q_best", "q_grid:r_1", "q_grid:r_2", "q_grid:r_3"]


# ---- saving a draft --------------------------------------------------------------------

def test_a_draft_keeps_ratings_comments_feedback_points_and_the_overall_rating(app, world, submitted, clock):
    clock.now = SENT + dt.timedelta(hours=2)
    status, body = save_review(submitted["manager"], submitted["id"], {
        "ratings": SPEC_RATINGS, "comments": {"q_grid": "Speed improved late on."}, "summary": "Good quarter.",
        "overallRating": 4, "overallReason": None,
        "feedback": [{"kind": "strength", "text": "Owns audits"}, {"kind": "improvement", "text": "Speed on long charts"},
                     {"kind": "action", "text": "Shadow QA twice a month", "dueDate": "2027-01-15"}]})
    assert status == 200, body
    # Autosave: no message, so the browser raises no toast.
    assert body["message"] == "" and body["data"]["savedAt"] == "2026-12-08T12:00:00+05:30"
    review = view(submitted["manager"], submitted["id"])["review"]
    assert review["ratings"] == SPEC_RATINGS
    assert review["comments"] == {"q_grid": "Speed improved late on."}
    assert (review["summary"], review["overallRating"]) == ("Good quarter.", 4)
    assert review["feedback"] == [
        {"kind": "strength", "text": "Owns audits", "dueDate": None},
        {"kind": "improvement", "text": "Speed on long charts", "dueDate": None},
        {"kind": "action", "text": "Shadow QA twice a month", "dueDate": "2027-01-15"},
    ]
    assert review["savedAt"] == "2026-12-08T12:00:00+05:30"


def test_the_suggested_score_is_the_weighted_mean_with_each_grid_row_at_its_questions_weight(app, world, submitted):
    save_review(submitted["manager"], submitted["id"], {"ratings": SPEC_RATINGS})
    assert view(submitted["manager"], submitted["id"])["review"]["suggestedScore"] == pytest.approx(4.0)
    # Only rated items count.
    save_review(submitted["manager"], submitted["id"], {"ratings": {"q_rate": None, "q_grid:r_1": None, "q_grid:r_2": None, "q_grid:r_3": 2}})
    assert view(submitted["manager"], submitted["id"])["review"]["suggestedScore"] == pytest.approx((3 * 2 + 2) / 3)


def test_a_save_is_partial_per_rating_and_comment_and_null_clears_one(app, world, submitted):
    manager = submitted["manager"]
    save_review(manager, submitted["id"], {"ratings": {"q_rate": 4, "q_best": 3}, "comments": {"q_rate": "Solid", "q_best": "Clear"}})
    save_review(manager, submitted["id"], {"ratings": {"q_best": None, "q_grid:r_1": 2}, "comments": {"q_best": None}})
    review = view(manager, submitted["id"])["review"]
    assert review["ratings"] == {"q_rate": 4, "q_grid:r_1": 2}
    assert review["comments"] == {"q_rate": "Solid"}


def test_feedback_points_are_replaced_as_a_whole_list_and_kept_in_order(app, world, submitted):
    manager = submitted["manager"]
    save_review(manager, submitted["id"], {"feedback": [{"kind": "strength", "text": "A"}, {"kind": "strength", "text": "B"}]})
    save_review(manager, submitted["id"], {"feedback": [{"kind": "strength", "text": "B"}]})
    assert view(manager, submitted["id"])["review"]["feedback"] == [{"kind": "strength", "text": "B", "dueDate": None}]
    # Leaving feedback out keeps it.
    save_review(manager, submitted["id"], {"summary": "Fine"})
    assert len(view(manager, submitted["id"])["review"]["feedback"]) == 1


@pytest.mark.parametrize("review, field", [
    ({"ratings": {"q_rate": 6}}, "ratings.q_rate"),
    ({"ratings": {"q_rate": 0}}, "ratings.q_rate"),
    ({"ratings": {"q_file": 3}}, "ratings.q_file"),
    ({"ratings": {"q_notes": 3}}, "ratings.q_notes"),
    ({"ratings": {"q_grid": 3}}, "ratings.q_grid"),
    ({"ratings": {"q_grid:r_9": 3}}, "ratings.q_grid:r_9"),
    ({"comments": {"q_unknown": "Hi"}}, "comments.q_unknown"),
    ({"overallRating": 6}, "overallRating"),
    ({"feedback": [{"kind": "praise", "text": "Hi"}]}, "feedback"),
    ({"feedback": [{"kind": "strength", "text": "  "}]}, "feedback"),
])
def test_a_review_of_the_wrong_shape_is_refused_at_its_field(app, world, submitted, review, field):
    status, body = save_review(submitted["manager"], submitted["id"], review)
    assert status == 422, body
    assert field in json.dumps(body)


def test_a_draft_can_be_saved_while_the_appraisal_is_with_the_lead(app, world, submitted):
    set_status(submitted["id"], "with_lead")
    status, body = save_review(submitted["manager"], submitted["id"], {"ratings": {"q_rate": 4}})
    assert status == 200, body


@pytest.mark.parametrize("stored", ["changes_requested", "finalised", "acknowledged"])
def test_a_draft_is_refused_once_the_appraisal_is_not_with_the_reviewers(app, world, submitted, stored):
    set_status(submitted["id"], stored)
    status, body = save_review(submitted["manager"], submitted["id"], {"ratings": {"q_rate": 4}})
    assert status == 409, body


def test_a_draft_is_refused_before_the_employee_submits(app, world, submitted):
    status, body = save_review(submitted["manager"], submitted["pending"], {"ratings": {"q_rate": 4}})
    assert status == 409, body


# ---- what the employee sees ------------------------------------------------------------

def test_the_employee_sees_none_of_the_managers_review_until_it_is_finalised(app, world, submitted):
    save_review(submitted["manager"], submitted["id"], {**COMPLETE, "comments": {"q_grid": SECRET_COMMENT}, "overallRating": 4,
                                                        "overallReason": "Private reason"})
    for status in ("submitted", "with_lead", "lead_reviewed", "resubmitted", "changes_requested"):
        set_status(submitted["id"], status)
        data = view(submitted["employee"], submitted["id"])
        text = json.dumps(data)
        assert "review" not in data and "finaliseChecks" not in data
        for secret in (SECRET_COMMENT, "Private reason", COMPLETE["summary"], "Owns the audit backlog", "suggestedScore"):
            assert secret not in text, (status, secret)
        listed = json.dumps(submitted["employee"].get("/api/appraisals/my/assignments")[1])
        assert SECRET_COMMENT not in listed


def test_once_finalised_the_employee_sees_the_review_without_the_suggested_score(app, world, submitted):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    assert finalise(submitted["manager"], submitted["id"])[0] == 200
    data = view(submitted["employee"], submitted["id"])
    assert data["review"]["summary"] == COMPLETE["summary"]
    assert data["review"]["overallRating"] == 4
    assert "suggestedScore" not in data["review"] and "finaliseChecks" not in data


# ---- finalising ------------------------------------------------------------------------

def test_finalising_locks_the_appraisal_and_records_who_when_the_score_and_an_event(app, world, submitted, clock):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    clock.now = SENT + dt.timedelta(days=1)
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 200, body
    assert body["message"] == f"Finalised. {world['users']['coder_a'].first_name} {world['users']['coder_a'].last_name} can now see the result."
    data = body["data"]
    assert data["status"] == "finalised" and data["canReview"] is False
    assert data["review"]["finalisedAt"] == "2026-12-09T10:00:00+05:30"
    assert data["review"]["finalisedBy"] == f"Asn {world['users']['manager'].last_name}"
    assignment = db.session.get(AppraisalAssignment, submitted["id"])
    assert assignment.finalised_by_id == world["users"]["manager"].id
    stored = AppraisalReview.query.filter_by(assignment_id=submitted["id"], kind="manager").one()
    # (4 + 2 × 3 + 4 + 3 + 4) ÷ 6 = 3.5; the overall defaults to it rounded.
    assert float(stored.suggested_score) == pytest.approx(3.5)
    assert stored.overall_rating == 4
    event = AppraisalEvent.query.filter_by(assignment_id=submitted["id"], action="appraisal_finalised").one()
    assert event.actor_id == world["users"]["manager"].id
    assert event.details == {"overallRating": 4, "suggestedScore": 3.5}
    # Ratings and answers are locked.
    assert save_review(submitted["manager"], submitted["id"], {"ratings": {"q_rate": 1}})[0] == 409
    assert submitted["employee"].patch(url(submitted["id"], "/answers"), {"answers": {"q_best": "Changed"}})[0] == 409
    assert finalise(submitted["manager"], submitted["id"])[0] == 409


def test_finalise_lists_everything_missing_on_an_empty_review(app, world, submitted):
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 422, body
    assert check_codes(body) == ["unrated", "overall_rating", "overall_comment", "feedback", "manager_questions"]
    assert body["data"]["checks"][0] == {"code": "unrated", "message": "Rate 5 more items.",
                                         "keys": ["q_rate", "q_best", "q_grid:r_1", "q_grid:r_2", "q_grid:r_3"]}
    assert db.session.get(AppraisalAssignment, submitted["id"]).status == "submitted"


@pytest.mark.parametrize("change, code", [
    ({"ratings": {"q_grid:r_3": None}}, "unrated"),
    ({"summary": "  "}, "overall_comment"),
    ({"feedback": []}, "feedback"),
    # Suggested 3.5: a final 5 is 1.5 away and needs a reason; with one it passes.
    ({"overallRating": 5}, "overall_reason"),
    # Self-rating 8 of 10 is 4.0, so a manager rating of 2 is flagged and needs a comment on the question.
    ({"ratings": {"q_rate": 2}}, "gap_comment"),
    # Grid self-rating 2 against a rating of 4.
    ({"ratings": {"q_grid:r_2": 4}}, "gap_comment"),
    # 1 or 5 needs a comment.
    ({"ratings": {"q_grid:r_1": 5}}, "extreme_comment"),
])
def test_finalise_refuses_each_unmet_check(app, world, submitted, change, code):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    save_review(submitted["manager"], submitted["id"], change)
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 422, body
    assert code in check_codes(body)


def test_finalise_passes_once_each_check_is_met(app, world, submitted):
    manager = submitted["manager"]
    save_review(manager, submitted["id"], {**COMPLETE, "ratings": {**COMPLETE["ratings"], "q_rate": 2, "q_grid:r_1": 5}, "overallRating": 5})
    assert check_codes(finalise(manager, submitted["id"])[1]) == ["overall_reason", "gap_comment", "extreme_comment"]
    save_review(manager, submitted["id"], {"overallReason": "Led the audit migration.", "comments": {"q_rate": "Several reworks.", "q_grid": "Spotless accuracy."}})
    status, body = finalise(manager, submitted["id"])
    assert status == 200, body


def test_finalise_is_refused_while_the_appraisal_is_with_the_lead(app, world, submitted):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    set_status(submitted["id"], "with_lead")
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 409, body
    assert check_codes(body) == ["with_lead"]


@pytest.mark.parametrize("stored", ["lead_reviewed", "resubmitted"])
def test_finalise_works_from_every_status_waiting_for_the_manager(app, world, submitted, stored):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    set_status(submitted["id"], stored)
    assert finalise(submitted["manager"], submitted["id"])[0] == 200


@pytest.mark.parametrize("stored", ["in_progress", "changes_requested", "acknowledged"])
def test_finalise_is_refused_when_the_appraisal_is_not_reviewable(app, world, submitted, stored):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    set_status(submitted["id"], stored)
    status, body = finalise(submitted["manager"], submitted["id"])
    assert status == 409, body


# ---- who may review ----------------------------------------------------------------------

@pytest.mark.parametrize("name", ["coder_a", "coder_b", "lead", "other_manager", "admin"])
def test_only_a_manager_of_the_project_may_save_a_review_or_finalise(app, world, submitted, name):
    grant(world, "create")
    client = login(app, world, name)
    assert save_review(client, submitted["id"], {"ratings": {"q_rate": 4}})[0] == 403
    assert finalise(client, submitted["id"])[0] == 403
    assert AppraisalReview.query.filter_by(assignment_id=submitted["id"]).count() == 0


def test_an_admin_with_a_grant_reads_the_review_but_cannot_change_it(app, world, submitted):
    save_review(submitted["manager"], submitted["id"], COMPLETE)
    grant(world, "read")
    data = view(login(app, world, "admin"), submitted["id"])
    assert data["review"]["summary"] == COMPLETE["summary"] and data["canReview"] is False
