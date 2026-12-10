"""Assignments: the Assign step (who could get a form, and their flags) and sending a form.

Access is decided in ``access.py``: assigning and sending need the forms build level, so they
widen with it. The clock is ``forms.services.india_now`` so tests can move it.
"""
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import (CHANGES_REQUESTED, FINALISED_STATUSES, NOT_STARTED,
                                              NOT_SUBMITTED_STATUSES, WAITING_FOR_MANAGER_STATUSES, WITH_LEAD,
                                              AppraisalAssignment, display_status, employee_change)
from app.appraisals.deadlines import services as deadlines
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.forms.models import AppraisalForm
from app.appraisals.notifications import services as notifications
from app.appraisals.offshore import services as offshore
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import User

NEEDS_EMPLOYEE_QUESTION = "Add at least one question for the employee to answer."
NEEDS_PERIOD = "Choose the period this form covers."
NEEDS_WINDOW = "Choose how long people have to answer."
WINDOW_PASSED = "The window's end has already passed. Choose a later end."


def _name(user):
    return f"{user.first_name} {user.last_name}".strip()


def _day(moment):
    day = rules.india_date(moment)
    return f"{day.day} {rules.MONTHS[day.month - 1]} {day.year}"


def blockers(form, now):
    """What the form still needs before it can be sent, in the order the Assign step lists it."""
    missing = []
    # Any question type counts, as long as the employee answers it.
    if not any(question.answered_by == "employee" for question in form.questions):
        missing.append(NEEDS_EMPLOYEE_QUESTION)
    if not (form.period_type and form.period_start and form.period_end):
        missing.append(NEEDS_PERIOD)
    closes = rules.deadline(now, form.window_mode, form.window_days, form.window_fixed_end)
    if closes is None:
        missing.append(NEEDS_WINDOW)
    elif closes <= now:
        missing.append(WINDOW_PASSED)
    return missing


def assignable_people(project_id):
    """The project's active people whose role type may be assigned a form (employee or lead)."""
    return (User.query.join(Role, Role.id == User.role_id).join(RoleType, RoleType.id == Role.role_type_id)
            .filter(User.project_id == project_id, User.is_active.is_(True),
                    RoleType.code.in_(access.ASSIGNABLE_ROLE_TYPES))
            .order_by(User.first_name, User.last_name, User.id).all())


def already_assigned(form):
    """Ids of people who already have a form of this form's family for the same period."""
    rows = (db.session.query(AppraisalAssignment.employee_id)
            .join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalForm.family_id == form.family_id, AppraisalForm.id != form.id,
                    AppraisalForm.period_start == form.period_start, AppraisalForm.period_end == form.period_end)
            .all())
    return {employee_id for (employee_id,) in rows}


def _deadline(form, now):
    return rules.deadline(now, form.window_mode, form.window_days, form.window_fixed_end)


def assign_step(user, form_id):
    form = form_services.form_for(user, form_id, access.FORM_BUILD_LEVEL)
    now = form_services.india_now()
    closes = _deadline(form, now)
    closes_on = rules.india_date(closes) if closes is not None else None
    people = assignable_people(form.project_id)
    taken = already_assigned(form)
    roles = {}
    for person in people:
        role = roles.setdefault(person.role_id, {"id": person.role_id, "title": person.role.title,
                                                 "roleType": person.role.role_type.code, "headCount": 0})
        role["headCount"] += 1
    return {
        "blockers": blockers(form, now),
        # The roles and people saved when the send was scheduled (kept if the schedule is cancelled).
        "saved": ({"roleIds": list(form.chosen_roles or []), "userIds": list(form.draft_people)}
                  if form.draft_people is not None else None),
        "deadline": closes.astimezone(rules.INDIA).isoformat() if closes is not None else None,
        "roles": sorted(roles.values(), key=lambda role: (role["title"], role["id"])),
        "people": [{
            "userId": person.id,
            "name": _name(person),
            "empId": person.emp_id,
            "roleId": person.role_id,
            "role": person.role.title,
            "joinDate": person.join_date.isoformat() if person.join_date else None,
            "lastWorkingDay": person.last_working_day.isoformat() if person.last_working_day else None,
            "leavesBeforeDeadline": bool(person.last_working_day and closes_on and person.last_working_day < closes_on),
            "alreadyAssigned": person.id in taken,
        } for person in people],
    }


def _refuse(message):
    abort(422, message=message)


def _names(users):
    return ", ".join(_name(user) for user in users)


def _count(count):
    return f"{count} {'person' if count == 1 else 'people'}"


def _india_iso(moment):
    return moment.astimezone(rules.INDIA).isoformat() if moment is not None else None


