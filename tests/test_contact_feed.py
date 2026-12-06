"""Contact-feed validation, route wiring, tenancy and saved web filters."""
import re
from unittest.mock import patch

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from gcrm.api.auth import require_login
from gcrm.api.jwt_auth import create_token
from gcrm.api.main import app
from gcrm.api.routers.contact_feed import feed_page_link, remember_feed_filters
from gcrm.organization_state import PIPELINE_STAGES
from gcrm.tools.db_contact_feed import feed_predicates, validate_feed_filters

AUTH = {"Authorization": f"Bearer {create_token('spectator')}"}


@pytest.fixture(autouse=True)
def no_stage_means_query():
    """The web list asks the database for the mean days per stage; these tests have no database."""
    with patch("gcrm.api.routers.contact_feed.get_stage_means", return_value=None):
        yield
CONTACT = {"id": 7, "kind": "person", "name": "Ann", "description": "Coordinator", "company": "Academy",
           "city": "Ulm", "email": "ann@academy.test", "phone": None,
           "pipeline_stage": "candidate", "created_at": "2026-10-06T12:00:00+00:00", "last_contact": "2026-10-04"}


@pytest.mark.parametrize("stage", ["", "none", *PIPELINE_STAGES])
def test_valid_contact_filters(stage):
    validate_feed_filters("person", stage, "newest")


@pytest.mark.parametrize("kind,stage,sort", [("alien", "", "newest"), ("", "invalid", "name"), ("", "", "sql")])
def test_invalid_filters_are_rejected(kind, stage, sort):
    with pytest.raises(ValueError):
        validate_feed_filters(kind, stage, sort)


def test_search_parameters_are_literal_and_workspace_and_type_are_bound():
    predicate, parameters = feed_predicates("100% a_b!", "person", "suspect", 3)
    assert "workspace_id=%s" in predicate and "kind=%s" in predicate
    assert "100%" not in predicate
    assert "%s = ANY(deal_stages)" in predicate  # one of the shown deals is at that stage
    assert parameters[:3] == [3, "person", "suspect"]
    assert parameters[3:10] == ["%100!%%"] * 7
    assert parameters[10:] == ["%a!_b!!%"] * 7
    assert feed_predicates("", "", "none", None) == (
        "(last_contact IS NOT NULL OR contacted) AND cardinality(deal_stages) = 0", [])
    # Without a stage filter nobody contacted is hidden: dated, or contacted by status alone.
    assert feed_predicates("", "", "", None) == ("(last_contact IS NOT NULL OR contacted)", [])


def test_web_filters_are_remembered_and_clear_resets_them():
    request = Request({"type": "http", "session": {}})
    selected = remember_feed_filters(request, q="Ann", kind="person", stage="suspect", sort="name")
    assert remember_feed_filters(request, q=None, kind=None, stage=None, sort=None) == selected
    cleared = remember_feed_filters(request, q="", kind="", stage="", sort="newest")
    assert cleared == {"search": "", "kind": "", "stage": "", "sort": "last_contact", "dir": "", "then": "", "then_dir": ""}
    assert "q=Ann" in feed_page_link(2, selected) and "page=2" in feed_page_link(2, selected)


def test_mobile_contacts_pass_filters_and_signed_in_workspace_to_query():
    with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]) as fetch, \
         patch("gcrm.api.routers.contact_feed._personal_identity", return_value=(9, 3)):
        response = TestClient(app).get("/api/contact-feed?search=Ann&kind=person&stage=candidate&sort=name&page=2", headers=AUTH)
    assert response.status_code == 200 and response.json() == [CONTACT]
    # no offer asked for: the Consulting view, nobody hidden — what the installed app expects
    # the signed-in user rides along so "my priority" and "my value" sorts have ratings to sort on
    fetch.assert_called_once_with(search="Ann", kind="person", stage="candidate", sort="name", dir=None, page=2,
                                  workspace_id=3, offer="consulting", user_id=9)


def test_mobile_contacts_pass_the_requested_direction():
    with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[]) as fetch, \
         patch("gcrm.api.routers.contact_feed._personal_identity", return_value=(9, 3)):
        TestClient(app).get("/api/contact-feed?sort=status&dir=desc", headers=AUTH)
    assert fetch.call_args.kwargs["sort"] == "status" and fetch.call_args.kwargs["dir"] == "desc"


