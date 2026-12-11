"""The appraisal events recorder.

Every audited action (create, send, view, comment, change request, review,
finalise, export, grant change, offshore open and submit, ...) is written
through ``services.record`` so actor, time and IP address are always captured
the same way. The events table is append-only: rows are never updated or
deleted (the model refuses it, and the migration gives the application role
insert and select only).
"""
