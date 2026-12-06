"""Windows and pace for the contract-flow graphs: pure date and money arithmetic.

Four ranges: 3 months (13 weeks) and 1 year (12 months), which start with this week or month and look
ahead unless slid back into the past; the whole business (from its first month; by year once that is
more than four years); and the outlook (monthly, from the first month, at most two years back, to
twelve months ahead). Each is cut into buckets: a week (Monday to Sunday), a month or a year. The target and the other income are spread evenly over the
days of each month, so a graph by the week can compare money in with a smooth pace. Nothing here
touches the database.
"""
import calendar
from datetime import date, timedelta
from decimal import Decimal

from gcrm.forecast_math import first_booking_month, live_bookings, month_index, month_targets
from gcrm.sale_series import shift_months

FLOW_RANGES = ("3m", "year", "all", "outlook")
DEFAULT_FLOW = "3m"      # weekly: shows the pick-up of a young business best
WEEKS_SHOWN = 13
MONTHS_SHOWN = 12
MONTHS_BEFORE_YEARS = 48
OUTLOOK_HISTORY_MONTHS = 24     # at most, counting this month
OUTLOOK_MONTHS_AHEAD = 12
AHEAD_WINDOWS = {"3m": ("week", WEEKS_SHOWN), "year": ("month", MONTHS_SHOWN)}    # start now; `back` slides them
AHEAD_RANGES = tuple(AHEAD_WINDOWS)
_ZERO = Decimal("0")


def bucket_start(granularity: str, day: date) -> date:
    """The first day of the week (Monday), month or year `day` falls in."""
    if granularity == "week":
        return day - timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    if granularity == "year":
        return date(day.year, 1, 1)
    raise ValueError(f"unknown bucket size {granularity!r}")


def _next_start(granularity: str, start: date) -> date:
    if granularity == "week":
        return start + timedelta(weeks=1)
    return shift_months(start, 12 if granularity == "year" else 1)


def bucket_end(granularity: str, start: date) -> date:
    """The last day (inclusive) of the bucket that begins on `start`."""
    return _next_start(granularity, start) - timedelta(days=1)


def shift_bucket(granularity: str, start: date, count: int) -> date:
    """The start of the bucket `count` buckets after the one beginning on `start` (before it when negative)."""
    if granularity == "week":
        return start + timedelta(weeks=count)
    return shift_months(start, count * (12 if granularity == "year" else 1))


def buckets_back(granularity: str, today: date, first_month: date | None) -> int:
    """How many buckets the business's first month lies before today's bucket: how far a window that
    starts now can slide back. 0 without a first month, or when it is still to come."""
    if first_month is None:
        return 0
    current, first = bucket_start(granularity, today), bucket_start(granularity, first_month)
    if granularity == "week":
        return max(0, (current - first).days // 7)
    return max(0, month_index(first, current) // (12 if granularity == "year" else 1))


def flow_buckets(range_key: str, today: date, first_month: date | None = None, back: int = 0) -> tuple[str, list[date]]:
    """(bucket size, the first day of each bucket, oldest first) for a range. `first_month` is the
    first month of the business, for "all" (default: this month) and as the furthest a window that
    starts now ("3m", "year") can be slid `back`, in buckets (it is held between 0 and that)."""
    if range_key in AHEAD_WINDOWS:
        granularity, count = AHEAD_WINDOWS[range_key]
        back = max(0, min(back, buckets_back(granularity, today, first_month)))
        first = shift_bucket(granularity, bucket_start(granularity, today), -back)
        return granularity, [shift_bucket(granularity, first, n) for n in range(count)]
    this_month = today.replace(day=1)
    if range_key == "outlook":
        first = min(first_month.replace(day=1), this_month) if first_month else this_month
        first = max(first, shift_months(this_month, 1 - OUTLOOK_HISTORY_MONTHS))
        last = shift_months(this_month, OUTLOOK_MONTHS_AHEAD)
        months = (last.year - first.year) * 12 + last.month - first.month + 1
        return "month", [shift_months(first, n) for n in range(months)]
    if range_key != "all":
        raise ValueError(f"unknown range {range_key!r}")
    first = min(first_month.replace(day=1), this_month) if first_month else this_month
    months = (this_month.year - first.year) * 12 + this_month.month - first.month + 1
    if months > MONTHS_BEFORE_YEARS:
        return "year", [date(year, 1, 1) for year in range(first.year, today.year + 1)]
    return "month", [shift_months(first, n) for n in range(months)]


def daily_pace(monthly_need: Decimal | None, lines: list[dict], start_month: date | None,
               first_day: date, last_day: date) -> dict[date, dict]:
    """{day: {"target", "covered"}} for each day from `first_day` to `last_day`: that month's target
    and confirmed other income divided evenly over the days of the month. A day before the first month
    of the business has no target; with no monthly need entered the target is 0."""
    days = [first_day + timedelta(days=n) for n in range((last_day - first_day).days + 1)]
    months = sorted({day.replace(day=1) for day in days})
    monthly = month_targets(monthly_need, lines, months, start_month)
    pace = {}
    for day in days:
        month = day.replace(day=1)
        length = calendar.monthrange(day.year, day.month)[1]
        target = monthly[month]["target"]
        pace[day] = {"target": (target or _ZERO) / length, "covered": monthly[month]["covered"] / length}
    return pace


def spread_by_bucket(by_month: dict[date, Decimal], granularity: str, starts: list[date]) -> dict[date, Decimal]:
    """{bucket start: €} of monthly amounts spread evenly over the days of their month, summed per bucket,
    so a week gets its share of each month it touches. By the month each bucket keeps its month's amount."""
    spread = {start: _ZERO for start in starts}
    day, last = starts[0], bucket_end(granularity, starts[-1])
    while day <= last:
        amount = by_month.get(day.replace(day=1))
        if amount:
            spread[bucket_start(granularity, day)] += amount / calendar.monthrange(day.year, day.month)[1]
        day += timedelta(days=1)
    return spread


def assumed_new_sales(monthly: Decimal, paying_months: int | None, delay: int, campaign: int | None,
                      today: date, granularity: str, starts: list[date]) -> tuple[dict[date, Decimal], dict[date, Decimal]]:
    """({bucket start: € booked}, {bucket start: € paid}) of the possible new sales the plan assumes: one
    booking of `monthly` euros each month from next month on, for `campaign` months (None: no end), each
    paying `monthly` a month for `paying_months` months (None: for ever) from `delay` months after it is
    booked. Each month's amounts are spread over its days, so by the week each week gets its share."""
    first_booking = first_booking_month(today)
    booked, paid = {}, {}
    month, last = starts[0].replace(day=1), bucket_end(granularity, starts[-1]).replace(day=1)
    while month <= last:
        index = month_index(first_booking, month)
        if index >= 0:
            if campaign is None or index < campaign:
                booked[month] = Decimal(monthly)
            paid[month] = Decimal(monthly) * live_bookings(index, paying_months, delay, campaign)
        month = shift_months(month, 1)
    return spread_by_bucket(booked, granularity, starts), spread_by_bucket(paid, granularity, starts)
