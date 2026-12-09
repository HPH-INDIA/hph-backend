"""Appraisals: the audit trail. One appraisal is walked from creating the form to its end through the API, and each
audited action must leave exactly one event, in order, with its actor and IP address.

Add your action as a step in ``STEPS`` (in the place it happens in an appraisal's life) when you start recording it:
the step does the action through the API and names the event it expects and who it expects as the actor.
"""
from dataclasses import dataclass
from typing import Callable

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.extensions import db
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_review import ANSWERS, COMPLETE, QUESTIONS, clock, url  # noqa: F401  (clock is a fixture)

TEST_CLIENT_IP = "127.0.0.1"


@dataclass
class Step:
    name: str
    act: Callable[[dict], None]
    action: str
    actor: str | None  # a name in the world's users; None for the system


def ok(result):
    status, body = result
    assert status in (200, 201), body
    return body["data"]


# ---- the steps -----------------------------------------------------------------------------

def create(walk):
    walk["form"] = create_form(walk["manager"], walk["world"]["project"])
    status, body = walk["manager"]._write("put", f"/api/appraisals/forms/{walk['form']['id']}", {
        "title": "Coder quarterly review", "description": None,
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


def finalise(walk):
    ok(walk["manager"].patch(url(walk["id"], "/review"), {**COMPLETE, "overallRating": 4}))  # a draft is not audited
    ok(walk["manager"].post(url(walk["id"], "/finalise"), {}))


STEPS = [
    Step("create a form", create, "form_created", "manager"),
    Step("send it", send_form, "form_sent", "manager"),
    Step("extend the deadline", extend_deadline, "deadline_extended", "manager"),
    Step("send a reminder", remind, "reminder_sent", "manager"),
    Step("start answering", start_answering, "answers_started", "coder_a"),
    Step("submit", submit, "answers_submitted", "coder_a"),
    Step("open the response", open_response, "response_viewed", "manager"),
    Step("finalise", finalise, "appraisal_finalised", "manager"),
]


# ---- the walk ------------------------------------------------------------------------------

def form_events(walk):
    if "form" not in walk:
        return []
    return AppraisalEvent.query.filter_by(form_id=walk["form"]["id"]).order_by(AppraisalEvent.id).all()


def test_every_audited_action_on_one_appraisal_leaves_one_event_in_order_with_actor_and_ip(app, world):
    walk = {"world": world, "manager": login(app, world, "manager"), "employee": login(app, world, "coder_a")}
    seen = 0
    for step in STEPS:
        step.act(walk)
        db.session.expire_all()
        new = form_events(walk)[seen:]
        assert [event.action for event in new] == [step.action], step.name
        (event,) = new
        expected_actor = world["users"][step.actor].id if step.actor else None
        assert (event.actor_id, event.actor_kind) == (expected_actor, "user" if step.actor else "system"), step.name
        assert event.ip_address == TEST_CLIENT_IP, step.name
        assert event.created_at is not None, step.name
        seen += 1
    assert [event.action for event in form_events(walk)] == [step.action for step in STEPS]
