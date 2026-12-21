"""Where the master sheet lives.

Production reads and writes the SharePoint / OneDrive file through Microsoft
Graph, signed in as the application (no person's Microsoft account is used).
The app registration needs the Graph *application* permission
Files.ReadWrite.All or Sites.ReadWrite.All, with admin consent.

ABSTRACTION_SHEET_PROVIDER=graph_user reads and writes the same way, but signed
in as one Microsoft person (delegated Files.ReadWrite) instead of as the
application. It needs no tenant-wide permission: the app can open exactly the
files that person can. Someone signs in once with
`flask --app run:app abstraction-microsoft-sign-in`; the refresh token is kept
encrypted in ABSTRACTION_GRAPH_USER_TOKEN_FILE.

ABSTRACTION_SHEET_PROVIDER=local swaps in files from a folder on the server
for local development and tests; it is never enabled in production.
"""
import base64
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import msal
import requests
from flask import current_app

from app.encryption.crypto import unwrap_key, wrap_key

GRAPH = "https://graph.microsoft.com/v1.0"
ALLOWED_HOST_SUFFIXES = (".sharepoint.com", ".sharepoint.us", "1drv.ms", "onedrive.live.com")
# Seconds per SharePoint call. A sync makes a download and an upload while the browser waits behind
# the frontend's nginx proxy (60 s by default), so each call has to stay well inside that.
TIMEOUT = 25


class SheetError(Exception):
    """A problem reaching the sheet, with a message safe to show the user."""

    def __init__(self, message, code="sheet_error", status=502):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass
class SheetFile:
    drive_id: str
    item_id: str
    name: str
    web_url: str | None = None
    etag: str | None = None


def _setting(name):
    config = current_app.config
    return config.get(f"ABSTRACTION_GRAPH_{name}") or config.get(f"ENTRA_{name}") or ""


