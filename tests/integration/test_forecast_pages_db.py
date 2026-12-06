"""The Forecast page and its plan forms, through real logins on the real schema."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

import gcrm.api.main as main
from gcrm.api.security import hash_password
from gcrm.db.connection import db
from gcrm.tools.db_organizations import save_organization
from gcrm.tools.deal_money import add_deal_sale
from gcrm.tools.deal_records import get_deals
from gcrm.tools.income_plan import add_other_income, get_plan
from gcrm.workspace_context import workspace_scope

pytestmark = pytest.mark.integration
PASSWORD = "a-long-test-password-1"
NEW = {"expected_new_hours": "3", "expected_new_rate": "100"}          # 3 hours a week at 100 euros: 1,300 a month


def _user(workspace, email, role="admin"):
    with db() as connection:
        connection.cursor().execute(
            "INSERT INTO users (email, name, password_hash, role, workspace_id, is_active) VALUES (%s, %s, %s, %s, %s, TRUE)",
            (email, email.split("@")[0], hash_password(PASSWORD), role, workspace))


def _browser(email):
    browser = TestClient(main.app)
    assert browser.post("/login", data={"email": email, "password": PASSWORD}, follow_redirects=False).status_code in (302, 303)
    return browser


@pytest.fixture
def world(clean_database, monkeypatch):
    monkeypatch.setattr("gcrm.tools.db_organizations.geocode", lambda city, country: None)
    with db() as connection:
        cursor = connection.cursor()
        cursor.execute("SELECT id FROM workspaces WHERE slug = 'default'")
        first = cursor.fetchone()["id"]
        cursor.execute("INSERT INTO workspaces (slug, name) VALUES ('other-customer', 'Other') "
                       "ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name RETURNING id")
        second = cursor.fetchone()["id"]
    _user(first, "owner@first.example")
    _user(first, "viewer@first.example", role="spectator")
    _user(second, "owner@second.example")
    with workspace_scope(first):
        school = save_organization("VHS Musterstadt", "Augsburg", source="test_fixture")
        deal = next(d["id"] for d in get_deals("organization", school) if d["offer_slug"] == "consulting")
        add_deal_sale(deal, "2400", date(2026, 11, 8), "Courses", first, status="booked", expected_on=date(2027, 2, 1), months=4)
    return {"first": first, "second": second}


def test_the_page_shows_tiles_and_a_row_per_period_in_each_view(world):
    page = _browser("owner@first.example")
    month = page.get("/forecast?lang=en").text
    for text in ("This month", "Next month", "The month after", "This quarter", "Next quarter",
                 "This year", "Next year", "Months", "Quarters", "Years"):
        assert text in month
    assert "02.2027" in month and "600" in month
    assert "Q1 2027" in page.get("/forecast?view=quarter&lang=en").text
    assert "2027" in page.get("/forecast?view=year&lang=en").text
    assert "Forecast" in month and 'href="/forecast"' in month                       # in the navigation
    assert "Months" in page.get("/forecast?view=nonsense&lang=en").text              # a bad view falls back, no crash


def test_an_admin_sets_the_plan_and_the_page_shows_targets_and_what_is_missing(world):
    admin = _browser("owner@first.example")
    assert admin.post("/forecast/need", data={"monthly_need": "5000", "view": "month"}, follow_redirects=False).status_code == 303
    assert admin.post("/forecast/other-income", follow_redirects=False, data={
        "label": "Support payment", "amount_eur": "1500", "first_received_on": "01.11.2026", "payments": "6",
        "confirmed": "1", "view": "month"}).status_code == 303
    page = admin.get("/forecast?lang=en").text
    assert "Support payment" in page and "Confirmed" in page
    assert "5.000" in page.replace("\xa0", "") and "still missing" in page             # the target is the plain need
    with workspace_scope(world["first"]):
        assert get_plan()["monthly_need"] == Decimal("5000.00")


def test_a_viewer_can_look_but_not_change_the_plan(world):
    viewer = _browser("viewer@first.example")
    assert viewer.get("/forecast?lang=en").status_code == 200
    assert 'action="/forecast/need"' not in viewer.get("/forecast?lang=en").text       # no plan forms for a viewer
    assert viewer.post("/forecast/need", data={"monthly_need": "1"}, follow_redirects=False).status_code == 403
    with workspace_scope(world["first"]):
        assert get_plan()["monthly_need"] is None


def test_bad_plan_input_is_a_400_not_a_crash(world):
    admin = _browser("owner@first.example")
    assert admin.post("/forecast/need", data={"monthly_need": "lots"}, follow_redirects=False).status_code == 400
    assert admin.post("/forecast/need", data={"monthly_need": "-5"}, follow_redirects=False).status_code == 400
    bad = {"label": "x", "amount_eur": "100", "first_received_on": "01.11.2026", "payments": "3"}
    assert admin.post("/forecast/other-income", data={**bad, "first_received_on": "nonsense"}, follow_redirects=False).status_code == 400
    assert admin.post("/forecast/other-income", data={**bad, "payments": "0"}, follow_redirects=False).status_code == 400
    assert admin.post("/forecast/other-income", data={**bad, "amount_eur": "0"}, follow_redirects=False).status_code == 400


def test_confirming_and_removing_other_income_works_only_inside_ones_own_workspace(world):
    with workspace_scope(world["first"]):
        line = add_other_income("Possible follow-on", Decimal("300"), date(2027, 5, 1), 15, False)
    stranger = _browser("owner@second.example")
    assert stranger.post(f"/forecast/other-income/{line}/confirmed", data={"confirmed": "1"}, follow_redirects=False).status_code == 404
    assert stranger.post(f"/forecast/other-income/{line}/delete", follow_redirects=False).status_code == 404
    owner = _browser("owner@first.example")
    assert owner.post(f"/forecast/other-income/{line}/confirmed", data={"confirmed": "1"}, follow_redirects=False).status_code == 303
    with workspace_scope(world["first"]):
        assert get_plan()["other_income"][0]["confirmed"] is True
    assert owner.post(f"/forecast/other-income/{line}/delete", follow_redirects=False).status_code == 303
    with workspace_scope(world["first"]):
        assert get_plan()["other_income"] == []


def test_another_workspace_sees_none_of_this_workspaces_money_or_plan(world):
    with workspace_scope(world["first"]):
        add_other_income("Private support", Decimal("1234"), date(2026, 11, 1), 6, True)
    page = _browser("owner@second.example").get("/forecast?lang=en").text.replace("\xa0", " ")
    assert "Private support" not in page and "1.234" not in page      # the other workspace's plan
    assert "600,00 €" not in page and "600 €" not in page             # nor its contract payments


def test_the_plan_form_takes_the_first_month_and_income_lines_take_the_month_they_cover(world):
    admin = _browser("owner@first.example")
    assert admin.post("/forecast/need", data={"monthly_need": "5000", "start_month": "01.10.2026", "view": "month"},
                      follow_redirects=False).status_code == 303
    assert admin.post("/forecast/other-income", follow_redirects=False, data={
        "label": "Support payment", "amount_eur": "1500", "first_received_on": "01.11.2026", "covers_from": "01.10.2026",
        "payments": "6", "confirmed": "1", "view": "month"}).status_code == 303
    with workspace_scope(world["first"]):
        plan = get_plan()
    assert plan["start_month"] == date(2026, 10, 1) and plan["other_income"][0]["covers_from"] == date(2026, 10, 1)
    page = admin.get("/forecast?lang=en").text.replace("\xa0", " ")
    assert "Other income" in page and "1.500" in page


def test_an_income_line_can_be_edited_from_the_page(world):
    with workspace_scope(world["first"]):
        line = add_other_income("Support", Decimal("1000"), date(2026, 11, 1), 3, False)
    admin = _browser("owner@first.example")
    page = admin.get("/forecast?lang=en").text
    assert f'/forecast/other-income/{line}/edit' in page
    assert admin.post(f"/forecast/other-income/{line}/edit", follow_redirects=False, data={
        "label": "Support payment", "amount_eur": "1500", "first_received_on": "01.11.2026", "covers_from": "01.10.2026",
        "payments": "6", "confirmed": "1", "view": "month"}).status_code == 303
    with workspace_scope(world["first"]):
        edited = get_plan()["other_income"][0]
    assert (edited["label"], edited["amount_eur"], edited["covers_from"]) == ("Support payment", Decimal("1500.00"), date(2026, 10, 1))
    stranger = _browser("owner@second.example")
    assert stranger.post(f"/forecast/other-income/{line}/edit", follow_redirects=False, data={
        "label": "Hijacked", "amount_eur": "1", "first_received_on": "01.11.2026", "payments": "1"}).status_code == 404
    assert admin.post(f"/forecast/other-income/{line}/edit", follow_redirects=False, data={
        "label": "", "amount_eur": "1", "first_received_on": "01.11.2026", "payments": "1"}).status_code == 400


def test_other_income_sits_left_of_total_and_is_part_of_it(world):
    admin = _browser("owner@first.example")
    admin.post("/forecast/need", data={"monthly_need": "5000", "view": "month"}, follow_redirects=False)
    admin.post("/forecast/other-income", follow_redirects=False, data={
        "label": "Support payment", "amount_eur": "1500", "first_received_on": "01.11.2026", "payments": "6",
        "confirmed": "1", "view": "month"})
    page = admin.get("/forecast?lang=en").text
    header = page[page.index("<thead>"):page.index("</thead>")]
    order = [header.index(label) for label in ("Collected", "Contracted", "Booked", "Expected", "Subtotal",
                                              "Other income", "Grand total", "Target", "Still missing")]
    assert order == sorted(order), "columns must run Collected, Contracted, Booked, Expected, Subtotal, Other income, Grand total, Target, Still missing"


def test_the_page_has_no_secured_column_and_calls_the_last_sum_the_grand_total(world):
    page = _browser("owner@first.example").get("/forecast?lang=en").text
    assert "Secured" not in page and "secured" not in page
    assert "Subtotal" in page and "Grand total" in page


def test_the_page_leaves_out_months_before_the_business_started(world):
    admin = _browser("owner@first.example")
    assert "09.2026" in admin.get("/forecast?lang=en").text                          # listed until a first month is set
    admin.post("/forecast/need", data={"monthly_need": "5000", "start_month": "01.10.2026", "view": "month"},
               follow_redirects=False)
    page = admin.get("/forecast?lang=en").text
    table = page[page.index("<tbody>"):page.index("</tbody>")]
    assert "09.2026" not in table and "10.2026" in table


def test_the_months_view_runs_through_the_end_of_next_year(world):
    page = _browser("owner@first.example").get("/forecast?lang=en").text
    table = page[page.index("<tbody>"):page.index("</tbody>")]
    year = date.today().year
    assert f"12.{year + 1}" in table and f"01.{year}" in table
    assert f"01.{year + 2}" not in table


def test_the_forecast_page_has_the_contract_flow_section_below_the_table_with_a_range_switch(world):
    page = _browser("owner@first.example").get("/forecast?lang=en").text
    assert page.index("<tbody>") < page.index('id="contract-flow"') < page.index('id="hours"') < page.index('id="plan"')
    section = page[page.index('id="contract-flow"'):page.index('id="hours"')]
    for text in ("Contract flow", "3 months", "1 year", "Whole business", "New business per week",
                 "Total won so far (running total)", "Money in and projection (running total)"):    # 3 months looks ahead
        assert text in section
    assert section.count("<svg") == 3 and section.count("<figure") == 3
    assert 'name="flow" value="3m"' in section and 'name="flow" value="year"' in section and 'name="flow" value="all"' in section
    assert 'aria-current="true"' in section                                  # the chosen range is marked


def test_the_range_is_chosen_with_the_flow_parameter_and_nonsense_falls_back(world):
    browser = _browser("owner@first.example")
    weekly = browser.get("/forecast?flow=3m&lang=en").text
    assert "New business per week" in weekly
    yearly = browser.get("/forecast?flow=year&lang=en").text
    assert "New business per month" in yearly
    assert "New business per week" in browser.get("/forecast?flow=decade&lang=en").text          # the default: 3 months, by week
    assert "New business per month" in browser.get("/forecast?flow=all&lang=en").text
    assert 'name="flow" value="year"' in browser.get("/forecast?flow=year&view=quarter&lang=en").text


def test_the_view_buttons_keep_the_chosen_range_and_the_range_buttons_keep_the_view(world):
    page = _browser("owner@first.example").get("/forecast?flow=3m&view=quarter&lang=en").text
    views = page[page.index('class="stat-periods"'):]
    assert '<input type="hidden" name="flow" value="3m"' in views[:views.index("</form>")]    # in the Months/Quarters/Years form
    section = page[page.index('id="contract-flow"'):page.index('id="hours"')]
    assert '<input type="hidden" name="view" value="quarter"' in section


def test_the_charts_show_the_figures_of_the_workspace_and_the_target_line_once_a_plan_exists(world):
    admin = _browser("owner@first.example")
    admin.post("/forecast/need", data={"monthly_need": "5000", "start_month": "01.10.2026", "view": "month"}, follow_redirects=False)
    with workspace_scope(world["first"]):
        add_deal_sale(next(d["id"] for d in get_deals("organization", save_organization("Chart Firm", "Ulm", source="test_fixture"))
                           if d["offer_slug"] == "consulting"), "1200", date(2026, 10, 20), "job", world["first"], status="expected")
    page = admin.get("/forecast?flow=all&lang=en").text.replace("\xa0", " ")
    section = page[page.index('id="contract-flow"'):page.index('id="hours"')]
    assert "Money in vs target (running total)" in section and "chart-line--ref" in section
    assert "10.2026: 1.200 € · 1 deal · Expected 1.200 €" in section and "10.2026: 1.200 € in total" in section
    assert "Kessler" not in section


def test_a_viewer_can_see_the_charts_and_another_workspace_sees_none_of_this_ones_money(world):
    with workspace_scope(world["first"]):
        add_deal_sale(next(d["id"] for d in get_deals("organization", save_organization("Private Firm", "Ulm", source="test_fixture"))
                           if d["offer_slug"] == "consulting"), "4321", date.today(), "", world["first"], status="booked")
    assert "contract-flow" in _browser("viewer@first.example").get("/forecast?lang=en").text
    other = _browser("owner@second.example").get("/forecast?lang=en").text.replace("\xa0", " ")
    assert "4.321" not in other and "Nothing entered yet in this range." in other


def test_the_charts_follow_the_language(world):
    browser = _browser("owner@first.example")
    with db() as connection:
        connection.cursor().execute("UPDATE users SET ui_language = 'de' WHERE email = 'owner@first.example'")
    browser.post("/settings/language", data={"ui_language": "de"})
    section = browser.get("/forecast").text
    section = section[section.index('id="contract-flow"'):section.index('id="hours"')]
    assert "Vertragsfluss" in section and "Neues Geschäft pro Woche" in section and "Gesamtes Geschäft" in section


def test_the_outlook_is_a_fourth_range_with_a_projection_line_and_the_target_ahead(world):
    admin = _browser("owner@first.example")
    admin.post("/forecast/need", data={"monthly_need": "5000", "start_month": "01.10.2026", "view": "month"}, follow_redirects=False)
    with workspace_scope(world["first"]):
        add_deal_sale(next(d["id"] for d in get_deals("organization", save_organization("Outlook Firm", "Ulm", source="test_fixture"))
                           if d["offer_slug"] == "consulting"), "1200", date(2026, 10, 20), "job", world["first"], status="booked",
                      expected_on=date(2027, 3, 1))
        add_deal_sale(next(d["id"] for d in get_deals("organization", save_organization("Undated Firm", "Ulm", source="test_fixture"))
                           if d["offer_slug"] == "consulting"), "800", date(2026, 10, 21), "no date", world["first"], status="booked")
    page = admin.get("/forecast?flow=outlook&lang=en").text.replace("\xa0", " ")
    section = page[page.index('id="contract-flow"'):page.index('id="hours"')]
    assert 'name="flow" value="outlook"' in section and "Outlook" in section
    assert "Money in, projection and target (running total)" in section
    assert "chart-line--smooth" in section and "chart-line--projection" in section and "chart-line--ref" in section
    assert "projected" in section and "by month end" in section
    assert "1 payment worth 800 € has no due day yet" in section
    assert "New business per month" in section                               # the first two charts are still there
    assert section.count("stat-chart--wide") == 1                            # the outlook chart spans the page
    assert "stat-chart--wide" not in admin.get("/forecast?flow=3m&lang=en").text


def test_the_outlook_keeps_the_chosen_view_and_the_other_ranges_still_work(world):
    browser = _browser("owner@first.example")
    page = browser.get("/forecast?flow=outlook&view=quarter&lang=en").text
    assert '<input type="hidden" name="flow" value="outlook"' in page
    assert "Money in (running total)" in browser.get("/forecast?flow=all&lang=en").text      # no plan: just money in
    assert "Money in and projection (running total)" in browser.get("/forecast?flow=3m&lang=en").text


def test_the_outlook_follows_the_language(world):
    browser = _browser("owner@first.example")
    browser.post("/settings/language", data={"ui_language": "de"})
    section = browser.get("/forecast?flow=outlook").text
    section = section[section.index('id="contract-flow"'):section.index('id="hours"')]
    assert "Ausblick" in section and "Eingang und Prognose (Laufende Summe)" in section


def test_the_outlook_lists_the_sales_with_no_due_day_as_links_to_fix_them(world):
    admin = _browser("owner@first.example")
    with workspace_scope(world["first"]):
        org = save_organization("Eckert Schulen", "Augsburg", source="test_fixture")
        add_deal_sale(next(d["id"] for d in get_deals("organization", org) if d["offer_slug"] == "consulting"),
                      "800", date(2026, 10, 21), "interview", world["first"], status="expected")
    page = admin.get("/forecast?flow=outlook&lang=en").text.replace("\xa0", " ")
    section = page[page.index('id="contract-flow"'):page.index('id="hours"')]
    assert f'href="/organizations/{org}#sales"' in section and "Eckert Schulen" in section and "800 €" in section
    assert "Expected" in section[section.index("Eckert Schulen"):]
    assert "contract-flow-undated" in section
    other = _browser("owner@second.example").get("/forecast?flow=outlook&lang=en").text
    assert "Eckert Schulen" not in other                                       # another workspace never sees it


def test_an_admin_enters_the_new_sales_he_expects_and_the_outlook_gets_a_blue_line(world):
    admin = _browser("owner@first.example")
    outlook = "/forecast?flow=outlook&lang=en"
    section = lambda page: page[page.index('id="contract-flow"'):page.index('id="hours"')]       # noqa: E731
    assert "chart-line--assumed" not in section(admin.get(outlook).text)                       # nothing entered: no blue line
    plan = admin.get(outlook).text
    assert 'action="/forecast/new-sales"' in plan and "Hours of work per week" in plan and "Rate per hour" in plan
    reply = admin.post("/forecast/new-sales", data={"expected_new_hours": "3", "expected_new_rate": "100,50", "view": "quarter"}, follow_redirects=False)
    assert reply.status_code == 303 and "view=quarter" in reply.headers["location"] and "flow=outlook" in reply.headers["location"]
    with workspace_scope(world["first"]):
        assert get_plan()["expected_new_monthly"] == Decimal("1306.50") and get_plan()["monthly_need"] is None
        assert (get_plan()["expected_new_hours"], get_plan()["expected_new_rate"]) == (Decimal("3.00"), Decimal("100.50"))
    page = admin.get(outlook).text.replace("\xa0", " ")
    assert "chart-line--assumed" in section(page) and "with possible new sales" in section(page)
    assert "a month of possible new sales" in section(page)
    assert "chart-line--assumed" in section(admin.get("/forecast?flow=3m&lang=en").text)        # the weeks ahead get it too
    assert "chart-line--assumed" not in section(admin.get("/forecast?flow=all&lang=en").text)   # the whole business looks back
    assert 'name="expected_new_hours"' in page and 'value="100.50"' in page and 'value="3.00"' in page
    assert "1.306,50" in page.replace("\xa0", "")                                        # the monthly value it works out to
    admin.post("/forecast/new-sales", data={"expected_new_hours": "", "expected_new_rate": ""}, follow_redirects=False)  # blank clears it
    with workspace_scope(world["first"]):
        assert get_plan()["expected_new_monthly"] is None
    assert "chart-line--assumed" not in section(admin.get(outlook).text)


def test_the_new_sales_form_is_for_admins_and_rejects_nonsense(world):
    viewer, admin = _browser("viewer@first.example"), _browser("owner@first.example")
    assert 'action="/forecast/new-sales"' not in viewer.get("/forecast?lang=en").text
    assert viewer.post("/forecast/new-sales", data=NEW, follow_redirects=False).status_code == 403
    for bad in ({"expected_new_hours": "lots", "expected_new_rate": "100"}, {"expected_new_hours": "3", "expected_new_rate": "-5"},
                {"expected_new_hours": "3", "expected_new_rate": ""}, {"expected_new_hours": "", "expected_new_rate": "100"},
                {"expected_new_hours": "200", "expected_new_rate": "100"}):
        assert admin.post("/forecast/new-sales", data=bad, follow_redirects=False).status_code == 400, bad
    with workspace_scope(world["first"]):
        assert get_plan()["expected_new_monthly"] is None
    with workspace_scope(world["second"]):
        assert get_plan()["expected_new_monthly"] is None


def test_the_blue_line_follows_the_language_and_a_viewer_sees_the_figure(world):
    admin = _browser("owner@first.example")
    admin.post("/forecast/new-sales", data={**NEW}, follow_redirects=False)
    admin.post("/settings/language", data={"ui_language": "de"})
    german = admin.get("/forecast?flow=outlook").text.replace("\xa0", " ")
    assert "mit möglichen Neuverkäufen" in german and "Arbeitsstunden pro Woche" in german
    viewer = _browser("viewer@first.example").get("/forecast?flow=outlook&lang=en").text.replace("\xa0", " ")
    assert "Possible new sales per month" in viewer and 'name="expected_new_hours"' not in viewer


def test_the_months_each_booking_pays_are_a_number_or_the_letter_i_and_zero_is_refused(world):
    admin = _browser("owner@first.example")
    for typed, stored in (("", 1), ("6", 6), ("i", None), ("I", None), ("\u221e", None), (" 12 ", 12)):
        assert admin.post("/forecast/new-sales", follow_redirects=False,
                          data={**NEW, "new_sales_months": typed}).status_code == 303
        with workspace_scope(world["first"]):
            assert get_plan()["expected_new_months"] == stored, typed
    for bad in ("0", "-3", "121", "forever", "2.5"):
        assert admin.post("/forecast/new-sales", follow_redirects=False,
                          data={**NEW, "new_sales_months": bad}).status_code == 400, bad
    admin.post("/forecast/new-sales", data={**NEW, "new_sales_months": "i"}, follow_redirects=False)
    page = admin.get("/forecast?flow=outlook&lang=en").text
    assert 'name="new_sales_months"' in page and "every month from then on" in page.replace("\xa0", " ")


def test_the_table_has_a_projected_column_between_subtotal_and_other_income_once_new_sales_are_expected(world):
    admin = _browser("owner@first.example")
    before = admin.get("/forecast?lang=en").text
    head = before[before.index("<thead>"):before.index("</thead>")]
    assert "Possible" not in head                                                  # nothing assumed: no column
    admin.post("/forecast/new-sales", data={**NEW, "new_sales_delay": "1"}, follow_redirects=False)
    page = admin.get("/forecast?lang=en").text
    head = page[page.index("<thead>"):page.index("</thead>")]
    assert head.index("Subtotal") < head.index("Possible") < head.index("Other income") < head.index("Grand total")
    assert "Possible = the possible new sales" in page


def test_the_delay_is_a_whole_number_of_months_and_blank_means_one(world):
    admin = _browser("owner@first.example")
    for typed, stored in (("", 1), ("0", 0), ("3", 3)):
        assert admin.post("/forecast/new-sales", follow_redirects=False,
                          data={**NEW, "new_sales_delay": typed}).status_code == 303
        with workspace_scope(world["first"]):
            assert get_plan()["expected_new_delay"] == stored, typed
    for bad in ("-1", "25", "soon", "1.5"):
        assert admin.post("/forecast/new-sales", follow_redirects=False,
                          data={**NEW, "new_sales_delay": bad}).status_code == 400, bad


def test_the_total_won_chart_shows_where_the_year_is_heading_once_new_sales_are_expected(world):
    admin = _browser("owner@first.example")
    section = lambda page: page[page.index('id="contract-flow"'):page.index('id="hours"')]       # noqa: E731
    assert "is heading for" not in section(admin.get("/forecast?flow=outlook&lang=en").text)
    admin.post("/forecast/new-sales", data={**NEW, "new_sales_months": "i"}, follow_redirects=False)
    page = section(admin.get("/forecast?flow=outlook&lang=en").text.replace("\xa0", " "))
    assert "total is heading for" in page and "possible new sales" in page
    assert "calendar year of each month is heading" in page
    assert "is heading for" not in section(admin.get("/forecast?flow=3m&lang=en").text)           # only the outlook


def test_the_new_business_chart_runs_six_months_ahead_with_blue_on_top_once_new_sales_are_expected(world):
    admin = _browser("owner@first.example")
    section = lambda page: page[page.index('id="contract-flow"'):page.index('id="hours"')]       # noqa: E731
    assert "chart-bar--assumed" not in section(admin.get("/forecast?flow=outlook&lang=en").text)
    admin.post("/forecast/new-sales", data={**NEW}, follow_redirects=False)
    page = section(admin.get("/forecast?flow=outlook&lang=en").text.replace("\xa0", " "))
    assert page.count("chart-bar--assumed") == 6                                          # the six months from next month on
    assert "Yellow: business you have entered" in page
    assert "chart-bar--assumed" in section(admin.get("/forecast?flow=year&lang=en").text)      # 1 year looks ahead too
    assert "chart-bar--assumed" not in section(admin.get("/forecast?flow=all&lang=en").text)


def test_the_campaign_length_is_a_whole_number_of_months_and_blank_means_no_end(world):
    admin = _browser("owner@first.example")
    for typed, stored in (("4", 4), ("", None), (" 12 ", 12)):
        assert admin.post("/forecast/new-sales", follow_redirects=False,
                          data={**NEW, "new_sales_campaign": typed}).status_code == 303
        with workspace_scope(world["first"]):
            assert get_plan()["expected_new_campaign"] == stored, typed
    for bad in ("0", "-2", "121", "long", "2.5"):
        assert admin.post("/forecast/new-sales", follow_redirects=False,
                          data={**NEW, "new_sales_campaign": bad}).status_code == 400, bad
    admin.post("/forecast/new-sales", data={**NEW, "new_sales_campaign": "4"}, follow_redirects=False)
    page = admin.get("/forecast?flow=outlook&lang=en").text
    assert 'name="new_sales_campaign"' in page and "campaign runs" in page


def test_the_page_says_what_the_hours_and_rate_work_out_to_a_month(world):
    admin = _browser("owner@first.example")
    admin.post("/forecast/new-sales", data=NEW, follow_redirects=False)
    page = admin.get("/forecast?flow=outlook&lang=en").text.replace("\xa0", "")
    assert "That works out to 1.300" in page and "52 weeks" in page and "Hours of work per week" in page


def test_the_page_has_a_weekly_hours_section_with_a_chart_for_everyone(world):
    for email in ("owner@first.example", "viewer@first.example"):
        page = _browser(email).get("/forecast?lang=en").text
        section = page[page.index('id="hours"'):page.index('id="plan"')]
        assert "Hours booked per week" in section
        assert "<svg" in section and "Yellow: hours on your sales" in section


def test_hours_on_sales_show_in_the_weekly_chart_and_the_capacity_adds_a_limit_line(world):
    admin = _browser("owner@first.example")
    with workspace_scope(world["first"]):
        school = save_organization("Hours School", "Ulm", source="test_fixture")
        deal = next(d["id"] for d in get_deals("organization", school) if d["offer_slug"] == "consulting")
        monday = date.today() - timedelta(days=date.today().weekday())
        add_deal_sale(deal, "700", date.today(), "course", world["first"], status="booked", hours=Decimal("14"),
                      work_from=monday, work_to=monday + timedelta(days=6))
    page = admin.get("/forecast?lang=en").text.replace("\xa0", " ")
    section = page[page.index('id="hours"'):page.index('id="plan"')]
    assert "14.0 h entered" not in section and "14 h entered" in section and "chart-limit" not in section
    assert admin.post("/forecast/capacity", data={"weekly_capacity": "30,5"}, follow_redirects=False).status_code == 303
    with workspace_scope(world["first"]):
        assert get_plan()["weekly_capacity"] == Decimal("30.50")
    page = admin.get("/forecast?lang=en").text.replace("\xa0", " ")
    section = page[page.index('id="hours"'):page.index('id="plan"')]
    assert "chart-limit" in section and "limit 30,5 h" in section
    admin.post("/forecast/capacity", data={"weekly_capacity": ""}, follow_redirects=False)
    with workspace_scope(world["first"]):
        assert get_plan()["weekly_capacity"] is None


def test_the_capacity_form_is_for_admins_and_refuses_nonsense(world):
    viewer, admin = _browser("viewer@first.example"), _browser("owner@first.example")
    assert 'action="/forecast/capacity"' not in viewer.get("/forecast?lang=en").text
    assert viewer.post("/forecast/capacity", data={"weekly_capacity": "30"}, follow_redirects=False).status_code == 403
    for bad in ("lots", "-3", "200"):
        assert admin.post("/forecast/capacity", data={"weekly_capacity": bad}, follow_redirects=False).status_code == 400, bad


def _flow_section(page):
    return page[page.index('id="contract-flow"'):page.index('id="hours"')]


def test_three_months_starts_this_week_with_a_slider_back_to_the_first_sale(world):
    from gcrm.flow_math import bucket_start, buckets_back
    today = date.today()
    monday = bucket_start("week", today)
    section = _flow_section(_browser("owner@first.example").get("/forecast?lang=en").text)
    assert "data-flow-slider" in section and 'type="range"' in section and 'name="back"' in section and 'dir="rtl"' in section
    assert f'max="{buckets_back("week", today, date(2026, 11, 1))}"' in section and 'value="0" dir="rtl"' in section
    assert f'{monday:%d.%m.%Y} – {monday + timedelta(weeks=13, days=-1):%d.%m.%Y}' in section       # 13 weeks from this Monday
    assert f">{monday:%d.%m.}<" in section                                                          # the first label of the charts


def test_back_slides_the_window_and_the_view_buttons_keep_it(world):
    from gcrm.flow_math import bucket_start
    monday = bucket_start("week", date.today())
    browser = _browser("owner@first.example")
    page = browser.get("/forecast?flow=3m&back=2&lang=en").text
    first = monday - timedelta(weeks=2)
    assert f'{first:%d.%m.%Y} – {first + timedelta(weeks=13, days=-1):%d.%m.%Y}' in _flow_section(page)
    assert 'value="2" dir="rtl"' in _flow_section(page)
    views = page[page.index('class="stat-periods"'):]
    assert '<input type="hidden" name="back" value="2"' in views[:views.index("</form>")]
    for nonsense in ("abc", "-3", "99999999"):
        assert 'value="0" dir="rtl"' in _flow_section(browser.get(f"/forecast?flow=3m&back={nonsense}&lang=en").text)
    held = _flow_section(browser.get("/forecast?flow=3m&back=99999&lang=en").text)       # no further than the first sale's month
    assert f'{bucket_start("week", date(2026, 11, 1)):%d.%m.%Y} –' in held


def test_one_year_starts_this_month_and_the_other_ranges_have_no_slider(world):
    this_month = date.today().replace(day=1)
    browser = _browser("owner@first.example")
    yearly = _flow_section(browser.get("/forecast?flow=year&lang=en").text)
    assert "data-flow-slider" in yearly and f"{this_month:%m.%Y} –" in yearly
    for other in ("all", "outlook"):
        assert "data-flow-slider" not in _flow_section(browser.get(f"/forecast?flow={other}&lang=en").text)
    empty = _flow_section(_browser("owner@second.example").get("/forecast?lang=en").text)
    assert "data-flow-slider" not in empty                                    # nothing to go back to


def test_the_slider_script_is_loaded_and_the_slider_speaks_german(world):
    browser = _browser("owner@first.example")
    page = browser.get("/forecast?lang=en").text
    assert "/static/flow-slider.js" in page and "Slide left to look back." in page
    browser.post("/settings/language", data={"ui_language": "de"})
    assert "Nach links schieben" in browser.get("/forecast").text
