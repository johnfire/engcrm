"""Contract flow: how much business was entered when, the running total, and money in against the target.

Everything the owner has entered at "expected" or above counts (expected, booked, contracted,
collected); cancelled money is left out. A sale sits in the bucket (week, month or year) of the
day it was entered: the date it was won (`won_on`), or the day it was recorded if "date won" lies in
the future (a payment day typed into it still counts from now). A contract paid in monthly payments is
one deal, entered once, in the bucket of that day. Money in is the sales collected, on the day the money came in,
plus the confirmed other income, spread over the days of the months it covers; the target is the
plan's monthly need spread the same way, up to today.

The outlook adds twelve months ahead, and 3 months and 1 year start with this week or month and look
ahead (unless slid back into the past). Their projection is not a guess about deals not yet won: it is
what is already scheduled, period by period — what has been collected, plus every unreceived sale on
its due day (a late payment counts in the current period), plus the confirmed other income for the
months it covers. A sale with no due day cannot be placed and is reported apart. The possible new
sales the plan assumes are drawn on top, apart. Run inside the workspace's scope.
"""
from datetime import date
from decimal import Decimal

from gcrm.db.connection import db
from gcrm.flow_math import (
    AHEAD_RANGES,
    assumed_new_sales,
    bucket_end,
    bucket_start,
    buckets_back,
    daily_pace,
    flow_buckets,
    shift_bucket,
)
from gcrm.forecast_math import first_booking_month, month_targets, new_sales_in_year
from gcrm.tools.income_plan import get_plan
from gcrm.tools.revenue import live_sales_sql

ENTERED_STATUSES = ("expected", "booked", "contracted", "collected")
_STATUS_LIST = ", ".join(f"'{status}'" for status in ENTERED_STATUSES)     # constants, never input
_ZERO = Decimal("0")
_CENT = Decimal("0.01")
ENTERED_ON = "LEAST(s.won_on, s.created_at::date)"     # a future "date won" counts from the day it was recorded


def _first_sale_month(cur, workspace_id: int, offer: str | None) -> date | None:
    scope, params = live_sales_sql(workspace_id, offer)
    cur.execute(f"SELECT MIN({ENTERED_ON}) AS first {scope} AND s.status IN ({_STATUS_LIST})", params)
    first = cur.fetchone()["first"]
    return first.replace(day=1) if first else None


def _scheduled_sales(cur, scope: str, params: list, today: date, granularity: str) -> tuple[dict[date, Decimal], dict]:
    """({bucket start: € still to arrive}, {"count", "total", "items"} of the unreceived sales with no due day)
    for a range that looks ahead. A sale received on a day still to come counts on that day. A payment whose
    due day has passed counts in the current week or month: it is still expected, so it is not left in the
    past. The sales with no due day cannot be placed: each is listed (who, how much, which status) so it can be fixed."""
    cur.execute(                                                    # granularity is one of three constants
        f"SELECT date_trunc('{granularity}', due)::date AS bucket, SUM(amount) AS eur FROM ("
        "  SELECT s.amount_eur AS amount, CASE WHEN s.status = 'collected' THEN s.collected_on ELSE s.expected_on END AS due "
        f"  {scope} AND s.status IN ({_STATUS_LIST}) AND (s.status <> 'collected' OR s.collected_on > %s)"
        ") x WHERE due IS NOT NULL GROUP BY 1",
        [*params, today],
    )
    current = bucket_start(granularity, today)
    scheduled: dict[date, Decimal] = {}
    for row in cur.fetchall():
        bucket = max(row["bucket"], current)
        scheduled[bucket] = scheduled.get(bucket, _ZERO) + Decimal(row["eur"])
    cur.execute(
        "SELECT s.id AS sale_id, s.deal_id, s.status, s.amount_eur, s.description, c.id AS organization_id, "
        f"c.name AS organization_name, p.id AS person_id, p.name AS person_name {scope} "
        "AND s.status IN ('expected', 'booked', 'contracted') AND s.expected_on IS NULL ORDER BY s.won_on, s.id",
        params,
    )
    items = [{**dict(row), "amount_eur": Decimal(row["amount_eur"])} for row in cur.fetchall()]
    return scheduled, {"count": len(items), "total": sum((item["amount_eur"] for item in items), _ZERO), "items": items}