class GraphSheetClient:
    provider = "graph"

    def configured(self):
        return bool(_setting("TENANT_ID") and _setting("CLIENT_ID")
                    and (_setting("CLIENT_SECRET") or _setting("PRIVATE_KEY_FILE")))

    def _token(self):
        if not self.configured():
            raise SheetError(
                "SharePoint access isn't set up on the server yet. Ask IT to add the Microsoft Graph settings.",
                code="not_configured", status=503)
        credential = _setting("CLIENT_SECRET")
        if _setting("PRIVATE_KEY_FILE"):
            credential = {"private_key": Path(_setting("PRIVATE_KEY_FILE")).read_text(),
                          "thumbprint": _setting("CERT_THUMBPRINT")}
        app = msal.ConfidentialClientApplication(
            _setting("CLIENT_ID"), client_credential=credential,
            authority="https://login.microsoftonline.com/" + _setting("TENANT_ID"), timeout=10)
        result = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
        if "access_token" not in result:
            raise SheetError("The server couldn't sign in to Microsoft. Ask IT to check the Graph settings.",
                             code="auth_failed", status=503)
        return result["access_token"]

    def _request(self, method, url, **kwargs):
        headers = {"Authorization": "Bearer " + self._token(), **kwargs.pop("headers", {})}
        try:
            response = requests.request(method, url, headers=headers, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as error:
            raise SheetError("Couldn't reach SharePoint. Try again in a moment.", code="unreachable") from error
        if response.status_code in (401, 403):
            raise SheetError(
                "The app doesn't have access to that file. Ask IT to grant it access to the site or file."
                if self.__class__ is GraphSheetClient else
                "The signed-in Microsoft account can't open that file. Link a workbook that account owns.",
                code="forbidden", status=403)
        if response.status_code == 404:
            raise SheetError("That file wasn't found. It may have been moved or deleted.", code="not_found", status=404)
        if response.status_code == 412:
            raise SheetError("The sheet changed while it was being saved.", code="conflict", status=409)
        if response.status_code == 423:
            raise SheetError(
                "The sheet is open or locked in Excel. Close it there and sync again.", code="locked", status=423)
        if response.status_code >= 400:
            raise SheetError(f"SharePoint returned an error ({response.status_code}).", code="graph_error")
        return response

    def resolve(self, link):
        parts = urlsplit(link.strip())
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not any(host == suffix.lstrip(".") or host.endswith(suffix)
                                               for suffix in ALLOWED_HOST_SUFFIXES):
            raise SheetError("Paste the SharePoint or OneDrive link to the workbook.", code="bad_link", status=422)
        encoded = base64.urlsafe_b64encode(link.strip().encode()).decode().rstrip("=")
        try:
            item = self._request("GET", f"{GRAPH}/shares/u!{encoded}/driveItem").json()
        except SheetError as error:
            if error.code in ("not_found", "graph_error"):
                raise SheetError(
                    "That link couldn't be opened. In SharePoint use Share > Copy link on the workbook and paste that.",
                    code="bad_link", status=422) from error
            raise
        if "file" not in item or not item.get("name", "").lower().endswith(".xlsx"):
            raise SheetError("That link isn't an Excel workbook (.xlsx).", code="bad_link", status=422)
        return SheetFile(drive_id=item["parentReference"]["driveId"], item_id=item["id"], name=item["name"],
                         web_url=item.get("webUrl"), etag=item.get("eTag"))

    def download(self, file):
        item = self._request("GET", f"{GRAPH}/drives/{file.drive_id}/items/{file.item_id}").json()
        content = self._request("GET", f"{GRAPH}/drives/{file.drive_id}/items/{file.item_id}/content").content
        return content, item.get("eTag")

    def upload(self, file, data, etag):
        headers = {"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        if etag:
            headers["If-Match"] = etag
        item = self._request(
            "PUT", f"{GRAPH}/drives/{file.drive_id}/items/{file.item_id}/content", headers=headers, data=data).json()
        return item.get("eTag")


USER_SCOPES = ["Files.ReadWrite"]


class GraphUserSheetClient(GraphSheetClient):
    """The same Graph calls, made as a signed-in Microsoft person rather than as the application."""

    @staticmethod
    def _token_file():
        return Path(current_app.config.get("ABSTRACTION_GRAPH_USER_TOKEN_FILE") or "")

    @classmethod
    def _cache(cls):
        cache = msal.SerializableTokenCache()
        path = cls._token_file()
        if path.name and path.is_file():
            try:
                cache.deserialize(unwrap_key(path.read_bytes()).decode())
            except Exception:  # noqa: BLE001 - unreadable (other key, damaged): treat as not signed in
                return msal.SerializableTokenCache()
        return cache

    @classmethod
    def _save(cls, cache):
        if not cache.has_state_changed:
            return
        path = cls._token_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        path.write_bytes(wrap_key(cache.serialize().encode()))

    @classmethod
    def application(cls, cache):
        config = current_app.config
        tenant = config.get("ABSTRACTION_GRAPH_USER_TENANT") or "organizations"
        return msal.PublicClientApplication(
            config["ABSTRACTION_GRAPH_USER_CLIENT_ID"], authority="https://login.microsoftonline.com/" + tenant,
            token_cache=cache, timeout=10)

    def signed_in_as(self):
        config = current_app.config
        if not (config.get("ABSTRACTION_GRAPH_USER_CLIENT_ID") and self._token_file().name):
            return None
        accounts = self.application(self._cache()).get_accounts()
        return accounts[0].get("username") if accounts else None

    def configured(self):
        return self.signed_in_as() is not None

    def _token(self):
        config = current_app.config
        if not (config.get("ABSTRACTION_GRAPH_USER_CLIENT_ID") and self._token_file().name):
            raise SheetError("Microsoft access isn't set up on the server yet.", code="not_configured", status=503)
        cache = self._cache()
        app = self.application(cache)
        accounts = app.get_accounts()
        result = app.acquire_token_silent(USER_SCOPES, account=accounts[0]) if accounts else None
        self._save(cache)
        if not result or "access_token" not in result:
            raise SheetError(
                "The Microsoft sign-in for the master sheet has expired or was never done. "
                "Ask whoever runs the server to sign in again.", code="not_configured", status=503)
        return result["access_token"]


class LocalSheetClient:
    """Workbooks in ABSTRACTION_LOCAL_SHEET_DIR; the 'link' is the file name."""

    provider = "local"

    def configured(self):
        return bool(current_app.config.get("ABSTRACTION_LOCAL_SHEET_DIR"))

    def _path(self, name):
        root = Path(current_app.config["ABSTRACTION_LOCAL_SHEET_DIR"]).resolve()
        path = (root / Path(name).name).resolve()
        if path.parent != root or path.suffix.lower() != ".xlsx":
            raise SheetError("Enter the file name of a workbook in the local sheet folder.", code="bad_link", status=422)
        if not path.is_file():
            raise SheetError("That file wasn't found. It may have been moved or deleted.", code="not_found", status=404)
        return path

    @staticmethod
    def _etag(path):
        stat = path.stat()
        return f"{stat.st_mtime_ns}-{stat.st_size}"

    def resolve(self, link):
        name = link.strip().removeprefix("local:").strip()
        path = self._path(name)
        return SheetFile(drive_id="local", item_id=path.name, name=path.name, web_url=None, etag=self._etag(path))

    def download(self, file):
        path = self._path(file.item_id)
        return path.read_bytes(), self._etag(path)

    def upload(self, file, data, etag):
        path = self._path(file.item_id)
        if etag and etag != self._etag(path):
            raise SheetError("The sheet changed while it was being saved.", code="conflict", status=409)
        path.write_bytes(data)
        return self._etag(path)


def get_client():
    override = current_app.extensions.get("abstraction_sheet_client")
    if override is not None:
        return override
    provider = current_app.config.get("ABSTRACTION_SHEET_PROVIDER")
    if provider == "local":
        return LocalSheetClient()
    if provider == "graph_user":
        return GraphUserSheetClient()
    return GraphSheetClient()
