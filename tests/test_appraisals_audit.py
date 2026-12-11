"""Appraisals: the audit trail. An appraisal is walked from creating the form to its end through the API, and each
audited action must leave exactly one event, in order, with its actor and IP address. One appraisal cannot take every
path (a lead review is either skipped or sent), so there are as few walks as cover every action, in ``WALKS``.

Add your action as a step in a walk (in the place it happens in an appraisal's life) when you start recording it:
the step does the action through the API and names the event it expects and who it expects as the actor.
"""
import re
from dataclasses import dataclass
from typing import Callable

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.extensions import db, mail
from tests.conftest import ApiClient
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_lead_review import LEAD_COMPLETE
from tests.test_appraisals_review import ANSWERS, COMPLETE, QUESTIONS, clock, url  # noqa: F401  (clock is a fixture)

TEST_CLIENT_IP = "127.0.0.1"
# The actor of a step done by the offshore reviewer (by email, with no portal account).
REVIEWER = "offshore reviewer"
REVIEWER_EMAIL = "audit.reviewer@example.com"
SECOND_REVIEWER_EMAIL = "audit.second@example.com"


@dataclass
class Step:
    name: str
    act: Callable[[dict], None]
    action: str
    actor: str | None  # a name in the world's users; REVIEWER for the offshore reviewer; None for the system


def ok(result):
    status, body = result
    assert status in (200, 201), body
    return body["data"]


# ---- the steps -----------------------------------------------------------------------------

def create(walk):
    walk["form"] = create_form(walk["manager"], walk["world"]["project"])
    status, body = walk["manager"]._write("put", f"/api/appraisals/forms/{walk['form']['id']}", {
        "title": "Coder quarterly review", "description": None, "leadReview": True,
        "sections": [{"key": walk["form"]["sections"][0]["key"], "title": "Your quarter", "questions": QUESTIONS}]})
    assert status == 200, body  # saving a draft is not audited


def send_form(walk):
    ok(send(walk["manager"], walk["form"], [walk["world"]["users"]["coder_a"]]))
    walk["id"] = AppraisalAssignment.query.filter_by(form_id=walk["form"]["id"]).one().id


def extend_deadline(walk):
    ok(walk["manager"].post(f"/api/appraisals/forms/{walk['form']['id']}/deadline-extensions", {
        "assignmentIds": [walk["id"]], "deadline": "2026-12-30T18:00:00+05:30", "reason": "Annual leave"}))


def remind(walk):
    ok(walk["manager"].post(f"/api/appraisals/forms/{walk['form']['id']}/reminders", {"assignmentId": walk["id"]}))


def start_answering(walk):
    ok(walk["employee"].patch(url(walk["id"], "/answers"), {"answers": ANSWERS}))


def submit(walk):
    ok(walk["employee"].post(url(walk["id"], "/submit"), {}))


def open_response(walk):
    ok(walk["manager"].get(url(walk["id"])))


def skip_lead_review(walk):
    ok(walk["manager"].post(url(walk["id"], "/lead-review/skip"), {"reason": "Lead on leave"}))


def send_lead_review(walk):
    lead = login(walk["app"], walk["world"], "lead")
    ok(lead.patch(url(walk["id"], "/review"), LEAD_COMPLETE))  # a draft is not audited
    ok(lead.post(url(walk["id"], "/lead-review/send"), {}))


def share_offshore(walk):
    data = ok(walk["manager"].post(url(walk["id"], "/offshore-shares"), {
        "name": "Audit Reviewer", "email": REVIEWER_EMAIL, "sections": [walk["form"]["sections"][0]["key"]],
        "expiresInDays": 7}))
    walk["token"] = data["link"].rsplit("/review/", 1)[1]


def reviewer_call(walk, name, body):
    """A call from the public review page: no session, in its own app context as in production."""
    app = walk["app"]
    with app.app_context():
        return ApiClient(app.test_client()).post(f"/api/appraisals/offshore-review/{name}", {"token": walk["token"], **body})


def open_offshore_link(walk):
    with mail.record_messages() as outbox:
        ok(reviewer_call(walk, "open", {}))
    walk["code"] = re.search(r"\b(\d{6})\b", outbox[0].body).group(1)


def wrong_offshore_code(walk):
    status, body = reviewer_call(walk, "verify", {"code": f"{(int(walk['code']) + 1) % 1_000_000:06d}"})
    assert status == 422, body


def right_offshore_code(walk):
    walk["secret"] = ok(reviewer_call(walk, "verify", {"code": walk["code"]}))["secret"]


def submit_offshore_review(walk):
    ok(reviewer_call(walk, "submit", {"secret": walk["secret"], "rating": 4, "strengths": "Careful audits"}))


def share_with_second_reviewer(walk):
    data = ok(walk["manager"].post(url(walk["id"], "/offshore-shares"), {
        "name": "Second Reviewer", "email": SECOND_REVIEWER_EMAIL, "sections": [walk["form"]["sections"][0]["key"]],
        "expiresInDays": 7}))
    walk["second_share"] = data["share"]["id"]


def resend_offshore_link(walk):
    ok(walk["manager"].post(f"/api/appraisals/offshore-shares/{walk['second_share']}/resend", {}))


def revoke_offshore_link(walk):
    ok(walk["manager"].post(f"/api/appraisals/offshore-shares/{walk['second_share']}/revoke", {}))


