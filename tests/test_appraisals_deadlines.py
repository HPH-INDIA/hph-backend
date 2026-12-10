"""Appraisals: deadlines - the overdue lock (no scheduled job needed), extending a deadline with a
reason, and reminding people who have not submitted.

The clock is moved by patching ``forms.services.india_now``. "Changes requested" cannot be reached
through the API yet, so the test that covers a change request going past its due time sets the
status and the deadline directly.
"""
import datetime as dt

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.extensions import db, mail
from app.mailing.models import EmailLog
from tests.test_appraisals_assign_send import create_form, login, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)
DEADLINE = "2026-12-18T23:59:00+05:30"
AFTER_DEADLINE = dt.datetime(2026, 12, 19, 9, 0, tzinfo=INDIA)
NEW_DEADLINE = "2026-12-22T18:00:00+05:30"
LOCKED = "The deadline has passed, so this appraisal can no longer be changed."
QUESTION = {"key": "q_1", "type": "short", "label": "Your best work this quarter", "mandatory": True,
            "answeredBy": "employee"}


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


@pytest.fixture
def sent(app, world):  # noqa: F811
    """One mandatory question, sent by the manager to coder_a, coder_b and qc on 8 Dec (closes 18 Dec, 23:59)."""
    manager = login(app, world, "manager")
    form = create_form(manager, world["project"])
    status, body = manager._write("put", f"/api/appraisals/forms/{form['id']}", {
        "title": "Coder quarterly review", "description": None,
        "sections": [{"key": form["sections"][0]["key"], "title": "Your quarter", "questions": [QUESTION]}]})
    assert status == 200, body
    users = world["users"]
    status, body = send(manager, form, [users["coder_a"], users["coder_b"], users["qc"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=form["id"])}
    return {"form": body["data"], "manager": manager,
            **{name: rows[users[name].id] for name in ("coder_a", "coder_b", "qc")}}


def assignment_url(assignment_id, tail=""):
    return f"/api/appraisals/assignments/{assignment_id}{tail}"


def save_answer(client, assignment_id, text="Cleared the backlog"):
    return client.patch(assignment_url(assignment_id, "/answers"), {"answers": {"q_1": text}})


def submit(client, assignment_id):
    return client.post(assignment_url(assignment_id, "/submit"), {})


def submitted(app, world, sent, name):
    client = login(app, world, name)
    assert save_answer(client, sent[name])[0] == 200
    assert submit(client, sent[name])[0] == 200


def rows_by_id(client, sent):
    status, body = client.get(f"/api/appraisals/forms/{sent['form']['id']}/assignments")
    assert status == 200, body
    return body["data"], {row["id"]: row for row in body["data"]["items"]}


def extend(client, sent, **body):
    return client.post(f"/api/appraisals/forms/{sent['form']['id']}/deadline-extensions", body)


def remind(client, sent, **body):
    return client.post(f"/api/appraisals/forms/{sent['form']['id']}/reminders", body)


def events(assignment_id, action):
    return AppraisalEvent.query.filter_by(assignment_id=assignment_id, action=action).order_by(AppraisalEvent.id).all()


def set_assignment(assignment_id, **values):
    assignment = db.session.get(AppraisalAssignment, assignment_id)
    for key, value in values.items():
        setattr(assignment, key, value)
    db.session.commit()


# ---- the lock --------------------------------------------------------------------

def test_an_unsubmitted_form_locks_at_the_deadline_with_no_job_running(app, world, sent, clock):
    employee = login(app, world, "coder_a")
    assert save_answer(employee, sent["coder_a"])[0] == 200
    clock.now = AFTER_DEADLINE

    item = employee.get("/api/appraisals/my/assignments")[1]["data"]["items"][0]
    assert item["overdue"] is True and item["daysLeftLabel"] == "Overdue"
    view = employee.get(assignment_url(sent["coder_a"]))[1]["data"]
    assert view["canEdit"] is False and view["overdue"] is True and view["openQuestions"] == []
    status, body = save_answer(employee, sent["coder_a"], "Too late")
    assert status == 409 and body["message"] == LOCKED
    status, body = submit(employee, sent["coder_a"])
    assert status == 409 and body["message"] == LOCKED
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["displayStatus"] == "overdue" and rows[sent["coder_a"]]["status"] == "in_progress"
    assert rows[sent["coder_b"]]["displayStatus"] == "overdue"


def test_a_form_submitted_in_time_never_shows_overdue(app, world, sent, clock):
    submitted(app, world, sent, "coder_a")
    clock.now = AFTER_DEADLINE
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["displayStatus"] == "submitted"
    item = login(app, world, "coder_a").get("/api/appraisals/my/assignments")[1]["data"]["items"][0]
    assert item["overdue"] is False


def test_a_change_request_past_its_due_time_locks_and_shows_overdue(app, world, sent, clock):
    due = dt.datetime(2026, 12, 11, 23, 59, tzinfo=INDIA)
    set_assignment(sent["coder_a"], status="changes_requested", deadline=due, answer_version=2, change_round=1)
    employee = login(app, world, "coder_a")
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["displayStatus"] == "changes_requested"

    clock.now = dt.datetime(2026, 12, 12, 0, 0, tzinfo=INDIA)
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["displayStatus"] == "overdue"
    view = employee.get(assignment_url(sent["coder_a"]))[1]["data"]
    assert view["overdue"] is True and view["canEdit"] is False
    status, body = save_answer(employee, sent["coder_a"], "A late change")
    assert status == 409 and body["message"] == LOCKED
    status, body = submit(employee, sent["coder_a"])
    assert status == 409 and body["message"] == LOCKED


# ---- extending -------------------------------------------------------------------

def test_the_extend_dialog_lists_everyone_who_has_not_submitted_or_owes_changes(app, world, sent, clock):
    submitted(app, world, sent, "qc")
    set_assignment(sent["coder_b"], status="changes_requested")
    clock.now = AFTER_DEADLINE
    status, body = sent["manager"].get(f"/api/appraisals/forms/{sent['form']['id']}/deadline-extensions")
    assert status == 200, body
    people = {person["id"]: person for person in body["data"]["items"]}
    assert set(people) == {sent["coder_a"], sent["coder_b"]}
    users = world["users"]
    assert people[sent["coder_a"]] == {
        "id": sent["coder_a"], "name": f"Asn {users['coder_a'].last_name}", "empId": users["coder_a"].emp_id,
        "role": world["roles"]["coder"].title, "status": "not_started", "displayStatus": "overdue", "deadline": DEADLINE}
    assert people[sent["coder_b"]]["status"] == "changes_requested"


def test_extending_one_person_reopens_their_form_and_leaves_others_locked(app, world, sent, clock):
    clock.now = AFTER_DEADLINE
    status, body = extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline="2026-12-22T18:00:00",
                          reason="Was on medical leave")
    assert status == 200, body
    assert body["message"] == "Deadline extended for 1 person to 22 Dec 2026 at 18:00."
    assert body["data"] == {"extended": 1, "deadline": NEW_DEADLINE}

    employee = login(app, world, "coder_a")
    item = employee.get("/api/appraisals/my/assignments")[1]["data"]["items"][0]
    assert item["deadline"] == NEW_DEADLINE and item["overdue"] is False
    assert item["daysLeft"] == 3 and item["daysLeftLabel"] == "3 days left"
    view = employee.get(assignment_url(sent["coder_a"]))[1]["data"]
    assert view["canEdit"] is True and view["deadline"] == NEW_DEADLINE
    assert save_answer(employee, sent["coder_a"])[0] == 200
    assert submit(employee, sent["coder_a"])[0] == 200

    assert save_answer(login(app, world, "coder_b"), sent["coder_b"])[1]["message"] == LOCKED
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_b"]]["displayStatus"] == "overdue" and rows[sent["coder_b"]]["deadline"] == DEADLINE


