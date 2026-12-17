from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from fca import api
from fca.api import FcaClient, retry_after_seconds
from fca.config import Settings


class FakeResponse:
    def __init__(self, status, headers=None, body=b"{}"):
        self.status_code = status
        self.headers = headers or {}
        self.content = body
        self.text = body.decode()


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.headers = {}

    def post(self, *args, **kwargs):
        self.calls += 1
        return self.responses.pop(0)


def _settings(retries=3):
    return Settings(base_url="https://example.test", token="x", timeline_date="2026-01-01",
                    delay_seconds=0, timeout_seconds=5, retries=retries)


def test_retry_after_seconds():
    assert retry_after_seconds("7") == 7.0
    assert retry_after_seconds("") is None
    assert retry_after_seconds(None) is None
    assert retry_after_seconds("not a date") is None


def test_retry_after_http_date():
    future = datetime.now(timezone.utc) + timedelta(seconds=30)
    value = retry_after_seconds(format_datetime(future, usegmt=True))
    assert 25 <= value <= 31
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    assert retry_after_seconds(format_datetime(past, usegmt=True)) == 0.0


def test_waits_at_least_retry_after(monkeypatch):
    slept = []
    monkeypatch.setattr(api.time, "sleep", lambda s: slept.append(s))
    session = FakeSession([
        FakeResponse(429, {"Retry-After": "45"}),
        FakeResponse(200, body=b'{"provision": []}'),
    ])
    client = FcaClient(_settings(3), session=session)
    client.post("ep", {})
    assert session.calls == 2
    assert slept[0] >= 45


def test_next_call_waits_after_exhausted_retries(monkeypatch):
    slept = []
    monkeypatch.setattr(api.time, "sleep", lambda s: slept.append(s))
    session = FakeSession([FakeResponse(429, {"Retry-After": "60"})])
    client = FcaClient(_settings(1), session=session)
    with pytest.raises(api.ApiError):
        client.post("ep", {})
    # The next call must not be sent before the server's 60 seconds are up.
    session.responses = [FakeResponse(200, body=b'{"provision": []}')]
    client.post("ep", {})
    assert any(s >= 55 for s in slept)