def _locked_form(user, form_id, statuses, refusal):
    form = form_services.form_for(user, form_id, access.FORM_BUILD_LEVEL)
    db.session.refresh(form, with_for_update=True)
    if form.status not in statuses:
        abort(409, message=refusal)
    return form


def _checked_recipients(form, data, at):
    """The people and roles chosen, checked against the rules every send follows (422 on any failure).
    `at` is when the form goes out; the window is judged from then."""
    missing = blockers(form, at)
    if missing:
        _refuse(" ".join(missing))

    user_ids, role_ids = data["user_ids"], data.get("role_ids") or []
    if not user_ids:
        _refuse("Choose at least one person to send the form to.")
    if len(set(user_ids)) != len(user_ids):
        _refuse("Each person can be sent the form only once.")
    roles = (Role.query.join(RoleType, RoleType.id == Role.role_type_id)
             .filter(Role.id.in_(role_ids), RoleType.code.in_(access.ASSIGNABLE_ROLE_TYPES)).all()) if role_ids else []
    if len(roles) != len(set(role_ids)):
        _refuse("Only employee and lead roles can be assigned a form.")

    eligible = {person.id: person for person in assignable_people(form.project_id)}
    outside = [person_id for person_id in user_ids if person_id not in eligible]
    if outside:
        known = User.query.filter(User.id.in_(outside)).order_by(User.first_name, User.last_name).all()
        who = _names(known) or "Some of the people chosen"
        _refuse(f"{who} can't be sent this form: only active employees and leads of this project can.")
    taken = already_assigned(form)
    duplicated = [eligible[person_id] for person_id in user_ids if person_id in taken]
    if duplicated:
        _refuse(f"{_names(duplicated)} already have this form for this period.")
    return [eligible[person_id] for person_id in user_ids], sorted({role.id for role in roles})


def deliver(form, recipients, chosen_role_ids, *, actor, sender_id, sent_at, counted_from, details=None):
    """The one send, used by Send now and by the scheduled send: an assignment per person, the form
    marked sent, and the ``form_sent`` event. The deadline counts from `counted_from` (the send time,
    or the scheduled time). The caller has locked the form row and commits."""
    closes = _deadline(form, counted_from)
    chosen = set(chosen_role_ids)
    for person in recipients:
        db.session.add(AppraisalAssignment(
            form_id=form.id, project_id=form.project_id, employee_id=person.id, role_id=person.role_id,
            role_title=person.role.title, status=NOT_STARTED, deadline=closes,
            added_individually=person.role_id not in chosen))
    form.status = "sent"
    form.sent_at = sent_at
    form.sent_by_id = sender_id
    form.deadline = closes
    form.chosen_roles = sorted(chosen)
    form.scheduled_send_at = None
    events.record("form_sent", actor, project=form.project_id, form=form, details={
        "people": len(recipients),
        "window": {"mode": form.window_mode, "days": form.window_days,
                   "fixedEnd": _india_iso(form.window_fixed_end) if form.window_fixed_end else None},
        "deadline": _india_iso(closes),
        **(details or {}),
    })
    return closes


def send_form(user, form_id, data):
    """Send a draft, or a scheduled form, now to the people chosen. The recipient list is worked out again here."""
    form = _locked_form(user, form_id, ("draft", "scheduled"), "This form has already been sent.")
    now = form_services.india_now()
    recipients, chosen = _checked_recipients(form, data, now)
    closes = deliver(form, recipients, chosen, actor=user, sender_id=user.id, sent_at=now, counted_from=now)
    form.updated_by_id = user.id
    db.session.commit()
    notifications.notify("form_sent", actor=user, form=form)
    db.session.refresh(form)
    count = len(recipients)
    message = f"Sent to {_count(count)}. Window closes {_day(closes)}."
    return {**form_services.serialize_form(form, user), "sentTo": count}, message


def schedule_send(user, form_id, data):
    """Save the roles and people chosen and send the form to them later (``jobs.scheduled_send``)."""
    form = _locked_form(user, form_id, ("draft",), "Only a draft form can be scheduled.")
    send_at = data["send_at"]
    if send_at.tzinfo is None:
        send_at = send_at.replace(tzinfo=rules.INDIA)
    if send_at <= form_services.india_now():
        abort(422, messages={"sendAt": ["Choose a send time in the future."]})
    recipients, chosen = _checked_recipients(form, data, send_at)
    form.status = "scheduled"
    form.scheduled_send_at = send_at
    form.chosen_roles = chosen
    form.draft_people = [person.id for person in recipients]
    # Whoever schedules the send is its sender.
    form.sent_by_id = user.id
    form.updated_by_id = user.id
    events.record("form_scheduled", user, project=form.project_id, form=form,
                  details={"people": len(recipients), "sendAt": _india_iso(send_at)})
    db.session.commit()
    db.session.refresh(form)
    at = send_at.astimezone(rules.INDIA)
    message = f"Scheduled to send to {_count(len(recipients))} on {_day(at)} at {at:%H:%M}."
    return form_services.serialize_form(form, user), message