def test_contacts_outside_the_pipeline_are_neither_hidden_nor_moved():
    from gcrm.tools import db_contact_feed

    with patch.object(db_contact_feed, "db") as database:
        cursor = database.return_value.__enter__.return_value.cursor.return_value
        cursor.fetchall.return_value = []
        db_contact_feed.get_contact_feed(workspace_id=3, offer="training", sort="name")
    sql = cursor.execute.call_args.args[0]
    assert "cardinality(deal_stages) > 0" not in sql
    # The stage never moves a row: the requested sort is the whole order.
    assert "ORDER BY lower(name) ASC NULLS LAST, kind, id LIMIT" in sql
    assert "not_in_pipeline" not in sql.split("ORDER BY")[-1]


@pytest.mark.parametrize("parameters", ["kind=alien", "stage=bogus", "sort=bogus", "page=0", "search=" + "x" * 101])
def test_mobile_invalid_filters_never_query_database(parameters):
    with patch("gcrm.api.routers.contact_feed.get_contact_feed") as fetch:
        response = TestClient(app).get("/api/contact-feed?" + parameters, headers=AUTH)
    assert response.status_code in (400, 422)
    fetch.assert_not_called()


def test_both_contact_views_require_sign_in():
    browser = TestClient(app)
    assert browser.get("/api/contact-feed").status_code in (401, 403)
    assert browser.get("/contact-feed/", follow_redirects=False).status_code in (303, 307)


def test_web_links_labels_pagination_and_filter_persistence():
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT] * 51) as fetch:
            browser = TestClient(app)
            response = browser.get("/contact-feed/?q=Ann&kind=person&stage=candidate&sort=name&lang=en")
            assert response.status_code == 200
            assert 'href="/people/7"' in response.text
            assert "Coordinator" in response.text and "Academy" in response.text
            assert 'page=2' in response.text and 'href="/contact-feed/"' in response.text
            assert 'value="person" selected' in response.text
            browser.get("/contact-feed/")
            assert fetch.call_args.kwargs["search"] == "Ann"
            assert fetch.call_args.kwargs["kind"] == "person"
            assert fetch.call_args.kwargs["extra_row"] is True
            german = browser.get("/contact-feed/?lang=de").text
            assert "Kontakte" in german and "Organisation" in german
    finally:
        app.dependency_overrides.pop(require_login, None)


COUNTS = {"month": {"people": 3, "organizations": 1}, "since_start": {"people": 12, "organizations": 9},
          "month_start": "2026-10-01", "business_start": "2026-10-01"}


def test_mobile_counts_use_the_signed_in_workspace():
    with patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS) as counts, \
         patch("gcrm.api.routers.contact_feed._personal_identity", return_value=(9, 3)):
        response = TestClient(app).get("/api/contact-feed/counts", headers=AUTH)
    assert response.status_code == 200 and response.json() == COUNTS
    counts.assert_called_once_with(3, offer=None)


