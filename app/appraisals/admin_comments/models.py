"""Admin comments: one row per remark, keeping the author's grant level at the time it was written."""
from app.appraisals.common import sql_in
from app.extensions import db

COMMENT_LEVELS = ("write", "create")


class AppraisalAdminComment(db.Model):
    __tablename__ = "appraisal_admin_comments"
    __table_args__ = (
        db.CheckConstraint(sql_in("author_level", COMMENT_LEVELS), name="ck_appraisal_admin_comments_author_level"),
        db.Index("ix_appraisal_admin_comments_assignment", "assignment_id", "id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_level = db.Column(db.String(16), nullable=False)
    text = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    author = db.relationship("User")
