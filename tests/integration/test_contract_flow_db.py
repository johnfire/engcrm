"""Contract flow on the real schema: what was entered when, the running total, and money in against the
target, per week, month or year — for the right workspace only."""
from datetime import date
from decimal import Decimal

import pytest

from gcrm.db.connection import db
from gcrm.tools.contract_flow import get_contract_flow
from gcrm.tools.db_organizations import save_organization
from gcrm.tools.db_people import save_person
from gcrm.tools.deal_money import add_deal_sale, set_sale_status
from gcrm.tools.deal_records import add_deal, get_deals
from gcrm.tools.income_plan import (
    add_other_income,
    get_plan,
    save_expected_new_sales,
    save_monthly_need,
)
from gcrm.workspace_context import workspace_scope

pytestmark = pytest.mark.integration
D = Decimal
TODAY = date(2026, 11, 18)


def _deal(owner, owner_id, slug="consulting"):
    return next(d["id"] for d in get_deals(owner, owner_id) if d["offer_slug"] == slug)


@pytest.fixture
def world(clean_database, monkeypatch):
    monkeypatch.setattr("gcrm.tools.db_organizations.geocode", lambda city, country: None)
    monkeypatch.setattr("gcrm.tools.db_people.geocode", lambda city, country: None)
    with db() as connection:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM workspaces WHERE slug = 'default'")
        first = cursor.fetchone()["id"]
        cursor.execute("INSERT INTO workspaces (slug, name) VALUES ('other-customer', 'Other') "
                       "ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name RETURNING id")
        second = cursor.fetchone()["id"]
    with workspace_scope(first):
        school = save_organization("VHS Musterstadt", "Augsburg", source="test_fixture")
        gone = save_organization("Deleted Firm", "Bonn", source="test_fixture")
        deal = _deal("organization", school)
        add_deal_sale(deal, "100", date(2026, 8, 20), "before the business", first, status="collected", collected_on=date(2026, 8, 25))
        add_deal_sale(deal, "600", date(2026, 10, 5), "first job", first, status="collected", collected_on=date(2026, 10, 20))
        add_deal_sale(deal, "2400", date(2026, 11, 3), "courses", first, status="booked", expected_on=date(2027, 2, 1), months=4)
        add_deal_sale(deal, "1000", date(2026, 11, 10), "maybe", first, status="expected", expected_on=date(2027, 6, 1))
        lost = add_deal_sale(deal, "900", date(2026, 11, 2), "fell through", first, status="booked")
        set_sale_status(deal, lost, "cancelled", workspace_id=first)
        solo = save_person("Pat Freelancer", source="test_fixture")
        with db() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT offer_id_for(NULL, 'consulting') AS id")
            own = add_deal("person", solo, cursor.fetchone()["id"])
        add_deal_sale(own, "300", date(2026, 11, 12), "coaching", first, status="contracted", expected_on=date(2026, 11, 28))
        add_deal_sale(_deal("organization", gone), "777", date(2026, 11, 6), "x", first, status="collected", collected_on=date(2026, 11, 7))
        with db() as connection:
            connection.cursor().execute("UPDATE contacts SET deleted_at = NOW() WHERE id = %s", (gone,))
        save_monthly_need(D("5000"), start_month=date(2026, 10, 1))
        add_other_income("Support payment", D("1500"), date(2026, 11, 1), 6, True, covers_from=date(2026, 10, 1))
    with workspace_scope(second):
        other = save_organization("Kessler Logistik", "Ulm", source="test_fixture")
        add_deal_sale(_deal("organization", other), "99999", date(2026, 11, 4), "big", second, status="collected",
                      collected_on=date(2026, 11, 5))
    with db() as connection:                    # the tests must not depend on the day they run: entered on the day won
        connection.cursor().execute("UPDATE sales SET created_at = won_on::timestamptz")
    return {"first": first, "second": second}


