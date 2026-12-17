"""FCA API client: POST with retry/backoff, returns the raw response bytes untouched."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests

from fca.config import Settings

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
FATAL_STATUS = {401, 403}  # bad/expired token: no point continuing a wave


def retry_after_seconds(value: str | None) -> float | None:
    """Parse a Retry-After header: either a number of seconds or an HTTP date."""
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def fatal(self) -> bool:
        return self.status in FATAL_STATUS


class NotFoundError(RuntimeError):
    """Raised when the API returns 404 (expected for chapters with no provisions)."""
    pass


def decode_json(raw: bytes) -> Any:
    return json.loads(raw.decode("utf-8-sig"))


class FcaClient:
    def __init__(self, settings: Settings, session: requests.Session | None = None):
        self.settings = settings
        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {settings.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self._not_before = 0.0  # monotonic time before which no request is sent

    def _wait_for_slot(self) -> None:
        """Sleep until any Retry-After the server gave us has passed, even across calls."""
        remaining = self._not_before - time.monotonic()
        if remaining > 0:
            log.info("server asked us to wait; pausing %.0fs", remaining)
            time.sleep(remaining)

    def post(self, endpoint: str, body: dict, params: dict | None = None) -> tuple[bytes, Any]:
        """Return (raw bytes, parsed JSON). Retries transient failures with exponential backoff,
        and always waits at least as long as the server's Retry-After header asks."""
        url = f"{self.settings.base_url}/{endpoint}"
        retries = max(1, self.settings.retries)
        last = ""
        for attempt in range(1, retries + 1):
            wait = 10 * 2 ** (attempt - 1)
            self._wait_for_slot()
            try:
                resp = self.session.post(url, params=params, json=body, timeout=self.settings.timeout_seconds)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    try:
                        return resp.content, decode_json(resp.content)
                    except ValueError as exc:
                        raise ApiError(f"{endpoint}: response is not valid JSON ({exc})") from exc
                last = f"HTTP {resp.status_code}: {resp.text[:300]}"
                if resp.status_code == 404:
                    raise NotFoundError(f"{endpoint}: {last}")
                if resp.status_code not in RETRY_STATUS:
                    raise ApiError(f"{endpoint}: {last}", resp.status_code)
                ra = retry_after_seconds(resp.headers.get("Retry-After"))
                if ra is not None:
                    wait = max(wait, ra)
            # Remember the back-off so the next call (even a later chapter) also waits.
            self._not_before = max(self._not_before, time.monotonic() + wait)
            if attempt < retries:
                log.warning("%s attempt %d/%d failed (%s); retrying in %ds", endpoint, attempt, retries, last, wait)
                time.sleep(wait)
        raise ApiError(f"{endpoint}: failed after {retries} attempts: {last}")


def save_atomic(data: bytes, path: Path) -> None:
    """Write bytes to path via a .tmp file + rename, so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
