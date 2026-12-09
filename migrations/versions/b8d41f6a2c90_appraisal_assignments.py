"""Appraisals: assignments, one employee's copy of a sent form.

New table: appraisal_assignments, with every column the spec's data model names
for it (status, deadline, answer version, change round, submission times, lead
at submission, lead skip, finalise and acknowledge, added-individually flag,
role at send time), so later work only writes to it.

The table follows the backend-only access model: RLS on, nothing granted to
PUBLIC / anon / authenticated, full access for hph_app when that role exists.

Revision ID: b8d41f6a2c90
Revises: d5f2a8c63e17
"""
import sqlalchemy as sa
from alembic import op

revision = "b8d41f6a2c90"
down_revision = "d5f2a8c63e17"
branch_labels = None
depends_on = None

_TABLE = "appraisal_assignments"
_SEQUENCE = f"{_TABLE}_id_seq"
_STATUSES = ("'not_started', 'in_progress', 'submitted', 'with_lead', 'lead_reviewed', 'changes_requested', "
             "'resubmitted', 'finalised', 'acknowledged'")


def _user_fk(name):
    return sa.Column(name, sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


def upgrade():
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("form_id", sa.Integer(), sa.ForeignKey("appraisal_forms.id"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("role_id", sa.Integer(), sa.ForeignKey("roles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("role_title", sa.String(128), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="not_started"),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answer_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("change_round", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latest_submitted_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("lead_id"),
        sa.Column("lead_skipped_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("lead_skipped_by_id"),
        sa.Column("lead_skip_reason", sa.Text(), nullable=True),
        sa.Column("finalised_at", sa.DateTime(timezone=True), nullable=True),
        _user_fk("finalised_by_id"),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledgement_comment", sa.Text(), nullable=True),
        sa.Column("added_individually", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("form_id", "employee_id", name="uq_appraisal_assignments_form_employee"),
        sa.CheckConstraint(f"status IN ({_STATUSES})", name="ck_appraisal_assignments_status"),
        sa.CheckConstraint("answer_version >= 1", name="ck_appraisal_assignments_answer_version"),
        sa.CheckConstraint("change_round >= 0", name="ck_appraisal_assignments_change_round"),
    )
    op.create_index("ix_appraisal_assignments_employee", _TABLE, ["employee_id", "status"])
    op.create_index("ix_appraisal_assignments_form_status", _TABLE, ["form_id", "status"])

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