def _flow(world, range_key="all", workspace="first", offer=None, back=0):
    with workspace_scope(world[workspace]):
        return get_contract_flow(world[workspace], range_key, TODAY, offer, back)


def _bucket(flow, start):
    return next(b for b in flow["buckets"] if b["start"] == start)


def test_the_whole_business_by_month_counts_expected_and_everything_above_it_and_not_cancelled(world):
    flow = _flow(world)
    assert flow["granularity"] == "month" and [b["start"] for b in flow["buckets"]] == [date(2026, 10, 1), date(2026, 11, 1)]
    october, november = flow["buckets"]
    assert october["entered"]["collected"] == D("600") and october["entered_total"] == D("600") and october["deals"] == 1
    assert (november["entered"]["booked"], november["entered"]["expected"], november["entered"]["contracted"]) == \
        (D("2400"), D("1000"), D("300"))
    assert november["entered_total"] == D("3700")          # the 900 that fell through, the other workspace and the deleted firm are not here
    assert november["deals"] == 3                          # the four monthly payments are one contract: one deal


def test_the_running_total_starts_from_everything_entered_before_the_window(world):
    october, november = _flow(world)["buckets"]
    assert october["cumulative"] == D("700") and november["cumulative"] == D("4400")      # 100 was won in August


def test_three_months_is_weekly_and_the_running_total_still_includes_older_sales(world):
    flow = _flow(world, "3m", back=12)                                     # slid back so it ends with this week
    assert flow["granularity"] == "week" and len(flow["buckets"]) == 13 and flow["buckets"][0]["start"] == date(2026, 8, 24)
    assert _bucket(flow, date(2026, 10, 5))["entered_total"] == D("600")
    assert (_bucket(flow, date(2026, 11, 2))["entered_total"], _bucket(flow, date(2026, 11, 2))["deals"]) == (D("2400"), 1)
    assert (_bucket(flow, date(2026, 11, 9))["entered_total"], _bucket(flow, date(2026, 11, 9))["deals"]) == (D("1300"), 2)
    assert flow["buckets"][0]["cumulative"] == D("100")                   # the August sale sits in its own week
    assert flow["buckets"][-1]["cumulative"] == D("4400")


def test_a_year_is_twelve_months(world):
    flow = _flow(world, "year", back=11)                                   # held at 3: the month of the first sale, August
    assert flow["granularity"] == "month" and len(flow["buckets"]) == 12
    assert flow["buckets"][0]["start"] == date(2026, 8, 1) and flow["buckets"][-1]["cumulative"] == D("4400")


def test_money_in_is_collected_sales_plus_the_other_income_covering_each_period_against_the_target_pace(world):
    flow = _flow(world)
    october, november = flow["buckets"]
    assert flow["has_target"] is True
    assert (october["sales_in"], october["other_in"], october["money_in"]) == (D("600"), D("1500.00"), D("2100.00"))
    assert october["target"].quantize(D("0.01")) == D("5000.00")
    # November only up to today, the 18th: 18 of 30 days
    assert november["sales_in"] == D("0") and november["other_in"].quantize(D("0.01")) == D("900.00")
    assert november["target"].quantize(D("0.01")) == D("3000.00")
    assert november["cum_money_in"].quantize(D("0.01")) == D("3000.00") and november["cum_target"].quantize(D("0.01")) == D("8000.00")


def test_three_months_money_in_adds_up_the_same_way_week_by_week(world):
    last = _flow(world, "3m", back=12)["buckets"][-1]
    assert last["cum_money_in"].quantize(D("0.01")) == D("3100.00")        # 100 + 600 collected, 1500 + 900 other income
    assert last["cum_target"].quantize(D("0.01")) == D("8000.00")          # nothing before the business started


