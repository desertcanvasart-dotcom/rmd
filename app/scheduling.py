from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


CADENCES = {"daily", "weekly", "monthly"}


def validate_schedule(cadence: str, time_of_day: str, timezone_name: str,
                      weekday: int | None = None,
                      day_of_month: int | None = None) -> dict[str, object]:
    cadence = cadence.strip().lower()
    if cadence not in CADENCES:
        raise ValueError("Cadence must be daily, weekly, or monthly.")
    try:
        parsed_time = datetime.strptime(time_of_day.strip(), "%H:%M")
    except ValueError as exc:
        raise ValueError("Time must use 24-hour HH:MM format.") from exc
    timezone_name = timezone_name.strip()
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Use a valid IANA timezone, such as Africa/Cairo.") from exc
    if cadence == "weekly":
        if weekday is None or weekday not in range(7):
            raise ValueError("Weekly schedules require a weekday from 0 (Monday) to 6 (Sunday).")
    else:
        weekday = None
    if cadence == "monthly":
        if day_of_month is None or day_of_month not in range(1, 29):
            raise ValueError("Monthly schedules require a day from 1 to 28.")
    else:
        day_of_month = None
    return {
        "cadence": cadence,
        "time_of_day": parsed_time.strftime("%H:%M"),
        "timezone": timezone_name,
        "weekday": weekday,
        "day_of_month": day_of_month,
    }


def next_run_at(schedule: dict[str, object], after_timestamp: float | None = None) -> float:
    after = datetime.fromtimestamp(
        after_timestamp, timezone.utc,
    ) if after_timestamp is not None else datetime.now(timezone.utc)
    zone = ZoneInfo(str(schedule["timezone"]))
    local_after = after.astimezone(zone)
    hour, minute = (int(part) for part in str(schedule["time_of_day"]).split(":"))
    candidate = local_after.replace(hour=hour, minute=minute, second=0, microsecond=0)
    cadence = str(schedule["cadence"])
    if cadence == "daily":
        if candidate <= local_after:
            candidate += timedelta(days=1)
    elif cadence == "weekly":
        days = (int(schedule["weekday"]) - local_after.weekday()) % 7
        candidate += timedelta(days=days)
        if candidate <= local_after:
            candidate += timedelta(days=7)
    else:
        day = int(schedule["day_of_month"])
        candidate = candidate.replace(day=day)
        if candidate <= local_after:
            year = candidate.year + (1 if candidate.month == 12 else 0)
            month = 1 if candidate.month == 12 else candidate.month + 1
            candidate = candidate.replace(year=year, month=month, day=day)
    return candidate.astimezone(timezone.utc).timestamp()
