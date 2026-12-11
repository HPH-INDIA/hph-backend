"""Appraisals: the scheduled reminders and digests. Each job runs through its ``flask appraisals`` command with the
clock moved, and is checked through the notices, the mail log and the mails themselves:

- deadline reminders to assignees who can still act, on the form's reminder days (3 days before, 1 day before and on
  the last day, by India calendar day), never twice for the same day;
- the day after a deadline, one email to each of the project's managers listing who did not submit;
- the 09:00 digest of new submissions to each lead and manager, with people and forms only;
- the offshore reminder 2 days before a reviewer's link expires.
"""
import datetime as dt
from uuid import uuid4

import pytest

from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.events.models import AppraisalEvent
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications.models import AppraisalNotification
from app.appraisals.offshore.models import AppraisalOffshoreShare
from app.extensions import db, mail
from app.mailing import tasks as mailing_tasks
from app.mailing.models import EmailLog
from app.users.models import User
from tests.test_appraisals_assign_send import login, ready_form, send, world  # noqa: F401  (world is a fixture)

INDIA = dt.timezone(dt.timedelta(hours=5, minutes=30))
SENT = dt.datetime(2026, 12, 8, 10, 0, tzinfo=INDIA)  # a 10-day window closes 18 Dec at 23:59
DEADLINE_DAY = dt.date(2026, 12, 18)
ANSWER = "Cleared the audit backlog."


class Clock:
    now = SENT


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    Clock.now = SENT
    monkeypatch.setattr(form_services, "india_now", lambda: Clock.now)
    return Clock


def at(day, hour=10, minute=0):
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=INDIA)


def run(app, command, now):
    Clock.now = now
    result = app.test_cli_runner().invoke(args=["appraisals", command])
    assert result.exit_code == 0, result.output
    db.session.expire_all()
    return result.output


def mails_to(user_or_email, template):
    email = getattr(user_or_email, "email", user_or_email)
    return EmailLog.query.filter_by(recipient=email, template_name=template, status="sent").count()


def notices(user, kind):
    return AppraisalNotification.query.filter_by(recipient_id=user.id, kind=kind).order_by(AppraisalNotification.id).all()


@pytest.fixture
def failing_for(monkeypatch):
    """Make the mail task refuse to queue anything addressed to the given emails."""
    real = mailing_tasks.send_email_task.delay
    refused = set()

    def delay(*args, **kwargs):
        if kwargs.get("recipient") in refused:
            raise RuntimeError("mail queue down")
        return real(*args, **kwargs)

    monkeypatch.setattr(mailing_tasks.send_email_task, "delay", delay)
    return refused


@pytest.fixture
def scene(app, world):  # noqa: F811
    """A form with no lead review sent on 8 Dec to coder_a and qc; it closes 18 Dec at 23:59."""
    manager = login(app, world, "manager")
    form = ready_form(manager, world)
    status, body = send(manager, form, [world["users"]["coder_a"], world["users"]["qc"]])
    assert status == 200, body
    users = world["users"]
    return {"app": app, "world": world, "users": users, "manager": manager, "form": form,
            "a": AppraisalAssignment.query.filter_by(form_id=form["id"], employee_id=users["coder_a"].id).one().id,
            "qc": AppraisalAssignment.query.filter_by(form_id=form["id"], employee_id=users["qc"].id).one().id}


def assignment(id_):
    return db.session.get(AppraisalAssignment, id_)


def set_status(id_, status, **columns):
    row = assignment(id_)
    row.status = status
    for name, value in columns.items():
        setattr(row, name, value)
    db.session.commit()


def submit_through_api(scene, name):
    client = login(scene["app"], scene["world"], name)
    id_ = scene["a"] if name == "coder_a" else scene["qc"]
    status, body = client.patch(f"/api/appraisals/assignments/{id_}/answers", {"answers": {"q_1": ANSWER}})
    assert status == 200, body
    status, body = client.post(f"/api/appraisals/assignments/{id_}/submit", {})
    assert status == 200, body