def test_the_offer_filter_limits_the_sales_but_not_the_plan(world):
    flow = _flow(world, offer="learnwohl")
    assert all(b["entered_total"] == D("0") and b["cumulative"] == D("0") for b in flow["buckets"])
    assert flow["buckets"][0]["other_in"].quantize(D("0.01")) == D("1500.00") and flow["has_target"] is True


def test_another_workspace_sees_only_its_own_money_and_no_target_without_a_plan(world):
    flow = _flow(world, workspace="second")
    assert flow["has_target"] is False
    (only,) = flow["buckets"]                                              # no plan, no sales before November: just this month
    assert only["entered_total"] == D("99999") and only["sales_in"] == D("99999") and only["target"] == D("0")
    assert "99999" not in str(_flow(world)) and "Kessler" not in str(_flow(world))


def test_an_unknown_range_is_refused(world):
    with workspace_scope(world["first"]), pytest.raises(ValueError):
        get_contract_flow(world["first"], "decade", TODAY, None)


def _extra_sales(world):
    """A booked payment that was due on 30 October and has not arrived, and one booked sale with no due day."""
    with workspace_scope(world["first"]):
        with db() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT d.id FROM deals d JOIN offers o ON o.id = d.offer_id JOIN contacts c ON c.id = d.contact_id "
                           "WHERE c.name = 'VHS Musterstadt' AND o.slug = 'consulting'")
            deal = cursor.fetchone()["id"]
        add_deal_sale(deal, "400", date(2026, 10, 12), "late payer", world["first"], status="booked", expected_on=date(2026, 10, 30))
        add_deal_sale(deal, "500", date(2026, 11, 12), "no date yet", world["first"], status="booked")


def _outlook(world, workspace="first", offer=None):
    return _flow(world, "outlook", workspace, offer)


def test_the_outlook_runs_monthly_from_the_first_month_to_twelve_months_ahead_and_marks_the_future(world):
    flow = _outlook(world)
    assert flow["granularity"] == "month" and flow["range"] == "outlook"
    starts = [b["start"] for b in flow["buckets"]]
    assert starts[0] == date(2026, 10, 1) and starts[-1] == date(2027, 11, 1) and len(starts) == 14
    assert [b["future"] for b in flow["buckets"]] == [False, False] + [True] * 12
    assert flow["buckets"][1]["end"] == date(2026, 11, 30)                     # a bucket keeps its true last day


def test_money_in_so_far_stops_at_today_and_the_past_months_are_unchanged(world):
    flow = _outlook(world)
    october, november, december = flow["buckets"][:3]
    assert (october["cum_money_in"], november["cum_money_in"]) == (D("2100.00"), D("3000.00"))
    assert december["cum_money_in"] is None and december["money_in"] is None and december["sales_in"] is None
    assert (october["entered_total"], november["entered_total"], december["entered_total"]) == (D("600"), D("3700"), D("0"))


def test_the_projection_adds_scheduled_sales_by_due_day_and_covering_income_to_what_is_collected(world):
    _extra_sales(world)
    flow = _outlook(world)
    projection = {b["start"]: b["projection"] for b in flow["buckets"]}
    # collected so far 600; other income 1500 a month Oct to Mar; scheduled: person 300 (28 Nov) and the late 400 -> November,
    # the contract 600 a month Feb to May, the expected 1000 in June
    assert projection[date(2026, 10, 1)] == D("2100.00")                          # the last month already behind us: what really came in
    expected = {date(2026, 11, 1): D("4300"), date(2026, 12, 1): D("5800"), date(2027, 1, 1): D("7300"), date(2027, 2, 1): D("9400"),
                date(2027, 3, 1): D("11500"), date(2027, 4, 1): D("12100"), date(2027, 5, 1): D("12700"), date(2027, 6, 1): D("13700"),
                date(2027, 11, 1): D("13700")}
    for month, value in expected.items():
        assert projection[month].quantize(D("0.01")) == value, month