def test_web_page_shows_month_and_since_start_counts_in_both_languages():
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS):
            english = TestClient(app).get("/contact-feed/?lang=en").text
            german = TestClient(app).get("/contact-feed/?lang=de").text
        assert "This month" in english and "3 people" in english and "1 organization" in english
        assert "All time (since 01.10.2026)" in english and "12 people" in english and "9 organizations" in english
        assert "Diesen Monat" in german and "3 Personen" in german and "9 Organisationen" in german
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_web_contact_list_still_loads_when_counts_fail():
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", side_effect=RuntimeError("db")):
            response = TestClient(app).get("/contact-feed/?lang=en")
        assert response.status_code == 200 and 'href="/people/7"' in response.text
        assert "This month" not in response.text
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_previous_month_totals_appear_in_order_with_localized_labels_and_month_tooltips():
    historical_counts = {**COUNTS, "previous_months": [
        {"month_start": "2026-10-01", "month_end": "2026-10-31", "people": 14, "organizations": 8},
        {"month_start": "2026-09-01", "month_end": "2026-09-30", "people": 7, "organizations": 5},
    ]}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=historical_counts):
            english = TestClient(app).get("/contact-feed/?lang=en").text
            german = TestClient(app).get("/contact-feed/?lang=de").text
        labels = ["This month", "Last month", "Two months ago", "All time (since"]
        assert [english.index(label) for label in labels] == sorted(english.index(label) for label in labels)
        assert "14 people · 8 organizations" in english and "7 people · 5 organizations" in english
        assert "Oktober 2026" in german and "September 2026" in german
        assert "Letzten Monat" in german and "Vor zwei Monaten" in german
        assert 'datetime="2026-10" title="October 2026">Last month</time>' in english
        assert 'datetime="2026-09" title="September 2026">Two months ago</time>' in english
        assert "14 Personen · 8 Organisationen" in german and "7 Personen · 5 Organisationen" in german
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_web_list_shows_the_first_contact_beside_the_last_in_both_languages():
    started = {**CONTACT, "first_contact": "2026-09-20"}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[started, {**CONTACT, "id": 8, "first_contact": None}]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS):
            english = TestClient(app).get("/contact-feed/?lang=en").text
            german = TestClient(app).get("/contact-feed/?lang=de").text
        header = english[english.index("<thead"):english.index("</thead>")]
        assert header.index("First contact") < header.index("Last contact")
        assert "20.09.2026" in english and "04.10.2026" in english
        assert "Erster Kontakt" in german and "20.09.2026" in german
        # the second row has no first-contact day (its last contact is dated): one dash with the "date not recorded" hint
        assert english.count('<span class="sr-only"> Contacted, date not recorded</span>') == 1
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_the_list_can_be_sorted_by_first_contact_and_by_days_with_a_second_sort():
    validate_feed_filters("", "", "first_contact")
    validate_feed_filters("", "", "pipeline_stage", "days")
    validate_feed_filters("", "", "name", "")
    with pytest.raises(ValueError):
        validate_feed_filters("", "", "name", "sql")


def test_the_second_sort_is_remembered_dropped_when_it_repeats_the_first_and_checked():
    request = Request({"type": "http", "session": {}})
    chosen = remember_feed_filters(request, q="", kind="", stage="", sort="pipeline_stage", dir="asc", then="days", then_dir="desc")
    assert (chosen["then"], chosen["then_dir"]) == ("days", "desc")
    assert "then=days" in feed_page_link(2, chosen) and "then_dir=desc" in feed_page_link(2, chosen)
    # the same column twice adds nothing, so it is dropped
    same = remember_feed_filters(request, q="", kind="", stage="", sort="days", dir="", then="days", then_dir="asc")
    assert (same["then"], same["then_dir"]) == ("", "")
    with pytest.raises(HTTPException) as bad:
        remember_feed_filters(request, q="", kind="", stage="", sort="name", dir="", then="drop table", then_dir="")
    assert bad.value.status_code == 400


def test_web_list_shows_the_stage_means_with_links_a_days_sort_and_the_second_sort():
    means = {"stages": [{"stage": "nibble", "contacts": 3, "counted": 2, "mean": 11},
                        {"stage": "prospect", "contacts": 0, "counted": 0, "mean": None},
                        {"stage": "opportunity", "contacts": 1, "counted": 1, "mean": 40},
                        {"stage": "customer", "contacts": 2, "counted": 2, "mean": 100}],
             "all": {"contacts": 6, "counted": 5, "mean": 62}}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS), \
             patch("gcrm.api.routers.contact_feed.get_stage_means", return_value=means):
            english = TestClient(app).get("/contact-feed/?lang=en&stage=nibble").text
            german = TestClient(app).get("/contact-feed/?lang=de").text
        block = english[english.index('class="stage-means'):english.index("</section>", english.index('class="stage-means'))]
        for stage in ("nibble", "prospect", "opportunity", "customer"):
            assert f"stage={stage}" in block                       # each stage name filters the list to it
        assert re.search(r'stage=(&amp;|&|")', block)               # and the All row sends an empty stage, clearing it
        assert ">11<" in block and ">40<" in block and ">100<" in block and ">62<" in block
        assert 'class="is-active"' in block                        # the chosen stage is marked
        assert "Mean days" in block and "With a day figure" in block
        table = english.index('<table class="contact-feed-table"')
        header = english[table:english.index("</thead>", table)]
        assert "sort=days" in header and "sort=first_contact" in header
        assert 'name="then"' in english and 'name="then_dir"' in english and "Then by" in english
        assert "Mittelwert Tage" in german and "Dann nach" in german
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_the_list_still_loads_without_the_stage_means():
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS), \
             patch("gcrm.api.routers.contact_feed.get_stage_means", side_effect=RuntimeError("db")):
            response = TestClient(app).get("/contact-feed/?lang=en")
    finally:
        app.dependency_overrides.pop(require_login, None)
    assert response.status_code == 200 and 'href="/people/7"' in response.text
    assert 'class="stage-means' not in response.text


