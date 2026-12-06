"""Windows and pace for the contract-flow graphs: pure date and money arithmetic."""
from datetime import date
from decimal import Decimal

import pytest

from gcrm.flow_math import (
    DEFAULT_FLOW,
    FLOW_RANGES,
    assumed_new_sales,
    bucket_end,
    bucket_start,
    buckets_back,
    daily_pace,
    flow_buckets,
    shift_bucket,
    spread_by_bucket,
)

D = Decimal
TODAY = date(2026, 11, 18)          # a Wednesday


def test_the_first_three_ranges_are_three_months_a_year_and_the_whole_business():
    assert FLOW_RANGES[:3] == ("3m", "year", "all") and DEFAULT_FLOW in FLOW_RANGES


def test_bucket_boundaries():
    assert bucket_start("week", date(2026, 11, 18)) == date(2026, 11, 16)          # the Monday
    assert bucket_start("week", date(2026, 11, 16)) == date(2026, 11, 16)
    assert bucket_start("month", date(2026, 11, 18)) == date(2026, 11, 1)
    assert bucket_start("year", date(2026, 11, 18)) == date(2026, 1, 1)
    assert bucket_end("week", date(2026, 11, 16)) == date(2026, 11, 22)
    assert bucket_end("month", date(2026, 2, 1)) == date(2026, 2, 28)
    assert bucket_end("month", date(2028, 2, 1)) == date(2028, 2, 29)
    assert bucket_end("year", date(2026, 1, 1)) == date(2026, 12, 31)
    with pytest.raises(ValueError):
        bucket_start("day", TODAY)


FIRST = date(2025, 6, 1)              # the business's first month, well before the windows


def test_three_months_is_thirteen_weeks_starting_with_this_week():
    granularity, starts = flow_buckets("3m", TODAY, FIRST)
    assert granularity == "week" and len(starts) == 13
    assert starts[0] == date(2026, 11, 16) and starts[-1] == date(2027, 2, 8)
    assert all(s.weekday() == 0 for s in starts) and starts == sorted(starts)


def test_three_months_slid_back_twelve_weeks_ends_with_this_week():
    granularity, starts = flow_buckets("3m", TODAY, FIRST, back=12)
    assert granularity == "week" and len(starts) == 13
    assert starts[0] == date(2026, 8, 24) and starts[-1] == date(2026, 11, 16)
    assert all(s.weekday() == 0 for s in starts) and starts == sorted(starts)


def test_a_year_is_twelve_months_starting_with_this_month():
    granularity, starts = flow_buckets("year", TODAY, FIRST)
    assert granularity == "month" and len(starts) == 12
    assert starts[0] == date(2026, 11, 1) and starts[-1] == date(2027, 10, 1)


def test_a_year_slid_back_eleven_months_ends_with_this_month():
    granularity, starts = flow_buckets("year", TODAY, FIRST, back=11)
    assert starts[0] == date(2025, 12, 1) and starts[-1] == date(2026, 11, 1)


def test_a_window_slides_back_no_further_than_the_first_month_and_never_forward():
    assert flow_buckets("3m", TODAY, date(2026, 10, 1), back=500)[1][0] == date(2026, 9, 28)    # the week of 1 October
    assert flow_buckets("year", TODAY, FIRST, back=500)[1][0] == FIRST
    assert flow_buckets("3m", TODAY, FIRST, back=-3)[1][0] == date(2026, 11, 16)
    assert flow_buckets("3m", TODAY, None, back=5)[1][0] == date(2026, 11, 16)               # nothing to go back to


def test_how_far_a_window_can_slide_back():
    assert buckets_back("week", TODAY, date(2026, 10, 1)) == 7                               # 28 September to 16 November
    assert buckets_back("month", TODAY, FIRST) == 17
    assert buckets_back("year", TODAY, FIRST) == 1
    assert buckets_back("month", TODAY, None) == 0 and buckets_back("month", TODAY, date(2027, 3, 1)) == 0


def test_shifting_a_bucket_moves_by_weeks_months_or_years():
    assert shift_bucket("week", date(2026, 11, 16), -2) == date(2026, 11, 2)
    assert shift_bucket("month", date(2026, 11, 1), 3) == date(2027, 2, 1)
    assert shift_bucket("year", date(2026, 1, 1), -1) == date(2025, 1, 1)


def test_the_whole_business_runs_from_its_first_month_to_this_month():
    granularity, starts = flow_buckets("all", TODAY, first_month=date(2026, 10, 17))
    assert granularity == "month" and starts == [date(2026, 10, 1), date(2026, 11, 1)]


def test_without_a_first_month_the_whole_business_is_just_this_month_and_a_future_start_is_clamped():
    assert flow_buckets("all", TODAY) == ("month", [date(2026, 11, 1)])
    assert flow_buckets("all", TODAY, first_month=date(2027, 3, 1)) == ("month", [date(2026, 11, 1)])


def test_a_long_history_is_shown_by_year():
    granularity, starts = flow_buckets("all", TODAY, first_month=date(2020, 3, 1))
    assert granularity == "year" and starts == [date(y, 1, 1) for y in range(2020, 2027)]
    granularity, starts = flow_buckets("all", TODAY, first_month=date(2022, 12, 1))   # exactly 48 months
    assert granularity == "month" and len(starts) == 48


def test_an_unknown_range_is_refused():
    with pytest.raises(ValueError):
        flow_buckets("decade", TODAY)


SUPPORT = {"amount_eur": D("1500"), "covers_from": date(2026, 10, 1), "payments": 6, "confirmed": True}


def _sum(pace, field, first, last):
    days = [d for d in pace if first <= d <= last]
    return sum((pace[d][field] for d in days), D("0"))


