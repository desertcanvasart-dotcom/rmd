from datetime import datetime, timezone

import pytest

from app.scheduling import next_run_at, validate_schedule


def timestamp(value: str) -> float:
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()


def test_daily_schedule_uses_local_timezone_and_advances_to_tomorrow():
    config = validate_schedule("daily", "09:30", "Africa/Cairo")
    assert next_run_at(config, timestamp("2026-07-14T05:00:00")) == timestamp("2026-07-14T06:30:00")
    assert next_run_at(config, timestamp("2026-07-14T07:00:00")) == timestamp("2026-07-15T06:30:00")


def test_weekly_and_monthly_schedules_select_the_next_occurrence():
    weekly = validate_schedule("weekly", "10:00", "UTC", weekday=4)
    assert next_run_at(weekly, timestamp("2026-07-14T12:00:00")) == timestamp("2026-07-17T10:00:00")
    monthly = validate_schedule("monthly", "08:00", "UTC", day_of_month=5)
    assert next_run_at(monthly, timestamp("2026-07-14T12:00:00")) == timestamp("2026-08-05T08:00:00")


@pytest.mark.parametrize("values", [
    ("hourly", "09:00", "UTC", None, None),
    ("daily", "25:00", "UTC", None, None),
    ("daily", "09:00", "Not/AZone", None, None),
    ("weekly", "09:00", "UTC", None, None),
    ("monthly", "09:00", "UTC", None, 31),
])
def test_invalid_schedule_settings_are_rejected(values):
    with pytest.raises(ValueError):
        validate_schedule(*values)