def test_a_payment_past_its_due_day_is_placed_in_this_month_and_one_without_a_due_day_is_listed_apart(world):
    _extra_sales(world)
    flow = _outlook(world)
    november = flow["buckets"][1]
    assert november["proj_sales"] == D("700")                                      # 300 contracted + the late 400
    assert flow["buckets"][0]["proj_sales"] == D("0")                              # October's late payment did not stay in October
    assert (flow["undated"]["count"], flow["undated"]["total"]) == (1, D("500"))


def test_the_target_runs_on_through_every_month_ahead(world):
    flow = _outlook(world)
    target = [b["cum_target"] for b in flow["buckets"]]
    assert target[0] == D("5000.00") and target[1] == D("10000.00")               # the whole of this month, not to date
    assert target[-1] == D("70000.00") and flow["has_target"] is True


def test_the_other_income_ends_when_it_ends(world):
    flow = _outlook(world)
    covered = [b["proj_other"] for b in flow["buckets"]]
    assert [c.quantize(D("0.01")) for c in covered[:7]] == [D("1500.00")] * 6 + [D("0.00")]      # Oct to Mar


def test_another_workspace_gets_its_own_outlook_without_a_target(world):
    flow = _outlook(world, workspace="second")
    assert flow["has_target"] is False and flow["undated"] == {"count": 0, "total": D("0"), "items": []}
    assert flow["buckets"][0]["start"] == date(2026, 11, 1) and len(flow["buckets"]) == 13
    assert flow["buckets"][0]["cum_money_in"] == D("99999.00") and flow["buckets"][-1]["projection"] == D("99999.00")
    assert "Brandt" not in str(_outlook(world)) and "Kessler" not in str(_outlook(world))


def test_the_offer_filter_removes_the_sales_but_not_the_other_income(world):
    _extra_sales(world)
    flow = _outlook(world, offer="learnwohl")
    assert all(b["proj_sales"] == D("0") for b in flow["buckets"]) and flow["undated"]["count"] == 0
    assert flow["buckets"][-1]["projection"].quantize(D("0.01")) == D("9000.00")        # six months of 1500, nothing else


def test_the_sales_with_no_due_day_are_listed_with_who_they_belong_to_so_they_can_be_fixed(world):
    with workspace_scope(world["first"]):
        with db() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT d.id AS deal, c.id AS contact FROM deals d JOIN offers o ON o.id = d.offer_id "
                           "JOIN contacts c ON c.id = d.contact_id WHERE c.name = 'VHS Musterstadt' AND o.slug = 'consulting'")
            org = cursor.fetchone()
            cursor.execute("SELECT d.id AS deal, p.id AS person FROM deals d JOIN people p ON p.id = d.person_id "
                           "WHERE p.name = 'Pat Freelancer'")
            person = cursor.fetchone()
        first = add_deal_sale(org["deal"], "800", date(2026, 11, 9), "Eckert", world["first"], status="expected")
        second = add_deal_sale(person["deal"], "250", date(2026, 11, 10), "coaching", world["first"], status="booked")
    flow = _outlook(world)
    items = flow["undated"]["items"]
    assert (flow["undated"]["count"], flow["undated"]["total"]) == (2, D("1050"))
    assert [(i["sale_id"], i["status"], i["amount_eur"]) for i in items] == [(first, "expected", D("800")), (second, "booked", D("250"))]
    assert items[0]["organization_id"] == org["contact"] and items[0]["organization_name"] == "VHS Musterstadt" and items[0]["person_id"] is None
    assert items[1]["person_id"] == person["person"] and items[1]["person_name"] == "Pat Freelancer" and items[1]["organization_id"] is None
    assert items[0]["deal_id"] == org["deal"] and items[0]["description"] == "Eckert"


