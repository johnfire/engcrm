"""The record tools of the remote MCP, over HTTP against the real schema."""
import json

import pytest
from fastapi.testclient import TestClient

from gcrm.api.main import app
from gcrm.api.rate_limit import FixedWindowRateLimiter
from gcrm.db.connection import db
from gcrm.mcp import records, remote
from gcrm.mcp.tokens import create_token

pytestmark = pytest.mark.integration


def _rows(query, params=()):
    with db() as connection:
        cursor = connection.cursor()
        cursor.execute(query, params)
        return [dict(row) for row in cursor.fetchall()] if cursor.description else []


@pytest.fixture
def account(clean_database):
    return _rows("INSERT INTO users (email, password_hash, role, workspace_id) "
                 "SELECT 'chris@example.test', 'hash', 'admin', id FROM workspaces WHERE slug = 'default' "
                 "RETURNING id, workspace_id")[0]


@pytest.fixture
def client(account, monkeypatch):
    # The limiter lives in the process; these tests make more calls than a minute allows one key.
    monkeypatch.setattr(remote, "_limiter", FixedWindowRateLimiter(max_attempts=10_000, window_seconds=60))
    with TestClient(app) as test_client:
        yield test_client


def _caller(client, token):
    def call(name, /, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}
        response = client.post("/mcp/", content=json.dumps(body), headers={
            "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json"})
        result = response.json()["result"]
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])
    return call


@pytest.fixture
def call(client, account):
    yield _caller(client, create_token(account["id"], "agent", "full"))
    # Offers and workspaces survive clean_database, so take back what a test here added.
    _rows("DELETE FROM offers WHERE slug = 'mcp-test-offer'")


def _organization(call, name="Beispiel GmbH"):
    return call("add_organization", name=name, city="Augsburg")["organization_id"]


def test_a_field_key_cannot_touch_records(client, account):
    call = _caller(client, create_token(account["id"], "phone"))
    for name, arguments in (("describe_data", {}), ("list_records", {"record_type": "organizations"}),
                            ("create_record", {"record_type": "cities", "values": {"city": "X"}}),
                            ("delete_record", {"record_type": "organizations", "record_id": 1, "confirm": True})):
        assert "full-access key" in call(name, **arguments)["error"]


def test_every_listed_type_can_be_described_and_listed(call):
    for record_type in records.TYPES:
        described = call("describe_data", record_type=record_type)
        assert "error" not in described, (record_type, described)
        listed = call("list_records", record_type=record_type, search="x")
        assert "records" in listed, (record_type, listed)


def test_no_secret_or_account_data_is_reachable(call):
    for record_type in records.TYPES:
        fields = call("describe_data", record_type=record_type)["fields"]
        assert not [f for f in fields if "token" in f or "hash" in f or "password" in f or "encrypted" in f]
    tables = {t.table for t in records.TYPES.values()}
    assert not tables & {"users", "workspaces", "mcp_tokens", "web_sessions", "backup_files", "push_tokens"}
    assert "Unknown record type" in call("list_records", record_type="users")["error"]
    assert "Cannot set" in call("create_record", record_type="cities",
                                values={"city": "X", "workspace_id": 99})["error"]
    assert "No field" in call("list_records", record_type="cities", filters={"1=1; --": 1})["error"]


def test_add_change_delete_restore_and_undo(call):
    organization = _organization(call)
    person = call("create_record", record_type="people",
                  values={"name": "Eva Muster", "contact_id": organization})["record"]
    changed = call("update_record", record_type="people", record_id=person["id"], values={"title": "CTO"})
    assert changed["record"]["title"] == "CTO"
    assert call("undo_last")["undone"] is True
    assert call("get_record", record_type="people", record_id=person["id"])["record"]["title"] is None

    preview = call("delete_record", record_type="organizations", record_id=organization)
    assert preview["deleted"] is False and preview["linked"]["people"] == 1
    assert call("delete_record", record_type="organizations", record_id=organization, confirm=True)["deleted"]
    assert call("list_records", record_type="organizations")["records"] == []
    assert call("restore_record", record_type="organizations", record_id=organization)["restored"]
    assert len(call("list_records", record_type="organizations", search="Beispiel")["records"]) == 1


def test_a_removed_row_comes_back_with_undo(call):
    city = call("create_record", record_type="cities", values={"city": "Kaufering"})["record"]
    assert call("delete_record", record_type="cities", record_id=city["id"], confirm=True)["deleted"]
    assert call("list_records", record_type="cities")["records"] == []
    assert call("undo_last")["undone"] is True
    assert call("get_record", record_type="cities", record_id=city["id"])["record"]["city"] == "Kaufering"


