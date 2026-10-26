"""Per-user timezone calendar handling and the scheduler single-instance lock."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.services.scheduler_lock import SchedulerLock
from backend.services.time_utils import is_valid_timezone, local_today, resolve_timezone


def test_local_today_uses_user_timezone():
    # 2026-01-01 20:30 UTC is already 2026-01-02 in Kolkata (+05:30).
    moment = datetime(2026, 1, 1, 20, 30, tzinfo=timezone.utc)
    assert local_today("Asia/Kolkata", moment).isoformat() == "2026-01-02"
    assert local_today("UTC", moment).isoformat() == "2026-01-01"
    assert local_today("America/New_York", moment).isoformat() == "2026-01-01"


def test_invalid_timezone_falls_back_to_utc():
    assert resolve_timezone("Not/AZone") is timezone.utc
    assert is_valid_timezone("Asia/Kolkata") is True
    assert is_valid_timezone("Not/AZone") is False
    assert is_valid_timezone("") is False


def test_scheduler_lock_is_exclusive(tmp_path):
    path = tmp_path / "scheduler.lock"
    first = SchedulerLock(path)
    second = SchedulerLock(path)

    assert first.acquire() is True
    assert second.acquire() is False

    first.release()
    assert second.acquire() is True
    second.release()