def test_the_target_and_the_covering_income_are_spread_evenly_over_the_days_of_each_month():
    pace = daily_pace(D("5000"), [SUPPORT], date(2026, 10, 1), date(2026, 10, 1), date(2026, 11, 30))
    assert len(pace) == 61
    assert _sum(pace, "target", date(2026, 10, 1), date(2026, 10, 31)).quantize(D("0.01")) == D("5000.00")
    assert _sum(pace, "target", date(2026, 11, 1), date(2026, 11, 30)).quantize(D("0.01")) == D("5000.00")
    assert _sum(pace, "covered", date(2026, 10, 1), date(2026, 11, 30)).quantize(D("0.01")) == D("3000.00")
    assert pace[date(2026, 11, 5)]["target"].quantize(D("0.01")) == D("166.67")          # 5000 / 30 days


def test_days_before_the_business_started_have_no_target():
    pace = daily_pace(D("5000"), [], date(2026, 10, 1), date(2026, 9, 28), date(2026, 10, 2))
    assert [pace[date(2026, 9, d)]["target"] for d in (28, 29, 30)] == [D("0")] * 3
    assert pace[date(2026, 10, 1)]["target"] > 0


def test_a_partial_range_gives_only_the_days_asked_for():
    pace = daily_pace(D("3100"), [], None, date(2026, 10, 10), date(2026, 10, 12))
    assert sorted(pace) == [date(2026, 10, 10), date(2026, 10, 11), date(2026, 10, 12)]
    assert pace[date(2026, 10, 10)]["target"] == D("100")                                 # 3100 / 31 days


def test_without_a_need_the_target_is_zero_but_income_still_counts_and_unconfirmed_income_does_not():
    maybe = {**SUPPORT, "confirmed": False}
    pace = daily_pace(None, [SUPPORT, maybe], None, date(2026, 10, 1), date(2026, 10, 31))
    assert _sum(pace, "target", date(2026, 10, 1), date(2026, 10, 31)) == D("0")
    assert _sum(pace, "covered", date(2026, 10, 1), date(2026, 10, 31)).quantize(D("0.01")) == D("1500.00")


def test_the_outlook_is_a_further_range_and_not_the_default():
    assert FLOW_RANGES == ("3m", "year", "all", "outlook") and DEFAULT_FLOW == "3m"


def test_the_outlook_runs_monthly_from_the_first_month_of_the_business_to_twelve_months_ahead():
    granularity, starts = flow_buckets("outlook", TODAY, first_month=date(2026, 10, 17))
    assert granularity == "month" and starts[0] == date(2026, 10, 1) and starts[-1] == date(2027, 11, 1)
    assert len(starts) == 14 and date(2026, 11, 1) in starts


def test_the_outlook_without_a_first_month_is_this_month_and_the_twelve_after_it():
    granularity, starts = flow_buckets("outlook", TODAY)
    assert granularity == "month" and starts[0] == date(2026, 11, 1) and len(starts) == 13 and starts[-1] == date(2027, 11, 1)


def test_the_outlook_looks_back_at_most_two_years():
    _, starts = flow_buckets("outlook", TODAY, first_month=date(2015, 1, 1))
    assert starts[0] == date(2024, 12, 1) and len(starts) == 24 + 12
    _, near = flow_buckets("outlook", TODAY, first_month=date(2025, 1, 1))
    assert near[0] == date(2025, 1, 1)


def test_a_monthly_amount_is_spread_over_the_days_of_its_month_and_summed_per_week():
    starts = [date(2026, 11, 23), date(2026, 11, 30), date(2026, 12, 7)]
    spread = spread_by_bucket({date(2026, 11, 1): D(3000), date(2026, 12, 1): D(3100)}, "week", starts)
    assert spread[date(2026, 11, 23)] == D(700)                               # 23-29 November: 7 of 30 days
    assert spread[date(2026, 11, 30)].quantize(D("0.01")) == D("700.00")     # 30 November (100) + 1-6 December (600)
    assert spread[date(2026, 12, 7)] == D(700)
    by_month = spread_by_bucket({date(2026, 11, 1): D(1000)}, "month", [date(2026, 11, 1), date(2026, 12, 1)])
    assert by_month[date(2026, 11, 1)].quantize(D("0.01")) == D("1000.00") and by_month[date(2026, 12, 1)] == 0


def test_the_assumed_new_sales_are_booked_from_next_month_and_paid_after_the_delay():
    months = [date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)]
    booked, paid = assumed_new_sales(D(1000), 3, 1, 2, TODAY, "month", months)       # 3 payments, a month later, a 2-month campaign
    assert [booked[m].quantize(D(1)) for m in months] == [0, 1000, 1000, 0]
    assert [paid[m].quantize(D(1)) for m in months] == [0, 0, 1000, 2000]             # January: December's; February: both


def test_by_the_week_the_assumed_new_sales_are_a_share_of_each_month():
    weeks = [date(2026, 11, 30) + (date(2026, 12, 7) - date(2026, 11, 30)) * n for n in range(6)]
    booked, _paid = assumed_new_sales(D(3100), 1, 1, None, date(2026, 12, 2), "week", weeks)
    assert booked[weeks[0]] == 0                                              # December is this month: nothing booked yet
    assert booked[weeks[4]].quantize(D("0.01")) == D("300.00")                # 28 Dec - 3 Jan: 3 January days of 31, at 100 a day
    assert booked[weeks[5]].quantize(D("0.01")) == D("700.00")                # 4-10 January
    assert sum(booked.values()).quantize(D("0.01")) == D("1000.00")           # the window ends on 10 January
