import io
import json
from urllib.error import HTTPError, URLError

import pytest

from app.mailing import sendgrid
from app.mailing.config import validate_mail_config


def _valid_config(**overrides):
    config = {
        "MAIL_SERVER": "smtp.example.com",
        "MAIL_PORT": 587,
        "MAIL_USE_TLS": True,
        "MAIL_USE_SSL": False,
        "MAIL_USERNAME": "smtp-user",
        "MAIL_PASSWORD": "smtp-password",
        "MAIL_DEFAULT_SENDER": "noreply@example.com",
        "FRONTEND_LOGIN_URL": "https://testing.example.com/login",
    }
    config.update(overrides)
    return config


def test_validate_mail_config_accepts_testing_smtp_settings():
    validate_mail_config(_valid_config())


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"MAIL_SERVER": "localhost"}, "must not point to Mailpit/localhost"),
        ({"MAIL_USE_SSL": True}, "cannot both be enabled"),
        ({"MAIL_PASSWORD": None}, "must be set together"),
        ({"MAIL_DEFAULT_SENDER": "not-an-email"}, "must be a valid email address"),
        (
            {"MAIL_DEFAULT_SENDER": "noreply@your-domain.example"},
            "must not use a reserved placeholder domain",
        ),
        ({"FRONTEND_LOGIN_URL": "http://testing.example.com/login"}, "absolute HTTPS URL"),
    ],
)
def test_validate_mail_config_rejects_unsafe_deployment_settings(overrides, expected):
    with pytest.raises(RuntimeError, match=expected):
        validate_mail_config(_valid_config(**overrides))


def test_send_email_task_sends_and_records_success(monkeypatch, app):
    from app.mailing import tasks

    sent_messages = []
    log_calls = []
    monkeypatch.setattr(tasks.mail, "send", sent_messages.append)
    monkeypatch.setattr(tasks, "_log", lambda *args: log_calls.append(args))

    with app.app_context():
        tasks.send_email_task.run(
            "person@example.com",
            "Subject",
            "<p>Body</p>",
            "Body",
            "test_template",
        )

    assert len(sent_messages) == 1
    message = sent_messages[0]
    assert message.recipients == ["person@example.com"]
    assert message.sender == app.config["MAIL_DEFAULT_SENDER"]
    assert log_calls == [
        ("person@example.com", "test_template", "sent", message.msgId, None)
    ]


# --- SendGrid backend -------------------------------------------------------

def _sendgrid_config(**overrides):
    config = _valid_config(
        EMAIL_BACKEND="sendgrid",
        MAIL_SERVER="localhost",  # SMTP settings are irrelevant for SendGrid
        MAIL_USERNAME=None,
        MAIL_PASSWORD=None,
        SENDGRID_API_KEY="SG.test-key",
        SENDGRID_API_URL="https://api.sendgrid.com/v3/mail/send",
        SENDGRID_SANDBOX_MODE=False,
        SENDGRID_TIMEOUT_SECONDS=15,
        MAIL_DEFAULT_SENDER="Vitalyse Health <noreply@example.com>",
    )
    config.update(overrides)
    return config


def test_validate_mail_config_accepts_sendgrid_without_smtp_settings():
    validate_mail_config(_sendgrid_config())


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"SENDGRID_API_KEY": ""}, "SENDGRID_API_KEY is required"),
        ({"SENDGRID_API_KEY": "not-a-key"}, "expected 'SG.' prefix"),
        ({"SENDGRID_API_URL": "http://api.sendgrid.com/v3/mail/send"}, "must be an HTTPS URL"),
        ({"EMAIL_BACKEND": "carrier-pigeon"}, "must be 'smtp' or 'sendgrid'"),
    ],
)
def test_validate_mail_config_rejects_bad_sendgrid_settings(overrides, expected):
    with pytest.raises(RuntimeError, match=expected):
        validate_mail_config(_sendgrid_config(**overrides))


