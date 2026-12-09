"""Beat entries for the appraisal jobs, merged into the beat schedule in ``app/celery_app.py``."""
from celery.schedules import crontab

BEAT_SCHEDULE = {
    "appraisals-send-scheduled-forms": {
        "task": "appraisals.send_scheduled_forms",
        "schedule": crontab(minute="*/5"),
    },
}
