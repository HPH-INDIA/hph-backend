"""Offshore shares: one reviewer's link to one assignment, and their answers to questions addressed to them.

Every column the spec's data model names is here from the start, including the ones only the public review page
uses (opened, verified and submitted times, the one-time code, wrong attempts, the lock, the access secret and the
four fixed review fields), so that page needs no migration. Only a SHA-256 hash of the link's token is stored.

A share's status (link sent, opened, submitted, revoked, expired) is never stored: ``share_status`` works it out
from the times, and expiry from ``expires_at``, on every read.
"""
from app.extensions import db

LINK_SENT = "link_sent"
OPENED = "opened"
SUBMITTED = "submitted"
REVOKED = "revoked"
EXPIRED = "expired"
SHARE_STATUSES = (LINK_SENT, OPENED, SUBMITTED, REVOKED, EXPIRED)
# Statuses in which the link still works (and the sender may resend or revoke it).
LIVE_STATUSES = (LINK_SENT, OPENED)

EXPIRY_DAYS = (3, 7, 14)
DEFAULT_EXPIRY_DAYS = 7

# The fixed recommendation list on the offshore review (the prototype's three).
RECOMMENDATIONS = ("ready_for_audit", "continue_current_role", "needs_more_support")

# Why a share was revoked: by the sender, because the manager finalised, or because the form was closed.
REVOKED_BY_SENDER = "revoked"
REVOKED_ON_FINALISE = "finalised"
REVOKED_ON_CLOSE = "form_closed"


def share_status(share, now):
    """The one answer to "what is this share's status right now": submitted, then revoked, then expired (from the
    expiry time, never stored), then opened, else link sent."""
    if share.submitted_at is not None:
        return SUBMITTED
    if share.revoked_at is not None:
        return REVOKED
    if now >= share.expires_at:
        return EXPIRED
    if share.opened_at is not None:
        return OPENED
    return LINK_SENT


def _in(column, values):
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class AppraisalOffshoreShare(db.Model):
    __tablename__ = "appraisal_offshore_shares"
    __table_args__ = (
        db.UniqueConstraint("token_hash", name="uq_appraisal_offshore_shares_token_hash"),
        db.CheckConstraint("rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_appraisal_offshore_shares_rating"),
        db.CheckConstraint(f"recommendation IS NULL OR {_in('recommendation', RECOMMENDATIONS)}",
                           name="ck_appraisal_offshore_shares_recommendation"),
        db.CheckConstraint("wrong_attempts >= 0", name="ck_appraisal_offshore_shares_wrong_attempts"),
        db.Index("ix_appraisal_offshore_shares_assignment", "assignment_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    reviewer_name = db.Column(db.String(255), nullable=False)
    reviewer_email = db.Column(db.String(255), nullable=False)
    # SHA-256 hex of the link's random token; the token itself is never stored.
    token_hash = db.Column(db.String(64), nullable=False)
    # Keys of the form sections the reviewer may read.
    sections = db.Column(db.JSON, nullable=False, default=list)
    # When the current link was emailed (the share's creation, or its latest resend).
    sent_at = db.Column(db.DateTime(timezone=True), nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    opened_at = db.Column(db.DateTime(timezone=True), nullable=True)
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    submitted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    revoked_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # REVOKED_BY_SENDER, REVOKED_ON_FINALISE or REVOKED_ON_CLOSE.
    revoked_reason = db.Column(db.String(32), nullable=True)
    shared_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # The one-time code: its hash, when it stops working, and when it was last sent (for the resend spacing).
    code_hash = db.Column(db.String(128), nullable=True)
    code_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    code_sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
    wrong_attempts = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    locked_until = db.Column(db.DateTime(timezone=True), nullable=True)
    # The short-lived secret a verified browser holds to read and submit.
    access_secret_hash = db.Column(db.String(128), nullable=True)
    access_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # The four fixed review fields.
    rating = db.Column(db.Integer, nullable=True)
    strengths = db.Column(db.Text, nullable=True)
    improvements = db.Column(db.Text, nullable=True)
    recommendation = db.Column(db.String(32), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    assignment = db.relationship("AppraisalAssignment")
    shared_by = db.relationship("User")


class AppraisalOffshoreAnswer(db.Model):
    """A reviewer's answer to a form question addressed to the offshore reviewer."""
    __tablename__ = "appraisal_offshore_answers"
    __table_args__ = (
        db.UniqueConstraint("share_id", "question_id", name="uq_appraisal_offshore_answers_share_question"),
    )

    id = db.Column(db.Integer, primary_key=True)
    share_id = db.Column(db.Integer, db.ForeignKey("appraisal_offshore_shares.id", ondelete="CASCADE"), nullable=False)
    question_id = db.Column(db.Integer, db.ForeignKey("appraisal_form_questions.id", ondelete="CASCADE"), nullable=False)
    value = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    share = db.relationship("AppraisalOffshoreShare")
    question = db.relationship("AppraisalFormQuestion")