def test_the_list_scrolls_with_the_page_not_in_a_box_of_its_own():
    """No window-high scroll box around the list: a second scrollbar inside the page's was one too many.
    The table may still scroll sideways (plain .table-scroll) on a narrow screen."""
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS):
            page = TestClient(app).get("/contact-feed/?lang=en").text
    finally:
        app.dependency_overrides.pop(require_login, None)
    assert "fit-table-height.js" not in page and "fit-window" not in page
    assert re.search(r'<div class="table-scroll">\s*<table class="contact-feed-table">', page)


MEANS = {"stages": [{"stage": "nibble", "contacts": 3, "counted": 2, "mean": 11},
                    {"stage": "customer", "contacts": 2, "counted": 2, "mean": 100}],
         "all": {"contacts": 5, "counted": 4, "mean": 37}}


def _feed_page(query=""):
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[CONTACT]), \
             patch("gcrm.api.routers.contact_feed.get_contact_counts", return_value=COUNTS), \
             patch("gcrm.api.routers.contact_feed.get_stage_means", return_value=MEANS):
            return TestClient(app).get(f"/contact-feed/?lang=en{query}").text
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_the_header_is_compact_hints_folded_and_filter_and_sort_on_one_line():
    page = _feed_page()
    # the two counting hints fold away behind one line; the offline inputs still point at theirs
    help_box = re.search(r'<details class="contact-counts-help">\s*<summary[^>]*>How these are counted</summary>.*?</details>', page, re.S)
    assert help_box and "count once per period" in help_box.group(0) and 'id="offline-hint"' in help_box.group(0)
    # filter and sort: two forms, side by side in one row
    controls = re.search(r'<div class="list-controls list-controls--inline">.*?id="list-filter-form".*?id="list-sort-form"', page, re.S)
    assert controls


def test_the_stage_means_fold_into_one_line_that_carries_the_all_stages_figure():
    folded = _feed_page()
    block = folded[folded.index('class="stage-means'):folded.index("</section>", folded.index('class="stage-means'))]
    summary = re.search(r"<details>\s*<summary>(.*?)</summary>", block, re.S)
    assert summary, "the stage table is folded when no stage is chosen"
    text = re.sub(r"<[^>]+>|\s+", " ", summary.group(1))
    assert "All four stages" in text and "5" in text and "37" in text
    opened = _feed_page("&stage=nibble")                                 # chosen from the table: it stays open
    block = opened[opened.index('class="stage-means'):opened.index("</section>", opened.index('class="stage-means'))]
    assert "<details open>" in block


def test_web_list_shows_my_ratings_instead_of_email_or_phone():
    rated = {**CONTACT, "priority": 2, "long_term_value": 3, "short_term_value": 0}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[rated]) as fetch:
            response = TestClient(app).get("/contact-feed/?lang=en")
    finally:
        app.dependency_overrides.pop(require_login, None)
    assert response.status_code == 200
    header = response.text.split("<thead>")[1].split("</thead>")[0]
    assert ">Priority<" in header and ">LT<" in header and ">ST<" in header
    assert "Email / phone" not in header
    body = response.text.split("<tbody>")[1]
    assert "ann@academy.test" not in body
    assert ">P2<" in body and 'title="High">H<' in body and 'title="Zero">0<' in body
    assert "user_id" in fetch.call_args.kwargs


