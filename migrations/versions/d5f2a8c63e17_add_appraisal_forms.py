"""Appraisals: forms, their sections and their questions.

New tables: appraisal_forms, appraisal_form_sections and appraisal_form_questions,
with every column the spec's data model names for them (period, window, lead
review, sending, per-type settings, condition, weight), so later work only
writes to them.

Every new table follows the backend-only access model: RLS on, nothing
granted to PUBLIC / anon / authenticated, full access for hph_app when that
role exists (same as lead_coverages and the IT tickets tables).

Revision ID: d5f2a8c63e17
Revises: d5e8b2f4c613
"""
import sqlalchemy as sa
from alembic import op

revision = "d5f2a8c63e17"
down_revision = "d5e8b2f4c613"
branch_labels = None
depends_on = None

_TABLES = ("appraisal_forms", "appraisal_form_sections", "appraisal_form_questions")
_SEQUENCES = tuple(f"{table}_id_seq" for table in _TABLES)
_QUESTION_TYPES = "'short', 'long', 'single', 'multi', 'dropdown', 'rating', 'grid', 'yesno', 'number', 'date', 'file', 'goal'"


def _timestamps():
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def _user_fk(name):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


def upgrade():
    op.create_table(
        "appraisal_forms",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("family_id", sa.Integer(), sa.ForeignKey("appraisal_forms.id", ondelete="SET NULL"), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("source", sa.String(16), nullable=False, server_default="blank"),
        sa.Column("lead_review", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("period_type", sa.String(16), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("fy_start_month", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("window_mode", sa.String(16), nullable=True),
        sa.Column("window_days", sa.Integer(), nullable=True),
        sa.Column("window_fixed_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scheduled_send_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("sent_by_id"),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_round_limit", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("reminder_offsets", sa.JSON(), nullable=False, server_default=sa.text("'[3, 1, 0]'")),
        sa.Column("chosen_roles", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("draft_people", sa.JSON(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("closed_by_id"),
        _user_fk("created_by_id"),
        _user_fk("updated_by_id"),
        *_timestamps(),
        sa.CheckConstraint("status IN ('draft', 'scheduled', 'sent', 'closed')", name="ck_appraisal_forms_status"),
        sa.CheckConstraint("source IN ('blank', 'template', 'copy')", name="ck_appraisal_forms_source"),
        sa.CheckConstraint("period_type IS NULL OR period_type IN ('quarterly', 'half', 'annual', 'custom')",
                           name="ck_appraisal_forms_period_type"),
        sa.CheckConstraint("window_mode IS NULL OR window_mode IN ('days', 'fixed')", name="ck_appraisal_forms_window_mode"),
        sa.CheckConstraint("version >= 1", name="ck_appraisal_forms_version"),
        sa.CheckConstraint("window_days IS NULL OR window_days >= 1", name="ck_appraisal_forms_window_days"),
        sa.CheckConstraint("fy_start_month BETWEEN 1 AND 12", name="ck_appraisal_forms_fy_start_month"),
        sa.CheckConstraint("change_round_limit >= 0", name="ck_appraisal_forms_change_round_limit"),
        sa.CheckConstraint("period_end IS NULL OR period_start IS NULL OR period_end >= period_start",
                           name="ck_appraisal_forms_period_order"),
    )
    op.create_index("ix_appraisal_forms_project_status", "appraisal_forms", ["project_id", "status"])
    op.create_index("ix_appraisal_forms_family", "appraisal_forms", ["family_id", "version"])

    op.create_table(
        "appraisal_form_sections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("form_id", sa.Integer(), sa.ForeignKey("appraisal_forms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("form_id", "key", name="uq_appraisal_form_sections_form_key"),
        sa.CheckConstraint("position >= 0", name="ck_appraisal_form_sections_position"),
    )
    op.create_index("ix_appraisal_form_sections_form_id", "appraisal_form_sections", ["form_id"])

    op.create_table(
        "appraisal_form_questions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("form_id", sa.Integer(), sa.ForeignKey("appraisal_forms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("section_id", sa.Integer(), sa.ForeignKey("appraisal_form_sections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("help_text", sa.Text(), nullable=True),
        sa.Column("mandatory", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("answered_by", sa.String(16), nullable=False, server_default="employee"),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("condition", sa.JSON(), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("form_id", "key", name="uq_appraisal_form_questions_form_key"),
        sa.CheckConstraint(f"type IN ({_QUESTION_TYPES})", name="ck_appraisal_form_questions_type"),
        sa.CheckConstraint("answered_by IN ('employee', 'manager', 'offshore')", name="ck_appraisal_form_questions_answered_by"),
        sa.CheckConstraint("weight >= 0", name="ck_appraisal_form_questions_weight"),
        sa.CheckConstraint("position >= 0", name="ck_appraisal_form_questions_position"),
    )
    op.create_index("ix_appraisal_form_questions_form_id", "appraisal_form_questions", ["form_id"])
    op.create_index("ix_appraisal_form_questions_section", "appraisal_form_questions", ["section_id", "position"])

    for table in _TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
        op.execute(f"""DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON TABLE public.{table} FROM anon; END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON TABLE public.{table} FROM authenticated; END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO hph_app;
                CREATE POLICY {table}_backend ON public.{table} TO hph_app USING (true) WITH CHECK (true);
            END IF;
        END $$""")
    for sequence in _SEQUENCES:
        op.execute(f"REVOKE ALL ON SEQUENCE public.{sequence} FROM PUBLIC")
        op.execute(f"""DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON SEQUENCE public.{sequence} FROM anon; END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON SEQUENCE public.{sequence} FROM authenticated; END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN GRANT USAGE, SELECT ON SEQUENCE public.{sequence} TO hph_app; END IF;
        END $$""")


def downgrade():
    for table in reversed(_TABLES):
        op.drop_table(table)
