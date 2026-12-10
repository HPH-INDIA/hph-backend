"""Appraisals: notifications. Each workflow action tells whoever has to act next: an in-portal notice in the Appraisals
section, and for the steps that matter most an email through the mail task. Notices are listed unread, newest first,
and marked read one at a time, all at once, or by opening the screen they link to.

The appraisal is walked through the API with the audit walk's steps, so the notices come from the real actions.
"""
import datetime as dt
from pathlib import Path

import pytest

from app.appraisals.assignments import services as assignment_services
from app.appraisals.assignments.models import AppraisalAssignment
from app.appraisals.context.models import ProjectGrant
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications import services as notifications
from app.appraisals.notifications.models import AppraisalNotification
from app.extensions import db, mail
from app.mailing import tasks as mailing_tasks
from app.mailing.models import EmailLog
from tests.test_appraisals_assign_send import login, send, world  # noqa: F401  (world is a fixture)
from tests.test_appraisals_audit import (REVIEWER_EMAIL, acknowledge, close_form, create, extend_deadline, finalise, open_offshore_link,
                                         open_response, remind, request_changes, resubmit, revoke_offshore_link,
                                         resend_offshore_link, right_offshore_code, send_form, send_lead_review,
                                         share_offshore, share_with_second_reviewer, skip_lead_review, start_answering,
                                         submit, submit_offshore_review, wrong_offshore_code)
from tests.test_appraisals_review import ANSWERS, COMPLETE, INDIA, QUESTIONS, ROWS, SENT, clock, url  # noqa: F401  (clock is a fixture)

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates" / "mailing"
ADMIN_COMMENT = "Admin-only remark about the audit sample"


def notices(user, **filters):
    return (AppraisalNotification.query.filter_by(recipient_id=user.id, **filters)
            .order_by(AppraisalNotification.id).all())


def kinds(user):
    return [notice.kind for notice in notices(user)]


def logged_templates(*users):
    rows = EmailLog.query.filter(EmailLog.recipient.in_([user.email for user in users])).order_by(EmailLog.id).all()
    return [(row.recipient, row.template_name) for row in rows]


@pytest.fixture
def walk(app, world):  # noqa: F811
    """A form with lead review on, ready to send to coder_a, who reports to the lead. A second active manager, an
    inactive manager and an admin with a Write grant are on the project."""
    users = world["users"]
    users["coder_a"].reports_to_id = users["lead"].id
    for name, active in (("manager_2", True), ("old_manager", False)):
        users[name] = _extra_manager(world, name, active)
    db.session.add(ProjectGrant(project_id=world["project"].id, admin_id=users["admin"].id, level="write"))
    db.session.commit()
    state = {"app": app, "world": world, "manager": login(app, world, "manager"), "employee": login(app, world, "coder_a")}
    create(state)
    return state


def _extra_manager(world, name, active):
    from app.users.models import User
    model = world["users"]["manager"]
    user = User(email=model.email.replace("-manager@", f"-{name}@"), first_name="Asn", last_name=f"{name}{model.id}",
                emp_id=f"{model.emp_id}-{name}", role_id=model.role_id, project_id=model.project_id,
                password_hash=model.password_hash, first_login=False, is_active=active)
    db.session.add(user)
    db.session.flush()
    return user


def submitted_without_lead(walk):
    walk["world"]["users"]["coder_a"].reports_to_id = None
    db.session.commit()
    send_form(walk)
    start_answering(walk)
    submit(walk)


def run_job_at(walk, command, moment):
    """Run a scheduled job through its command as if it were `moment`, then put the clock back."""
    previous = form_services.india_now
    form_services.india_now = lambda: moment
    try:
        result = walk["app"].test_cli_runner().invoke(args=["appraisals", command])
        assert result.exit_code == 0, result.output
    finally:
        form_services.india_now = previous
    db.session.expire_all()


def list_missed_deadline(walk):
    """The day after the extended deadline (30 Dec), before the employee has submitted."""
    run_job_at(walk, "list-missed-deadlines", dt.datetime(2026, 12, 31, 9, 0, tzinfo=INDIA))


def morning_digest(walk):
    run_job_at(walk, "send-digest", dt.datetime(2026, 12, 9, 9, 0, tzinfo=INDIA))


def offshore_reminder(walk):
    """Two days before the 7-day link shared on 8 Dec expires."""
    run_job_at(walk, "remind-offshore", dt.datetime(2026, 12, 13, 9, 0, tzinfo=INDIA))