def test_giving_an_undated_expected_sale_a_day_brings_it_into_the_projection(world):
    from gcrm.tools.deal_money import set_sale_due_day
    with workspace_scope(world["first"]):
        with db() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT d.id AS deal FROM deals d JOIN offers o ON o.id = d.offer_id JOIN contacts c ON c.id = d.contact_id "
                           "WHERE c.name = 'VHS Musterstadt' AND o.slug = 'consulting'")
            deal = cursor.fetchone()["deal"]
        sale = add_deal_sale(deal, "800", date(2026, 11, 9), "Eckert", world["first"], status="expected")
    before = _outlook(world)
    assert before["undated"]["count"] == 1 and before["undated"]["items"][0]["sale_id"] == sale
    with workspace_scope(world["first"]):
        assert set_sale_due_day(deal, sale, date(2027, 3, 10), world["first"]) == 1
    after = _outlook(world)
    assert after["undated"] == {"count": 0, "total": D("0"), "items": []}
    march = next(b for b in after["buckets"] if b["start"] == date(2027, 3, 1))
    march_before = next(b for b in before["buckets"] if b["start"] == date(2027, 3, 1))
    assert march["projection"] - march_before["projection"] == D("800")
    assert after["buckets"][-1]["projection"] - before["buckets"][-1]["projection"] == D("800")
    assert next(b for b in after["buckets"] if b["start"] == date(2027, 2, 1))["projection"] == \
        next(b for b in before["buckets"] if b["start"] == date(2027, 2, 1))["projection"]        # nothing earlier than its month moved


def _enter(world, amount, won_on, entered_on, *, months=1, status="expected", due=date(2027, 2, 28)):
    """A sale of the first workspace's VHS Musterstadt, entered (created) on `entered_on` with date won `won_on`.
    A future date won can no longer be typed (2026-11-28), but rows entered before that still carry one, so the
    sale is recorded on its entry day and `won_on` is then written straight into the row, as such a legacy row."""
    with workspace_scope(world["first"]):
        with db() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT d.id AS deal FROM deals d JOIN offers o ON o.id = d.offer_id JOIN contacts c ON c.id = d.contact_id "
                           "WHERE c.name = 'VHS Musterstadt' AND o.slug = 'consulting'")
            deal = cursor.fetchone()["deal"]
        add_deal_sale(deal, amount, entered_on, "test", world["first"], status=status, expected_on=due, months=months)
    with db() as connection:
        connection.cursor().execute("UPDATE sales SET created_at = %s::timestamptz, won_on = %s WHERE description = 'test'",
                                    (entered_on, won_on))


def test_a_sale_whose_date_won_lies_in_the_future_counts_from_the_day_it_was_entered(world):
    before = _flow(world)
    _enter(world, "1200", date(2027, 1, 31), date(2026, 11, 7), months=3)                # "won" 31 January, typed on 7 November
    flow = _flow(world)
    november_before, november = before["buckets"][1], flow["buckets"][1]
    assert november["entered_total"] - november_before["entered_total"] == D("1200") and november["entered"]["expected"] == D("2200")
    assert november["deals"] - november_before["deals"] == 1                              # a contract is one deal
    assert flow["buckets"][-1]["cumulative"] - before["buckets"][-1]["cumulative"] == D("1200")
    week = _bucket(_flow(world, "3m", back=12), date(2026, 11, 2))                                 # 7 November is a Saturday: the week of the 2nd
    assert (week["entered_total"], week["deals"]) == (D("3600"), 2)
    assert _flow(world)["buckets"][0]["entered_total"] == D("600")                        # October is untouched


def test_a_sale_whose_date_won_is_in_the_future_is_not_counted_before_the_day_it_was_entered(world):
    _enter(world, "700", date(2027, 1, 31), date(2026, 11, 19), months=1)                 # entered after "today" (18 November)
    flow = _flow(world)
    assert flow["buckets"][1]["entered_total"] == D("3700") and flow["buckets"][1]["deals"] == 3