def extra_manager(world, name):
    model = world["users"]["manager"]
    user = User(email=model.email.replace("-manager@", f"-{name}@"), first_name="Asn", last_name=f"{name}{model.id}",
                emp_id=f"{model.emp_id}-{name}", role_id=model.role_id, project_id=model.project_id,
                password_hash=model.password_hash, first_login=False, is_active=True)
    db.session.add(user)
    db.session.commit()
    return user


# ---- deadline reminders --------------------------------------------------------------------------------------------

def run_reminders(scene, day, hour=10):
    return run(scene["app"], "remind-deadlines", at(day, hour))


def test_assignees_are_reminded_3_days_before_1_day_before_and_on_the_last_day(scene):
    coder = scene["users"]["coder_a"]
    reminded_on = []
    for offset in range(0, 13):
        day = dt.date(2026, 12, 8) + dt.timedelta(days=offset)
        before = mails_to(coder, "appraisal_reminder")
        run_reminders(scene, day)
        if mails_to(coder, "appraisal_reminder") > before:
            reminded_on.append(day.day)
    assert reminded_on == [15, 17, 18]
    texts = [notice.text for notice in notices(coder, "reminder_sent")]
    assert len(texts) == 3 and all("18 Dec 2026 at 23:59" in text for text in texts)
    assert [n.link for n in notices(coder, "reminder_sent")] == [f"/appraisals/my/{scene['a']}"] * 3
    events = (AppraisalEvent.query.filter_by(assignment_id=scene["a"], action="reminder_sent")
              .order_by(AppraisalEvent.id).all())
    assert [(e.actor_kind, e.details["trigger"], e.details["daysBefore"]) for e in events] == [
        ("system", "schedule", 3), ("system", "schedule", 1), ("system", "schedule", 0)]


def test_one_day_before_is_judged_by_india_calendar_day_not_by_hours_left(scene):
    """At 00:30 India time on 17 Dec there are 47 hours left, but the deadline's India date is tomorrow."""
    output = run(scene["app"], "remind-deadlines", at(dt.date(2026, 12, 17), 0, 30))
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 1
    assert "Reminded 2 people" in output


def test_running_the_reminders_again_the_same_day_sends_nothing(scene):
    run_reminders(scene, DEADLINE_DAY, 9)
    output = run_reminders(scene, DEADLINE_DAY, 15)
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 1
    assert len(notices(scene["users"]["coder_a"], "reminder_sent")) == 1
    assert output.strip() == "No reminders are due."


def test_people_who_submitted_are_not_reminded(scene):
    submit_through_api(scene, "qc")
    run_reminders(scene, DEADLINE_DAY)
    assert mails_to(scene["users"]["qc"], "appraisal_reminder") == 0
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 1


def test_nobody_is_reminded_on_a_closed_form(scene):
    form = db.session.get(AppraisalForm, scene["form"]["id"])
    form.status = "closed"
    db.session.commit()
    run_reminders(scene, DEADLINE_DAY)
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 0


def test_after_an_extension_the_reminder_days_count_from_the_new_deadline(scene):
    status, body = scene["manager"].post(f"/api/appraisals/forms/{scene['form']['id']}/deadline-extensions", {
        "assignmentIds": [scene["a"]], "deadline": "2026-12-22T18:00:00+05:30", "reason": "Annual leave"})
    assert status == 200, body
    coder = scene["users"]["coder_a"]
    run_reminders(scene, dt.date(2026, 12, 15))  # 3 days before the old deadline: moved away
    assert mails_to(coder, "appraisal_reminder") == 0
    assert mails_to(scene["users"]["qc"], "appraisal_reminder") == 1
    run_reminders(scene, dt.date(2026, 12, 19))  # 3 days before the new one
    assert mails_to(coder, "appraisal_reminder") == 1
    assert "22 Dec 2026 at 18:00" in notices(coder, "reminder_sent")[0].text


