# Appraisal scheduled jobs

Some appraisal work happens without anyone pressing a button: scheduled sends, deadline reminders, the list of people who missed a deadline, the morning digest of new submissions, and the offshore link reminder. Days are India calendar days (Asia/Kolkata), as everywhere else in appraisals. Deadline locks and link expiry do not depend on any job; they are checked on every request.

Each job is one service function in `app/appraisals/jobs/`, exposed two ways: as a Celery task on the beat schedule (`app/appraisals/jobs/schedule.py`, merged in `app/celery_app.py`) and as a `flask appraisals` command. Every job records what it has done in the database, so running it again, more often than needed, or twice at the same time never sends anything twice.

## What each job does

| Command | Celery task | What it sends |
| --- | --- | --- |
| `flask appraisals send-scheduled` | `appraisals.send_scheduled_forms` | Scheduled forms whose send time has come. |
| `flask appraisals remind-deadlines` | `appraisals.send_deadline_reminders` | An email and a notice to each assignee who has not submitted (or has changes requested), on the form's reminder days: 3 days before, 1 day before and on the last day of their own deadline. |
| `flask appraisals list-missed-deadlines` | `appraisals.send_missed_deadline_lists` | The day after a deadline, one email to each of the project's managers listing who did not submit. |
| `flask appraisals send-digest` | `appraisals.send_submission_digests` | One email to each lead and manager listing the people and forms submitted before 09:00 today that they have not had a summary of. |
| `flask appraisals remind-offshore` | `appraisals.send_offshore_reminders` | A reminder to each offshore reviewer who has not submitted, 2 days before their link expires. |

"Never twice" is kept in the database: a deadline reminder by its `reminder_sent` event (with the day it is for), a missed-deadline list by a `missed_deadline_listed` event per manager and day, the digest by the notices' `emailed_at`, and the offshore reminder by an `offshore_reminder_sent` event. A send that fails for one person is logged and left for the next run; it never stops the job for the others.

## Running them in production

Nothing in this repository starts a Celery worker or beat in production. Until one of these is set up, none of the jobs above runs:

- **A Celery worker and beat**, with `celery_worker.py`. The beat already has every entry: `send-scheduled` every 5 minutes, the other four daily at 03:30 UTC (09:00 India time; the beat runs in UTC).
- **Or a system timer** (cron or a systemd timer) calling the commands from the backend's environment:

| Command | How often |
| --- | --- |
| `flask appraisals send-scheduled` | Every 5 minutes |
| `flask appraisals remind-deadlines` | Once a day at 09:00 India time |
| `flask appraisals list-missed-deadlines` | Once a day at 09:00 India time |
| `flask appraisals send-digest` | Once a day at 09:00 India time (not before: it only collects submissions made before the latest 09:00) |
| `flask appraisals remind-offshore` | Once a day at 09:00 India time |

Use one or the other, not both (both together is still safe, only wasteful). Running a daily job again later the same day, for example after a failure, sends only what the earlier run could not. If a day is missed altogether, that day's deadline reminders, missed-deadline lists and offshore reminders are skipped; the digest picks up the waiting submissions on its next run.
