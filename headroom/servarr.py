"""Small JSON HTTP helpers for Tautulli, Sonarr and Radarr.

API keys are sent on the request and never copied into error messages.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from .redact import scrub, scrub_url

_CALLS = threading.local()


def begin_count() -> None:
    _CALLS.n = 0


def note_call() -> None:
    if hasattr(_CALLS, "n"):
        _CALLS.n += 1


def call_count() -> int:
    return int(getattr(_CALLS, "n", 0))


class ServiceError(RuntimeError):
    """A configured service could not be reached or returned an error."""

    def __init__(self, service: str, message: str, status: Optional[int] = None):
        self.service = service
        self.status = status
        super().__init__(message)


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


def _http_error_detail(exc: urllib.error.HTTPError, secrets: tuple = ()) -> str:
    try:
        raw = exc.read()
    except Exception:
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return ""
    detail = ""
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        for key in ("message", "error", "description", "title"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                detail = val.strip()
                break
    elif isinstance(parsed, list):
        parts = []
        for item in parsed:
            if isinstance(item, dict):
                msg = item.get("errorMessage") or item.get("message") or ""
                if isinstance(msg, str) and msg.strip():
                    parts.append(msg.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        detail = "; ".join(parts[:3])
    elif not text.lstrip().startswith("<"):
        detail = text.splitlines()[0].strip()
    detail = scrub(detail, secrets)
    if len(detail) > 200:
        detail = detail[:197].rstrip() + "..."
    return detail


def request_json(service: str, url: str, *, method: str = "GET",
                 headers: Optional[Dict[str, str]] = None,
                 body: Any = None, timeout: float = 30,
                 secrets: tuple = ()) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    safe = scrub_url(url, secrets)
    note_call()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = _http_error_detail(exc, secrets)
        msg = "%s returned HTTP %d: %s" % (service, exc.code, detail) if detail else "%s returned HTTP %d" % (service, exc.code)
        raise ServiceError(service, msg, status=exc.code) from None
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise ServiceError(
            service, "Could not reach %s at %s: %s" % (service, safe, scrub(str(reason), secrets))
        ) from None
    except OSError as exc:
        raise ServiceError(
            service, "Could not reach %s at %s: %s" % (service, safe, scrub(str(exc), secrets))
        ) from None
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ServiceError(service, "%s sent a reply that is not JSON" % service) from None


def request_bytes(service: str, url: str, *, headers: Optional[Dict[str, str]] = None,
                  timeout: float = 30, secrets: tuple = ()) -> tuple:
    req = urllib.request.Request(url, method="GET")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    safe = scrub_url(url, secrets)
    note_call()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(), resp.headers.get("Content-Type") or "application/octet-stream"
    except urllib.error.HTTPError as exc:
        detail = _http_error_detail(exc, secrets)
        msg = "%s returned HTTP %d: %s" % (service, exc.code, detail) if detail else "%s returned HTTP %d" % (service, exc.code)
        raise ServiceError(service, msg, status=exc.code) from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ServiceError(
            service, "Could not reach %s at %s: %s" % (service, safe, scrub(str(reason), secrets))
        ) from None


class ArrClient:
    """Sonarr or Radarr, both of which speak /api/v3 with X-Api-Key."""

    def __init__(self, service: str, url: str, api_key: str, timeout: float = 20):
        self.service = service
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self) -> Dict[str, str]:
        return {"X-Api-Key": self.api_key}

    def get_bytes(self, path: str) -> tuple:
        return request_bytes(self.service, _join(self.url, path),
                             headers=self._headers(), timeout=self.timeout,
                             secrets=(self.api_key,))

    def get(self, path: str, query: Optional[Dict[str, Any]] = None) -> Any:
        url = _join(self.url, path)
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return request_json(self.service, url, headers=self._headers(),
                            timeout=self.timeout, secrets=(self.api_key,))

    def post(self, path: str, body: Any, timeout: Optional[float] = None) -> Any:
        return request_json(self.service, _join(self.url, path), method="POST",
                            headers=self._headers(), body=body,
                            timeout=self.timeout if timeout is None else timeout,
                            secrets=(self.api_key,))

    def put(self, path: str, body: Any) -> Any:
        return request_json(self.service, _join(self.url, path), method="PUT",
                            headers=self._headers(), body=body,
                            timeout=self.timeout, secrets=(self.api_key,))

    def delete(self, path: str, query: Optional[Dict[str, Any]] = None) -> Any:
        url = _join(self.url, path)
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return request_json(self.service, url, method="DELETE",
                            headers=self._headers(), timeout=self.timeout,
                            secrets=(self.api_key,))