def add_admin_comment(walk):
    client = login(walk["app"], walk["world"], "admin")
    status, body = client.post(url(walk["id"], "/admin-comments"), {"text": ADMIN_COMMENT})
    assert status == 201, body


# ---- who receives what -----------------------------------------------------------------------------------------------

def test_sending_a_form_gives_each_assignee_a_notice_and_an_email_linking_to_their_fill_page(walk):
    users = walk["world"]["users"]
    with mail.record_messages() as outbox:
        status, body = send(walk["manager"], walk["form"], [users["coder_a"], users["qc"]])
    assert status == 200, body
    rows = {row.employee_id: row.id for row in AppraisalAssignment.query.filter_by(form_id=walk["form"]["id"])}
    for name in ("coder_a", "qc"):
        [notice] = notices(users[name])
        assert notice.kind == "form_sent"
        assert notice.link == f"/appraisals/my/{rows[users[name].id]}"
        assert notice.assignment_id == rows[users[name].id] and notice.form_id == walk["form"]["id"]
        assert notice.read_at is None and notice.emailed_at is not None
        assert "Coder quarterly review" in notice.text
    assert sorted(message.recipients[0] for message in outbox) == sorted([users["coder_a"].email, users["qc"].email])
    assert logged_templates(users["coder_a"]) == [(users["coder_a"].email, "appraisal_form_sent")]
    assert notices(users["manager"]) == [] and notices(users["manager_2"]) == []


def test_a_scheduled_send_notifies_each_assignee_too(walk, clock):
    users = walk["world"]["users"]
    status, body = walk["manager"].post(f"/api/appraisals/forms/{walk['form']['id']}/schedule", {
        "roleIds": [], "userIds": [users["coder_a"].id], "sendAt": "2026-12-09T09:00:00"})
    assert status == 200, body
    clock.now = SENT + dt.timedelta(days=1)
    with mail.record_messages() as outbox:
        assert assignment_services.send_scheduled_form(walk["form"]["id"], clock.now) == "sent"
    assert kinds(users["coder_a"]) == ["form_sent"]
    assert [message.recipients for message in outbox] == [[users["coder_a"].email]]


def test_a_submission_goes_to_the_lead_when_the_lead_reviews_first_with_no_email(walk):
    users = walk["world"]["users"]
    send_form(walk)
    start_answering(walk)
    with mail.record_messages() as outbox:
        submit(walk)
    assert outbox == []
    [notice] = notices(users["lead"])
    assert notice.kind == "answers_submitted"
    assert notice.link == f"/appraisals/forms/{walk['form']['id']}/responses/{walk['id']}"
    assert notice.emailed_at is None  # the daily digest picks it up
    assert notices(users["manager"]) == [] and notices(users["manager_2"]) == []


def test_a_submission_with_no_lead_step_goes_to_every_active_manager_of_the_project(walk):
    users = walk["world"]["users"]
    with mail.record_messages() as outbox:
        submitted_without_lead(walk)
    assert [message.recipients for message in outbox] == [[users["coder_a"].email]]  # the form-sent email only
    for name in ("manager", "manager_2"):
        assert kinds(users[name]) == ["answers_submitted"]
        assert notices(users[name])[0].emailed_at is None
    for name in ("old_manager", "other_manager", "lead", "admin"):
        assert notices(users[name]) == []


def test_a_sent_lead_review_is_a_notice_for_the_managers_only(walk):
    users = walk["world"]["users"]
    send_form(walk)
    start_answering(walk)
    submit(walk)
    with mail.record_messages() as outbox:
        send_lead_review(walk)
    assert outbox == []
    for name in ("manager", "manager_2"):
        assert kinds(users[name]) == ["lead_review_sent"]
    assert kinds(users["lead"]) == ["answers_submitted"]
    assert kinds(users["coder_a"]) == ["form_sent"]


