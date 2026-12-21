"""Add quality measures abstraction.

New tables: abstraction_sheets (the linked SharePoint master sheet, plus earlier ones set aside),
abstraction_abstractors (sheet name -> login), abstraction_patients (one row
per sheet row; identity encrypted) and abstraction_sync_logs. Seeds the
`quality_abstraction` feature for manager / admin / super_admin roles and a
"Quality Abstractor" role (employee type) that has only this feature.

Every new table follows the backend-only access model: RLS on, nothing
granted to PUBLIC / anon / authenticated, full access for hph_app when that
role exists (same as practices and IT tickets).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d5a8c3e1f704"
down_revision = "b4e7c2a91d05"
branch_labels = None
depends_on = None

_TABLES = ("abstraction_sheets", "abstraction_abstractors", "abstraction_patients", "abstraction_sync_logs")
_FEATURE = "quality_abstraction"
_ROLE_TITLE = "Quality Abstractor"
_OVERSIGHT = ["manager", "admin", "super_admin"]


def _timestamp(name):
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade():
    op.create_table(
        "abstraction_sheets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("set_aside_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("link", sa.Text(), nullable=False),
        sa.Column("drive_id", sa.String(255), nullable=False),
        sa.Column("item_id", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("web_url", sa.Text(), nullable=True),
        sa.Column("worksheet_name", sa.String(255), nullable=True),
        sa.Column("etag", sa.String(255), nullable=True),
        sa.Column("last_read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connected_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        _timestamp("created_at"),
        sa.UniqueConstraint("drive_id", "item_id", name="uq_abstraction_sheets_file"),
    )
    # One linked sheet at a time; earlier sheets stay, set aside, until removed.
    op.create_index("uq_abstraction_sheets_active", "abstraction_sheets", ["is_active"], unique=True,
                    postgresql_where=sa.text("is_active"))
    op.create_table(
        "abstraction_abstractors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("name_key", sa.String(255), nullable=False, unique=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        _timestamp("created_at"),
    )
    op.create_index("ix_abstraction_abstractors_user_id", "abstraction_abstractors", ["user_id"])
    op.create_table(
        "abstraction_patients",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sheet_id", sa.Integer(), sa.ForeignKey("abstraction_sheets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("row_key", sa.String(64), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("practice_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("abstractor_id", sa.Integer(),
                  sa.ForeignKey("abstraction_abstractors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("identity_enc", sa.LargeBinary(), nullable=False),
        sa.Column("values", postgresql.JSONB(), nullable=False),
        sa.Column("done", postgresql.JSONB(), nullable=False),
        sa.Column("needed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("done_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("edited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.UniqueConstraint("sheet_id", "row_key", name="uq_abstraction_patients_sheet_row_key"),
    )
    op.create_index("ix_abstraction_patients_abstractor", "abstraction_patients", ["sheet_id", "abstractor_id"])
    op.create_index("ix_abstraction_patients_practice", "abstraction_patients", ["sheet_id", "practice_name"])
    op.create_table(
        "abstraction_sync_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("sheet_name", sa.String(255), nullable=True),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("added", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("removed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("written", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message", sa.String(1000), nullable=True),
        _timestamp("created_at"),
    )

    connection = op.get_bind()
    feature_id = connection.execute(sa.text(
        "INSERT INTO features (codename, title, description, active) VALUES (:code, :title, :description, true) "
        "ON CONFLICT (codename) DO UPDATE SET title = EXCLUDED.title RETURNING id"),
        dict(code=_FEATURE, title="Quality abstraction",
             description="Abstract quality measures for assigned patients from the SharePoint master sheet. "
                         "Managers and admins see every abstractor; admins link the sheet.")).scalar_one()
    role_id = connection.execute(sa.text(
        "SELECT r.id FROM roles r WHERE r.title = :title"), dict(title=_ROLE_TITLE)).scalar()
    if role_id is None:
        connection.execute(sa.text(
            "INSERT INTO roles (role_type_id, title, is_active) "
            "SELECT id, :title, true FROM role_types WHERE code = 'employee'"), dict(title=_ROLE_TITLE))
    connection.execute(sa.text(
        "INSERT INTO role_features (role_id, feature_id, can_read, can_write) "
        "SELECT r.id, :feature_id, true, true FROM roles r JOIN role_types rt ON rt.id = r.role_type_id "
        "WHERE rt.code = ANY(:oversight) OR r.title = :title ON CONFLICT (role_id, feature_id) DO NOTHING"),
        dict(feature_id=feature_id, oversight=_OVERSIGHT, title=_ROLE_TITLE))

    for table in _TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC")
        op.execute(f"REVOKE ALL ON SEQUENCE public.{table}_id_seq FROM PUBLIC")
        op.execute(f"""DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON TABLE public.{table} FROM anon;
                REVOKE ALL ON SEQUENCE public.{table}_id_seq FROM anon;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON TABLE public.{table} FROM authenticated;
                REVOKE ALL ON SEQUENCE public.{table}_id_seq FROM authenticated;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hph_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO hph_app;
                GRANT USAGE, SELECT ON SEQUENCE public.{table}_id_seq TO hph_app;
                CREATE POLICY {table}_backend ON public.{table} TO hph_app USING (true) WITH CHECK (true);
            END IF;
        END $$""")


def downgrade():
    connection = op.get_bind()
    connection.execute(sa.text(
        "DELETE FROM role_features WHERE feature_id IN (SELECT id FROM features WHERE codename = :code)"),
        dict(code=_FEATURE))
    connection.execute(sa.text("DELETE FROM features WHERE codename = :code"), dict(code=_FEATURE))
    # The role is kept if anyone is still assigned to it (RESTRICT would refuse the delete).
    connection.execute(sa.text(
        "DELETE FROM roles r WHERE r.title = :title AND NOT EXISTS (SELECT 1 FROM users u WHERE u.role_id = r.id) "
        "AND NOT EXISTS (SELECT 1 FROM role_features rf WHERE rf.role_id = r.id)"), dict(title=_ROLE_TITLE))
    op.drop_table("abstraction_sync_logs")
    op.drop_table("abstraction_patients")
    op.drop_table("abstraction_abstractors")
    op.drop_table("abstraction_sheets")
