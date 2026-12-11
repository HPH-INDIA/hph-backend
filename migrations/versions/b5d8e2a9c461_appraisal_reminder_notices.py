"""Appraisals: a deadline reminder is also an in-portal notice.

Widens the kind check on appraisal_notifications with 'reminder_sent'. No new table.

Revision ID: b5d8e2a9c461
Revises: 9c4e1b7a3d52
"""
from alembic import op

revision = "b5d8e2a9c461"
down_revision = "9c4e1b7a3d52"
branch_labels = None
depends_on = None

_TABLE = "appraisal_notifications"
_CHECK = "ck_appraisal_notifications_kind"
_KINDS = ("form_sent", "changes_requested", "appraisal_finalised", "answers_submitted", "answers_resubmitted",
          "lead_review_sent", "admin_comment_added", "offshore_review_submitted")


def _kind_check(kinds):
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, f"kind IN ({', '.join(repr(kind) for kind in kinds)})")


def upgrade():
    _kind_check(_KINDS + ("reminder_sent",))


def downgrade():
    op.execute(f"DELETE FROM public.{_TABLE} WHERE kind = 'reminder_sent'")
    _kind_check(_KINDS)