def test_an_extension_lapses_too(app, world, sent, clock):
    clock.now = AFTER_DEADLINE
    extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline=NEW_DEADLINE, reason="Leave")
    clock.now = dt.datetime(2026, 12, 22, 18, 1, tzinfo=INDIA)
    assert save_answer(login(app, world, "coder_a"), sent["coder_a"])[1]["message"] == LOCKED


def test_an_extension_records_the_old_deadline_the_new_one_and_the_reason(app, world, sent, clock):
    clock.now = AFTER_DEADLINE
    extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline=NEW_DEADLINE, reason="Was on medical leave")
    [event] = events(sent["coder_a"], "deadline_extended")
    assert event.actor_id == world["users"]["manager"].id and event.form_id == sent["form"]["id"]
    assert event.project_id == world["project"].id
    assert event.details == {"oldDeadline": DEADLINE, "newDeadline": NEW_DEADLINE, "reason": "Was on medical leave",
                             "everyone": False}
    assert events(sent["coder_b"], "deadline_extended") == []


def test_extending_for_everyone_moves_every_unsubmitted_deadline_and_the_forms(app, world, sent, clock):
    submitted(app, world, sent, "qc")
    clock.now = AFTER_DEADLINE
    status, body = extend(sent["manager"], sent, everyone=True, deadline=NEW_DEADLINE, reason="Office was closed")
    assert status == 200, body
    assert body["message"] == "Deadline extended for 2 people to 22 Dec 2026 at 18:00."
    _, rows = rows_by_id(sent["manager"], sent)
    assert {rows[sent[name]]["deadline"] for name in ("coder_a", "coder_b")} == {NEW_DEADLINE}
    assert rows[sent["qc"]]["deadline"] == DEADLINE
    assert {rows[sent[name]]["displayStatus"] for name in ("coder_a", "coder_b")} == {"not_started"}
    form = sent["manager"].get(f"/api/appraisals/forms/{sent['form']['id']}")[1]["data"]
    assert form["deadline"] == NEW_DEADLINE
    assert [event.details["everyone"] for event in events(sent["coder_b"], "deadline_extended")] == [True]
    assert events(sent["qc"], "deadline_extended") == []


