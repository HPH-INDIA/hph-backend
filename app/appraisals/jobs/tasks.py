"""Celery tasks for the appraisal jobs; each only calls its service function. Imported by celery_worker.py."""
from app.appraisals.jobs import digest, missed_deadlines, offshore_reminders, reminders, scheduled_send
from app.extensions import celery


@celery.task(name="appraisals.send_scheduled_forms")
def send_scheduled_forms_task():
    return scheduled_send.send_due_forms()


@celery.task(name="appraisals.send_deadline_reminders")
def send_deadline_reminders_task():
    return reminders.send_deadline_reminders()


@celery.task(name="appraisals.send_missed_deadline_lists")
def send_missed_deadline_lists_task():
    return missed_deadlines.send_missed_deadline_lists()


@celery.task(name="appraisals.send_submission_digests")
def send_submission_digests_task():
    return digest.send_submission_digests()


@celery.task(name="appraisals.send_offshore_reminders")
def send_offshore_reminders_task():
    return offshore_reminders.send_offshore_reminders()
