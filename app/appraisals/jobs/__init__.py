"""Appraisals: scheduled work (scheduled sends, deadline reminders, missed-deadline lists, the 09:00 digest and the
offshore link reminder). How to run them in production: ``docs/appraisal-scheduled-jobs.md``.

Nothing in the repo starts a Celery worker or beat in production, so every job is written once and
exposed two ways, and production picks one (a beat, or a system timer calling the command):

- one plain service function per job in its own module here (``scheduled_send.send_due_forms``). It takes
  ``now`` (default: ``forms.services.india_now()``, which tests patch), does the work, commits, and returns
  a short summary. It must be safe to run twice or at the same time: lock the row and re-check its state
  before acting, so a second run finds nothing to do.
- a Celery task in ``tasks.py`` that only calls it, named ``appraisals.<job>``, with its beat entry in
  ``schedule.BEAT_SCHEDULE`` (merged into the beat schedule in ``app/celery_app.py``).
- a command in ``commands.py`` under ``flask appraisals <job>`` that only calls it and echoes the summary.
"""
