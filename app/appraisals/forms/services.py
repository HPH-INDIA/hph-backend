"""Forms: create a draft, save its whole definition, list, read and delete. Access is decided in ``access.py``."""
from uuid import uuid4

from flask import current_app
from flask_smorest import abort

from app.appraisals import access, rules
from app.appraisals.assignments.models import NOT_SUBMITTED_STATUSES, AppraisalAssignment
from app.appraisals.events import services as events
from app.appraisals.forms.models import (DEFAULT_FY_START_MONTH, AppraisalForm, AppraisalFormQuestion,
                                         AppraisalFormSection)
from app.extensions import db
from app.roles.models import Role, RoleType
from app.users.models import User

BLANK_TITLE = "Untitled appraisal form"
FIRST_SECTION_TITLE = "Section 1"
DEFAULT_WINDOW_DAYS = 10
NO_LEADS = "No one in this project has a lead role, so every review goes straight to the manager."


def india_now():
    return rules.india_now()


def fy_start_month_setting():
    """The financial year's first month (server setting APPRAISAL_FY_START_MONTH, default April)."""
    return int(current_app.config.get("APPRAISAL_FY_START_MONTH", DEFAULT_FY_START_MONTH))


def active_lead_count(project_id):
    return (User.query.join(Role, Role.id == User.role_id).join(RoleType, RoleType.id == Role.role_type_id)
            .filter(User.project_id == project_id, User.is_active.is_(True), RoleType.code == "lead").count())


def new_key(prefix):
    return f"{prefix}_{uuid4().hex[:12]}"


def _iso(value):
    return value.isoformat() if value is not None else None


def _india_iso(value):
    return value.astimezone(rules.INDIA).isoformat() if value is not None else None


def _progress(form):
    """How many of a sent form's people have submitted; None before it is sent."""
    if form.status not in ("sent", "closed"):
        return None
    rows = AppraisalAssignment.query.filter(AppraisalAssignment.form_id == form.id)
    total = rows.count()
    pending = rows.filter(AppraisalAssignment.status.in_(NOT_SUBMITTED_STATUSES)).count()
    return {"submitted": total - pending, "total": total}


# ---- reading -----------------------------------------------------------------

def form_for(user, form_id, needed=access.FORM_VIEW_LEVEL):
    form = db.session.get(AppraisalForm, form_id)
    if form is None:
        abort(404, message="Form not found.")
    if not access.level_satisfies(access.project_level(user, form.project), needed):
        abort(403, message="You don't have access to this form.")
    return form


def _role_titles(role_ids):
    if not role_ids:
        return []
    roles = Role.query.filter(Role.id.in_(role_ids)).order_by(Role.title).all()
    return [role.title for role in roles]


def serialize_period(form):
    """The period as chosen (quarter or half and financial year, or custom dates), its dates and its label."""
    start, month = form.period_start, form.fy_start_month
    into_fy = rules.months_into_fy(start, month) if start is not None else None
    named = form.period_type in ("quarterly", "half", "annual") and start is not None
    return {
        "type": form.period_type,
        "quarter": into_fy // 3 + 1 if named and form.period_type == "quarterly" else None,
        "half": into_fy // 6 + 1 if named and form.period_type == "half" else None,
        "fyStartYear": rules.fy_start_year_of(start, month) if named else None,
        "start": _iso(form.period_start),
        "end": _iso(form.period_end),
        "label": rules.period_label(form.period_type, form.period_start, form.period_end, month),
    }


def serialize_window(form):
    closes = rules.deadline(india_now(), form.window_mode, form.window_days, form.window_fixed_end)
    return {"mode": form.window_mode, "days": form.window_days,
            "fixedEnd": _iso(form.window_fixed_end.astimezone(rules.INDIA)) if form.window_fixed_end else None,
            # The deadline if the form were sent now, for the builder's "Closes" notice.
            "closesIfSentToday": _iso(closes.astimezone(rules.INDIA)) if closes else None}


def serialize_summary(form, user):
    can_build = access.can_build_forms(user, form.project)
    return {
        "id": form.id,
        "projectId": form.project_id,
        "familyId": form.family_id,
        "version": form.version,
        "title": form.title,
        "status": form.status,
        "source": form.source,
        "period": serialize_period(form),
        "roles": _role_titles(form.chosen_roles),
        "deadline": _india_iso(form.deadline),
        "sentAt": _india_iso(form.sent_at),
        "scheduledSendAt": _india_iso(form.scheduled_send_at),
        "closedAt": _iso(form.closed_at),
        "progress": _progress(form),
        "createdAt": _iso(form.created_at),
        "updatedAt": _iso(form.updated_at),
        "canEdit": can_build and form.status == "draft",
        "canDelete": can_build and form.status == "draft",
        # A draft or a scheduled form can still be sent (or scheduled) from the Assign step.
        "canSend": can_build and form.status in ("draft", "scheduled"),
    }


def serialize_question(question):
    return {
        "key": question.key,
        "type": question.type,
        "label": question.label,
        "helpText": question.help_text,
        "mandatory": question.mandatory,
        "answeredBy": question.answered_by,
        "weight": question.weight,
        "settings": question.settings or {},
        "condition": question.condition,
    }