def _year_known(starts: list[date], this_month: date, collected_by_day: dict, scheduled: dict, plan: dict) -> dict[int, Decimal]:
    """{year: €} of what is already received or scheduled in each calendar year the outlook reaches from this
    month on, plus the confirmed other income covering that year: the part of "where the year is heading"
    that needs no assumption."""
    totals = {}
    for year in {start.year for start in starts if start >= this_month}:
        months = [date(year, month, 1) for month in range(1, 13)]
        covered = month_targets(plan["monthly_need"], plan["other_income"], months, plan["start_month"])
        totals[year] = (sum((euros for day, euros in collected_by_day.items() if day.year == year), _ZERO)
                        + sum((scheduled.get(month, _ZERO) for month in months), _ZERO)
                        + sum((covered[month]["covered"] for month in months), _ZERO))
    return totals


def get_contract_flow(workspace_id: int, range_key: str, today: date | None = None, offer: str | None = None,
                      back: int = 0) -> dict:
    """{"range", "granularity", "has_target", "today", "current", "back", "max_back", "undated", "buckets": [...]}
    for the range ("3m", "year", "all" or "outlook"); "3m" and "year" start `back` weeks or months before
    this one (held between 0 and the first month of the business, `max_back`). A bucket: start, end,
    future (it begins after today), entered {status: €}, entered_total, deals, cumulative (everything entered
    up to the end of the bucket, including before the window), sales_in, other_in, money_in, target, and the
    running cum_money_in / cum_target from the start of the window (None for a future bucket's money in; the
    target of a future bucket is its whole period's). The ranges that look ahead (outlook, "3m", "year") give
    each bucket projection (running, period end; None before the previous period), proj_sales (still to
    arrive in the period) and proj_other (other income covering it); `undated` counts the sales with no due
    day. With possible new sales in the plan, new_booked is the share of them booked in the bucket,
    with_new the projection plus what they have paid by then, and won_with_new the running total plus what
    has been booked by then (from the current period on). Raises ValueError for a range it does not know."""
    today = today or date.today()
    plan = get_plan()
    outlook = range_key == "outlook"
    ahead = outlook or range_key in AHEAD_RANGES                   # these draw the time still to come
    with db() as conn:
        cur = conn.cursor()
        first_month = None
        if range_key in ("all", "outlook"):
            first_month = plan["start_month"] or _first_sale_month(cur, workspace_id, offer)
        elif range_key in AHEAD_RANGES:                     # the slider reaches the earliest of the plan and the sales
            known = [month for month in (plan["start_month"], _first_sale_month(cur, workspace_id, offer)) if month]
            first_month = min(known) if known else None
        granularity, starts = flow_buckets(range_key, today, first_month, back)
        window_start = starts[0]
        last_day = bucket_end(granularity, starts[-1]) if ahead else today
        seen_until = min(today, last_day)                          # a window slid into the past ends before today
        scope, params = live_sales_sql(workspace_id, offer)
        bucket = f"date_trunc('{granularity}', {ENTERED_ON})::date"             # granularity is one of three constants
        entered_in_window = f"{scope} AND s.status IN ({_STATUS_LIST}) AND {ENTERED_ON} BETWEEN %s AND %s"
        cur.execute(f"SELECT {bucket} AS b, s.status, SUM(s.amount_eur) AS eur {entered_in_window} GROUP BY 1, 2",
                    [*params, window_start, seen_until])
        entered_rows = cur.fetchall()
        cur.execute(f"SELECT {bucket} AS b, COUNT(DISTINCT COALESCE(s.series_id::text, s.id::text)) AS n "
                    f"{entered_in_window} GROUP BY 1", [*params, window_start, seen_until])
        deals = {row["b"]: row["n"] for row in cur.fetchall()}
        cur.execute(f"SELECT COALESCE(SUM(s.amount_eur), 0) AS eur {scope} AND s.status IN ({_STATUS_LIST}) "
                    f"AND {ENTERED_ON} < %s", [*params, window_start])
        base = Decimal(cur.fetchone()["eur"])
        cur.execute(f"SELECT s.collected_on AS d, SUM(s.amount_eur) AS eur {scope} AND s.status = 'collected' "
                    "AND s.collected_on BETWEEN %s AND %s GROUP BY 1", [*params, window_start, seen_until])
        collected_by_day = {row["d"]: Decimal(row["eur"]) for row in cur.fetchall()}
        scheduled, undated = _scheduled_sales(cur, scope, params, today, granularity) if ahead else ({}, None)
    entered: dict[date, dict] = {}
    for row in entered_rows:
        entered.setdefault(row["b"], {status: _ZERO for status in ENTERED_STATUSES})[row["status"]] = Decimal(row["eur"])
    pace = daily_pace(plan["monthly_need"], plan["other_income"], plan["start_month"], window_start, last_day)
    per_bucket: dict[date, dict] = {start: {"sales": _ZERO, "other": _ZERO, "target": _ZERO, "other_full": _ZERO,
                                            "target_full": _ZERO} for start in starts}
    for day, share in pace.items():
        slot = per_bucket[bucket_start(granularity, day)]
        slot["other_full"] += share["covered"]
        slot["target_full"] += share["target"]
        if day <= today:
            slot["other"] += share["covered"]
            slot["target"] += share["target"]
    for day, euros in collected_by_day.items():
        per_bucket[bucket_start(granularity, day)]["sales"] += euros
    collected_total = sum(collected_by_day.values(), _ZERO)
    current = bucket_start(granularity, today)
    previous = shift_bucket(granularity, current, -1)
    this_month = today.replace(day=1)
    expected_new = (plan["expected_new_monthly"] or None) if ahead else None             # 0 draws nothing
    paying_months, delay = plan["expected_new_months"], plan["expected_new_delay"]          # None: for ever
    campaign = plan["expected_new_campaign"]                                               # None: it never stops
    booked_new, paid_new = (assumed_new_sales(expected_new, paying_months, delay, campaign, today, granularity, starts)
                            if expected_new else ({}, {}))
    year_known = _year_known(starts, this_month, collected_by_day, scheduled, plan) if outlook and expected_new else {}
    buckets, running, money_in = [], base, _ZERO
    target, target_seen = _ZERO, _ZERO                   # the target through each bucket's end, and through today
    other_through, scheduled_through, paid_through, booked_through = _ZERO, _ZERO, _ZERO, _ZERO
    for start in starts:
        by_status = entered.get(start, {status: _ZERO for status in ENTERED_STATUSES})
        total = sum(by_status.values(), _ZERO)
        running += total
        flows = per_bucket[start]
        future = start > today
        money_in += flows["sales"] + flows["other"]
        target += flows["target_full"]
        target_seen += flows["target"]
        whole = outlook or future                         # the outlook counts this month's target whole
        bucket = {
            "start": start, "end": bucket_end(granularity, start), "future": future,
            "entered": by_status, "entered_total": total, "deals": deals.get(start, 0), "cumulative": running,
            "sales_in": None if future else flows["sales"].quantize(_CENT),
            "other_in": None if future else flows["other"].quantize(_CENT),
            "money_in": None if future else (flows["sales"] + flows["other"]).quantize(_CENT),
            "target": (flows["target_full"] if whole else flows["target"]).quantize(_CENT),
            "cum_money_in": None if future else money_in.quantize(_CENT),
            "cum_target": (target if whole else target_seen).quantize(_CENT),
            "projection": None, "proj_sales": None, "proj_other": None, "with_new": None,
            "new_booked": None, "won_with_new": None, "year_known": None, "year_new": None, "year_total": None,
        }
        if outlook and expected_new and start >= this_month:      # where the calendar year of this month is heading
            first_booking = first_booking_month(today)
            new_in_year = new_sales_in_year(expected_new, paying_months, delay, first_booking, start, start.year, campaign)
            bucket.update(year_known=year_known[start.year].quantize(_CENT), year_new=new_in_year.quantize(_CENT),
                          year_total=(year_known[start.year] + new_in_year).quantize(_CENT))
        if ahead:
            other_through += flows["other_full"]
            scheduled_through += scheduled.get(start, _ZERO)
            paid_through += paid_new.get(start, _ZERO)
            booked_through += booked_new.get(start, _ZERO)
            bucket["proj_sales"] = scheduled.get(start, _ZERO).quantize(_CENT)
            bucket["proj_other"] = flows["other_full"].quantize(_CENT)
            if start >= current:
                bucket["projection"] = (collected_total + other_through + scheduled_through).quantize(_CENT)
            elif start == previous:
                bucket["projection"] = bucket["cum_money_in"]              # joins the projection to what really came in
            if expected_new:
                bucket["new_booked"] = booked_new[start].quantize(_CENT)
                if start >= current:
                    bucket["with_new"] = (bucket["projection"] + paid_through).quantize(_CENT)
                    bucket["won_with_new"] = (running + booked_through).quantize(_CENT)
                elif start == previous:
                    bucket["with_new"], bucket["won_with_new"] = bucket["projection"], running
        buckets.append(bucket)
    max_back = buckets_back(granularity, today, first_month) if range_key in AHEAD_RANGES else 0
    return {"range": range_key, "granularity": granularity, "today": today, "current": current,
            "back": max(0, min(back, max_back)), "max_back": max_back, "undated": undated,
            "expected_new": expected_new, "expected_new_months": paying_months,
            "expected_new_delay": delay,
            "expected_new_campaign": campaign, "has_target": plan["monthly_need"] is not None, "buckets": buckets}