def test_a_reminder_already_sent_for_a_day_is_sent_again_after_the_deadline_moves_onto_another_day(scene):
    coder = scene["users"]["coder_a"]
    run_reminders(scene, dt.date(2026, 12, 15))  # 3 days before 18 Dec
    status, body = scene["manager"].post(f"/api/appraisals/forms/{scene['form']['id']}/deadline-extensions", {
        "assignmentIds": [scene["a"]], "deadline": "2026-12-19T23:59:00+05:30", "reason": "Sick leave"})
    assert status == 200, body
    run_reminders(scene, dt.date(2026, 12, 16))  # 3 days before the new deadline
    assert mails_to(coder, "appraisal_reminder") == 2


def test_nobody_past_their_deadline_is_reminded(scene):
    set_status(scene["a"], "in_progress", deadline=at(dt.date(2026, 12, 18), 9))
    run_reminders(scene, DEADLINE_DAY, 10)  # their deadline passed an hour ago
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 0
    assert mails_to(scene["users"]["qc"], "appraisal_reminder") == 1


def test_changes_requested_get_the_same_reminders_against_their_due_time(scene):
    coder = scene["users"]["coder_a"]
    run_reminders(scene, dt.date(2026, 12, 17))  # 1 day before the form's deadline, while still not submitted
    set_status(scene["a"], "changes_requested", deadline=at(dt.date(2026, 12, 20), 23, 59), change_round=1,
               answer_version=2)
    run_reminders(scene, dt.date(2026, 12, 18))  # 2 days before the change request's due time: nothing
    assert mails_to(coder, "appraisal_reminder") == 1
    run_reminders(scene, dt.date(2026, 12, 19))  # 1 day before it
    assert mails_to(coder, "appraisal_reminder") == 2
    run_reminders(scene, dt.date(2026, 12, 20))  # on its last day
    assert mails_to(coder, "appraisal_reminder") == 3
    assert "20 Dec 2026 at 23:59" in notices(coder, "reminder_sent")[-1].text


def test_the_reminder_days_are_read_from_the_form(scene):
    form = db.session.get(AppraisalForm, scene["form"]["id"])
    form.reminder_offsets = [5]
    db.session.commit()
    for day in (13, 15, 17, 18):
        run_reminders(scene, dt.date(2026, 12, day))
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 1
    [event] = AppraisalEvent.query.filter_by(assignment_id=scene["a"], action="reminder_sent").all()
    assert event.details["daysBefore"] == 5


def test_a_reminder_that_cannot_be_sent_does_not_stop_the_others_and_goes_on_the_next_run(scene, failing_for):
    failing_for.add(scene["users"]["coder_a"].email)
    output = run_reminders(scene, DEADLINE_DAY, 9)
    assert mails_to(scene["users"]["qc"], "appraisal_reminder") == 1
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 0
    assert notices(scene["users"]["coder_a"], "reminder_sent") == []
    assert "Could not remind 1 person" in output
    failing_for.clear()
    run_reminders(scene, DEADLINE_DAY, 12)
    assert mails_to(scene["users"]["coder_a"], "appraisal_reminder") == 1
    assert mails_to(scene["users"]["qc"], "appraisal_reminder") == 1


# ---- the day after the deadline -----------------------------------------------------------------------------------

def run_missed(scene, day, hour=9):
    return run(scene["app"], "list-missed-deadlines", at(day, hour))


