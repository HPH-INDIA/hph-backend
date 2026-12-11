"""Appraisals: change requests (one row per round on an assignment).

New table: appraisal_change_requests. Each round keeps the reopened question keys, the manager's message, the
due time, who asked and when, and when the employee resubmitted.

The table follows the backend-only access model: RLS on, nothing granted to PUBLIC / anon / authenticated, full
access for hph_app when that role exists.

Revision ID: f3a9c5e2b71d
Revises: 7afd58cc7a64
"""
import sqlalchemy as sa
from alembic import op

revision = "f3a9c5e2b71d"
down_revision = "7afd58cc7a64"
branch_labels = None
depends_on = None

_TABLE = "appraisal_change_requests"


def _lock_down(table):
    sequence = f"{table}_id_seq"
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
    op.execute(f"REVOKE ALL ON SEQUENCE public.{sequence} FROM PUBLIC")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON SEQUENCE public.{sequence} FROM anon; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON SEQUENCE public.{sequence} FROM authenticated; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN GRANT USAGE, SELECT ON SEQUENCE public.{sequence} TO hph_app; END IF;
    END $$""")


def upgrade():
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("question_keys", sa.JSON(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("assignment_id", "round", name="uq_appraisal_change_requests_assignment_round"),
        sa.CheckConstraint("round >= 1", name="ck_appraisal_change_requests_round"),
    )
    _lock_down(_TABLE)


def downgrade():
    op.drop_table(_TABLE)
