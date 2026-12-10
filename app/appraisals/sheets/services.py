"""Sheets: the project sheet (one row per employee of a form) and the export log.

Both exports are produced in the browser: the employee's sheet is a print-styled page built from the reads the review
screen already makes, and the project sheet is turned into an Excel file from the rows below. The browser then calls
`log_export`, so every export leaves an audit event.

The project sheet is an export, not a paged list: every assignment of the form comes back in one call, read with a
fixed number of queries however many people there are (the assignments with their people eagerly loaded, then one
query each for the finalisers, the manager reviews and the offshore counts).
"""
from sqlalchemy.orm import contains_eager, joinedload, selectinload

from app.appraisals import access, rules
from app.appraisals.assignments.models import FINALISED_STATUSES, AppraisalAssignment, display_status, employee_change
from app.appraisals.events import services as events
from app.appraisals.forms import services as form_services
from app.appraisals.leads import services as lead_reviews
from app.appraisals.offshore import services as offshore
from app.appraisals.reviews.models import MANAGER, AppraisalReview
from app.extensions import db
from app.roles.models import Role
from app.users.models import User

EMPLOYEE_SHEET = "employee"
PROJECT_SHEET = "project"
SHEETS = (EMPLOYEE_SHEET, PROJECT_SHEET)


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() if user is not None else None


def _india_iso(moment):
    return moment.astimezone(rules.INDIA).isoformat() if moment is not None else None


def _with_role(path):
    """Load a user's role and its type with them (the lead column asks whether someone is a lead)."""
    return path.selectinload(User.role).joinedload(Role.role_type)


def _assignments(form):
    employee = AppraisalAssignment.employee
    return (AppraisalAssignment.query.join(User, User.id == AppraisalAssignment.employee_id)
            .filter(AppraisalAssignment.form_id == form.id)
            .options(contains_eager(employee),
                     _with_role(contains_eager(employee)),
                     _with_role(contains_eager(employee).selectinload(User.reports_to)),
                     _with_role(selectinload(AppraisalAssignment.lead)))
            .order_by(User.first_name, User.last_name, User.id).all())


def _by_id(model, ids):
    ids = {each for each in ids if each is not None}
    return {row.id: row for row in model.query.filter(model.id.in_(ids))} if ids else {}


def _manager_reviews(assignment_ids):
    if not assignment_ids:
        return {}
    rows = AppraisalReview.query.filter(AppraisalReview.assignment_id.in_(assignment_ids), AppraisalReview.kind == MANAGER)
    return {review.assignment_id: review for review in rows}


def _row(assignment, review, finaliser, offshore_in, now):
    """One employee's row. The suggested score and overall rating are the finalised result, so they stay empty
    until the appraisal is finalised (a draft review is not a result)."""
    finalised = assignment.status in FINALISED_STATUSES
    return {
        "id": assignment.id,
        "name": _name(assignment.employee),
        "empId": assignment.employee.emp_id,
        "role": assignment.role_title,
        "lead": _name(lead_reviews.expected_lead(assignment)),
        "status": assignment.status,
        "displayStatus": display_status(assignment.status, assignment.deadline, now),
        "submittedAt": _india_iso(assignment.latest_submitted_at),
        "finalisedAt": _india_iso(assignment.finalised_at) if finalised else None,
        "suggestedScore": float(review.suggested_score) if finalised and review and review.suggested_score is not None else None,
        "overallRating": review.overall_rating if finalised and review else None,
        "finalisedBy": _name(finaliser) if finalised else None,
        "offshoreIn": offshore_in,
        "employeeChange": employee_change(assignment, rules.india_date(now)),
    }


def project_sheet(user, form_id):
    """Every assignment of the form as a sheet row, ordered by name, for a manager, any grant or a Super Admin."""
    form = form_services.form_for(user, form_id, access.SHEET_LEVEL)
    assignments = _assignments(form)
    ids = [assignment.id for assignment in assignments]
    finalisers = _by_id(User, (assignment.finalised_by_id for assignment in assignments))
    reviews = _manager_reviews(ids)
    counts = offshore.offshore_counts(ids)
    now = form_services.india_now()
    items = [_row(assignment, reviews.get(assignment.id), finalisers.get(assignment.finalised_by_id),
                  counts[assignment.id]["in"], now) for assignment in assignments]
    period = rules.period_label(form.period_type, form.period_start, form.period_end, form.fy_start_month)
    return {"form": {"id": form.id, "title": form.title, "period": period}, "items": items, "total": len(items)}


def log_export(user, data):
    """Record that `user` saved a sheet: an employee's sheet through the print dialog (PDF), or the project sheet as
    an Excel file. The browser calls this when it produces the file, since the file never passes through the server."""
    if data["sheet"] == EMPLOYEE_SHEET:
        assignment = access.require_sheet_exporter(user, data["assignment_id"])
        events.record("employee_sheet_exported", user, project=assignment.project_id, form=assignment.form_id,
                      assignment=assignment, details={"format": "pdf", "employeeId": assignment.employee_id,
                                                      "employeeName": _name(assignment.employee)})
    else:
        form = form_services.form_for(user, data["form_id"], access.SHEET_LEVEL)
        rows = AppraisalAssignment.query.filter_by(form_id=form.id).count()
        events.record("project_sheet_exported", user, project=form.project_id, form=form,
                      details={"format": "excel", "rows": rows})
    db.session.commit()
    return {}
