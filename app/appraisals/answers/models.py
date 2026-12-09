"""Answers: one row per assignment, question and version (spec, answer versions).

An assignment starts at version 1. Draft saves write the row for the assignment's current version;
submitting freezes it. A later version gets rows of its own, so earlier rows are never overwritten.
The answer in force for a question is its highest-version row. A cleared answer is a row whose
value is null, so it hides an earlier version's value rather than falling back to it.
"""
from app.extensions import db


class AppraisalAnswer(db.Model):
    __tablename__ = "appraisal_answers"
    __table_args__ = (
        db.UniqueConstraint("assignment_id", "question_id", "version", name="uq_appraisal_answers_assignment_question_version"),
        db.CheckConstraint("version >= 1", name="ck_appraisal_answers_version"),
        db.Index("ix_appraisal_answers_assignment_version", "assignment_id", "version"),
        db.Index("ix_appraisal_answers_question", "question_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False)
    question_id = db.Column(db.Integer, db.ForeignKey("appraisal_form_questions.id", ondelete="CASCADE"), nullable=False)
    version = db.Column(db.Integer, nullable=False)
    # The answer as the browser sends it; its shape per question type is checked in answers/shapes.py.
    value = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    assignment = db.relationship("AppraisalAssignment")
    question = db.relationship("AppraisalFormQuestion")
