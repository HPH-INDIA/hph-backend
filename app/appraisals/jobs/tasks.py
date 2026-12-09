"""Celery tasks for the appraisal jobs; each only calls its service function. Imported by celery_worker.py."""
from app.appraisals.jobs import scheduled_send
from app.extensions import celery


@celery.task(name="appraisals.send_scheduled_forms")
def send_scheduled_forms_task():
    return scheduled_send.send_due_forms()
