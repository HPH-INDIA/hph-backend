"""Quality measures abstraction.

One SharePoint workbook (the master sheet) is linked at a time. Its rows are
copied here so abstractors work in the app; only patients whose needed measure
groups are all marked done are written back to the sheet.

Linking a different sheet sets the current one aside (is_active = false) with
its patients and entries, so linking it again resumes where it stopped. Only
the active sheet's patients are ever shown. Everything hangs off
abstraction_sheets with ON DELETE CASCADE, so disconnecting a sheet, removing
an earlier one, or its retention running out leaves none of its rows behind.
"""
from sqlalchemy.dialects.postgresql import JSONB

from app.extensions import db


class AbstractionSheet(db.Model):
    __tablename__ = "abstraction_sheets"
    __table_args__ = (
        # Only one sheet can be linked at a time; earlier ones are kept set aside.
        db.Index("uq_abstraction_sheets_active", "is_active", unique=True, postgresql_where=db.text("is_active")),
        db.UniqueConstraint("drive_id", "item_id", name="uq_abstraction_sheets_file"),
    )

    id = db.Column(db.Integer, primary_key=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    set_aside_at = db.Column(db.DateTime(timezone=True), nullable=True)
    link = db.Column(db.Text, nullable=False)
    drive_id = db.Column(db.String(255), nullable=False)
    item_id = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    web_url = db.Column(db.Text, nullable=True)
    worksheet_name = db.Column(db.String(255), nullable=True)
    etag = db.Column(db.String(255), nullable=True)
    last_read_at = db.Column(db.DateTime(timezone=True), nullable=True)
    last_synced_at = db.Column(db.DateTime(timezone=True), nullable=True)
    connected_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)

    connected_by = db.relationship("User", foreign_keys=[connected_by_id])


class AbstractionAbstractor(db.Model):
    """A name from the sheet's Assigned Abstractor column and the login it belongs to."""

    __tablename__ = "abstraction_abstractors"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    name_key = db.Column(db.String(255), nullable=False, unique=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)

    user = db.relationship("User", foreign_keys=[user_id])


class AbstractionPatient(db.Model):
    __tablename__ = "abstraction_patients"
    __table_args__ = (
        db.UniqueConstraint("sheet_id", "row_key", name="uq_abstraction_patients_sheet_row_key"),
        db.Index("ix_abstraction_patients_abstractor", "sheet_id", "abstractor_id"),
        db.Index("ix_abstraction_patients_practice", "sheet_id", "practice_name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    sheet_id = db.Column(db.Integer, db.ForeignKey("abstraction_sheets.id", ondelete="CASCADE"), nullable=False)
    # Keyed hash of MBI + name; identifies the row without storing them in the clear.
    row_key = db.Column(db.String(64), nullable=False)
    row_number = db.Column(db.Integer, nullable=False)
    practice_name = db.Column(db.String(255), nullable=False, default="", server_default="")
    abstractor_id = db.Column(
        db.Integer, db.ForeignKey("abstraction_abstractors.id", ondelete="SET NULL"), nullable=True)
    # MBI, name, sex and birth date, AES-GCM encrypted with the master key.
    identity_enc = db.Column(db.LargeBinary, nullable=False)
    # Every other template column, header -> text.
    values = db.Column(JSONB, nullable=False, default=dict)
    # measure group id -> true once the abstractor marks it done.
    done = db.Column(JSONB, nullable=False, default=dict)
    needed_count = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    done_count = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    is_complete = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # Changed in the app since the last write to the sheet.
    edited = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    completed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    synced_at = db.Column(db.DateTime(timezone=True), nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)
    updated_at = db.Column(
        db.DateTime(timezone=True), server_default=db.func.now(), onupdate=db.func.now(), nullable=False)

    sheet = db.relationship("AbstractionSheet")
    abstractor = db.relationship("AbstractionAbstractor")


class AbstractionSyncLog(db.Model):
    """Audit trail of every link, read and write against the sheet."""

    __tablename__ = "abstraction_sync_logs"

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(16), nullable=False)  # connect / resume / set_aside / refresh / sync / disconnect / remove
    sheet_name = db.Column(db.String(255), nullable=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    added = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    removed = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    written = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    message = db.Column(db.String(1000), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False)

    actor = db.relationship("User", foreign_keys=[actor_id])