def cancel_schedule(user, form_id):
    """Back to draft, keeping the roles and people chosen."""
    form = _locked_form(user, form_id, ("scheduled",), "This form is not scheduled.")
    events.record("form_schedule_cancelled", user, project=form.project_id, form=form,
                  details={"sendAt": _india_iso(form.scheduled_send_at)})
    form.status = "draft"
    form.scheduled_send_at = None
    form.sent_by_id = None
    form.updated_by_id = user.id
    db.session.commit()
    db.session.refresh(form)
    return form_services.serialize_form(form, user), "Schedule cancelled. The form is a draft again."


# ---- the scheduled send --------------------------------------------------------

NOBODY_LEFT = "Nobody on the saved list can still be sent the form."


def due_scheduled_form_ids(now):
    return [form_id for (form_id,) in db.session.query(AppraisalForm.id)
            .filter(AppraisalForm.status == "scheduled", AppraisalForm.scheduled_send_at <= now)
            .order_by(AppraisalForm.scheduled_send_at, AppraisalForm.id).all()]


def _skip_reason(person, form, eligible_ids, taken):
    if person is None or not person.is_active:
        return "inactive"
    if person.project_id != form.project_id:
        return "left the project"
    if person.id not in eligible_ids:
        return "no longer an employee or lead"
    if person.id in taken:
        return "already has this form for this period"
    return None


def send_scheduled_form(form_id, now):
    """Send one due scheduled form to its saved people, as the system. Returns "sent", "failed", or None when
    there was nothing to do (it was cancelled, sent already, or is not due). Safe to run twice: the form row
    is locked and its status checked again, so only one run can send it."""
    form = db.session.get(AppraisalForm, form_id, with_for_update=True, populate_existing=True)
    if form is None or form.status != "scheduled" or form.scheduled_send_at > now:
        db.session.rollback()
        return None
    scheduled_for = form.scheduled_send_at
    eligible_ids = {person.id for person in assignable_people(form.project_id)}
    taken = already_assigned(form)
    saved = list(form.draft_people or [])
    users = {user.id: user for user in User.query.filter(User.id.in_(saved)).all()} if saved else {}
    recipients, skipped = [], []
    for person_id in saved:
        person = users.get(person_id)
        reason = _skip_reason(person, form, eligible_ids, taken)
        if reason is None:
            recipients.append(person)
        else:
            skipped.append({"userId": person_id, "name": _name(person) if person else None, "reason": reason})

    missing = blockers(form, scheduled_for)
    closes = _deadline(form, scheduled_for)
    if not missing and closes is not None and closes <= now:
        missing = [WINDOW_PASSED]
    if missing or not recipients:
        form.status = "draft"
        form.scheduled_send_at = None
        form.sent_by_id = None
        events.record("scheduled_send_failed", None, project=form.project_id, form=form, details={
            "scheduledFor": _india_iso(scheduled_for), "reason": " ".join(missing) or NOBODY_LEFT, "skipped": skipped})
        db.session.commit()
        return "failed"

    deliver(form, recipients, form.chosen_roles or [], actor=None, sender_id=form.sent_by_id, sent_at=now,
            counted_from=scheduled_for, details={"scheduledFor": _india_iso(scheduled_for), "skipped": skipped})
    db.session.commit()
    notifications.notify("form_sent", form=form)
    return "sent"


# ---- the responses list ------------------------------------------------------

# Each filter tab's stored statuses (None: every status). Overdue is not a tab: overdue people
# stay in their stored status's tab.
TAB_STATUSES = {
    "all": None,
    "review": WAITING_FOR_MANAGER_STATUSES,
    "lead": (WITH_LEAD,),
    "pending": NOT_SUBMITTED_STATUSES,
    "changes": (CHANGES_REQUESTED,),
    "finalised": FINALISED_STATUSES,
    # Past the lead (sent on, skipped or resubmitted) and not finalised or back with the employee.
    "sent_to_manager": WAITING_FOR_MANAGER_STATUSES,
}
# Each stat tile counts the rows of one tab, so a tile always matches its tab. Add a tile here.
TILES = (("sent", "all"), ("notSubmitted", "pending"), ("waitingForReview", "review"),
         ("changesRequested", "changes"), ("finalised", "finalised"), ("withLead", "lead"), ("sentToManager", "sent_to_manager"))