def request_changes(walk):
    ok(walk["manager"].post(url(walk["id"], "/changes"), {
        "questions": ["q_best"], "message": "Add numbers to your best work.", "dueDate": "2026-12-12"}))


def resubmit(walk):
    ok(walk["employee"].patch(url(walk["id"], "/answers"), {"answers": {"q_best": "Cleared 312 charts."}}))
    ok(walk["employee"].post(url(walk["id"], "/submit"), {}))


def finalise(walk):
    ok(walk["manager"].patch(url(walk["id"], "/review"), {**COMPLETE, "overallRating": 4}))  # a draft is not audited
    ok(walk["manager"].post(url(walk["id"], "/finalise"), {}))


def print_sheet(walk):
    ok(walk["manager"].post("/api/appraisals/exports", {"sheet": "employee", "assignmentId": walk["id"]}))


def export_project_sheet(walk):
    ok(walk["manager"].get(f"/api/appraisals/forms/{walk['form']['id']}/sheet"))  # reading the rows is not audited
    ok(walk["manager"].post("/api/appraisals/exports", {"sheet": "project", "formId": walk["form"]["id"]}))


def close_form(walk):
    ok(walk["manager"].post(f"/api/appraisals/forms/{walk['form']['id']}/close", {}))


def acknowledge(walk):
    ok(walk["employee"].post(url(walk["id"], "/acknowledge"), {"comment": "Thanks for the feedback."}))


WALKS = {
    # The lead review is skipped; the appraisal then goes through offshore review, a change request and to its end,
    # with the form closed before the employee acknowledges.
    "lead review skipped": [
        Step("create a form", create, "form_created", "manager"),
        Step("send it", send_form, "form_sent", "manager"),
        Step("extend the deadline", extend_deadline, "deadline_extended", "manager"),
        Step("send a reminder", remind, "reminder_sent", "manager"),
        Step("start answering", start_answering, "answers_started", "coder_a"),
        Step("submit", submit, "answers_submitted", "coder_a"),
        Step("open the response", open_response, "response_viewed", "manager"),
        Step("skip the lead review", skip_lead_review, "lead_review_skipped", "manager"),
        Step("share with an offshore reviewer", share_offshore, "offshore_shared", "manager"),
        Step("the reviewer opens the link", open_offshore_link, "offshore_link_opened", REVIEWER),
        Step("the reviewer enters a wrong code", wrong_offshore_code, "offshore_code_failed", REVIEWER),
        Step("the reviewer enters the right code", right_offshore_code, "offshore_code_verified", REVIEWER),
        Step("the reviewer submits a review", submit_offshore_review, "offshore_review_submitted", REVIEWER),
        Step("share with a second reviewer", share_with_second_reviewer, "offshore_shared", "manager"),
        Step("send them a new link", resend_offshore_link, "offshore_link_resent", "manager"),
        Step("revoke their link", revoke_offshore_link, "offshore_revoked", "manager"),
        Step("request changes", request_changes, "changes_requested", "manager"),
        Step("resubmit", resubmit, "answers_resubmitted", "coder_a"),
        Step("finalise", finalise, "appraisal_finalised", "manager"),
        Step("save the sheet as a PDF", print_sheet, "employee_sheet_exported", "manager"),
        Step("export the project sheet", export_project_sheet, "project_sheet_exported", "manager"),
        Step("close the form", close_form, "form_closed", "manager"),
        Step("acknowledge after the form is closed", acknowledge, "appraisal_acknowledged", "coder_a"),
    ],
    # The lead reviews and sends their review on to the manager.
    "lead review sent": [
        Step("create a form", create, "form_created", "manager"),
        Step("send it", send_form, "form_sent", "manager"),
        Step("start answering", start_answering, "answers_started", "coder_a"),
        Step("submit", submit, "answers_submitted", "coder_a"),
        Step("the lead sends their review", send_lead_review, "lead_review_sent", "lead"),
    ],
}


# ---- the walk ------------------------------------------------------------------------------

def form_events(walk):
    if "form" not in walk:
        return []
    return AppraisalEvent.query.filter_by(form_id=walk["form"]["id"]).order_by(AppraisalEvent.id).all()


@pytest.mark.parametrize("path", list(WALKS))
def test_every_audited_action_on_one_appraisal_leaves_one_event_in_order_with_actor_and_ip(app, world, path):
    steps = WALKS[path]
    world["users"]["coder_a"].reports_to_id = world["users"]["lead"].id  # so a submission goes to the lead
    db.session.commit()
    walk = {"app": app, "world": world, "manager": login(app, world, "manager"), "employee": login(app, world, "coder_a")}
    seen = 0
    for step in steps:
        step.act(walk)
        db.session.expire_all()
        new = form_events(walk)[seen:]
        assert [event.action for event in new] == [step.action], step.name
        (event,) = new
        if step.actor == REVIEWER:
            assert (event.actor_id, event.actor_kind, event.actor_email) == (None, "offshore", REVIEWER_EMAIL), step.name
        else:
            expected_actor = world["users"][step.actor].id if step.actor else None
            assert (event.actor_id, event.actor_kind) == (expected_actor, "user" if step.actor else "system"), step.name
        assert event.ip_address == TEST_CLIENT_IP, step.name
        assert event.created_at is not None, step.name
        seen += 1
    assert [event.action for event in form_events(walk)] == [step.action for step in steps]
