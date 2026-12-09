"""Appraisals: answers, one row per assignment, question and version.

New table: appraisal_answers. Draft saves write the row for the assignment's
current version; submitting freezes it; a later version gets rows of its own,
so earlier rows are never overwritten.

The table follows the backend-only access model: RLS on, nothing granted to
PUBLIC / anon / authenticated, full access for hph_app when that role exists.

Revision ID: e2c7a4f19b36
Revises: b8d41f6a2c90
"""
import sqlalchemy as sa
from alembic import op

revision = "e2c7a4f19b36"
down_revision = "b8d41f6a2c90"
branch_labels = None
depends_on = None

_TABLE = "appraisal_answers"
_SEQUENCE = f"{_TABLE}_id_seq"


def upgrade():
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question_id", sa.Integer(), sa.ForeignKey("appraisal_form_questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("assignment_id", "question_id", "version", name="uq_appraisal_answers_assignment_question_version"),
        sa.CheckConstraint("version >= 1", name="ck_appraisal_answers_version"),
    )
    op.create_index("ix_appraisal_answers_assignment_version", _TABLE, ["assignment_id", "version"])
    op.create_index("ix_appraisal_answers_question", _TABLE, ["question_id"])

    op.execute(f"ALTER TABLE public.{_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE} FROM PUBLIC")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON TABLE public.{_TABLE} FROM anon; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON TABLE public.{_TABLE} FROM authenticated; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.{_TABLE} TO hph_app;
            CREATE POLICY {_TABLE}_backend ON public.{_TABLE} TO hph_app USING (true) WITH CHECK (true);
        END IF;
    END $$""")
    op.execute(f"REVOKE ALL ON SEQUENCE public.{_SEQUENCE} FROM PUBLIC")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON SEQUENCE public.{_SEQUENCE} FROM anon; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON SEQUENCE public.{_SEQUENCE} FROM authenticated; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN GRANT USAGE, SELECT ON SEQUENCE public.{_SEQUENCE} TO hph_app; END IF;
    END $$""")


def downgrade():
    op.drop_table(_TABLE)
