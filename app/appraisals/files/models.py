"""Files: one row per attached file. The bytes live in private storage at `storage_path`; nothing has a public address.

A file belongs to one assignment and one question. The answer to a file question is a list of references to these
rows ({id, name, contentType, size}). A row referenced by a submitted version is never deleted, even when a later
version drops it.
"""
from app.extensions import db


class AppraisalFile(db.Model):
    __tablename__ = "appraisal_files"
    __table_args__ = (
        db.UniqueConstraint("storage_path", name="uq_appraisal_files_storage_path"),
        db.CheckConstraint("size_bytes > 0", name="ck_appraisal_files_size_bytes"),
        db.Index("ix_appraisal_files_assignment_question", "assignment_id", "question_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    question_id = db.Column(db.Integer, db.ForeignKey("appraisal_form_questions.id", ondelete="CASCADE"), nullable=False)
    storage_path = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255), nullable=False)
    content_type = db.Column(db.String(128), nullable=False)
    size_bytes = db.Column(db.Integer, nullable=False)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    assignment = db.relationship("AppraisalAssignment")
    question = db.relationship("AppraisalFormQuestion")

    def reference(self):
        """The file as an answer refers to it."""
        return {"id": self.id, "name": self.original_name, "contentType": self.content_type, "size": self.size_bytes}
