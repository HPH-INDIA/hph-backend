"""Appraisals: an employee's acknowledgement is an in-portal notice for the project's managers.

Widens the kind check on appraisal_notifications with 'appraisal_acknowledged'. No new table.

Revision ID: c3e7a1d94f26
Revises: b5d8e2a9c461
"""
from alembic import op

revision = "c3e7a1d94f26"
down_revision = "b5d8e2a9c461"
branch_labels = None
depends_on = None

_TABLE = "appraisal_notifications"
_CHECK = "ck_appraisal_notifications_kind"
_KINDS = ("form_sent", "changes_requested", "appraisal_finalised", "answers_submitted", "answers_resubmitted",
          "lead_review_sent", "admin_comment_added", "offshore_review_submitted", "reminder_sent")


def _kind_check(kinds):
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, f"kind IN ({', '.join(repr(kind) for kind in kinds)})")


def upgrade():
    _kind_check(_KINDS + ("appraisal_acknowledged",))


def downgrade():
    op.execute(f"DELETE FROM public.{_TABLE} WHERE kind = 'appraisal_acknowledged'")
    _kind_check(_KINDS)
