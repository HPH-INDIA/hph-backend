"""In-portal notices: one row per recipient per event, shown in the Appraisals section until read."""
from app.extensions import db

# The kinds are the audit action that caused the notice.
FORM_SENT = "form_sent"
CHANGES_REQUESTED = "changes_requested"
FINALISED = "appraisal_finalised"
SUBMITTED = "answers_submitted"
RESUBMITTED = "answers_resubmitted"
LEAD_REVIEW_SENT = "lead_review_sent"
ADMIN_COMMENT_ADDED = "admin_comment_added"
OFFSHORE_REVIEW_SUBMITTED = "offshore_review_submitted"
REMINDER = "reminder_sent"
ACKNOWLEDGED = "appraisal_acknowledged"
NOTICE_KINDS = (FORM_SENT, CHANGES_REQUESTED, FINALISED, SUBMITTED, RESUBMITTED, LEAD_REVIEW_SENT, ADMIN_COMMENT_ADDED,
                OFFSHORE_REVIEW_SUBMITTED, REMINDER, ACKNOWLEDGED)


class AppraisalNotification(db.Model):
    """`emailed_at` is when the notice's email was queued: set at once for the kinds emailed immediately, and left
    empty on a submission notice until the daily digest that tells its recipient about it is sent."""

    __tablename__ = "appraisal_notifications"
    __table_args__ = (
        db.CheckConstraint("kind IN ('form_sent', 'changes_requested', 'appraisal_finalised', 'answers_submitted', "
                           "'answers_resubmitted', 'lead_review_sent', 'admin_comment_added', "
                           "'offshore_review_submitted', 'reminder_sent', 'appraisal_acknowledged')", name="ck_appraisal_notifications_kind"),
        db.Index("ix_appraisal_notifications_recipient", "recipient_id", "read_at", "created_at"),
        db.Index("ix_appraisal_notifications_digest", "kind", "emailed_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind = db.Column(db.String(32), nullable=False)
    text = db.Column(db.Text, nullable=False)
    link = db.Column(db.String(255), nullable=False)
    form_id = db.Column(db.Integer, db.ForeignKey("appraisal_forms.id", ondelete="CASCADE"), nullable=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=True)
    read_at = db.Column(db.DateTime(timezone=True), nullable=True)
    emailed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    recipient = db.relationship("User")
