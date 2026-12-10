"""Beat entries for the appraisal jobs, merged into the beat schedule in ``app/celery_app.py``.

The beat runs in Celery's default time zone, UTC: 03:30 UTC is 09:00 India time (India has no daylight saving).
"""
from celery.schedules import crontab

NINE_IN_INDIA = crontab(hour=3, minute=30)

BEAT_SCHEDULE = {
    "appraisals-send-scheduled-forms": {
        "task": "appraisals.send_scheduled_forms",
        "schedule": crontab(minute="*/5"),
    },
    "appraisals-send-deadline-reminders": {
        "task": "appraisals.send_deadline_reminders",
        "schedule": NINE_IN_INDIA,
    },
    "appraisals-send-missed-deadline-lists": {
        "task": "appraisals.send_missed_deadline_lists",
        "schedule": NINE_IN_INDIA,
    },
    "appraisals-send-submission-digests": {
        "task": "appraisals.send_submission_digests",
        "schedule": NINE_IN_INDIA,
    },
    "appraisals-send-offshore-reminders": {
        "task": "appraisals.send_offshore_reminders",
        "schedule": NINE_IN_INDIA,
    },
}
