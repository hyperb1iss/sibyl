"""Read five-field cron expressions into the values both schedulers match on."""

import calendar
from dataclasses import dataclass, replace

_FIELDS = {
    "minute": (0, 59),
    "hour": (0, 23),
    "day of month": (1, 31),
    "month": (1, 12),
    "weekday": (0, 7),
}
_NAMES = {
    "month": ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
    "weekday": ["sun", "mon", "tue", "wed", "thu", "fri", "sat"],
}
_LEAP_YEAR = 2028


@dataclass(frozen=True)
class CronTimes:
    """The values a run's time must have, every field at once. None allows any.

    Weekdays count from Monday = 0, as datetime, arq and the local scheduler do.
    """

    minute: set[int] | None
    hour: set[int] | None
    day: set[int] | None
    month: set[int] | None
    weekday: set[int] | None

    def can_happen(self) -> bool:
        """Whether any month has the day. arq searches forever for one that does not come."""
        return self.day is None or any(
            min(self.day) <= calendar.monthrange(_LEAP_YEAR, month)[1]
            for month in self.month or range(1, 13)
        )


def parse_cron(expression: str) -> list[CronTimes]:
    """The times a cron expression names: a run is due when any of them matches.

    There are two when the expression limits both the day of month and the
    weekday, because cron then runs on either. As in cron, a field that
    starts with ``*`` does not count as a limit there: ``*/2`` in one narrows
    the days the other names.
    """
    fields = expression.split()
    if len(fields) != len(_FIELDS):
        raise ValueError(
            f"needs five fields (minute, hour, day of month, month, weekday), not {len(fields)}"
        )
    minute, hour, day, month, weekday = (
        _parse_field(name, text) for name, text in zip(_FIELDS, fields, strict=True)
    )
    if weekday is not None:
        weekday = {(value - 1) % 7 for value in weekday}
    both = CronTimes(minute, hour, day, month, weekday)
    either_day = not fields[2].startswith("*") and not fields[4].startswith("*")
    choices = [replace(both, weekday=None), replace(both, day=None)] if either_day else [both]
    possible = [times for times in choices if times.can_happen()]
    if not possible:
        raise ValueError(f"day of month {fields[2]} never comes in month {fields[3]}")
    return possible


def _parse_field(name: str, text: str) -> set[int] | None:
    if text == "*":
        return None
    low, high = _FIELDS[name]
    values: set[int] = set()
    for part in text.split(","):
        span, stepped, step = part.partition("/")
        start, ranged, end = span.partition("-")
        if span == "*":
            first, last = low, high
        else:
            first = _parse_value(name, start, part)
            last = _parse_value(name, end, part) if ranged else first
        if first > last:
            raise ValueError(f"{name} {part} ends before it starts")
        if stepped and not (span == "*" or ranged):
            raise ValueError(f"{name} {part} needs * or a range before its step")
        if stepped and (not _is_number(step) or int(step) == 0):
            raise ValueError(f"{name} {part} needs a step of 1 or more")
        values.update(range(first, last + 1, int(step) if stepped else 1))
    return values


def _parse_value(name: str, text: str, part: str) -> int:
    low, high = _FIELDS[name]
    names = _NAMES.get(name, [])
    if text.lower() in names:
        return low + names.index(text.lower())
    if not _is_number(text):
        raise ValueError(f"{name} {part!r} is not a value from {low} to {high}")
    if not low <= int(text) <= high:
        raise ValueError(f"{name} {part} is outside {low} to {high}")
    return int(text)


def _is_number(text: str) -> bool:
    return text.isascii() and text.isdigit()
