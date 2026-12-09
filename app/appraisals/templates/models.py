from app.extensions import db


class AppraisalTemplate(db.Model):
    """A snapshot of a form's sections, questions and lead-review setting.

    A template belongs to the project it was saved from and is offered only there,
    until a Super Admin shares it (the approval), which offers it in every project.
    The seeded template has no project and is shared from the start.
    """

    __tablename__ = "appraisal_templates"
    __table_args__ = (
        db.CheckConstraint("shared OR project_id IS NOT NULL", name="ck_appraisal_templates_owner"),
        db.Index("ix_appraisal_templates_project_id", "project_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    # The project it was saved from; empty only for a template seeded as shared.
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True)
    shared = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    shared_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    shared_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # {"leadReview": bool, "sections": [{key, title, description, questions: [...]}]}, as the form serialises them.
    definition = db.Column(db.JSON, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    project = db.relationship("Project")
    shared_by = db.relationship("User", foreign_keys=[shared_by_id])