@pytest.mark.parametrize("sort,column,direction", [
    ("priority", "rating.priority", "ASC"),
    ("long_term_value", "rating.long_term_value", "DESC"),
    ("short_term_value", "rating.short_term_value", "DESC"),
])
def test_feed_sorts_by_my_ratings_best_first(sort, column, direction):
    from unittest.mock import MagicMock

    from gcrm.tools.db_contact_feed import get_contact_feed

    connection = MagicMock()
    connection.cursor.return_value.fetchall.return_value = []
    with patch("gcrm.tools.db_contact_feed.db") as database:
        database.return_value.__enter__.return_value = connection
        get_contact_feed(sort=sort, user_id=9)
    query, parameters = connection.cursor.return_value.execute.call_args.args
    # Best rating first, whatever the pipeline stage.
    assert f"ORDER BY {column} {direction} NULLS LAST" in query
    assert parameters[:2] == [9, 9]  # the two rating tables, read for this user only


def test_web_list_shows_next_contact_with_overdue_marked_and_step_on_hover():
    overdue = {**CONTACT, "id": 1, "next_contact": "2020-01-31", "next_contact_step": "Invite to coffee"}
    upcoming = {**CONTACT, "id": 2, "next_contact": "2099-12-31", "next_contact_step": "Send portfolio"}
    undated = {**CONTACT, "id": 3, "next_contact": None, "next_contact_step": None}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[overdue, upcoming, undated]):
            english = TestClient(app).get("/contact-feed/?lang=en")
            german = TestClient(app).get("/contact-feed/?lang=de")
    finally:
        app.dependency_overrides.pop(require_login, None)
    assert english.status_code == 200
    assert ">Next contact<" in english.text.split("<thead>")[1].split("</thead>")[0]
    assert ">Nächster Kontakt<" in german.text.split("<thead>")[1].split("</thead>")[0]
    rows = english.text.split("<tbody>")[1].split("</tbody>")[0].split("<tr>")[1:]
    assert 'next-step__due next-step__due--overdue" title="Invite to coffee">31.01.2020' in rows[0]
    assert '<span class="sr-only"> · overdue</span>' in rows[0]
    assert 'next-step__due" title="Send portfolio">31.12.2099' in rows[1] and "overdue" not in rows[1]
    assert "next-step__due" not in rows[2]


def test_feed_sorts_by_next_contact_soonest_first_blanks_last():
    from unittest.mock import MagicMock

    from gcrm.tools.db_contact_feed import get_contact_feed

    connection = MagicMock()
    connection.cursor.return_value.fetchall.return_value = []
    with patch("gcrm.tools.db_contact_feed.db") as database:
        database.return_value.__enter__.return_value = connection
        get_contact_feed(sort="next_contact")
    query = connection.cursor.return_value.execute.call_args.args[0]
    assert "ORDER BY next_contact ASC NULLS LAST, kind, id" in query


def test_contacted_without_a_date_shows_a_dash_not_none():
    undated = {**CONTACT, "kind": "organization", "id": 929, "name": "Mischok GmbH", "last_contact": None,
               "last_contact_kind": "organization", "last_contact_id": 929}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[undated]):
            response = TestClient(app).get("/contact-feed/?lang=en")
    finally:
        app.dependency_overrides.pop(require_login, None)
    row = response.text.split("<tbody>")[1].split("</tbody>")[0]
    assert "None" not in row
    assert 'title="Contacted, date not recorded">—</span><span class="sr-only"> Contacted, date not recorded</span>' in row


def test_every_name_on_the_list_shows_its_id_to_tell_duplicates_apart():
    organization = {**CONTACT, "kind": "organization", "id": 1193, "name": "BIB Augsburg GmbH Wallstraße",
                    "people": [{"id": 750, "name": "Anke Mufti", "description": None, "email": None,
                                "phone": None, "last_contact": "2026-10-05"}]}
    person = {**CONTACT, "id": 7}
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.contact_feed.get_contact_feed", return_value=[organization, person]):
            body = TestClient(app).get("/contact-feed/?lang=en").text.split("<tbody>")[1]
    finally:
        app.dependency_overrides.pop(require_login, None)
    for shown in ('BIB Augsburg GmbH Wallstraße</a> <span class="record-id">#1193</span>',
                  'Anke Mufti</a> <span class="record-id">#750</span>',
                  'Ann</a> <span class="record-id">#7</span>'):
        assert shown in body
