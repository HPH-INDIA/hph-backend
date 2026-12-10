"""Forms: one questionnaire for one project and one period, its ordered sections and questions.

Every column the spec's data model names is here from the start, so later work
(question types, reordering, period and window, sending, templates) only
writes to them. Sections and questions carry a stable key generated in the
browser; the draft is saved as one whole document and matched by key.
"""
from app.appraisals.common import sql_in
from app.extensions import db

DRAFT = "draft"
SCHEDULED = "scheduled"
SENT = "sent"
CLOSED = "closed"
FORM_STATUSES = (DRAFT, SCHEDULED, SENT, CLOSED)
FORM_SOURCES = ("blank", "template", "copy")
PERIOD_TYPES = ("quarterly", "half", "annual", "custom")
WINDOW_MODES = ("days", "fixed")
QUESTION_TYPES = ("short", "long", "single", "multi", "dropdown", "rating", "grid", "yesno", "number", "date", "file", "goal")
ANSWERED_BY = ("employee", "manager", "offshore")

DEFAULT_FY_START_MONTH = 4
DEFAULT_CHANGE_ROUND_LIMIT = 2
DEFAULT_REMINDER_OFFSETS = (3, 1, 0)


class AppraisalForm(db.Model):
    __tablename__ = "appraisal_forms"
    __table_args__ = (
        db.CheckConstraint(sql_in("status", FORM_STATUSES), name="ck_appraisal_forms_status"),
        db.CheckConstraint(sql_in("source", FORM_SOURCES), name="ck_appraisal_forms_source"),
        db.CheckConstraint(f"period_type IS NULL OR {sql_in('period_type', PERIOD_TYPES)}", name="ck_appraisal_forms_period_type"),
        db.CheckConstraint(f"window_mode IS NULL OR {sql_in('window_mode', WINDOW_MODES)}", name="ck_appraisal_forms_window_mode"),
        db.CheckConstraint("version >= 1", name="ck_appraisal_forms_version"),
        db.CheckConstraint("window_days IS NULL OR window_days >= 1", name="ck_appraisal_forms_window_days"),
        db.CheckConstraint("fy_start_month BETWEEN 1 AND 12", name="ck_appraisal_forms_fy_start_month"),
        db.CheckConstraint("change_round_limit >= 0", name="ck_appraisal_forms_change_round_limit"),
        db.CheckConstraint("period_end IS NULL OR period_start IS NULL OR period_end >= period_start",
                           name="ck_appraisal_forms_period_order"),
        db.Index("ix_appraisal_forms_project_status", "project_id", "status"),
        db.Index("ix_appraisal_forms_family", "family_id", "version"),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    # The first form in a line of copies; a form that starts a line points at itself.
    family_id = db.Column(db.Integer, db.ForeignKey("appraisal_forms.id", ondelete="SET NULL"), nullable=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(16), nullable=False, default=DRAFT, server_default=DRAFT)
    source = db.Column(db.String(16), nullable=False, default="blank", server_default="blank")
    lead_review = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    period_type = db.Column(db.String(16), nullable=True)
    period_start = db.Column(db.Date, nullable=True)
    period_end = db.Column(db.Date, nullable=True)
    fy_start_month = db.Column(db.Integer, nullable=False, default=DEFAULT_FY_START_MONTH,
                               server_default=str(DEFAULT_FY_START_MONTH))
    window_mode = db.Column(db.String(16), nullable=True)
    window_days = db.Column(db.Integer, nullable=True)
    window_fixed_end = db.Column(db.DateTime(timezone=True), nullable=True)
    scheduled_send_at = db.Column(db.DateTime(timezone=True), nullable=True)
    sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
    sent_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deadline = db.Column(db.DateTime(timezone=True), nullable=True)
    change_round_limit = db.Column(db.Integer, nullable=False, default=DEFAULT_CHANGE_ROUND_LIMIT,
                                   server_default=str(DEFAULT_CHANGE_ROUND_LIMIT))
    reminder_offsets = db.Column(db.JSON, nullable=False, default=lambda: list(DEFAULT_REMINDER_OFFSETS))
    # Role ids chosen on the Assign step, and the draft selection of people (ticked off / added individually).
    chosen_roles = db.Column(db.JSON, nullable=False, default=list)
    draft_people = db.Column(db.JSON, nullable=True)
    closed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    closed_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    project = db.relationship("Project")
    sections = db.relationship("AppraisalFormSection", back_populates="form", cascade="all, delete-orphan",
                               order_by="AppraisalFormSection.position")
    # Read-only: questions are owned (and deleted) through their section.
    questions = db.relationship("AppraisalFormQuestion", viewonly=True)


class AppraisalFormSection(db.Model):
    __tablename__ = "appraisal_form_sections"
    __table_args__ = (
        db.UniqueConstraint("form_id", "key", name="uq_appraisal_form_sections_form_key"),
        db.CheckConstraint("position >= 0", name="ck_appraisal_form_sections_position"),
    )

    id = db.Column(db.Integer, primary_key=True)
    form_id = db.Column(db.Integer, db.ForeignKey("appraisal_forms.id", ondelete="CASCADE"), nullable=False, index=True)
    key = db.Column(db.String(64), nullable=False)
    title = db.Column(db.String(255), nullable=False, default="", server_default="")
    description = db.Column(db.Text, nullable=True)
    position = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    form = db.relationship("AppraisalForm", back_populates="sections")
    questions = db.relationship("AppraisalFormQuestion", back_populates="section", cascade="all, delete-orphan",
                                order_by="AppraisalFormQuestion.position")


class AppraisalFormQuestion(db.Model):
    __tablename__ = "appraisal_form_questions"
    __table_args__ = (
        db.UniqueConstraint("form_id", "key", name="uq_appraisal_form_questions_form_key"),
        db.CheckConstraint(sql_in("type", QUESTION_TYPES), name="ck_appraisal_form_questions_type"),
        db.CheckConstraint(sql_in("answered_by", ANSWERED_BY), name="ck_appraisal_form_questions_answered_by"),
        db.CheckConstraint("weight >= 0", name="ck_appraisal_form_questions_weight"),
        db.CheckConstraint("position >= 0", name="ck_appraisal_form_questions_position"),
        db.Index("ix_appraisal_form_questions_section", "section_id", "position"),
    )

    id = db.Column(db.Integer, primary_key=True)
    form_id = db.Column(db.Integer, db.ForeignKey("appraisal_forms.id", ondelete="CASCADE"), nullable=False, index=True)
    section_id = db.Column(db.Integer, db.ForeignKey("appraisal_form_sections.id", ondelete="CASCADE"), nullable=False)
    key = db.Column(db.String(64), nullable=False)
    type = db.Column(db.String(16), nullable=False)
    label = db.Column(db.Text, nullable=False)
    help_text = db.Column(db.Text, nullable=True)
    mandatory = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    answered_by = db.Column(db.String(16), nullable=False, default="employee", server_default="employee")
    weight = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    # Position within the section.
    position = db.Column(db.Integer, nullable=False)
    # Per-type settings (options, scale, meanings, min/max, unit, ...) and the optional condition.
    settings = db.Column(db.JSON, nullable=False, default=dict)
    condition = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    form = db.relationship("AppraisalForm")
    section = db.relationship("AppraisalFormSection", back_populates="questions")