def test_extending_a_change_request_moves_its_due_time_and_clears_overdue(app, world, sent, clock):
    due = dt.datetime(2026, 12, 11, 23, 59, tzinfo=INDIA)
    set_assignment(sent["coder_a"], status="changes_requested", deadline=due, answer_version=2, change_round=1)
    clock.now = dt.datetime(2026, 12, 12, 9, 0, tzinfo=INDIA)
    status, body = extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline="2026-12-14T23:59:00+05:30",
                          reason="Needed the client's numbers")
    assert status == 200, body
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["displayStatus"] == "changes_requested"
    assert rows[sent["coder_a"]]["deadline"] == "2026-12-14T23:59:00+05:30"
    [event] = events(sent["coder_a"], "deadline_extended")
    assert event.details["oldDeadline"] == "2026-12-11T23:59:00+05:30"


def test_someone_who_already_has_longer_is_left_alone(app, world, sent, clock):
    clock.now = AFTER_DEADLINE
    extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline="2026-12-28T23:59:00+05:30", reason="Leave")
    status, body = extend(sent["manager"], sent, everyone=True, deadline=NEW_DEADLINE, reason="Office was closed")
    assert status == 200, body
    assert body["data"]["extended"] == 2
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["deadline"] == "2026-12-28T23:59:00+05:30"
    assert len(events(sent["coder_a"], "deadline_extended")) == 1


def test_nobody_gains_time_when_everyone_chosen_already_has_longer(app, world, sent, clock):
    status, body = extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline="2026-12-15T23:59:00",
                          reason="Shorter")
    assert status == 422 and body["message"] == "Everyone chosen already has until 15 Dec 2026 at 23:59 or later."
    assert events(sent["coder_a"], "deadline_extended") == []


