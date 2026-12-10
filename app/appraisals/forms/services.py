"""Forms: create a draft, save its whole definition, list, read and delete. Access is decided in ``access.py``."""
from uuid import uuid4

from flask import current_app
from flask_smorest import abort
from sqlalchemy import func

from app.appraisals import access, rules
from app.appraisals.assignments.models import FINALISED_STATUSES, NOT_SUBMITTED_STATUSES, AppraisalAssignment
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
    """How many of a sent form's people have submitted and been finalised; None before it is sent."""
    if form.status not in ("sent", "closed"):
        return None
    rows = AppraisalAssignment.query.filter(AppraisalAssignment.form_id == form.id)
    total = rows.count()
    pending = rows.filter(AppraisalAssignment.status.in_(NOT_SUBMITTED_STATUSES)).count()
    finalised = rows.filter(AppraisalAssignment.status.in_(FINALISED_STATUSES)).count()
    return {"submitted": total - pending, "finalised": finalised, "total": total}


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
        "closedAt": _india_iso(form.closed_at),
        "progress": _progress(form),
        "createdAt": _iso(form.created_at),
        "updatedAt": _iso(form.updated_at),
        "canEdit": can_build and form.status == "draft",
        "canDelete": can_build and form.status == "draft",
        # A draft or a scheduled form can still be sent (or scheduled) from the Assign step.
        "canSend": can_build and form.status in ("draft", "scheduled"),
        "canClose": form.status == "sent" and access.can_close_forms(user, form.project),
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


def serialize_sections(form):
    return [{
        "key": section.key,
        "title": section.title,
        "description": section.description,
        "questions": [serialize_question(question) for question in section.questions],
    } for section in form.sections]


def definition_of(form):
    """The snapshot a template keeps: sections, questions and the lead-review setting."""
    return {"leadReview": form.lead_review, "sections": serialize_sections(form)}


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
        "sections": serialize_sections(form),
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
    """A new draft: blank, from a template the project is offered, or a copy of one of the project's forms."""
    project = access.require_project_level(user, project_id, access.FORM_BUILD_LEVEL)
    source = data.get("source", "blank")
    if source == "copy":
        return _copy_form(user, project, data["form_id"])
    if source == "template":
        return _from_template(user, project, data["template_id"])
    form = _new_draft(user, project, BLANK_TITLE, "blank")
    form.sections.append(AppraisalFormSection(key=new_key("s"), title=FIRST_SECTION_TITLE, position=0))
    _start_family(form)
    events.record("form_created", user, project=project, form=form)
    db.session.commit()
    return form


def _new_draft(user, project, title, source, period=True, **columns):
    """A draft with the server's financial year and a 10-day window; with `period`, the quarter holding today."""
    month = fy_start_month_setting()
    columns = {"window_mode": "days", "window_days": DEFAULT_WINDOW_DAYS, **columns}
    form = AppraisalForm(project_id=project.id, title=title, source=source, fy_start_month=month,
                         created_by_id=user.id, updated_by_id=user.id, **columns)
    if period:
        today = india_now().date()
        form.period_type = "quarterly"
        form.period_start, form.period_end = rules.period_dates(
            "quarterly", month, fy_start_year=rules.fy_start_year_of(today, month),
            quarter=rules.months_into_fy(today, month) // 3 + 1)
    db.session.add(form)
    return form


def _start_family(form):
    db.session.flush()
    form.family_id = form.id


def _from_template(user, project, template_id):
    from app.appraisals.templates import services as templates
    template = templates.offered_to(project, template_id)
    definition = template.definition or {}
    form = _new_draft(user, project, template.name, "template", description=template.description,
                      lead_review=bool(definition.get("leadReview")) and active_lead_count(project.id) > 0)
    _fill_sections(form, definition.get("sections", []))
    _start_family(form)
    events.record("form_created", user, project=project, form=form,
                  details={"source": "template", "templateId": template.id})
    db.session.commit()
    return form


def _copy_form(user, project, form_id):
    """The next version in the source's family: same definition and settings, new keys, no period."""
    original = db.session.get(AppraisalForm, form_id)
    if original is None or original.project_id != project.id:
        abort(404, message="Form not found.")
    family_id = original.family_id or original.id
    latest = db.session.query(func.max(AppraisalForm.version)).filter(AppraisalForm.family_id == family_id).scalar()
    version = max(latest or 0, original.version) + 1
    days = original.window_days if original.window_mode == "days" and original.window_days else DEFAULT_WINDOW_DAYS
    form = _new_draft(user, project, original.title, "copy", period=False, description=original.description,
                      lead_review=original.lead_review and active_lead_count(project.id) > 0,
                      family_id=family_id, version=version, window_days=days)
    _fill_sections(form, serialize_sections(original))
    db.session.flush()
    events.record("form_copied", user, project=project, form=form,
                  details={"fromFormId": original.id, "fromVersion": original.version, "version": version})
    db.session.commit()
    return form


def _fresh_key(old_key):
    """A new key with the old one's prefix (s_, q_, o_, r_)."""
    prefix = old_key.split("_", 1)[0] if isinstance(old_key, str) and "_" in old_key else "k"
    return new_key(prefix)


def _rekeyed(value):
    """`value` with every nested "key" (options, grid rows, whatever their shape) made new."""
    if isinstance(value, list):
        return [_rekeyed(item) for item in value]
    if isinstance(value, dict):
        return {name: _fresh_key(item) if name == "key" else _rekeyed(item) for name, item in value.items()}
    return value


def _fill_sections(form, sections):
    """Add serialised `sections` to a new draft, giving every section, question, option and row a new key."""
    for position, incoming in enumerate(sections):
        section = AppraisalFormSection(key=_fresh_key(incoming["key"]), title=incoming.get("title") or "",
                                       description=incoming.get("description"), position=position)
        for question_position, fields in enumerate(incoming.get("questions", [])):
            section.questions.append(AppraisalFormQuestion(
                form=form, key=_fresh_key(fields["key"]), type=fields["type"], label=fields["label"],
                help_text=fields.get("helpText"), mandatory=fields.get("mandatory", True),
                answered_by=fields.get("answeredBy", "employee"), weight=fields.get("weight", 1),
                settings=_rekeyed(fields.get("settings") or {}), condition=fields.get("condition"),
                position=question_position))
        form.sections.append(section)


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
