"""Follow-up web routes expose the review and task actions to signed-in users."""
import re
from datetime import date, datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from gcrm.api.auth import require_admin, require_login
from gcrm.api.main import app

client = TestClient(app)


def test_follow_up_page_shows_filters_and_review_link():
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.follow_ups.find_follow_ups", return_value=[]), \
             patch("gcrm.api.routers.follow_ups.list_offers", return_value=[]), \
             patch("gcrm.api.routers.follow_ups.list_follow_up_people", return_value=[]), \
             patch("gcrm.api.routers.follow_ups.list_follow_up_targets", return_value=[]):
            response = client.get("/follow-ups/")
        assert response.status_code == 200
        assert "Review older follow-ups" in response.text
        assert 'name="direction"' in response.text
        assert "Undated follow-ups remain visible" in response.text
    finally:
        app.dependency_overrides.pop(require_login, None)


def test_follow_up_completion_uses_identity_and_version():
    app.dependency_overrides[require_login] = lambda: "admin"
    app.dependency_overrides[require_admin] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.follow_ups.change_follow_up_status") as change:
            response = client.post("/follow-ups/17/status", data={"status": "completed",
                                   "version": "2026-11-24T09:00:00+00:00"}, follow_redirects=False)
        assert response.status_code == 303
        assert change.call_args.args[:2] == (17, "completed")
    finally:
        app.dependency_overrides.pop(require_login, None)
        app.dependency_overrides.pop(require_admin, None)


def _page(query="", tasks=()):
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.follow_ups.find_follow_ups", return_value=list(tasks)) as find, \
             patch("gcrm.api.routers.follow_ups.list_offers", return_value=[]), \
             patch("gcrm.api.routers.follow_ups.list_follow_up_people", return_value=[]), \
             patch("gcrm.api.routers.follow_ups.list_follow_up_targets", return_value=[]):
            return client.get(f"/follow-ups/?lang=en{query}"), find
    finally:
        app.dependency_overrides.pop(require_login, None)


def _task(number, due=None):
    return {"id": number, "due_date": due, "contact_id": 1, "organization_name": "Example GmbH", "person_id": None,
            "contact_person_id": None, "task_type": "commitment", "deal_id": None, "offer_name": None,
            "pipeline_stage": None, "deal_status": None, "task_text": f"step {number}",
            "updated_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}


def test_the_chosen_sort_reaches_the_query_and_every_link_keeps_it():
    tasks = [_task(n, date(2027, 1, n)) for n in range(1, 27)]          # 26: one more than a page, so a Next link
    response, find = _page("&sort=stage&direction=desc&stage=prospect", tasks)
    assert response.status_code == 200
    assert (find.call_args.kwargs["sort"], find.call_args.kwargs["direction"]) == ("stage", "desc")
    next_link = re.search(r'<a href="(/follow-ups/\?[^"]*page=2[^"]*)"', response.text).group(1)
    assert "sort=stage" in next_link and "direction=desc" in next_link and "stage=prospect" in next_link
    form = re.search(r'<form method="get" action="/follow-ups/".*?</form>', response.text, re.S).group(0)
    assert re.search(r'<option value="stage"\s+selected', form) and re.search(r'<option value="desc"\s+selected', form)


def test_the_column_headers_sort_and_a_second_click_turns_the_order_round():
    head = re.search(r"<thead>.*?</thead>", _page("&stage=prospect")[0].text, re.S).group(0)
    for key in ("date", "name", "type", "offer", "stage", "status"):    # nothing chosen: date ascending is the default
        first = "desc" if key == "date" else "asc"
        assert re.search(rf'<th class="sortable"[^>]*><a href="/follow-ups/\?[^"]*sort={key}&amp;direction={first}', head), key
    assert head.count("aria-sort") == 1 and 'aria-sort="ascending"' in head      # the date column, the default
    head = re.search(r"<thead>.*?</thead>", _page("&sort=offer&direction=asc&stage=prospect")[0].text, re.S).group(0)
    offer = re.search(r'aria-sort="ascending"><a href="([^"]+)"', head).group(1)
    assert "sort=offer&amp;direction=desc" in offer and "stage=prospect" in offer and "page=1" in offer


def test_the_undated_heading_only_belongs_to_the_date_order():
    tasks = [_task(1, date(2027, 1, 1)), _task(2), _task(3, date(2027, 2, 1)), _task(4)]
    by_date = _page("", [tasks[0], tasks[2], tasks[1], tasks[3]])[0].text
    assert by_date.count('class="follow-up-group"') == 1
    by_name = _page("&sort=name", tasks)[0].text                         # undated steps mixed in: no heading
    assert 'class="follow-up-group"' not in by_name


def test_an_unknown_sort_is_a_bad_request_not_a_crash():
    app.dependency_overrides[require_login] = lambda: "admin"
    try:
        with patch("gcrm.api.routers.follow_ups.find_follow_ups", side_effect=ValueError("Invalid follow-up sort")), \
             patch("gcrm.api.routers.follow_ups.list_offers", return_value=[]):
            assert client.get("/follow-ups/?sort=nonsense").status_code == 400
    finally:
        app.dependency_overrides.pop(require_login, None)