def test_a_back_dated_sale_keeps_its_date_won(world):
    _enter(world, "700", date(2026, 10, 5), date(2026, 11, 7), months=1)                  # won in October, typed in November
    october, november = _flow(world)["buckets"]
    assert october["entered_total"] == D("1300") and november["entered_total"] == D("3700")


def test_without_an_expectation_there_is_no_new_sales_line(world):
    flow = _outlook(world)
    assert flow["expected_new"] is None and all(b["with_new"] is None for b in flow["buckets"])


def test_expected_new_sales_add_up_month_by_month_on_top_of_the_projection(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), 1, 0)
    flow = _outlook(world)
    assert flow["expected_new"] == D("1000.00")
    october, november, december = flow["buckets"][:3]
    assert october["with_new"] == october["projection"] == D("2100.00")           # the last month already behind us: what really came in
    assert november["with_new"] - november["projection"] == D("0.00")             # this month is not counted: the first booking is next month's
    assert december["with_new"] - december["projection"] == D("1000.00")
    last = flow["buckets"][-1]                                                    # November 2027 is the 12th month of bookings, from December
    assert last["start"] == date(2027, 11, 1) and last["with_new"] - last["projection"] == D("12000.00")
    steps = [b["with_new"] - b["projection"] for b in flow["buckets"][1:]]
    assert steps == [D("0.00")] + [D("1000.00") * n for n in range(1, 13)]


def test_the_expectation_never_changes_the_scheduled_projection_or_the_money_in(world):
    before = _outlook(world)
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), 1, 0)
    after = _outlook(world)
    assert [b["projection"] for b in before["buckets"]] == [b["projection"] for b in after["buckets"]]
    assert [b["cum_money_in"] for b in before["buckets"]] == [b["cum_money_in"] for b in after["buckets"]]
    assert [b["entered_total"] for b in before["buckets"]] == [b["entered_total"] for b in after["buckets"]]


def test_a_zero_expectation_draws_no_line_and_another_workspace_is_not_affected(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("0"))
    assert _outlook(world)["expected_new"] is None
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("500"))
    other = _outlook(world, workspace="second")
    assert other["expected_new"] is None and all(b["with_new"] is None for b in other["buckets"])


def _extra(flow):
    return [b["with_new"] - b["projection"] for b in flow["buckets"][1:]]


def test_a_booking_that_keeps_paying_for_three_months_stacks_up_then_levels_off(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), 3, 0)
    flow = _outlook(world)
    assert flow["expected_new_months"] == 3
    one, two, three, four, five = _extra(flow)[:5]
    # this month nothing; then months 1..4 of cumulative money: 1000, 3000, 6000, then each month adds 3 live bookings = 3000
    assert [one, two, three, four, five] == [D("0.00"), D("1000.00"), D("3000.00"), D("6000.00"), D("9000.00")]


def test_a_booking_that_pays_for_ever_grows_by_one_more_stream_every_month(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), None, 0)
    flow = _outlook(world)
    assert flow["expected_new_months"] is None
    extra = _extra(flow)
    assert extra[:4] == [D("0.00"), D("1000.00"), D("3000.00"), D("6000.00")]
    assert extra[-1] == D("1000.00") * 12 * 13 / 2                                       # 12 months of bookings: 1000 * k(k+1)/2


def test_one_month_is_the_one_off_version_and_a_long_run_never_pays_before_it_is_booked(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), 1, 0)
        assert _extra(_outlook(world))[:4] == [D("0.00"), D("1000.00"), D("2000.00"), D("3000.00")]
        save_expected_new_sales(D("1000"), 120, 0)
    assert _extra(_outlook(world)) == _extra_forever_for_13_months()


def _extra_forever_for_13_months():
    return [D("0.00")] + [D("1000.00") * k * (k + 1) / 2 for k in range(1, 13)]


