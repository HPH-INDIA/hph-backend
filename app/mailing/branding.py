"""Images embedded in outgoing mail, referenced from templates as `cid:<content id>`."""
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

_ASSETS = Path(__file__).parent / "assets"
LOGO_CONTENT_ID = "hph-logo"


class InlineImage(NamedTuple):
    content_id: str
    filename: str
    content_type: str
    data: bytes


@lru_cache(maxsize=1)
def _logo():
    return InlineImage(LOGO_CONTENT_ID, "hph-logo.png", "image/png", (_ASSETS / "hph-logo.png").read_bytes())


def inline_images_for(html_body):
    """Embed the logo only when the message shows it, so it never appears as a stray attachment."""
    return [_logo()] if f"cid:{LOGO_CONTENT_ID}" in (html_body or "") else []
