"""Assignments: one employee's copy of a sent form.

Every column the spec's data model names is here from the start (status, deadline, answer
version, change round, submission times, lead at submission, lead skip, finalise and
acknowledge), so later work only writes to them. The status values and the overdue rule live
here and nowhere else.
"""
from app.extensions import db

NOT_STARTED = "not_started"
IN_PROGRESS = "in_progress"
SUBMITTED = "submitted"
WITH_LEAD = "with_lead"
LEAD_REVIEWED = "lead_reviewed"
CHANGES_REQUESTED = "changes_requested"
RESUBMITTED = "resubmitted"
FINALISED = "finalised"
ACKNOWLEDGED = "acknowledged"

ASSIGNMENT_STATUSES = (NOT_STARTED, IN_PROGRESS, SUBMITTED, WITH_LEAD, LEAD_REVIEWED, CHANGES_REQUESTED,
                       RESUBMITTED, FINALISED, ACKNOWLEDGED)
# Overdue is never stored: it is shown, and saves and submits are refused, whenever the deadline has
# passed on an assignment in one of these statuses.
OVERDUE_ABLE_STATUSES = (NOT_STARTED, IN_PROGRESS, CHANGES_REQUESTED)
# Statuses that mean the person has not yet submitted; every other status counts as submitted.
NOT_SUBMITTED_STATUSES = (NOT_STARTED, IN_PROGRESS)
# Submitted responses the manager can act on now (review, request changes, finalise).
WAITING_FOR_MANAGER_STATUSES = (SUBMITTED, LEAD_REVIEWED, RESUBMITTED)
FINALISED_STATUSES = (FINALISED, ACKNOWLEDGED)
# Shown in place of the stored status when `is_overdue`; never stored.
OVERDUE = "overdue"


def is_overdue(status, deadline, now):
    return status in OVERDUE_ABLE_STATUSES and deadline is not None and now > deadline


def display_status(status, deadline, now):
    """The status to show: "overdue" when `is_overdue`, else the stored status."""
    return OVERDUE if is_overdue(status, deadline, now) else status


# How the employee has changed since the form was sent. The appraisal stays with its form's project and stays
# reviewable; reviewers only see it flagged.
DEACTIVATED = "deactivated"
LEFT = "left"
MOVED = "moved"


def employee_change(assignment, today):
    """DEACTIVATED, LEFT (past their last working day; `today` is the India date) or MOVED (in another project now) for
    the assignment's employee, in that order, or None. Worked out on each read, never stored; never for the employee."""
    employee = assignment.employee
    if not employee.is_active:
        return DEACTIVATED
    if employee.last_working_day is not None and employee.last_working_day < today:
        return LEFT
    if employee.project_id != assignment.project_id:
        return MOVED
    return None


def _in(column, values):
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class AppraisalAssignment(db.Model):
    __tablename__ = "appraisal_assignments"
    __table_args__ = (
        db.UniqueConstraint("form_id", "employee_id", name="uq_appraisal_assignments_form_employee"),
        db.CheckConstraint(_in("status", ASSIGNMENT_STATUSES), name="ck_appraisal_assignments_status"),
        db.CheckConstraint("answer_version >= 1", name="ck_appraisal_assignments_answer_version"),
        db.CheckConstraint("change_round >= 0", name="ck_appraisal_assignments_change_round"),
        db.Index("ix_appraisal_assignments_employee", "employee_id", "status"),
        db.Index("ix_appraisal_assignments_form_status", "form_id", "status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    form_id = db.Column(db.Integer, db.ForeignKey("appraisal_forms.id"), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    employee_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # The employee's role when the form was sent, kept even if their role changes later.
    role_id = db.Column(db.Integer, db.ForeignKey("roles.id", ondelete="SET NULL"), nullable=True)
    role_title = db.Column(db.String(128), nullable=True)
    status = db.Column(db.String(24), nullable=False, default=NOT_STARTED, server_default=NOT_STARTED)
    deadline = db.Column(db.DateTime(timezone=True), nullable=False)
    answer_version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    change_round = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    first_submitted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    latest_submitted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # The lead fixed on the assignment at submission.
    lead_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    lead_skipped_at = db.Column(db.DateTime(timezone=True), nullable=True)
    lead_skipped_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    lead_skip_reason = db.Column(db.Text, nullable=True)
    finalised_at = db.Column(db.DateTime(timezone=True), nullable=True)
    finalised_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    acknowledged_at = db.Column(db.DateTime(timezone=True), nullable=True)
    acknowledgement_comment = db.Column(db.Text, nullable=True)
    # True when the person was added on their own rather than through one of the chosen roles.
    added_individually = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    form = db.relationship("AppraisalForm")
    project = db.relationship("Project")
    employee = db.relationship("User", foreign_keys=[employee_id])
    lead = db.relationship("User", foreign_keys=[lead_id])
