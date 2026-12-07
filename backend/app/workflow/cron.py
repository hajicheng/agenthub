"""Standard 5-field cron parser (minute hour day-of-month month day-of-week) in local time."""
from datetime import datetime, timedelta

_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _parse_field(token: str, minimum: int, maximum: int) -> tuple[set[int], bool]:
    wild = token == '*'
    values: set[int] = set()
    for part in token.split(','):
        if not part:
            raise ValueError('Empty cron field segment')
        step = 1
        has_step = '/' in part
        if has_step:
            part, raw_step = part.split('/', 1)
            step = int(raw_step)
            if step <= 0:
                raise ValueError('Cron step must be positive')
        if part == '*':
            start, end = minimum, maximum
        elif '-' in part:
            raw_start, raw_end = part.split('-', 1)
            start, end = int(raw_start), int(raw_end)
        elif has_step:
            start, end = int(part), maximum
        else:
            start = end = int(part)
        if not (minimum <= start <= end <= maximum):
            raise ValueError(f'Cron value {part} out of range {minimum}..{maximum}')
        values.update(range(start, end + 1, step))
    if maximum == 7 and 7 in values:
        values.discard(7)
        values.add(0)
    return values, wild


class CronSchedule:
    def __init__(self, expression: str):
        parts = (expression or '').strip().split()
        if len(parts) != 5:
            raise ValueError('Cron expression must have 5 fields (min hour dom month dow)')
        parsed = [_parse_field(part, *bounds) for part, bounds in zip(parts, _BOUNDS)]
        self.minutes, _ = parsed[0]
        self.hours, _ = parsed[1]
        self.days, self.dom_wild = parsed[2]
        self.months, _ = parsed[3]
        self.weekdays, self.dow_wild = parsed[4]

    def matches(self, dt: datetime) -> bool:
        if dt.minute not in self.minutes or dt.hour not in self.hours or dt.month not in self.months:
            return False
        cron_dow = (dt.weekday() + 1) % 7  # Python Monday=0 -> Cron Sunday=0, Monday=1..Saturday=6
        dom_ok = dt.day in self.days
        dow_ok = cron_dow in self.weekdays
        if self.dom_wild and self.dow_wild:
            return True
        if self.dom_wild:
            return dow_ok
        if self.dow_wild:
            return dom_ok
        return dom_ok or dow_ok  # Vixie cron OR rule when both DOM and DOW are restricted

    def next_after(self, after: datetime) -> datetime:
        candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = candidate + timedelta(days=366 * 4)
        while candidate <= limit:
            if candidate.month not in self.months:
                year = candidate.year + (1 if candidate.month == 12 else 0)
                month = 1 if candidate.month == 12 else candidate.month + 1
                candidate = candidate.replace(year=year, month=month, day=1, hour=0, minute=0)
                continue
            if not self._day_matches(candidate):
                candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if candidate.hour not in self.hours:
                candidate = (candidate + timedelta(hours=1)).replace(minute=0)
                continue
            if candidate.minute not in self.minutes:
                candidate += timedelta(minutes=1)
                continue
            return candidate
        raise ValueError('Cron expression does not match any date within 4 years')

    def _day_matches(self, dt: datetime) -> bool:
        cron_dow = (dt.weekday() + 1) % 7
        dom_ok = dt.day in self.days
        dow_ok = cron_dow in self.weekdays
        if self.dom_wild and self.dow_wild:
            return True
        if self.dom_wild:
            return dow_ok
        if self.dow_wild:
            return dom_ok
        return dom_ok or dow_ok


def validate_cron(expression: str) -> CronSchedule:
    return CronSchedule(expression)