def _escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _people(form, args):
    """The form's assignments narrowed by role and search (not by tab), joined to the employee."""
    query = (AppraisalAssignment.query.join(User, User.id == AppraisalAssignment.employee_id)
             .filter(AppraisalAssignment.form_id == form.id))
    if args.get("role_id") is not None:
        query = query.filter(AppraisalAssignment.role_id == args["role_id"])
    search = (args.get("search") or "").strip()
    if search:
        pattern = f"%{_escape_like(search)}%"
        full_name = db.func.concat(User.first_name, " ", User.last_name)
        query = query.filter(db.or_(full_name.ilike(pattern, escape="\\"),
                                    User.emp_id.ilike(pattern, escape="\\")))
    return query


def _in_tab(query, tab):
    statuses = TAB_STATUSES[tab]
    return query if statuses is None else query.filter(AppraisalAssignment.status.in_(statuses))


def _counts(query):
    by_status = dict(query.with_entities(AppraisalAssignment.status, db.func.count())
                     .group_by(AppraisalAssignment.status).order_by(None).all())
    return {tile: sum(number for status, number in by_status.items()
                      if TAB_STATUSES[tab] is None or status in TAB_STATUSES[tab])
            for tile, tab in TILES}


def _form_roles(form):
    rows = (db.session.query(AppraisalAssignment.role_id, AppraisalAssignment.role_title)
            .filter(AppraisalAssignment.form_id == form.id, AppraisalAssignment.role_id.isnot(None))
            .distinct().all())
    return sorted(({"id": role_id, "title": title} for role_id, title in rows),
                  key=lambda role: (role["title"] or "", role["id"]))


def serialize_response_row(assignment, user, now):
    """One person's row: who, role at send, stored and shown status, submission, and what the caller may do."""
    submitted = assignment.status not in NOT_SUBMITTED_STATUSES
    return {
        "id": assignment.id,
        "employeeId": assignment.employee_id,
        "name": _name(assignment.employee),
        "empId": assignment.employee.emp_id,
        "roleId": assignment.role_id,
        "role": assignment.role_title,
        "status": assignment.status,
        "displayStatus": display_status(assignment.status, assignment.deadline, now),
        "submittedAt": _india_iso(assignment.latest_submitted_at),
        "deadline": _india_iso(assignment.deadline),
        "canOpen": submitted,
        "canReview": (assignment.status in WAITING_FOR_MANAGER_STATUSES
                      and access.reviews_as_manager(user, assignment.project) and not access.form_closed(assignment)),
        "closed": access.form_closed(assignment),
        "employeeChange": employee_change(assignment, rules.india_date(now)),
    }


def list_responses(user, form_id, args):
    """A form's responses: one page of rows for the chosen tab, role and search, and the tile counts
    over the same role and search, so each tile equals its tab's total."""
    from app.appraisals.leads import services as lead_reviews
    form = db.session.get(AppraisalForm, form_id)
    as_lead = form is not None and lead_reviews.leads_project(user, form.project)
    if not as_lead:
        form = form_services.form_for(user, form_id, access.RESPONSES_VIEW_LEVEL)
    people = _people(form, args)
    if as_lead:
        people = people.filter(lead_reviews.team_filter(user))
    rows = _in_tab(people, args.get("filter", "all"))
    total = rows.count()
    page, page_size = args.get("page", 1), args.get("page_size", 25)
    assignments = (rows.order_by(User.first_name, User.last_name, User.id)
                   .offset((page - 1) * page_size).limit(page_size).all())
    now = form_services.india_now()
    # Remind and Extend deadline: a manager of the project, while the form is out.
    manages_deadlines = form.status == "sent" and access.manages_deadlines(user, form.project)
    items = [{**serialize_response_row(assignment, user, now),
              "canRemind": manages_deadlines and deadlines.can_remind(assignment, now),
              **lead_reviews.row_fields(assignment, user, as_lead)} for assignment in assignments]
    offshore.add_response_counts(user, form, items)
    return {"items": items, "total": total, "page": page, "pageSize": page_size,
            "counts": _counts(people), "roles": _form_roles(form), "canManageDeadlines": manages_deadlines, "asLead": as_lead}


def waiting_for_manager_count(user):
    """Responses waiting on `user` as manager across their projects' sent forms."""
    project_ids = access.manager_project_ids(user)
    if not project_ids:
        return 0
    return (AppraisalAssignment.query.join(AppraisalForm, AppraisalForm.id == AppraisalAssignment.form_id)
            .filter(AppraisalForm.project_id.in_(project_ids), AppraisalForm.status == "sent",
                    AppraisalAssignment.status.in_(WAITING_FOR_MANAGER_STATUSES)).count())