def test_the_day_after_the_deadline_each_manager_gets_one_email_listing_who_did_not_submit(scene):
    submit_through_api(scene, "qc")
    manager = scene["users"]["manager"]
    run_missed(scene, DEADLINE_DAY, 23)  # on the last day: not yet
    assert mails_to(manager, "appraisal_deadline_passed") == 0
    with mail.record_messages() as outbox:
        output = run_missed(scene, dt.date(2026, 12, 19))
    assert mails_to(manager, "appraisal_deadline_passed") == 1
    [message] = outbox
    coder, qc = scene["users"]["coder_a"], scene["users"]["qc"]
    for body in (message.body, message.html):
        assert f"{coder.first_name} {coder.last_name}" in body and coder.emp_id in body
        assert qc.last_name not in body
        assert f"/appraisals/forms/{scene['form']['id']}/responses" in body
    assert "Listed 1 person" in output
    run_missed(scene, dt.date(2026, 12, 20))  # two days after: not again
    assert mails_to(manager, "appraisal_deadline_passed") == 1
    assert not [notice for notice in AppraisalNotification.query.filter_by(recipient_id=manager.id)
                if notice.kind not in ("answers_submitted",)]


def test_the_missed_deadline_list_is_sent_once_however_often_it_runs(scene):
    run_missed(scene, dt.date(2026, 12, 19), 0)
    output = run_missed(scene, dt.date(2026, 12, 19), 18)
    assert mails_to(scene["users"]["manager"], "appraisal_deadline_passed") == 1
    assert output.strip() == "No missed-deadline lists to send."
    events = AppraisalEvent.query.filter_by(form_id=scene["form"]["id"], action="missed_deadline_listed").all()
    assert len(events) == 1 and events[0].actor_kind == "system"
    assert events[0].details["date"] == "2026-12-18"


def test_nobody_is_listed_when_everyone_submitted(scene):
    submit_through_api(scene, "qc")
    submit_through_api(scene, "coder_a")
    run_missed(scene, dt.date(2026, 12, 19))
    assert mails_to(scene["users"]["manager"], "appraisal_deadline_passed") == 0


def test_someone_with_an_extension_is_listed_the_day_after_their_own_deadline(scene):
    status, body = scene["manager"].post(f"/api/appraisals/forms/{scene['form']['id']}/deadline-extensions", {
        "assignmentIds": [scene["a"]], "deadline": "2026-12-20T18:00:00+05:30", "reason": "Annual leave"})
    assert status == 200, body
    coder = scene["users"]["coder_a"]
    with mail.record_messages() as outbox:
        run_missed(scene, dt.date(2026, 12, 19))
        run_missed(scene, dt.date(2026, 12, 21))
    assert len(outbox) == 2
    assert coder.last_name not in outbox[0].body and scene["users"]["qc"].last_name in outbox[0].body
    assert coder.last_name in outbox[1].body


def test_a_manager_whose_email_fails_does_not_stop_the_others(scene, failing_for):
    second = extra_manager(scene["world"], "manager_2")
    failing_for.add(scene["users"]["manager"].email)
    run_missed(scene, dt.date(2026, 12, 19), 9)
    assert mails_to(second, "appraisal_deadline_passed") == 1
    failing_for.clear()
    run_missed(scene, dt.date(2026, 12, 19), 10)
    assert mails_to(scene["users"]["manager"], "appraisal_deadline_passed") == 1
    assert mails_to(second, "appraisal_deadline_passed") == 1


# ---- the 09:00 digest ---------------------------------------------------------------------------------------------

def run_digest(scene, day, hour=9, minute=0):
    return run(scene["app"], "send-digest", at(day, hour, minute))


def test_at_nine_each_manager_gets_one_email_listing_the_new_submissions(scene):
    Clock.now = at(dt.date(2026, 12, 9), 15)
    submit_through_api(scene, "coder_a")
    submit_through_api(scene, "qc")
    manager = scene["users"]["manager"]
    with mail.record_messages() as outbox:
        output = run_digest(scene, dt.date(2026, 12, 10))
    assert mails_to(manager, "appraisal_submission_digest") == 1
    [message] = outbox
    title = scene["form"]["title"]
    for body in (message.body, message.html):
        for name in ("coder_a", "qc"):
            assert scene["users"][name].last_name in body
        assert title in body and ANSWER not in body
        assert f"/appraisals/forms/{scene['form']['id']}/responses/{scene['a']}" in body
    assert all(notice.emailed_at is not None for notice in notices(manager, "answers_submitted"))
    assert "Sent 1 digest" in output