def test_the_first_payment_comes_after_the_delay_so_the_blue_line_starts_later(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"))                                      # the default: one month after it is booked
        assert get_plan()["expected_new_delay"] == 1
    assert _extra(_outlook(world))[:4] == [D("0.00"), D("0.00"), D("1000.00"), D("2000.00")]
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), None, 2)                             # for ever, first payment two months on
    assert _extra(_outlook(world))[:5] == [D("0.00"), D("0.00"), D("0.00"), D("1000.00"), D("3000.00")]


def test_the_year_total_is_what_is_known_for_the_year_plus_the_new_sales_started_by_that_month(world):
    from gcrm.tools.forecast import get_forecast
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), None, 1)                              # for ever, a month after booking
    flow = _outlook(world)
    by_month = {b["start"]: b for b in flow["buckets"]}
    assert by_month[date(2026, 10, 1)]["year_total"] is None                      # months behind us: not drawn
    november, january, february, march = (by_month[date(*m, 1)] for m in ((2026, 11), (2027, 1), (2027, 2), (2027, 3)))
    assert november["year_new"] == D("0.00")                                      # nothing booked has started paying yet
    assert [january["year_new"], february["year_new"], march["year_new"]] == [D("12000.00"), D("23000.00"), D("33000.00")]
    assert january["year_known"] == february["year_known"] == march["year_known"]     # the known part does not move within a year
    assert january["year_total"] == january["year_known"] + january["year_new"]
    with workspace_scope(world["first"]):
        year = {p["start"]: p for p in get_forecast(world["first"], "year", TODAY)["periods"]}[date(2027, 1, 1)]
    assert january["year_known"] == year["subtotal"] + year["covered"]            # the same known money the table shows for 2027


def test_without_an_expectation_there_is_no_year_total(world):
    flow = _outlook(world)
    assert all(b["year_total"] is None and b["year_known"] is None for b in flow["buckets"])


def test_a_campaign_that_stops_flattens_the_blue_lines(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("1000"), None, 1, 4)
    flow = _outlook(world)
    assert flow["expected_new_campaign"] == 4
    extra = _extra(flow)
    # bookings December to March, first paid a month on: cash per month 0, 0, 1000, 2000, 3000, 4000, 4000 ... so the
    # running total gains 4000 a month once it stops growing
    assert extra[:6] == [D("0.00"), D("0.00"), D("1000.00"), D("3000.00"), D("6000.00"), D("10000.00")]
    assert extra[-1] - extra[-2] == D("4000.00")
    by_month = {b["start"]: b for b in flow["buckets"]}
    assert [by_month[date(2027, m, 1)]["year_new"] for m in (1, 2, 3, 4, 11)] == [D("12000.00"), D("23000.00"), D("33000.00")] + [D("42000.00")] * 2


# 3 months and 1 year start with this week or month and look ahead; `back` slides them into the past.
WEEK = date(2026, 11, 16)                        # the Monday of TODAY's week


def _cents(value):
    return value.quantize(D("0.01"))


def test_three_months_starts_with_this_week_and_the_weeks_ahead_are_future(world):
    flow = _flow(world, "3m")
    starts = [b["start"] for b in flow["buckets"]]
    assert starts[0] == WEEK and starts[-1] == date(2027, 2, 8) and len(starts) == 13
    assert [b["future"] for b in flow["buckets"]] == [False] + [True] * 12
    assert (flow["back"], flow["max_back"], flow["current"]) == (0, 16, WEEK)          # back to the week of 1 August, the first sale's month
    this_week, next_week = flow["buckets"][:2]
    assert this_week["cumulative"] == D("4400") and next_week["cumulative"] == D("4400")
    assert _cents(this_week["cum_money_in"]) == D("150.00") and next_week["cum_money_in"] is None   # 3 days of 50 other income
    assert this_week["cum_target"] == D("500.00")                     # the target to today: 3 days of 5000 / 30
    assert next_week["cum_target"] == D("2333.33")                    # then whole weeks: through 29 November, 14 days


