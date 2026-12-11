"""Appraisals: an appraisal whose employee has since been deactivated, moved to another project or passed their last
working day stays with its form's project and stays reviewable; reviewers see it flagged. The flag is worked out on
each read (India date), never stored, and never sent to the employee."""
import datetime as dt

import pytest

from app.extensions import db
from tests.test_appraisals_assign_send import login, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import (  # noqa: F401  (clock and submitted are fixtures)
    COMPLETE, SENT, clock, finalise, save_review, submitted, url, view)


def coder(world):
    return world["users"]["coder_a"]


def deactivate(world):
    coder(world).is_active = False


def move(world):
    coder(world).project_id = world["other"].id


def leave_yesterday(world):
    coder(world).last_working_day = SENT.date() - dt.timedelta(days=1)


CHANGES = [(deactivate, "deactivated"), (move, "moved"), (leave_yesterday, "left")]


def change(world, how):
    how(world)
    db.session.commit()


def row(client, form_id, assignment_id):
    status, body = client.get(f"/api/appraisals/forms/{form_id}/assignments")
    assert status == 200, body
    return next(item for item in body["data"]["items"] if item["id"] == assignment_id)


def sheet_row(client, form_id, assignment_id):
    status, body = client.get(f"/api/appraisals/forms/{form_id}/sheet")
    assert status == 200, body
    return next(item for item in body["data"]["items"] if item["id"] == assignment_id)


def test_an_unchanged_employee_is_not_flagged_anywhere(app, world, submitted):
    manager, form_id, assignment_id = submitted["manager"], submitted["form"]["id"], submitted["id"]
    assert row(manager, form_id, assignment_id)["employeeChange"] is None
    assert view(manager, assignment_id)["employeeChange"] is None
    assert sheet_row(manager, form_id, assignment_id)["employeeChange"] is None


@pytest.mark.parametrize("how, flag", CHANGES)
def test_a_changed_employee_is_flagged_on_the_responses_review_and_sheet(app, world, submitted, how, flag):
    change(world, how)
    manager, form_id, assignment_id = submitted["manager"], submitted["form"]["id"], submitted["id"]
    assert row(manager, form_id, assignment_id)["employeeChange"] == flag
    assert view(manager, assignment_id)["employeeChange"] == flag
    assert sheet_row(manager, form_id, assignment_id)["employeeChange"] == flag


def test_the_last_working_day_itself_is_not_yet_left_and_the_day_is_judged_in_india(app, world, submitted, clock):
    coder(world).last_working_day = SENT.date()
    db.session.commit()
    assert view(submitted["manager"], submitted["id"])["employeeChange"] is None
    # 00:30 on 9 Dec in India is still 8 Dec in UTC: the employee has left.
    clock.now = dt.datetime(2026, 12, 9, 0, 30, tzinfo=SENT.tzinfo)
    assert view(submitted["manager"], submitted["id"])["employeeChange"] == "left"


def test_deactivated_wins_over_left_and_moved(app, world, submitted):
    for how in (deactivate, move, leave_yesterday):
        how(world)
    db.session.commit()
    assert view(submitted["manager"], submitted["id"])["employeeChange"] == "deactivated"


@pytest.mark.parametrize("how, flag", CHANGES)
def test_a_flagged_appraisal_is_not_cancelled_and_can_still_be_finalised(app, world, submitted, how, flag):
    change(world, how)
    manager = submitted["manager"]
    data = view(manager, submitted["id"])
    assert data["status"] == "submitted" and data["canReview"] is True
    assert save_review(manager, submitted["id"], {**COMPLETE, "overallRating": 4})[0] == 200
    status, body = finalise(manager, submitted["id"])
    assert status == 200, body


def test_the_employees_lead_sees_the_flag_on_their_team_rows_and_review(app, world, submitted):
    from app.appraisals.assignments.models import AppraisalAssignment
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    db.session.get(AppraisalAssignment, submitted["id"]).lead_id = users["lead"].id
    db.session.get(AppraisalAssignment, submitted["id"]).status = "with_lead"
    leave_yesterday(world)
    db.session.commit()
    lead = login(app, world, "lead")
    assert row(lead, submitted["form"]["id"], submitted["id"])["employeeChange"] == "left"
    assert view(lead, submitted["id"])["employeeChange"] == "left"


@pytest.mark.parametrize("how", [move, leave_yesterday])
def test_the_employee_is_never_sent_the_flag(app, world, submitted, how):
    change(world, how)
    assert "employeeChange" not in view(submitted["employee"], submitted["id"])
    status, body = submitted["employee"].get("/api/appraisals/my/assignments")
    assert status == 200, body
    assert all("employeeChange" not in item for item in body["data"]["items"])
