"""Appraisals: offshore shares (one reviewer's emailed link to one assignment) and offshore answers.

New tables: appraisal_offshore_shares, appraisal_offshore_answers. A share stores only a SHA-256 hash of its
link token (unique), the sections shared, the expiry, the opened / verified / submitted / revoked times, the
one-time code state (hash, expiry, last send, wrong attempts, lock), the access secret (hash, expiry) and the
four fixed review fields. Its status is worked out from these, never stored.

Both tables follow the backend-only access model: RLS on, nothing granted to PUBLIC / anon /
authenticated, full access for hph_app when that role exists.

Revision ID: 7afd58cc7a64
Revises: c3f81a6d27e4
"""
import sqlalchemy as sa
from alembic import op

revision = "7afd58cc7a64"
down_revision = "c3f81a6d27e4"
branch_labels = None
depends_on = None

_TABLES = ("appraisal_offshore_shares", "appraisal_offshore_answers")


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
        "appraisal_offshore_shares",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("appraisal_assignments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reviewer_name", sa.String(255), nullable=False),
        sa.Column("reviewer_email", sa.String(255), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("sections", sa.JSON(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(32), nullable=True),
        sa.Column("shared_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("code_hash", sa.String(128), nullable=True),
        sa.Column("code_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("code_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("wrong_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("access_secret_hash", sa.String(128), nullable=True),
        sa.Column("access_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("strengths", sa.Text(), nullable=True),
        sa.Column("improvements", sa.Text(), nullable=True),
        sa.Column("recommendation", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("token_hash", name="uq_appraisal_offshore_shares_token_hash"),
        sa.CheckConstraint("rating IS NULL OR rating BETWEEN 1 AND 5", name="ck_appraisal_offshore_shares_rating"),
        sa.CheckConstraint("recommendation IS NULL OR recommendation IN "
                           "('ready_for_audit', 'continue_current_role', 'needs_more_support')",
                           name="ck_appraisal_offshore_shares_recommendation"),
        sa.CheckConstraint("wrong_attempts >= 0", name="ck_appraisal_offshore_shares_wrong_attempts"),
    )
    op.create_index("ix_appraisal_offshore_shares_assignment", "appraisal_offshore_shares", ["assignment_id"])
    op.create_table(
        "appraisal_offshore_answers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("share_id", sa.Integer(), sa.ForeignKey("appraisal_offshore_shares.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question_id", sa.Integer(), sa.ForeignKey("appraisal_form_questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("share_id", "question_id", name="uq_appraisal_offshore_answers_share_question"),
    )
    for table in _TABLES:
        _lock_down(table)


def downgrade():
    op.drop_table("appraisal_offshore_answers")
    op.drop_table("appraisal_offshore_shares")