class _FakeResponse:
    def __init__(self, message_id):
        self.headers = {"X-Message-Id": message_id}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_sendgrid_send_mail_posts_v3_payload(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse("sg-message-1")

    monkeypatch.setattr(sendgrid, "urlopen", fake_urlopen)

    message_id = sendgrid.send_mail(
        _sendgrid_config(SENDGRID_SANDBOX_MODE=True),
        recipient="person@example.com",
        subject="Subject",
        html_body="<p>Body</p>",
        text_body="Body",
    )

    request = captured["request"]
    payload = json.loads(request.data)
    assert message_id == "sg-message-1"
    assert request.full_url == "https://api.sendgrid.com/v3/mail/send"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer SG.test-key"
    assert captured["timeout"] == 15
    assert payload["personalizations"] == [{"to": [{"email": "person@example.com"}]}]
    assert payload["from"] == {"email": "noreply@example.com", "name": "Vitalyse Health"}
    assert [part["type"] for part in payload["content"]] == ["text/plain", "text/html"]
    assert payload["tracking_settings"]["click_tracking"]["enable"] is False
    assert payload["mail_settings"] == {"sandbox_mode": {"enable": True}}


def _http_error(code, body=b""):
    return HTTPError("https://api.sendgrid.com/v3/mail/send", code, "error", {}, io.BytesIO(body))


@pytest.mark.parametrize(
    ("error", "retryable", "expected"),
    [
        (_http_error(401), False, "HTTP 401"),
        (
            _http_error(403, json.dumps({"errors": [{"message": "sender not verified"}]}).encode()),
            False,
            "sender not verified",
        ),
        (_http_error(429), True, "rate limit"),
        (_http_error(503), True, "HTTP 503"),
        (URLError("dns failure"), True, "unreachable"),
    ],
)
def test_sendgrid_send_mail_classifies_errors(monkeypatch, error, retryable, expected):
    def fake_urlopen(request, timeout):
        raise error

    monkeypatch.setattr(sendgrid, "urlopen", fake_urlopen)

    with pytest.raises(sendgrid.SendGridError, match=expected) as excinfo:
        sendgrid.send_mail(
            _sendgrid_config(), recipient="p@example.com", subject="S", html_body="<p>B</p>", text_body="B"
        )
    assert excinfo.value.retryable is retryable
    assert "SG.test-key" not in str(excinfo.value)


def _use_sendgrid(monkeypatch, app, **overrides):
    from app.mailing import tasks

    monkeypatch.setitem(app.config, "EMAIL_BACKEND", "sendgrid")
    monkeypatch.setitem(app.config, "SENDGRID_API_KEY", "SG.test-key")
    monkeypatch.setitem(app.config, "MAIL_SUPPRESS_SEND", False)
    for key, value in overrides.items():
        monkeypatch.setitem(app.config, key, value)
    log_calls = []
    monkeypatch.setattr(tasks, "_log", lambda *args: log_calls.append(args))
    return tasks, log_calls


def test_send_email_task_uses_sendgrid_and_records_message_id(monkeypatch, app):
    tasks, log_calls = _use_sendgrid(monkeypatch, app)
    monkeypatch.setattr(tasks.sendgrid, "send_mail", lambda config, **kwargs: "sg-message-1")

    with app.app_context():
        tasks.send_email_task.run("person@example.com", "Subject", "<p>Body</p>", "Body", "test_template")

    assert log_calls == [("person@example.com", "test_template", "sent", "sg-message-1", None)]


def test_send_email_task_does_not_retry_permanent_sendgrid_errors(monkeypatch, app):
    tasks, log_calls = _use_sendgrid(monkeypatch, app)

    def fail(config, **kwargs):
        raise sendgrid.SendGridError("SendGrid send failed (HTTP 401).", retryable=False)

    monkeypatch.setattr(tasks.sendgrid, "send_mail", fail)
    monkeypatch.setattr(tasks.send_email_task, "retry", lambda **kwargs: pytest.fail("should not retry"))

    with app.app_context():
        tasks.send_email_task.run("person@example.com", "Subject", "<p>Body</p>", "Body", "test_template")

    assert log_calls == [
        ("person@example.com", "test_template", "failed", None, "SendGrid send failed (HTTP 401).")
    ]


def test_send_email_task_retries_transient_sendgrid_errors(monkeypatch, app):
    tasks, log_calls = _use_sendgrid(monkeypatch, app)
    error = sendgrid.SendGridError("SendGrid send failed (HTTP 503).", retryable=True)

    def fail(config, **kwargs):
        raise error

    class Retry(Exception):
        pass

    retried = []

    def fake_retry(exc):
        retried.append(exc)
        return Retry()

    monkeypatch.setattr(tasks.sendgrid, "send_mail", fail)
    monkeypatch.setattr(tasks.send_email_task, "retry", fake_retry)

    with app.app_context(), pytest.raises(Retry):
        tasks.send_email_task.run("person@example.com", "Subject", "<p>Body</p>", "Body", "test_template")

    assert retried == [error]
    assert log_calls[0][2] == "failed"


def test_send_email_task_honours_suppress_send_for_sendgrid(monkeypatch, app):
    tasks, log_calls = _use_sendgrid(monkeypatch, app, MAIL_SUPPRESS_SEND=True)
    monkeypatch.setattr(tasks.sendgrid, "send_mail", lambda config, **kwargs: pytest.fail("should not send"))

    with app.app_context():
        tasks.send_email_task.run("person@example.com", "Subject", "<p>Body</p>", "Body", "test_template")

    assert log_calls == [("person@example.com", "test_template", "suppressed", None, None)]


# --- Default footer ---------------------------------------------------------


def _render_all(app):
    from datetime import datetime, timezone

    from flask import render_template

    now = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
    context = {
        "first_name": "Test",
        "email": "person@example.com",
        "temp_password": "temp-value",
        "expires_at": now,
        "changed_at": now,
        "is_resend": False,
        "login_url": "https://example.com/login",
    }
    with app.test_request_context():
        return {
            name: tuple(render_template(f"mailing/{name}.{ext}", **context) for ext in ("html", "txt"))
            for name in ("temporary_password", "password_changed", "deployment_smoke_test")
        }


def test_every_email_has_the_default_footer(app):
    for name, (html, text) in _render_all(app).items():
        assert html.count("Thanks &amp; Regards,") == 1, name
        assert html.count('src="cid:hph-logo"') == 1, name
        assert "HPH Tech India" in html, name
        assert text.rstrip().endswith("HPH Tech India\nHuman Powered Health Technologies"), name
        assert "Thanks & Regards," in text, name


def test_temporary_password_email_keeps_its_content_with_the_footer(app):
    html, text = _render_all(app)["temporary_password"]
    for body in (html, text):
        assert "temp-value" in body
        assert "https://example.com/login" in body
        assert "person@example.com" in body


def test_sendgrid_embeds_the_logo_inline(monkeypatch):
    import base64

    from app.mailing.branding import inline_images_for

    captured = {}

    def fake_urlopen(request, timeout):
        captured["payload"] = json.loads(request.data)
        return _FakeResponse("sg-message-1")

    monkeypatch.setattr(sendgrid, "urlopen", fake_urlopen)
    html = '<img src="cid:hph-logo">'
    sendgrid.send_mail(
        _sendgrid_config(),
        recipient="p@example.com",
        subject="S",
        html_body=html,
        text_body="B",
        inline_images=inline_images_for(html),
    )

    (attachment,) = captured["payload"]["attachments"]
    assert attachment["content_id"] == "hph-logo"
    assert attachment["disposition"] == "inline"
    assert attachment["type"] == "image/png"
    assert base64.b64decode(attachment["content"]).startswith(b"\x89PNG")


def test_smtp_embeds_the_logo_inline_only_when_used(monkeypatch, app):
    from app.mailing import tasks

    sent = []
    monkeypatch.setattr(tasks.mail, "send", sent.append)
    monkeypatch.setattr(tasks, "_log", lambda *args: None)
    with app.app_context():
        for html in ('<img src="cid:hph-logo">', "<p>No logo</p>"):
            tasks.send_email_task.run("p@example.com", "S", html, "B", "test_template")
        assert "Content-ID: <hph-logo>" in sent[0].as_string()

    assert len(sent[0].attachments) == 1
    assert sent[1].attachments == []
