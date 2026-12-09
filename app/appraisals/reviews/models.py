"""Reviews: one lead review and one manager review per assignment, and the manager's feedback points.

A review holds ratings by rating item key (the question key, or "<question key>:<row key>" for a grid row) and
comments by question key, both as JSON, so renaming a label never breaks them. Feedback points are rows so they
keep their order and an action item keeps its due date.
"""
from app.extensions import db

LEAD = "lead"
MANAGER = "manager"
REVIEW_KINDS = (LEAD, MANAGER)

STRENGTH = "strength"
IMPROVEMENT = "improvement"
ACTION = "action"
FEEDBACK_KINDS = (STRENGTH, IMPROVEMENT, ACTION)


def _in(column, values):
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class AppraisalReview(db.Model):
    __tablename__ = "appraisal_reviews"
    __table_args__ = (
        db.UniqueConstraint("assignment_id", "kind", name="uq_appraisal_reviews_assignment_kind"),
        db.CheckConstraint(_in("kind", REVIEW_KINDS), name="ck_appraisal_reviews_kind"),
        db.CheckConstraint("overall_rating IS NULL OR overall_rating BETWEEN 1 AND 5", name="ck_appraisal_reviews_overall_rating"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    kind = db.Column(db.String(16), nullable=False)
    # Who last saved it (a project's managers share one manager review).
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    ratings = db.Column(db.JSON, nullable=False, default=dict)
    comments = db.Column(db.JSON, nullable=False, default=dict)
    # The manager's overall comment for the employee, or the lead's summary for the manager.
    summary = db.Column(db.Text, nullable=True)
    overall_rating = db.Column(db.Integer, nullable=True)
    overall_reason = db.Column(db.Text, nullable=True)
    # The unrounded suggested score, stored when the manager finalises.
    suggested_score = db.Column(db.Numeric(6, 4), nullable=True)
    # When the lead sent their review to the manager.
    sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
    saved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    assignment = db.relationship("AppraisalAssignment")
    reviewer = db.relationship("User")


class AppraisalFeedbackPoint(db.Model):
    __tablename__ = "appraisal_feedback_points"
    __table_args__ = (
        db.CheckConstraint(_in("kind", FEEDBACK_KINDS), name="ck_appraisal_feedback_points_kind"),
        db.Index("ix_appraisal_feedback_points_assignment", "assignment_id", "kind", "position"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    kind = db.Column(db.String(16), nullable=False)
    text = db.Column(db.Text, nullable=False)
    # Action items only.
    due_date = db.Column(db.Date, nullable=True)
    position = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)