def test_three_months_projects_week_by_week_what_is_scheduled(world):
    flow = _flow(world, "3m")
    projection = {b["start"]: b["projection"] for b in flow["buckets"]}
    assert projection[WEEK] == D("350.00")                            # this week's other income, whole
    assert projection[date(2026, 11, 23)] == D("1000.00")             # + next week's 350 and the 300 due on 28 November
    assert _bucket(flow, date(2026, 11, 23))["proj_sales"] == D("300.00")
    # 16 November to 7 February: other income 750 + 1500 + 1500 + 375; scheduled 300 + the first 600 of the contract
    assert projection[date(2027, 2, 1)] == D("5025.00")


def test_three_months_puts_a_late_payment_in_this_week_and_lists_the_undated(world):
    _extra_sales(world)
    flow = _flow(world, "3m")
    assert flow["buckets"][0]["proj_sales"] == D("400.00")
    assert (flow["undated"]["count"], flow["undated"]["total"]) == (1, D("500"))


def test_a_window_slid_wholly_into_the_past_has_no_projection_and_ignores_money_after_it(world):
    with workspace_scope(world["first"]):
        with db() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT d.id FROM deals d JOIN offers o ON o.id = d.offer_id JOIN contacts c ON c.id = d.contact_id "
                           "WHERE c.name = 'VHS Musterstadt' AND o.slug = 'consulting'")
            deal = cursor.fetchone()["id"]
        add_deal_sale(deal, "250", date(2026, 11, 16), "this week", world["first"], status="collected", collected_on=date(2026, 11, 17))
    past = _flow(world, "3m", back=500)                               # held at 16: 27 July to 25 October
    assert past["back"] == 16 and past["buckets"][0]["start"] == date(2026, 7, 27) and past["buckets"][-1]["start"] == date(2026, 10, 19)
    assert all(b["projection"] is None and not b["future"] for b in past["buckets"])
    assert past["buckets"][-1]["cumulative"] == D("700")               # August's 100 and October's 600; November lies after it
    assert past["buckets"][-1]["cum_money_in"] is not None             # this week's 250 is not looked for in the window
    assert _flow(world, "3m")["buckets"][0]["sales_in"] == D("250.00")


def test_a_year_starts_with_this_month_and_projects_month_by_month(world):
    flow = _flow(world, "year")
    starts = [b["start"] for b in flow["buckets"]]
    assert starts[0] == date(2026, 11, 1) and starts[-1] == date(2027, 10, 1) and flow["max_back"] == 3     # back to August
    november, december = flow["buckets"][:2]
    assert november["cum_target"] == D("3000.00") and december["cum_target"] == D("10000.00")   # to today, then whole months
    assert november["projection"] == D("1800.00")                    # November's other income and the 300 due on the 28th
    assert december["projection"] == D("3300.00")
    assert _bucket(flow, date(2027, 2, 1))["projection"] == D("6900.00")


def test_the_possible_new_sales_are_spread_over_the_weeks_and_added_to_both_totals(world):
    with workspace_scope(world["first"]):
        save_expected_new_sales(D("3100"), 1, 0)                        # one-off bookings, paid the month they are booked
    flow = _flow(world, "3m")
    assert flow["expected_new"] == D("3100.00")
    booked = {b["start"]: b["new_booked"] for b in flow["buckets"]}
    assert booked[WEEK] == D("0.00") and booked[date(2026, 11, 30)] == D("600.00")     # December's first 6 days, 100 a day
    assert booked[date(2026, 12, 7)] == D("700.00")
    won = {b["start"]: b["won_with_new"] for b in flow["buckets"]}
    assert won[WEEK] == D("4400.00") and won[date(2026, 11, 30)] == D("5000.00")
    december_week = _bucket(flow, date(2026, 11, 30))
    assert december_week["with_new"] - december_week["projection"] == D("600.00")
    assert _bucket(_flow(world, "year"), date(2026, 12, 1))["new_booked"] == D("3100.00")
