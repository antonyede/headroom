"""Keep API keys and passwords out of logs, errors and responses."""

from __future__ import annotations

import logging
import re
from typing import Iterable, List
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_QUERY_KEYS = ("apikey", "api_key", "apiKey", "token", "password")


def scrub(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace known secrets and secret query parameters in `text`."""
    if not text:
        return text
    out = str(text)
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***")
    out = re.sub(
        r"(?i)((?:apikey|api_key|token|password)=)([^&\s]+)",
        r"\1***",
        out,
    )
    out = re.sub(r"(?i)(X-Api-Key:\s*)(\S+)", r"\1***", out)
    return out


def scrub_url(url: str, secrets: Iterable[str] = ()) -> str:
    """Return `url` with secret query parameters removed."""
    parts = urlsplit(url)
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key.lower() in {k.lower() for k in _QUERY_KEYS}:
            query.append((key, "***"))
        else:
            query.append((key, value))
    cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return scrub(cleaned, secrets)


class RedactingFilter(logging.Filter):
    """Logging filter that strips configured secrets from every record."""

    def __init__(self, secrets: Iterable[str] = ()):
        super().__init__()
        self.secrets = [s for s in secrets if s]  # type: List[str]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = scrub(message, self.secrets)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def install(secrets: Iterable[str]) -> None:
    root = logging.getLogger()
    filt = RedactingFilter(secrets)
    root.addFilter(filt)
    for handler in root.handlers:
        handler.addFilter(filt)