def test_a_change_request_gives_the_employee_a_notice_and_an_email(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    with mail.record_messages() as outbox:
        request_changes(walk)
    assert kinds(users["coder_a"]) == ["form_sent", "changes_requested"]
    notice = notices(users["coder_a"])[-1]
    assert notice.link == f"/appraisals/my/{walk['id']}" and notice.emailed_at is not None
    assert [message.recipients for message in outbox] == [[users["coder_a"].email]]
    assert logged_templates(users["coder_a"])[-1] == (users["coder_a"].email, "appraisal_changes_requested")


def test_a_resubmission_is_a_notice_for_the_managers_with_no_email(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    request_changes(walk)
    with mail.record_messages() as outbox:
        resubmit(walk)
    assert outbox == []
    for name in ("manager", "manager_2"):
        assert kinds(users[name]) == ["answers_submitted", "answers_resubmitted"]


def test_an_admin_comment_is_a_notice_for_the_managers_with_no_email(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    with mail.record_messages() as outbox:
        add_admin_comment(walk)
    assert outbox == []
    for name in ("manager", "manager_2"):
        assert kinds(users[name])[-1] == "admin_comment_added"
        assert ADMIN_COMMENT not in notices(users[name])[-1].text
    assert notices(users["admin"]) == []


def test_a_submitted_offshore_review_tells_the_sender_and_the_managers_by_notice_and_email(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    share_offshore(walk)  # shared by a manager, who is told once
    open_offshore_link(walk)
    right_offshore_code(walk)
    with mail.record_messages() as outbox:
        submit_offshore_review(walk)
    for name in ("manager", "manager_2"):
        assert kinds(users[name])[-1] == "offshore_review_submitted"
        assert kinds(users[name]).count("offshore_review_submitted") == 1
        assert notices(users[name])[-1].link == f"/appraisals/forms/{walk['form']['id']}/responses/{walk['id']}"
    assert sorted(message.recipients[0] for message in outbox) == sorted([users["manager"].email, users["manager_2"].email])
    assert REVIEWER_EMAIL not in [message.recipients[0] for message in outbox]


def test_an_admin_who_shared_is_told_when_the_offshore_review_comes_in(walk):
    users = walk["world"]["users"]
    db.session.get(ProjectGrant, ProjectGrant.query.filter_by(admin_id=users["admin"].id).one().id).level = "create"
    db.session.commit()
    submitted_without_lead(walk)
    walk["manager"] = login(walk["app"], walk["world"], "admin")  # the admin shares
    share_offshore(walk)
    open_offshore_link(walk)
    right_offshore_code(walk)
    submit_offshore_review(walk)
    assert kinds(users["admin"]) == ["offshore_review_submitted"]
    assert logged_templates(users["admin"]) == [(users["admin"].email, "appraisal_offshore_review_submitted")]


def test_finalising_gives_the_employee_a_notice_and_an_email_linking_to_their_result(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    with mail.record_messages() as outbox:
        finalise(walk)
    notice = notices(users["coder_a"])[-1]
    assert (notice.kind, notice.link) == ("appraisal_finalised", f"/appraisals/my/{walk['id']}/result")
    assert [message.recipients for message in outbox] == [[users["coder_a"].email]]
    assert logged_templates(users["coder_a"])[-1] == (users["coder_a"].email, "appraisal_finalised")


def test_acknowledging_is_a_notice_for_the_projects_active_managers_with_no_email(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    finalise(walk)
    with mail.record_messages() as outbox:
        status, body = walk["employee"].post(url(walk["id"], "/acknowledge"), {"comment": "Thanks."})
    assert status == 200, body
    assert body["message"] == "Acknowledged. Your manager has been notified."
    assert outbox == []
    for name in ("manager", "manager_2"):
        notice = notices(users[name])[-1]
        assert notice.kind == "appraisal_acknowledged"
        assert notice.link == f"/appraisals/forms/{walk['form']['id']}/responses/{walk['id']}"
        assert "acknowledged" in notice.text and "Thanks." not in notice.text
    for name in ("old_manager", "other_manager", "lead", "admin"):
        assert "appraisal_acknowledged" not in kinds(users[name])


def test_an_acknowledgement_notice_is_settled_by_opening_the_appraisal(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    finalise(walk)
    acknowledge(walk)
    assert notices(users["manager"], kind="appraisal_acknowledged")[0].read_at is None
    status, _ = walk["manager"].get(url(walk["id"]))
    assert status == 200
    assert notices(users["manager"], kind="appraisal_acknowledged")[0].read_at is not None


def test_the_submit_message_names_the_lead_when_it_goes_to_the_lead(walk):
    users = walk["world"]["users"]
    send_form(walk)
    start_answering(walk)
    status, body = walk["employee"].post(url(walk["id"], "/submit"), {})
    assert status == 200, body
    lead = users["lead"]
    assert body["message"] == f"Submitted. Your lead, {lead.first_name} {lead.last_name}, has been notified."


def test_the_submit_message_names_the_manager_when_it_goes_to_the_manager(walk):
    walk["world"]["users"]["coder_a"].reports_to_id = None
    db.session.commit()
    send_form(walk)
    start_answering(walk)
    status, body = walk["employee"].post(url(walk["id"], "/submit"), {})
    assert status == 200, body
    assert body["message"] == "Submitted. Your manager has been notified."


def test_closing_the_form_settles_the_notice_asking_the_employee_to_fill_it_in(walk):
    users = walk["world"]["users"]
    send_form(walk)
    assert [notice.kind for notice in notices(users["coder_a"], read_at=None)] == ["form_sent"]
    close_form(walk)
    assert notices(users["coder_a"], read_at=None) == []


def test_closing_the_form_settles_reviewers_action_notices_and_leaves_informational_ones(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    add_admin_comment(walk)
    assert {notice.kind for notice in notices(users["manager_2"], read_at=None)} == {"answers_submitted", "admin_comment_added"}
    close_form(walk)
    assert [notice.kind for notice in notices(users["manager_2"], read_at=None)] == ["admin_comment_added"]


def test_nobody_is_told_about_their_own_action(walk):
    """No workflow action today is done by one of its own recipients, so the guard is checked on the call itself."""
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    assignment = db.session.get(AppraisalAssignment, walk["id"])
    notifications.notify("answers_resubmitted", actor=users["manager_2"], assignment=assignment)
    assert kinds(users["manager"])[-1] == "answers_resubmitted"
    assert "answers_resubmitted" not in kinds(users["manager_2"])


def test_the_assignee_is_only_ever_told_about_their_own_steps(walk):
    """Every path of an appraisal (lead review sent, offshore review, admin comment, change request, finalise): the
    employee never gets a notice that shows reviewer-only activity."""
    users = walk["world"]["users"]
    for step in (send_form, extend_deadline, remind, start_answering, submit, open_response, send_lead_review,
                 share_offshore, open_offshore_link, wrong_offshore_code, right_offshore_code, submit_offshore_review,
                 share_with_second_reviewer, resend_offshore_link, revoke_offshore_link, add_admin_comment,
                 request_changes, resubmit, finalise, acknowledge):
        step(walk)
    assert set(kinds(users["coder_a"])) <= set(notifications.ASSIGNEE_KINDS)
    assert set(notifications.ASSIGNEE_KINDS) == {"form_sent", "changes_requested", "appraisal_finalised", "reminder_sent"}
    assert kinds(users["coder_a"]) == ["form_sent", "changes_requested", "appraisal_finalised"]


# ---- emails --------------------------------------------------------------------------------------------------------

def test_a_failing_email_does_not_undo_or_block_the_action(walk, monkeypatch):
    users = walk["world"]["users"]

    def broken(*args, **kwargs):
        raise RuntimeError("mail server down")

    monkeypatch.setattr(mailing_tasks.send_email_task, "delay", broken)
    status, body = send(walk["manager"], walk["form"], [users["coder_a"]])
    assert status == 200, body
    assignment = AppraisalAssignment.query.filter_by(form_id=walk["form"]["id"]).one()
    assert db.session.get(AppraisalForm, walk["form"]["id"]).status == "sent"
    [notice] = notices(users["coder_a"])
    assert notice.emailed_at is None  # the email never went
    walk["id"] = assignment.id
    start_answering(walk)
    submit(walk)
    skip_lead_review(walk)
    finalise(walk)
    db.session.expire_all()
    assert db.session.get(AppraisalAssignment, assignment.id).status == "finalised"
    assert kinds(users["coder_a"])[-1] == "appraisal_finalised"


def test_every_appraisal_email_links_to_the_portal_and_carries_no_answer_rating_comment_or_question(walk):
    """Every appraisal mail template is sent by walking one appraisal end to end with realistic content."""
    users = walk["world"]["users"]
    with mail.record_messages() as outbox:
        for step in (send_form, extend_deadline, remind, list_missed_deadline, start_answering, submit, morning_digest,
                     skip_lead_review, add_admin_comment, share_offshore, offshore_reminder, open_offshore_link,
                     right_offshore_code, submit_offshore_review, request_changes, resubmit, finalise, acknowledge):
            step(walk)
    templates = {row.template_name for row in EmailLog.query.filter(EmailLog.recipient.in_(
        [user.email for user in users.values()] + [REVIEWER_EMAIL]))}
    on_disk = {path.stem for path in TEMPLATES.glob("appraisal_*.html")}
    assert on_disk == {path.stem for path in TEMPLATES.glob("appraisal_*.txt")}
    assert templates == on_disk
    private = [ANSWERS["q_best"], "Cleared 312 charts.", "Add numbers to your best work.", ADMIN_COMMENT,
               "Careful audits", "Thanks for the feedback.", *COMPLETE["comments"].values(), COMPLETE["summary"],
               COMPLETE["answers"]["q_notes"], *(point["text"] for point in COMPLETE["feedback"]),
               *(question["label"] for question in QUESTIONS), *(row["label"] for row in ROWS),
               "Exceeds expectations", "Meets expectations", "rating", "Rating", "rated"]
    assert len(outbox) >= len(on_disk)
    for message in outbox:
        for body in (message.subject, message.body, message.html):
            for text in private:
                assert text not in body, (message.subject, text)
        if not message.recipients[0] == REVIEWER_EMAIL:
            assert "http://localhost:5173/appraisals/" in message.body and "http://localhost:5173/appraisals/" in message.html


# ---- the list ------------------------------------------------------------------------------------------------------

def test_the_list_shows_my_unread_notices_newest_first(walk, clock):
    submitted_without_lead(walk)
    clock.now = SENT + dt.timedelta(hours=1)
    add_admin_comment(walk)
    status, body = walk["manager"].get("/api/appraisals/notifications")
    assert status == 200, body
    data = body["data"]
    assert data["total"] == 2 and data["page"] == 1
    assert [item["kind"] for item in data["items"]] == ["admin_comment_added", "answers_submitted"]
    item = data["items"][0]
    assert set(item) == {"id", "kind", "text", "link", "formId", "assignmentId", "createdAt"}
    assert item["link"] == f"/appraisals/forms/{walk['form']['id']}/responses/{walk['id']}"
    assert item["createdAt"].endswith("+05:30")
    assert walk["employee"].get("/api/appraisals/notifications")[1]["data"]["total"] == 0  # submitting settled it


def test_marking_one_notice_read_takes_it_off_the_list(walk):
    submitted_without_lead(walk)
    [item] = walk["manager"].get("/api/appraisals/notifications")[1]["data"]["items"]
    status, body = walk["manager"].post(f"/api/appraisals/notifications/{item['id']}/read", {})
    assert status == 200, body
    assert body["data"]["id"] == item["id"] and body["data"]["readAt"]
    assert walk["manager"].get("/api/appraisals/notifications")[1]["data"]["total"] == 0


def test_nobody_can_mark_someone_elses_notice(walk):
    submitted_without_lead(walk)
    [item] = walk["manager"].get("/api/appraisals/notifications")[1]["data"]["items"]
    assert walk["employee"].post(f"/api/appraisals/notifications/{item['id']}/read", {})[0] == 404
    assert notices(walk["world"]["users"]["manager"])[0].read_at is None


def test_mark_all_read_clears_only_my_notices(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    add_admin_comment(walk)
    status, body = walk["manager"].post("/api/appraisals/notifications/read-all", {})
    assert status == 200, body
    assert body["data"] == {"read": 2} and body["message"] == "All notices marked as read."
    assert all(notice.read_at for notice in notices(users["manager"]))
    assert all(notice.read_at is None for notice in notices(users["manager_2"]))


def test_opening_the_screen_a_notice_links_to_marks_it_read(walk):
    users = walk["world"]["users"]
    walk["world"]["users"]["coder_a"].reports_to_id = None
    db.session.commit()
    send_form(walk)
    assert notices(users["coder_a"])[0].read_at is None
    status, _ = walk["employee"].get(url(walk["id"]))
    assert status == 200
    db.session.expire_all()
    assert notices(users["coder_a"])[0].read_at is not None
    start_answering(walk)
    submit(walk)
    assert notices(users["manager"])[0].read_at is None
    open_response(walk)
    db.session.expire_all()
    assert notices(users["manager"])[0].read_at is not None
    assert notices(users["manager_2"])[0].read_at is None


def test_a_refused_open_marks_nothing_read(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    other = login(walk["app"], walk["world"], "other_manager")
    assert other.get(url(walk["id"]))[0] == 403
    assert notices(users["manager"])[0].read_at is None


# ---- settling: a notice that asks for an action leaves the list when that action happens, by any route -----------

def unread_kinds(user):
    db.session.expire_all()
    return [notice.kind for notice in notices(user) if notice.read_at is None]


def test_submitting_settles_the_assignees_ready_to_fill_in_and_reminder_notices(walk):
    users = walk["world"]["users"]
    send_form(walk)
    notifications.add_reminder_notice(db.session.get(AppraisalAssignment, walk["id"]), SENT)
    db.session.commit()
    assert badges(walk["employee"])["unreadNotices"] == 2
    start_answering(walk)
    submit(walk)  # straight from the fill page; the notices were never opened
    assert unread_kinds(users["coder_a"]) == []
    assert badges(walk["employee"])["unreadNotices"] == 0
    assert kinds(users["coder_a"]) == ["form_sent", "reminder_sent"]  # settled, not deleted


def test_resubmitting_settles_the_asked_you_to_update_notice(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    request_changes(walk)
    assert unread_kinds(users["coder_a"]) == ["changes_requested"]
    resubmit(walk)
    assert unread_kinds(users["coder_a"]) == []


def test_the_lead_sending_their_review_settles_the_submission_notice_waiting_for_them(walk):
    users = walk["world"]["users"]
    send_form(walk)
    start_answering(walk)
    submit(walk)
    assert unread_kinds(users["lead"]) == ["answers_submitted"]
    send_lead_review(walk)
    assert unread_kinds(users["lead"]) == []
    for name in ("manager", "manager_2"):
        assert unread_kinds(users[name]) == ["lead_review_sent"]


def test_skipping_the_lead_settles_the_submission_notice_the_lead_can_no_longer_act_on(walk):
    users = walk["world"]["users"]
    send_form(walk)
    start_answering(walk)
    submit(walk)
    skip_lead_review(walk)
    assert unread_kinds(users["lead"]) == []


def test_a_change_request_settles_every_reviewers_submission_notice(walk):
    users = walk["world"]["users"]
    submitted_without_lead(walk)
    request_changes(walk)  # by `manager`; manager_2 need not act either
    for name in ("manager", "manager_2"):
        assert unread_kinds(users[name]) == []


def test_finalising_settles_what_waited_for_a_reviewer_and_leaves_what_only_informs(walk):
    users = walk["world"]["users"]
    send_form(walk)
    start_answering(walk)
    submit(walk)
    send_lead_review(walk)
    add_admin_comment(walk)
    assert unread_kinds(users["manager_2"]) == ["lead_review_sent", "admin_comment_added"]
    finalise(walk)
    for name in ("manager", "manager_2"):
        assert unread_kinds(users[name]) == ["admin_comment_added"]  # informational: settled by opening only
    assert badges(login(walk["app"], walk["world"], "manager_2"))["unreadNotices"] == 1
    assert unread_kinds(users["coder_a"]) == ["appraisal_finalised"]  # likewise, until the result is opened


def test_settling_touches_only_that_appraisals_notices(walk):
    users = walk["world"]["users"]
    send(walk["manager"], walk["form"], [users["coder_a"], users["qc"]])
    walk["id"] = AppraisalAssignment.query.filter_by(form_id=walk["form"]["id"], employee_id=users["coder_a"].id).one().id
    start_answering(walk)
    submit(walk)
    assert unread_kinds(users["coder_a"]) == []
    assert unread_kinds(users["qc"]) == ["form_sent"]


# ---- the badge -----------------------------------------------------------------------------------------------------

def badges(client):
    status, body = client.get("/api/appraisals/context")
    assert status == 200, body
    return body["data"]["badges"]


def test_the_badges_count_my_forms_to_fill_reviews_waiting_and_unread_notices(walk, clock):
    send_form(walk)
    assert badges(walk["employee"]) == {"formsToFill": 1, "reviewsWaiting": 0, "unreadNotices": 1}
    start_answering(walk)
    assert badges(walk["employee"])["formsToFill"] == 1
    submit(walk)
    assert badges(walk["employee"])["formsToFill"] == 0
    lead = login(walk["app"], walk["world"], "lead")
    assert badges(lead) == {"formsToFill": 0, "reviewsWaiting": 1, "unreadNotices": 1}
    skip_lead_review(walk)
    assert badges(walk["manager"]) == {"formsToFill": 0, "reviewsWaiting": 1, "unreadNotices": 0}
    request_changes(walk)
    assert badges(walk["employee"])["formsToFill"] == 1  # an update is waiting on them
    clock.now = SENT + dt.timedelta(days=30)
    assert badges(walk["employee"])["formsToFill"] == 0  # past the due time it is locked, not waiting


def test_a_closed_form_is_not_waiting_to_be_filled(walk):
    send_form(walk)
    form = db.session.get(AppraisalForm, walk["form"]["id"])
    form.status = "closed"
    db.session.commit()
    assert badges(walk["employee"])["formsToFill"] == 0
