"""Appraisals: per-project admin grants and the append-only events table.

New tables: appraisal_project_grants (one Read, Write or Create level per admin
per project) and appraisal_events (the audit trail every appraisal action
writes to).

Both follow the backend-only access model: RLS on, nothing granted to PUBLIC /
anon / authenticated. When hph_app exists it gets full access to the grants
table but only SELECT and INSERT on the events table, so logged events cannot
be edited or removed by the application.

Revision ID: d5e8b2f4c613
Revises: a7c3e91f5d20
"""
import sqlalchemy as sa
from alembic import op

revision = "d5e8b2f4c613"
down_revision = "a7c3e91f5d20"
branch_labels = None
depends_on = None

_TABLES = ("appraisal_project_grants", "appraisal_events")
_SEQUENCES = ("appraisal_project_grants_id_seq", "appraisal_events_id_seq")


def _timestamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _revoke_public(table):
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
    op.execute(f"""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN REVOKE ALL ON TABLE public.{table} FROM anon; END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN REVOKE ALL ON TABLE public.{table} FROM authenticated; END IF;
    END $$""")


def upgrade():
    op.create_table(
        "appraisal_project_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(),
                  sa.ForeignKey("projects.id", ondelete="CASCADE", name="fk_appraisal_project_grants_project_id"),
                  nullable=False),
        sa.Column("admin_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_appraisal_project_grants_admin_id"),
                  nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("granted_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_appraisal_project_grants_granted_by_id"),
                  nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("project_id", "admin_id", name="uq_appraisal_project_grants_project_admin"),
        sa.CheckConstraint("level IN ('read', 'write', 'create')", name="ck_appraisal_project_grants_level"),
    )
    op.create_index("ix_appraisal_project_grants_admin_id", "appraisal_project_grants", ["admin_id"])

    op.create_table(
        "appraisal_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("form_id", sa.Integer(), nullable=True),
        sa.Column("assignment_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id", name="fk_appraisal_events_actor_id"),
                  nullable=True),
        sa.Column("actor_email", sa.String(255), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("ip_address", sa.String(45), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("actor_kind IN ('user', 'offshore', 'system')", name="ck_appraisal_events_actor_kind"),
    )
    op.create_index("ix_appraisal_events_project_id", "appraisal_events", ["project_id", "created_at"])
    op.create_index("ix_appraisal_events_form_id", "appraisal_events", ["form_id", "created_at"])
    op.create_index("ix_appraisal_events_assignment_id", "appraisal_events", ["assignment_id", "created_at"])

    for table in _TABLES:
        _revoke_public(table)
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN
            GRANT SELECT, INSERT, UPDATE, DELETE ON public.appraisal_project_grants TO hph_app;
            CREATE POLICY appraisal_project_grants_backend ON public.appraisal_project_grants
                TO hph_app USING (true) WITH CHECK (true);
            GRANT SELECT, INSERT ON public.appraisal_events TO hph_app;
            CREATE POLICY appraisal_events_backend_read ON public.appraisal_events
                FOR SELECT TO hph_app USING (true);
            CREATE POLICY appraisal_events_backend_insert ON public.appraisal_events
                FOR INSERT TO hph_app WITH CHECK (true);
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