def test_the_digest_sent_twice_in_a_row_sends_nothing_the_second_time(scene):
    Clock.now = at(dt.date(2026, 12, 9), 15)
    submit_through_api(scene, "coder_a")
    run_digest(scene, dt.date(2026, 12, 10), 9, 0)
    output = run_digest(scene, dt.date(2026, 12, 10), 9, 5)
    assert mails_to(scene["users"]["manager"], "appraisal_submission_digest") == 1
    assert output.strip() == "No new submissions to summarise."


def test_a_submission_after_nine_waits_for_the_next_mornings_digest(scene):
    Clock.now = at(dt.date(2026, 12, 9), 15)
    submit_through_api(scene, "coder_a")
    run_digest(scene, dt.date(2026, 12, 10))
    Clock.now = at(dt.date(2026, 12, 10), 11)
    submit_through_api(scene, "qc")
    manager = scene["users"]["manager"]
    for hour in (12, 18, 23):  # a job that runs all day sends nothing more today
        run_digest(scene, dt.date(2026, 12, 10), hour)
    assert mails_to(manager, "appraisal_submission_digest") == 1
    with mail.record_messages() as outbox:
        run_digest(scene, dt.date(2026, 12, 11))
    [message] = outbox
    assert scene["users"]["qc"].last_name in message.body and scene["users"]["coder_a"].last_name not in message.body


def test_a_lead_gets_their_own_digest_for_the_submissions_waiting_on_them(app, world):  # noqa: F811
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    db.session.commit()
    manager = login(app, world, "manager")
    form = ready_form(manager, world, leadReview=True)
    status, body = send(manager, form, [users["coder_a"]])
    assert status == 200, body
    scene = {"app": app, "world": world, "form": form,
             "a": AppraisalAssignment.query.filter_by(form_id=form["id"]).one().id}
    submit_through_api(scene, "coder_a")
    run_digest(scene, dt.date(2026, 12, 9))
    assert mails_to(users["lead"], "appraisal_submission_digest") == 1
    assert mails_to(users["manager"], "appraisal_submission_digest") == 0


def test_a_digest_that_cannot_be_sent_does_not_stop_the_others_and_goes_next_time(scene, failing_for):
    second = extra_manager(scene["world"], "manager_2")
    Clock.now = at(dt.date(2026, 12, 9), 15)
    submit_through_api(scene, "coder_a")
    failing_for.add(scene["users"]["manager"].email)
    output = run_digest(scene, dt.date(2026, 12, 10))
    assert mails_to(second, "appraisal_submission_digest") == 1
    assert "Could not send 1 digest" in output
    assert all(notice.emailed_at is None for notice in notices(scene["users"]["manager"], "answers_submitted"))
    failing_for.clear()
    run_digest(scene, dt.date(2026, 12, 10), 10)
    assert mails_to(scene["users"]["manager"], "appraisal_submission_digest") == 1
    assert mails_to(second, "appraisal_submission_digest") == 1


# ---- the offshore reminder ----------------------------------------------------------------------------------------

def share(scene, email, days=7):
    status, body = scene["manager"].post(f"/api/appraisals/assignments/{scene['a']}/offshore-shares", {
        "name": f"Reviewer {email.split('.')[0]}", "email": email, "sections": [scene["form"]["sections"][0]["key"]],
        "expiresInDays": days})
    assert status == 201, body
    return body["data"]["share"]["id"]


