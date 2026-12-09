"""The appraisal events recorder lives here.

Every audited action (create, send, view, comment, change request, review,
finalise, export, grant change, offshore open and submit, ...) is written
through one recorder in this package, so actor, time and IP address are always
captured the same way and the events table stays append-only. It arrives with
the first audited action; until then nothing records events.
"""
