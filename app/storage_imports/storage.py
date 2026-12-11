"""Small server-only Supabase Storage REST adapter; never exposes its secret."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from flask import current_app


class StorageUnavailable(RuntimeError):
    pass


def configured():
    """True when the server has storage credentials; without them nothing can be stored."""
    return bool(current_app.config["SUPABASE_URL"] and current_app.config["SUPABASE_STORAGE_SECRET_KEY"])


def _request(method, path, payload=None, *, missing_ok=False, binary=False, raw=None):
    origin = current_app.config["SUPABASE_URL"].rstrip("/")
    secret = current_app.config["SUPABASE_STORAGE_SECRET_KEY"]
    if not origin or not secret:
        raise StorageUnavailable("Supabase Storage is not configured.")
    headers = {"Authorization": f"Bearer {secret}", "apikey": secret}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    if raw is not None:
        # The bucket accepts octet-stream only; the real content type is kept by the caller.
        headers["Content-Type"] = "application/octet-stream"
        headers["x-upsert"] = "false"
        body = raw
    try:
        with urlopen(Request(origin + "/storage/v1" + path, data=body, headers=headers, method=method), timeout=30) as response:
            limit = current_app.config["IMPORT_MAX_FILE_BYTES"]
            data = response.read(limit + 1) if binary else response.read(1_000_000)
            if binary and len(data) > limit:
                raise ValueError("The uploaded file exceeds the configured size limit.")
            return data if binary else json.loads(data or b"{}")
    except HTTPError as exc:
        if missing_ok and exc.code in (400, 404):
            # Storage reports missing objects as 400 with a 404 statusCode.
            try:
                detail = json.loads(exc.read(10_000))
            except (ValueError, OSError):
                detail = {}
            if exc.code == 404 or str(detail.get("statusCode")) == "404":
                return None
        hints = {
            400: "Check the import bucket settings and SUPABASE_URL.",
            401: "Check SUPABASE_STORAGE_SECRET_KEY; use a backend secret/service-role key.",
            403: "Check the backend key permissions and that the key belongs to SUPABASE_URL.",
            404: "Check SUPABASE_URL and that Storage is available for this project.",
            429: "Storage request limit reached. Retry shortly.",
        }
        hint = hints.get(exc.code, "Supabase Storage may be unavailable. Retry shortly." if exc.code >= 500 else "Check the backend Storage configuration.")
        # Status and operation only: provider response bodies can contain secrets
        # or identifiers and must never be echoed to API clients or deploy logs.
        operation = "bucket configuration" if path.startswith("/bucket") else "file operation"
        raise StorageUnavailable(f"Supabase Storage {operation} failed (HTTP {exc.code}, {method}). {hint}") from None
    except (URLError, TimeoutError, OSError):
        raise StorageUnavailable("Supabase Storage is temporarily unavailable.") from None


def _path(path):
    return quote(current_app.config["SUPABASE_IMPORT_BUCKET"], safe="") + "/" + quote(path, safe="/")


def sign_upload(path):
    result = _request("POST", "/object/upload/sign/" + _path(path), {})
    url = result["url"]
    origin = current_app.config["SUPABASE_URL"].rstrip("/")
    if url.startswith("/"):
        url = origin + "/storage/v1" + url
    if urlsplit(url).netloc != urlsplit(origin).netloc:
        raise StorageUnavailable("Unexpected signed upload URL origin.")
    return url


def upload(path, data):
    """Store `data` (bytes) at `path` in the private bucket, server-side; refuses to overwrite an existing object."""
    _request("POST", "/object/" + _path(path), raw=bytes(data))


def exists(path):
    return _request("GET", "/object/info/authenticated/" + _path(path), missing_ok=True)


def download(path):
    return _request("GET", "/object/authenticated/" + _path(path), binary=True)


def delete(path):
    return _request("DELETE", "/object/" + quote(current_app.config["SUPABASE_IMPORT_BUCKET"], safe=""), {"prefixes": [path]})
