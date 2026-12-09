"""``flask appraisals <job>``: the appraisal jobs as commands, for a system timer when no beat runs."""
import click
from flask.cli import AppGroup

from app.appraisals.jobs import scheduled_send

appraisals_cli = AppGroup("appraisals", help="Appraisal jobs.")


@appraisals_cli.command("send-scheduled")
def send_scheduled_command():
    """Send every scheduled appraisal form whose send time has come. Safe to run at any interval."""
    click.echo(scheduled_send.describe(scheduled_send.send_due_forms()))
