from app.appraisals.common import sql_in
from app.extensions import db

GRANT_LEVELS = ("read", "write", "create")


class ProjectGrant(db.Model):
    """An admin's Read, Write or Create level on one project's appraisals. No row means no access."""

    __tablename__ = "appraisal_project_grants"
    __table_args__ = (
        db.UniqueConstraint("project_id", "admin_id", name="uq_appraisal_project_grants_project_admin"),
        db.CheckConstraint(sql_in("level", GRANT_LEVELS), name="ck_appraisal_project_grants_level"),
        db.Index("ix_appraisal_project_grants_admin_id", "admin_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    admin_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    level = db.Column(db.String(16), nullable=False)
    granted_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(),
                           nullable=False)

    project = db.relationship("Project")
    admin = db.relationship("User", foreign_keys=[admin_id])
    granted_by = db.relationship("User", foreign_keys=[granted_by_id])