def test_follow_ups_keep_the_deal_card_right(call):
    organization = _organization(call)
    offer = _rows("SELECT id FROM offers LIMIT 1")[0]["id"]
    deals = call("list_records", record_type="deals", filters={"contact_id": organization})["records"]
    deal = deals[0]["id"] if deals else call("create_record", record_type="deals",
                                             values={"contact_id": organization, "offer_id": offer})["record"]["id"]
    made = call("create_record", record_type="follow_ups", values={
        "contact_id": organization, "deal_id": deal, "task_text": "Send quote",
        "task_type": "commitment", "status": "active"})
    assert "record" in made, made
    task = made["record"]
    step = lambda: call("get_record", record_type="deals", record_id=deal)["record"]["next_step"]  # noqa: E731
    assert step() == "Send quote"
    done = call("update_record", record_type="follow_ups", record_id=task["id"], values={"status": "completed"})
    assert done["record"]["completed_at"] and step() is None


def test_suppression_and_drafts_cannot_be_weakened(call):
    organization = _organization(call)

    def change(values):
        return call("update_record", record_type="organizations", record_id=organization, values=values)

    assert change({"do_not_contact": True})["saved"]
    assert "switched on" in change({"do_not_contact": False})["error"]
    assert "web address" in change({"website": "javascript:alert(1)"})["error"]
    assert "Cannot set status" in call("create_record", record_type="email_drafts", values={
        "contact_id": organization, "draft_subject": "s", "draft_body": "b", "status": "approved"})["error"]


def test_another_workspace_does_not_exist(call):
    other = _rows("INSERT INTO workspaces (name, slug) VALUES ('Other', 'other') "
                  "ON CONFLICT (slug) DO UPDATE SET name = 'Other' RETURNING id")[0]["id"]
    foreign = _rows("INSERT INTO contacts (name, workspace_id) VALUES ('Fremd AG', %s) RETURNING id",
                    (other,))[0]["id"]
    assert call("list_records", record_type="organizations", search="Fremd")["records"] == []
    for name, extra in (("get_record", {}), ("update_record", {"values": {"notes": "x"}}),
                        ("delete_record", {"confirm": True}), ("erase_record", {"confirm_name": "Fremd AG"})):
        assert "no contacts record" in call(name, record_type="organizations", record_id=foreign, **extra)["error"]
    assert "no contacts record" in call("create_record", record_type="people",
                                        values={"name": "Eve", "contact_id": foreign})["error"]
    for record_type, values in (
            ("shows", {"name": "Messe", "venue_contact_id": foreign}),
            ("map_pins", {"contact_id": foreign, "list_name": "l", "place_key": "k", "maps_name": "m"})):
        assert "no contacts record" in call("create_record", record_type=record_type, values=values)["error"]
    assert _rows("SELECT name, notes, deleted_at FROM contacts WHERE id = %s", (foreign,))[0] == {
        "name": "Fremd AG", "notes": None, "deleted_at": None}


def test_erasing_needs_the_exact_name_and_leaves_no_copy(call):
    organization = _organization(call)
    call("update_record", record_type="organizations", record_id=organization, values={"notes": "private"})
    assert call("erase_record", record_type="organizations", record_id=organization)["erased"] is False
    assert call("erase_record", record_type="organizations", record_id=organization,
                confirm_name="Beispiel GmbH")["erased"] is True
    assert _rows("SELECT 1 FROM contacts") == []
    assert _rows("SELECT 1 FROM mcp_actions") == []