@pytest.fixture
def shared(scene):
    """coder_a has submitted; on 8 Dec their manager shares it with two reviewers for 7 days (until 15 Dec 10:00)."""
    set_status(scene["a"], "submitted", latest_submitted_at=SENT, first_submitted_at=SENT, answer_version=2)
    token = uuid4().hex[:8]
    scene["first_email"], scene["second_email"] = f"first.{token}@example.com", f"second.{token}@example.com"
    scene["first"] = share(scene, scene["first_email"])
    scene["second"] = share(scene, scene["second_email"])
    return scene


def run_offshore(scene, day, hour=10):
    return run(scene["app"], "remind-offshore", at(day, hour))


def test_an_offshore_reviewer_is_reminded_2_days_before_their_link_expires(shared):
    reminded_on = []
    for day in range(8, 17):
        before = mails_to(shared["first_email"], "appraisal_offshore_reminder")
        run_offshore(shared, dt.date(2026, 12, day))
        if mails_to(shared["first_email"], "appraisal_offshore_reminder") > before:
            reminded_on.append(day)
    assert reminded_on == [13]
    events = AppraisalEvent.query.filter_by(assignment_id=shared["a"], action="offshore_reminder_sent").all()
    assert sorted(event.details["shareId"] for event in events) == sorted([shared["first"], shared["second"]])
    assert all(event.actor_kind == "system" and event.details["reviewerName"] for event in events)


def test_the_offshore_reminder_tells_the_reviewer_when_the_link_expires_and_nothing_else(shared):
    with mail.record_messages() as outbox:
        run_offshore(shared, dt.date(2026, 12, 13))
    message = next(m for m in outbox if m.recipients == [shared["first_email"]])
    assert "15 Dec 2026" in message.body and "Reviewer first" in message.body
    assert "/review/" not in message.body and ANSWER not in message.body


def test_the_offshore_reminder_runs_twice_and_reminds_once(shared):
    run_offshore(shared, dt.date(2026, 12, 13), 9)
    output = run_offshore(shared, dt.date(2026, 12, 13), 17)
    assert mails_to(shared["first_email"], "appraisal_offshore_reminder") == 1
    assert output.strip() == "No offshore links expire in 2 days."


def test_a_reviewer_who_submitted_or_whose_link_was_revoked_is_not_reminded(shared):
    first = db.session.get(AppraisalOffshoreShare, shared["first"])
    first.submitted_at = at(dt.date(2026, 12, 10))
    db.session.commit()
    status, body = shared["manager"].post(f"/api/appraisals/offshore-shares/{shared['second']}/revoke", {})
    assert status == 200, body
    run_offshore(shared, dt.date(2026, 12, 13))
    assert mails_to(shared["first_email"], "appraisal_offshore_reminder") == 0
    assert mails_to(shared["second_email"], "appraisal_offshore_reminder") == 0


def test_an_offshore_reminder_that_cannot_be_sent_does_not_stop_the_others(shared, failing_for):
    failing_for.add(shared["first_email"])
    run_offshore(shared, dt.date(2026, 12, 13), 9)
    assert mails_to(shared["second_email"], "appraisal_offshore_reminder") == 1
    failing_for.clear()
    run_offshore(shared, dt.date(2026, 12, 13), 11)
    assert mails_to(shared["first_email"], "appraisal_offshore_reminder") == 1
    assert mails_to(shared["second_email"], "appraisal_offshore_reminder") == 1


# ---- the jobs as Celery tasks -------------------------------------------------------------------------------------

def test_each_job_is_a_celery_task_on_the_beat_schedule():
    from app.appraisals.jobs import schedule, tasks
    names = {entry["task"] for entry in schedule.BEAT_SCHEDULE.values()}
    for task in ("appraisals.send_deadline_reminders", "appraisals.send_missed_deadline_lists",
                 "appraisals.send_submission_digests", "appraisals.send_offshore_reminders"):
        assert task in names
        assert any(getattr(value, "name", None) == task for value in vars(tasks).values())
