"""The scheduled send: every scheduled form whose send time has come goes out to its saved people."""
from app.appraisals.assignments import services as assignment_services
from app.appraisals.forms import services as form_services


def send_due_forms(now=None):
    """Send each due scheduled form through the same send as Send now. Returns {"sent": n, "failed": n}.
    Each form is locked and re-checked before it is sent, so running this twice never sends a form twice."""
    now = now or form_services.india_now()
    summary = {"sent": 0, "failed": 0}
    for form_id in assignment_services.due_scheduled_form_ids(now):
        outcome = assignment_services.send_scheduled_form(form_id, now)
        if outcome:
            summary[outcome] += 1
    return summary


def describe(summary):
    if not summary["sent"] and not summary["failed"]:
        return "No scheduled forms are due."
    lines = []
    for key, verb in (("sent", "Sent"), ("failed", "Could not send")):
        if summary[key]:
            lines.append(f"{verb} {summary[key]} scheduled form{'' if summary[key] == 1 else 's'}.")
    return " ".join(lines)