def test_every_writable_type_can_be_added_changed_and_deleted(call):
    organization = _organization(call)
    offer = _rows("SELECT id FROM offers LIMIT 1")[0]["id"]
    made = {}

    def add(record_type, **values):
        result = call("create_record", record_type=record_type, values=values)
        assert "record" in result, (record_type, result)
        made[record_type] = result["record"]["id"]
        return result["record"]["id"]

    person = add("people", name="Eva Muster", contact_id=organization)
    deals = call("list_records", record_type="deals", filters={"contact_id": organization})["records"]
    deal = deals[0]["id"] if deals else add("deals", contact_id=organization, offer_id=offer)
    add("activities", contact_id=organization, interaction_date="2026-12-01", method="phone")
    add("person_notes", person_id=person, note="Met at the fair")
    add("follow_ups", contact_id=organization, task_text="Call", task_type="check_in", status="active")
    add("offers", slug="mcp-test-offer", name="Test offer", revenue_kind="one_off")
    contract = add("contracts", deal_id=deal, title="Pilot")
    add("contract_links", contract_id=contract, label="PDF", url="https://example.test/a.pdf")
    add("sales", deal_id=deal, contract_id=contract, amount_eur=100, won_on="2026-12-01", status="booked")
    add("subscriptions", deal_id=deal, amount_eur_month=50, started_on="2026-12-01")
    add("other_income", label="Grant", amount_eur=10, first_received_on="2026-12-01", payments=1,
        covers_from="2026-12-01")
    add("email_drafts", contact_id=organization, draft_subject="Hi", draft_body="Text")
    add("consent", contact_id=organization, legal_basis="legitimate_interest", opt_out=True)
    add("research_dossiers", contact_id=organization, evidence=[{"a": 1}])
    add("analyses", contact_id=organization, recommended_services=["audit"])
    city = add("cities", city="Kaufering")
    add("city_scans", city_id=city, level=1)
    add("scan_areas", latitude=48.0, longitude=10.8, radius_m=500)
    add("map_pins", contact_id=organization, list_name="l", place_key="k", maps_name="m")
    add("shows", name="Messe", venue_contact_id=organization)
    add("saved_messages", title="Intro", body="Hello")
    add("booking_types", kind="video", minutes=30, weekdays=[1, 2])
    add("booking_hours", weekday=1, opens="09:00", closes="12:00")
    add("booking_blocks", starts_at="2027-01-01T09:00:00+01:00", ends_at="2027-01-01T10:00:00+01:00")

    writable = {name for name, t in records.TYPES.items() if "c" in t.ops}
    assert writable - set(made) <= {"deals"}  # deals may already exist for a new organization

    for record_type, record_id in reversed(list(made.items())):
        if "d" not in records.TYPES[record_type].ops:
            continue
        gone = call("delete_record", record_type=record_type, record_id=record_id, confirm=True)
        assert gone.get("deleted"), (record_type, gone)
        undone = call("undo_last")
        assert undone.get("undone"), (record_type, undone)
        back = call("list_records", record_type=record_type, filters={"id": record_id})["records"]
        assert len(back) == 1, record_type


def test_a_field_key_undoes_only_field_saves(client, account, call):
    phone = _caller(client, create_token(account["id"], "phone"))
    organization = _organization(phone)
    call("create_record", record_type="cities", values={"city": "Kaufering"})
    assert phone("undo_last")["undone"] is True
    assert _rows("SELECT deleted_at FROM contacts WHERE id = %s", (organization,))[0]["deleted_at"]
    assert len(call("list_records", record_type="cities")["records"]) == 1


def test_lists_give_the_total_and_page_through_everything(call):
    _rows("INSERT INTO contacts (name, city) SELECT 'Firma ' || n, 'Augsburg' FROM generate_series(1, 120) n")
    seen, offset = [], 0
    while offset is not None:
        page = call("list_records", record_type="organizations", limit=50, offset=offset, fields=["name"])
        assert page["total"] == 120 and set(page["records"][0]) == {"id", "name"}
        seen += [r["name"] for r in page["records"]]
        offset = page["next_offset"]
    assert len(set(seen)) == 120


def test_names_are_found_anywhere_in_the_database(call):
    _rows("INSERT INTO contacts (name, city) SELECT 'Firma ' || n, 'Augsburg' FROM generate_series(1, 120) n")
    _rows("INSERT INTO contacts (name, deleted_at) VALUES ('LIGO', NOW())")
    result = call("find_records", record_type="organizations", names=["firma 1", "LIGO", "Niemand_%"])
    first = result["found"]["firma 1"]
    assert first["records"][0]["name"] == "Firma 1" and first["matches"] > 5 and len(first["records"]) == 5
    assert result["found"]["LIGO"]["records"][0]["deleted_at"]
    assert result["not_found"] == ["Niemand_%"]
    assert "no name" in call("find_records", record_type="deals", names=["x"])["error"]


def test_a_record_comes_with_my_ratings_and_everything_linked(call, account):
    organization = _organization(call)
    person = call("create_record", record_type="people",
                  values={"name": "Eva Muster", "contact_id": organization})["record"]["id"]
    call("set_ratings", organization_id=organization, priority=2, short_term_value=3, long_term_value=1)
    call("set_ratings", person_id=person, priority=1)
    call("log_activity", note="Visited", organization_id=organization)
    other = _rows("INSERT INTO users (email, password_hash, role, workspace_id) SELECT 'b@example.test', 'h', "
                  "'admin', %s RETURNING id", (account["workspace_id"],))[0]["id"]
    _rows("INSERT INTO contact_user_priorities (user_id, contact_id, priority) VALUES (%s, %s, 6)",
          (other, organization))

    full = call("get_record", record_type="organizations", record_id=organization)
    assert full["my_ratings"] == {"priority": 2, "short_term_value": 3, "long_term_value": 1}
    assert full["related"]["people"]["records"][0]["my_ratings"] == {"priority": 1}
    assert full["related"]["activities"]["records"][0]["summary"] == "Visited"
    found = call("find_records", record_type="organizations", names=["beispiel"])
    assert found["found"]["beispiel"]["records"][0]["my_ratings"]["priority"] == 2
    assert call("get_record", record_type="people", record_id=person)["my_ratings"] == {"priority": 1}
