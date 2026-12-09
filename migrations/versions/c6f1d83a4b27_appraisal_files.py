"""Appraisals: files attached to file-upload answers.

New table: appraisal_files. One row per attached file: its assignment and
question, where its bytes are in private storage, its original name, content
type and size, and who uploaded it. The answer to a file question refers to
these rows; a row referenced by a submitted version is kept.

The table follows the backend-only access model: RLS on, nothing granted to
PUBLIC / anon / authenticated, full access for hph_app when that role exists.

Revision ID: c6f1d83a4b27
Revises: e2c7a4f19b36
"""
import sqlalchemy as sa
from alembic import op

revision = "c6f1d83a4b27"
down_revision = "e2c7a4f19b36"
branch_labels = None
depends_on = None

_TABLE = "appraisal_files"
_SEQUENCE = f"{_TABLE}_id_seq"


def upgrade():
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question_id", sa.Integer(), sa.ForeignKey("appraisal_form_questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("storage_path", sa.String(255), nullable=False),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("uploaded_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("storage_path", name="uq_appraisal_files_storage_path"),
        sa.CheckConstraint("size_bytes > 0", name="ck_appraisal_files_size_bytes"),
    )
    op.create_index("ix_appraisal_files_assignment_question", _TABLE, ["assignment_id", "question_id"])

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
