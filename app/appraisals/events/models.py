from app.extensions import db

ACTOR_KINDS = ("user", "offshore", "system")


class AppraisalEvent(db.Model):
    """One audited appraisal action. Append-only: the code never updates or deletes a row.

    project_id, form_id and assignment_id are deliberately not foreign keys, so the
    record survives the deletion of what it describes (a deleted draft, for example).
    """

    __tablename__ = "appraisal_events"
    __table_args__ = (
        db.CheckConstraint("actor_kind IN ('user', 'offshore', 'system')", name="ck_appraisal_events_actor_kind"),
        db.Index("ix_appraisal_events_project_id", "project_id", "created_at"),
        db.Index("ix_appraisal_events_form_id", "form_id", "created_at"),
        db.Index("ix_appraisal_events_assignment_id", "assignment_id", "created_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, nullable=True)
    form_id = db.Column(db.Integer, nullable=True)
    assignment_id = db.Column(db.Integer, nullable=True)
    action = db.Column(db.String(64), nullable=False)
    actor_kind = db.Column(db.String(16), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    actor_email = db.Column(db.String(255), nullable=True)
    details = db.Column(db.JSON, nullable=False, default=dict)
    ip_address = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)

    actor = db.relationship("User")


@db.event.listens_for(AppraisalEvent, "before_update")
@db.event.listens_for(AppraisalEvent, "before_delete")
def _append_only(mapper, connection, target):
    raise RuntimeError("Appraisal events are append-only.")
