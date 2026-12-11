"""Appraisals: seed the `appraisals` feature ("Project appraisal").

Read and write for the super admin, admin, manager, lead and employee role
types; nothing for client. The feature only decides whether the Appraisals
section appears in the sidebar. What each person may do on a project is
decided by the appraisals module's own access layer.

Revision ID: a7c3e91f5d20
Revises: b4e7c2a91d05
"""
import sqlalchemy as sa
from alembic import op

revision = "a7c3e91f5d20"
down_revision = "b4e7c2a91d05"
branch_labels = None
depends_on = None

_ROLE_TYPES = ["super_admin", "admin", "manager", "lead", "employee"]


def upgrade():
    connection = op.get_bind()
    feature_id = connection.execute(sa.text(
        "INSERT INTO features (codename, title, description, active) VALUES (:code, :title, :description, true) "
        "ON CONFLICT (codename) DO UPDATE SET title = EXCLUDED.title RETURNING id"),
        dict(code="appraisals", title="Project appraisal",
             description="Appraisal forms, responses, reviews and results for each project.")).scalar_one()
    connection.execute(sa.text(
        "INSERT INTO role_features (role_id, feature_id, can_read, can_write) "
        "SELECT r.id, :feature_id, true, true FROM roles r "
        "JOIN role_types rt ON rt.id = r.role_type_id WHERE rt.code = ANY(:role_types) "
        "ON CONFLICT (role_id, feature_id) DO NOTHING"),
        dict(feature_id=feature_id, role_types=_ROLE_TYPES))


def downgrade():
    connection = op.get_bind()
    connection.execute(sa.text(
        "DELETE FROM role_features WHERE feature_id IN (SELECT id FROM features WHERE codename = 'appraisals')"))
    connection.execute(sa.text("DELETE FROM features WHERE codename = 'appraisals'"))
