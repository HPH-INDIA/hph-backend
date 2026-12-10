"""Appraisals: in-portal notices (who is told what about an appraisal, and when they read it).

New table: appraisal_notifications. Follows the backend-only access model: RLS on, nothing granted to
PUBLIC / anon / authenticated, full access for hph_app when that role exists.

Revision ID: 9c4e1b7a3d52
Revises: f7a2d9c4e815
"""
import sqlalchemy as sa
from alembic import op

revision = "9c4e1b7a3d52"
down_revision = "f7a2d9c4e815"
branch_labels = None
depends_on = None

_TABLE = "appraisal_notifications"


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
        sa.Column("recipient_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("link", sa.String(255), nullable=False),
        sa.Column("form_id", sa.Integer(), sa.ForeignKey("appraisal_forms.id", ondelete="CASCADE"), nullable=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("emailed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('form_sent', 'changes_requested', 'appraisal_finalised', 'answers_submitted', "
                           "'answers_resubmitted', 'lead_review_sent', 'admin_comment_added', "
                           "'offshore_review_submitted')", name="ck_appraisal_notifications_kind"),
    )
    op.create_index("ix_appraisal_notifications_recipient", _TABLE, ["recipient_id", "read_at", "created_at"])
    op.create_index("ix_appraisal_notifications_digest", _TABLE, ["kind", "emailed_at"])
    _lock_down(_TABLE)


def downgrade():
    op.drop_table(_TABLE)