@pytest.mark.parametrize(("body", "field", "message"), [
    ({"reason": "   "}, "reason", "Give a reason for the extension."),
    ({"reason": None}, "reason", None),
    ({"deadline": "2026-12-19T08:59:00+05:30"}, "deadline", "Choose a date and time in the future."),
    ({"deadline": None}, "deadline", None),
])
def test_an_extension_needs_a_reason_and_a_future_deadline(app, world, sent, clock, body, field, message):
    clock.now = AFTER_DEADLINE
    request = {"assignmentIds": [sent["coder_a"]], "deadline": NEW_DEADLINE, "reason": "Leave", **body}
    status, response = sent["manager"].post(f"/api/appraisals/forms/{sent['form']['id']}/deadline-extensions", request)
    assert status == 422, response
    errors = response["data"]["errors"]
    assert field in errors
    if message:
        assert errors[field] == [message]


def test_an_extension_needs_someone_to_extend(app, world, sent, clock):
    status, body = extend(sent["manager"], sent, assignmentIds=[], deadline=NEW_DEADLINE, reason="Leave")
    assert status == 422 and body["message"] == "Choose who gets more time."


def test_someone_who_has_submitted_or_is_not_on_the_form_cannot_be_extended(app, world, sent, clock):
    submitted(app, world, sent, "qc")
    status, body = extend(sent["manager"], sent, assignmentIds=[sent["qc"]], deadline=NEW_DEADLINE, reason="Leave")
    assert status == 422 and body["message"] == f"Asn {world['users']['qc'].last_name} has already submitted."
    status, body = extend(sent["manager"], sent, assignmentIds=[sent["coder_a"] + 100000], deadline=NEW_DEADLINE,
                          reason="Leave")
    assert status == 422 and body["message"] == "Some of the people chosen are not on this form."


def test_extending_everyone_when_everyone_has_submitted_is_refused(app, world, sent, clock):
    for name in ("coder_a", "coder_b", "qc"):
        submitted(app, world, sent, name)
    status, body = extend(sent["manager"], sent, everyone=True, deadline=NEW_DEADLINE, reason="Leave")
    assert status == 422 and body["message"] == "Everyone on this form has already submitted."


def test_a_closed_form_cannot_be_extended_or_reminded(app, world, sent, clock):
    form = db.session.get(AppraisalForm, sent["form"]["id"])
    form.status = "closed"
    db.session.commit()
    status, body = extend(sent["manager"], sent, everyone=True, deadline=NEW_DEADLINE, reason="Leave")
    assert status == 409 and body["message"] == "This form is closed."
    assert remind(sent["manager"], sent)[0] == 409


# ---- reminding -------------------------------------------------------------------

def test_remind_pending_emails_everyone_who_has_not_submitted(app, world, sent, clock):
    submitted(app, world, sent, "qc")
    with mail.record_messages() as outbox:
        status, body = remind(sent["manager"], sent)
    assert status == 200, body
    assert body["message"] == "Reminder sent to 2 people."
    assert body["data"] == {"reminded": 2, "skipped": 0}
    users = world["users"]
    assert sorted(message.recipients[0] for message in outbox) == sorted([users["coder_a"].email, users["coder_b"].email])
    logged = EmailLog.query.filter(EmailLog.recipient.in_([users[name].email for name in ("coder_a", "coder_b", "qc")]),
                                   EmailLog.template_name == "appraisal_reminder").all()  # sending the form emailed too
    assert sorted(row.recipient for row in logged) == sorted([users["coder_a"].email, users["coder_b"].email])
    assert len(events(sent["coder_a"], "reminder_sent")) == 1 and events(sent["qc"], "reminder_sent") == []


def test_the_reminder_links_to_the_portal_and_carries_no_appraisal_content(app, world, sent, clock):
    save_answer(login(app, world, "coder_a"), sent["coder_a"], "A private draft answer")
    with mail.record_messages() as outbox:
        remind(sent["manager"], sent, assignmentId=sent["coder_a"])
    [message] = outbox
    assert message.subject == "Reminder: your appraisal is due 18 Dec 2026"
    link = f"http://localhost:5173/appraisals/my/{sent['coder_a']}"
    for body in (message.body, message.html):
        assert link in body and "18 Dec 2026 at 23:59" in body
        for private in ("A private draft answer", "Your best work this quarter", "Coder quarterly review"):
            assert private not in body


