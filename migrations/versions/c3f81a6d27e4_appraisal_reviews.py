"""Appraisals: reviews (one lead and one manager review per assignment) and the manager's feedback points.

New tables: appraisal_reviews, appraisal_feedback_points. A review keeps ratings by rating item key and
comments by question key as JSON; feedback points are rows (strength, improvement or action, with an
action's due date) kept in order.

Both tables follow the backend-only access model: RLS on, nothing granted to PUBLIC / anon /
authenticated, full access for hph_app when that role exists.

Revision ID: c3f81a6d27e4
Revises: e2c7a4f19b36
"""
import sqlalchemy as sa
from alembic import op

revision = "c3f81a6d27e4"
down_revision = "e2c7a4f19b36"
branch_labels = None
depends_on = None

_TABLES = ("appraisal_reviews", "appraisal_feedback_points")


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
        "appraisal_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("reviewer_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("ratings", sa.JSON(), nullable=False),
        sa.Column("comments", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("overall_rating", sa.Integer(), nullable=True),
        sa.Column("overall_reason", sa.Text(), nullable=True),
        sa.Column("suggested_score", sa.Numeric(6, 4), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("assignment_id", "kind", name="uq_appraisal_reviews_assignment_kind"),
        sa.CheckConstraint("kind IN ('lead', 'manager')", name="ck_appraisal_reviews_kind"),
        sa.CheckConstraint("overall_rating IS NULL OR overall_rating BETWEEN 1 AND 5", name="ck_appraisal_reviews_overall_rating"),
    )
    op.create_table(
        "appraisal_feedback_points",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('strength', 'improvement', 'action')", name="ck_appraisal_feedback_points_kind"),
    )
    op.create_index("ix_appraisal_feedback_points_assignment", "appraisal_feedback_points", ["assignment_id", "kind", "position"])
    for table in _TABLES:
        _lock_down(table)


def downgrade():
    op.drop_table("appraisal_feedback_points")
    op.drop_table("appraisal_reviews")
