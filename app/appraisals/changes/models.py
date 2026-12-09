"""Change requests: one row per round on an assignment (spec, data model).

A round reopens the questions it names (by stable key, so renaming a label never breaks it), carries the manager's
message and a due time, and is resolved when the employee resubmits. The assignment's ``change_round`` counts the
rounds used; the form's ``change_round_limit`` caps them.
"""
from app.extensions import db


class AppraisalChangeRequest(db.Model):
    __tablename__ = "appraisal_change_requests"
    __table_args__ = (
        db.UniqueConstraint("assignment_id", "round", name="uq_appraisal_change_requests_assignment_round"),
        db.CheckConstraint("round >= 1", name="ck_appraisal_change_requests_round"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    round = db.Column(db.Integer, nullable=False)
    # Keys of the reopened employee questions, in form order.
    question_keys = db.Column(db.JSON, nullable=False)
    message = db.Column(db.Text, nullable=False)
    due_at = db.Column(db.DateTime(timezone=True), nullable=False)
    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_at = db.Column(db.DateTime(timezone=True), nullable=False)
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    assignment = db.relationship("AppraisalAssignment")
    requested_by = db.relationship("User")