def test_a_row_reminder_goes_to_one_person(app, world, sent, clock):
    with mail.record_messages() as outbox:
        status, body = remind(sent["manager"], sent, assignmentId=sent["coder_b"])
    assert status == 200, body
    assert body["message"] == f"Reminder sent to Asn {world['users']['coder_b'].last_name}."
    assert [message.recipients for message in outbox] == [[world["users"]["coder_b"].email]]
    [event] = events(sent["coder_b"], "reminder_sent")
    assert event.actor_id == world["users"]["manager"].id and event.form_id == sent["form"]["id"]
    assert event.details == {"trigger": "manager"}
    assert events(sent["coder_a"], "reminder_sent") == []


def test_people_past_their_deadline_are_not_reminded_until_extended(app, world, sent, clock):
    clock.now = AFTER_DEADLINE
    extend(sent["manager"], sent, assignmentIds=[sent["coder_a"]], deadline=NEW_DEADLINE, reason="Leave")
    with mail.record_messages() as outbox:
        status, body = remind(sent["manager"], sent)
    assert status == 200, body
    assert body["message"] == "Reminder sent to 1 person. 2 people past their deadline were not reminded."
    assert [message.recipients for message in outbox] == [[world["users"]["coder_a"].email]]
    status, body = remind(sent["manager"], sent, assignmentId=sent["coder_b"])
    name = f"Asn {world['users']['coder_b'].last_name}"
    assert status == 409 and body["message"] == f"{name}'s deadline has passed. Extend it before sending a reminder."


def test_someone_who_has_submitted_is_not_reminded(app, world, sent, clock):
    submitted(app, world, sent, "qc")
    status, body = remind(sent["manager"], sent, assignmentId=sent["qc"])
    assert status == 409 and body["message"] == f"Asn {world['users']['qc'].last_name} has already submitted."
    status, body = remind(sent["manager"], sent, assignmentId=sent["qc"] + 100000)
    assert status == 422 and body["message"] == "That person is not on this form."


def test_remind_pending_with_nobody_to_remind_is_refused(app, world, sent, clock):
    for name in ("coder_a", "coder_b", "qc"):
        submitted(app, world, sent, name)
    with mail.record_messages() as outbox:
        status, body = remind(sent["manager"], sent)
    assert status == 409 and body["message"] == "Nobody on this form is waiting to submit."
    assert outbox == []


def test_the_responses_list_says_who_can_be_reminded_and_that_the_manager_manages_deadlines(app, world, sent, clock):
    submitted(app, world, sent, "qc")
    data, rows = rows_by_id(sent["manager"], sent)
    assert data["canManageDeadlines"] is True
    assert {row_id: row["canRemind"] for row_id, row in rows.items()} == {
        sent["coder_a"]: True, sent["coder_b"]: True, sent["qc"]: False}
    clock.now = AFTER_DEADLINE
    _, rows = rows_by_id(sent["manager"], sent)
    assert rows[sent["coder_a"]]["canRemind"] is False


# ---- who may ---------------------------------------------------------------------

@pytest.mark.parametrize("name", ["other_manager", "admin", "lead", "coder_a"])
def test_only_a_manager_of_the_project_may_extend_or_remind(app, world, sent, name):
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=world["users"]["admin"].id, level="create"))
    db.session.commit()
    client = login(app, world, name)
    form_id = sent["form"]["id"]
    assert client.get(f"/api/appraisals/forms/{form_id}/deadline-extensions")[0] == 403
    with mail.record_messages() as outbox:
        assert extend(client, sent, everyone=True, deadline=NEW_DEADLINE, reason="Leave")[0] == 403
        assert remind(client, sent)[0] == 403
        assert remind(client, sent, assignmentId=sent["coder_a"])[0] == 403
    assert outbox == []
    assert events(sent["coder_a"], "deadline_extended") == [] and events(sent["coder_a"], "reminder_sent") == []


def test_an_unknown_form_is_not_found(app, world, sent):
    manager = sent["manager"]
    assert manager.get("/api/appraisals/forms/999999999/deadline-extensions")[0] == 404
    assert manager.post("/api/appraisals/forms/999999999/reminders", {})[0] == 404
