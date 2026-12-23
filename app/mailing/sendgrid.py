"""Minimal SendGrid v3 Web API client (HTTPS, no SDK); never exposes the API key."""
import base64
import json
from email.utils import parseaddr
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SendGridError(RuntimeError):
    """A failed send. `retryable` is False for errors a retry cannot fix
    (bad key, unverified sender, malformed request)."""

    def __init__(self, message, *, retryable):
        super().__init__(message)
        self.retryable = retryable


_HINTS = {
    400: "SendGrid rejected the request; check DEFAULT_FROM_EMAIL and the recipient address.",
    401: "Check SENDGRID_API_KEY.",
    403: "Check that SENDGRID_API_KEY has Mail Send permission and DEFAULT_FROM_EMAIL is a verified sender or domain.",
    413: "The message exceeds SendGrid's size limit.",
    429: "SendGrid rate limit reached.",
}


def _sender(default_sender):
    """Flask-Mail accepts "Name <addr>" or an (name, addr) tuple; SendGrid wants a dict."""
    if isinstance(default_sender, (tuple, list)):
        name, address = default_sender
    else:
        name, address = parseaddr(default_sender or "")
    return {"email": address, **({"name": name} if name else {})}


def _error_detail(exc):
    """SendGrid's error `message` fields describe the request, not the key; keep them short."""
    try:
        body = json.loads(exc.read(10_000))
        messages = [e.get("message") for e in body.get("errors", []) if e.get("message")]
    except (ValueError, OSError, AttributeError):
        messages = []
    return "; ".join(messages)[:500]


def send_mail(config, *, recipient, subject, html_body, text_body, inline_images=()):
    """Send one message and return SendGrid's X-Message-Id (or None)."""
    api_key = config["SENDGRID_API_KEY"]
    if not api_key:
        raise SendGridError("SENDGRID_API_KEY is not configured.", retryable=False)

    payload = {
        "personalizations": [{"to": [{"email": recipient}]}],
        "from": _sender(config["MAIL_DEFAULT_SENDER"]),
        "subject": subject,
        # SendGrid requires text/plain before text/html.
        "content": [
            *([{"type": "text/plain", "value": text_body}] if text_body else []),
            *([{"type": "text/html", "value": html_body}] if html_body else []),
        ],
        # Transactional mail carries login links and temporary passwords;
        # don't let click tracking rewrite them.
        "tracking_settings": {"click_tracking": {"enable": False, "enable_text": False}},
    }
    if inline_images:
        payload["attachments"] = [
            {
                "content": base64.b64encode(image.data).decode(),
                "type": image.content_type,
                "filename": image.filename,
                "disposition": "inline",
                "content_id": image.content_id,
            }
            for image in inline_images
        ]
    if config["SENDGRID_SANDBOX_MODE"]:
        payload["mail_settings"] = {"sandbox_mode": {"enable": True}}

    request = Request(
        config["SENDGRID_API_URL"],
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=config["SENDGRID_TIMEOUT_SECONDS"]) as response:
            return response.headers.get("X-Message-Id")
    except HTTPError as exc:
        hint = _HINTS.get(exc.code, "SendGrid may be unavailable." if exc.code >= 500 else "")
        detail = _error_detail(exc)
        message = f"SendGrid send failed (HTTP {exc.code}). {hint}" + (f" Details: {detail}" if detail else "")
        raise SendGridError(message.strip(), retryable=exc.code == 429 or exc.code >= 500) from None
    except (URLError, TimeoutError, OSError) as exc:
        raise SendGridError(f"SendGrid is unreachable: {type(exc).__name__}.", retryable=True) from None
