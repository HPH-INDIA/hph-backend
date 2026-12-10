"""``flask appraisals <job>``: the appraisal jobs as commands, for a system timer when no beat runs."""
import click
from flask.cli import AppGroup

from app.appraisals.jobs import digest, missed_deadlines, offshore_reminders, reminders, scheduled_send

appraisals_cli = AppGroup("appraisals", help="Appraisal jobs.")


@appraisals_cli.command("send-scheduled")
def send_scheduled_command():
    """Send every scheduled appraisal form whose send time has come. Safe to run at any interval."""
    click.echo(scheduled_send.describe(scheduled_send.send_due_forms()))


@appraisals_cli.command("remind-deadlines")
def remind_deadlines_command():
    """Remind assignees on their form's reminder days (3, 1 and 0 days before by default). Once a day is enough;
    running it more often never reminds anyone twice for the same day."""
    click.echo(reminders.describe(reminders.send_deadline_reminders()))


@appraisals_cli.command("list-missed-deadlines")
def list_missed_deadlines_command():
    """Email each project's managers who did not submit by a deadline that passed yesterday. Once a day is enough;
    running it more often never sends a list twice."""
    click.echo(missed_deadlines.describe(missed_deadlines.send_missed_deadline_lists()))


@appraisals_cli.command("send-digest")
def send_digest_command():
    """Email each lead and manager the submissions made before 09:00 India time today that they have not had a
    summary of. Run it at 09:00 India time; running it again later the same day sends nothing new."""
    click.echo(digest.describe(digest.send_submission_digests()))


@appraisals_cli.command("remind-offshore")
def remind_offshore_command():
    """Remind offshore reviewers whose link expires in 2 days (India calendar days). Once a day is enough; running
    it more often never reminds a reviewer twice."""
    click.echo(offshore_reminders.describe(offshore_reminders.send_offshore_reminders()))