def serialize_form(form, user):
    return {
        **serialize_summary(form, user),
        "description": form.description,
        "leadReview": form.lead_review,
        "activeLeads": active_lead_count(form.project_id),
        "fyStartMonth": form.fy_start_month,
        "window": serialize_window(form),
        "changeRoundLimit": form.change_round_limit,
        "reminderOffsets": form.reminder_offsets,
        "sections": [{
            "key": section.key,
            "title": section.title,
            "description": section.description,
            "questions": [serialize_question(question) for question in section.questions],
        } for section in form.sections],
    }


def list_forms(user, project_id, args):
    project = access.require_project_level(user, project_id, access.FORM_VIEW_LEVEL)
    query = AppraisalForm.query.filter(AppraisalForm.project_id == project.id)
    if args.get("status"):
        query = query.filter(AppraisalForm.status.in_(args["status"]))
    total = query.count()
    page, page_size = args.get("page", 1), args.get("page_size", 25)
    forms = (query.order_by(AppraisalForm.updated_at.desc(), AppraisalForm.id.desc())
             .offset((page - 1) * page_size).limit(page_size).all())
    return {"items": [serialize_summary(form, user) for form in forms], "total": total, "page": page,
            "pageSize": page_size, "canCreate": access.can_build_forms(user, project)}


# ---- writing -----------------------------------------------------------------

def create_form(user, project_id, data):
    project = access.require_project_level(user, project_id, access.FORM_BUILD_LEVEL)
    month = fy_start_month_setting()
    today = india_now().date()
    # A new draft covers the quarter holding today, with a 10-day window.
    start, end = rules.period_dates("quarterly", month, fy_start_year=rules.fy_start_year_of(today, month),
                                    quarter=rules.months_into_fy(today, month) // 3 + 1)
    form = AppraisalForm(project_id=project.id, title=BLANK_TITLE, source=data.get("source", "blank"),
                         fy_start_month=month, period_type="quarterly", period_start=start, period_end=end,
                         window_mode="days", window_days=DEFAULT_WINDOW_DAYS,
                         created_by_id=user.id, updated_by_id=user.id)
    form.sections.append(AppraisalFormSection(key=new_key("s"), title=FIRST_SECTION_TITLE, position=0))
    db.session.add(form)
    db.session.flush()
    form.family_id = form.id
    events.record("form_created", user, project=project, form=form)
    db.session.commit()
    return form


def _editable(user, form_id):
    form = form_for(user, form_id, access.FORM_BUILD_LEVEL)
    if form.status != "draft":
        abort(409, message="Only a draft form can be changed.")
    return form


def save_draft(user, form_id, document):
    """Replace the draft's definition with `document`, matching sections and questions by key."""
    form = _editable(user, form_id)
    form.title = document["title"].strip()
    form.description = document.get("description")
    form.updated_by_id = user.id
    _apply_settings(form, document)

    sections_by_key = {section.key: section for section in form.sections}
    questions_by_key = {question.key: question for question in form.questions}
    kept_sections = []
    for position, incoming in enumerate(document["sections"]):
        section = sections_by_key.pop(incoming["key"], None) or AppraisalFormSection(key=incoming["key"], form=form)
        section.title, section.description, section.position = incoming["title"], incoming.get("description"), position
        kept_questions = []
        for question_position, fields in enumerate(incoming["questions"]):
            question = questions_by_key.pop(fields["key"], None) or AppraisalFormQuestion(key=fields["key"], form=form)
            question.type = fields["type"]
            question.label = fields["label"].strip()
            question.help_text = fields.get("help_text")
            question.mandatory = fields["mandatory"]
            question.answered_by = fields["answered_by"]
            question.weight = fields["weight"]
            question.settings = fields["settings"]
            question.condition = fields.get("condition")
            question.position = question_position
            kept_questions.append(question)
        section.questions = kept_questions
        kept_sections.append(section)
    # Questions that moved out of a removed section are kept by their new section; the rest go with it.
    for question in questions_by_key.values():
        db.session.delete(question)
    form.sections = kept_sections
    db.session.flush()
    db.session.commit()
    db.session.refresh(form)
    return form


def _apply_settings(form, document):
    """Lead review, period and window, each only when the document carries it."""
    if document.get("lead_review") is not None:
        if document["lead_review"] and active_lead_count(form.project_id) == 0:
            abort(422, messages={"leadReview": [NO_LEADS]})
        form.lead_review = document["lead_review"]
    period = document.get("period")
    if period is not None:
        form.period_type = period["type"]
        form.period_start, form.period_end = rules.period_dates(
            period["type"], form.fy_start_month, quarter=period.get("quarter"), half=period.get("half"),
            fy_start_year=period.get("fy_start_year"), start=period.get("start"), end=period.get("end"))
    window = document.get("window")
    if window is not None:
        form.window_mode = window["mode"]
        fixed = window["mode"] == "fixed"
        form.window_days = None if fixed else window["days"]
        end = window.get("fixed_end") if fixed else None
        form.window_fixed_end = end.replace(tzinfo=rules.INDIA) if end is not None and end.tzinfo is None else end


def delete_draft(user, form_id):
    form = _editable(user, form_id)
    events.record("draft_deleted", user, project=form.project_id, form=form.id)
    db.session.delete(form)
    db.session.commit()
