from flask import current_app
from flask_mail import Message

from app.extensions import celery, db, mail
from app.mailing import sendgrid
from app.mailing.branding import inline_images_for
from app.mailing.models import EmailLog


def _log(recipient, template_name, status, provider_message_id, error_message):
    db.session.add(
        EmailLog(
            recipient=recipient,
            template_name=template_name,
            status=status,
            provider_message_id=provider_message_id,
            error_message=error_message,
        )
    )
    db.session.commit()


def _send_smtp(config, recipient, subject, html_body, text_body):
    message = Message(
        subject=subject,
        recipients=[recipient],
        body=text_body,
        html=html_body,
        sender=config["MAIL_DEFAULT_SENDER"],
    )
    for image in inline_images_for(html_body):
        message.attach(
            image.filename,
            image.content_type,
            image.data,
            disposition="inline",
            headers={"Content-ID": f"<{image.content_id}>"},
        )
    # Our own Message-ID; there is no provider id when sending over raw SMTP.
    try:
        mail.send(message)
    except Exception as exc:
        exc.provider_message_id = message.msgId
        raise
    return message.msgId


@celery.task(bind=True, name="mailing.send_email", max_retries=3, default_retry_delay=30)
def send_email_task(self, recipient, subject, html_body, text_body, template_name):
    """Performs the actual send (SMTP or SendGrid, per EMAIL_BACKEND), with
    retry/backoff on transient failures (§5) — the thing the request itself
    must never wait on. EmailLog records the outcome either way; never the
    message content itself (e.g. a temp password), only metadata about the
    attempt.
    """
    config = current_app.config
    backend = config["EMAIL_BACKEND"]

    if backend == "sendgrid":
        if config["MAIL_SUPPRESS_SEND"]:
            _log(recipient, template_name, "suppressed", None, None)
            return
        try:
            message_id = sendgrid.send_mail(
                config,
                recipient=recipient,
                subject=subject,
                html_body=html_body,
                text_body=text_body,
                inline_images=inline_images_for(html_body),
            )
        except sendgrid.SendGridError as exc:
            _log(recipient, template_name, "failed", None, str(exc))
            if not exc.retryable:
                # A bad key or unverified sender won't fix itself; don't burn retries.
                current_app.logger.error("Email %s not sent: %s", template_name, exc)
                return
            raise self.retry(exc=exc)
    elif backend == "smtp":
        try:
            message_id = _send_smtp(config, recipient, subject, html_body, text_body)
        except Exception as exc:
            _log(recipient, template_name, "failed", getattr(exc, "provider_message_id", None), str(exc))
            raise self.retry(exc=exc)
    else:
        _log(recipient, template_name, "failed", None, f"Unknown EMAIL_BACKEND {backend!r}")
        return

    _log(recipient, template_name, "sent", message_id, None)
