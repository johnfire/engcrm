"""The agent keys page: make a key with your password, see it once, revoke it."""
import re

import pytest
from fastapi.testclient import TestClient

from gcrm.api.main import app
from gcrm.api.security import hash_password
from gcrm.db.connection import db
from gcrm.mcp.tokens import create_token, verify_token

pytestmark = pytest.mark.integration

PASSWORD = "a long test password"


def _user(email, role="admin"):
    with db() as connection:
        cursor = connection.cursor()
        cursor.execute("INSERT INTO users (email, password_hash, role, workspace_id) "
                       "SELECT %s, %s, %s, id FROM workspaces WHERE slug = 'default' RETURNING id",
                       (email, hash_password(PASSWORD), role))
        return cursor.fetchone()["id"]


def _signed_in(email):
    client = TestClient(app)
    client.post("/login", data={"email": email, "password": PASSWORD})
    return client


def test_a_key_is_shown_once_and_can_be_revoked(clean_database):
    _user("chris@example.test")
    client = _signed_in("chris@example.test")
    page = client.get("/settings/agent-keys")
    assert page.status_code == 200
    assert page.headers["referrer-policy"] == "same-origin"  # otherwise real browsers cannot submit the form
    made = client.post("/settings/agent-keys", data={"label": "Qwen4", "full": "1", "current_password": PASSWORD})
    key = re.search(r'<code id="new-key">(engcrm_[\w-]+)</code>', made.text).group(1)
    assert made.headers["cache-control"] == "no-store"
    account = verify_token(key)
    assert account["scope"] == "full"
    again = client.get("/settings/agent-keys")
    assert "Qwen4" in again.text and key not in again.text
    client.post(f"/settings/agent-keys/{account['token_id']}/revoke")
    assert verify_token(key) is None


def test_no_key_without_the_password_and_none_for_a_non_admin(clean_database):
    _user("chris@example.test")
    _user("reader@example.test", role="spectator")
    client = _signed_in("chris@example.test")
    refused = client.post("/settings/agent-keys", data={"label": "x", "current_password": "wrong"})
    assert refused.status_code == 400 and "engcrm_" not in refused.text
    assert _signed_in("reader@example.test").get("/settings/agent-keys").status_code == 403


def test_one_admin_cannot_revoke_anothers_key(clean_database):
    mine, theirs = _user("chris@example.test"), _user("other@example.test")
    assert mine != theirs
    key = create_token(theirs, "theirs")
    client = _signed_in("chris@example.test")
    assert client.post(f"/settings/agent-keys/{verify_token(key)['token_id']}/revoke").status_code == 404
    assert verify_token(key)


def test_the_two_factor_page_lets_a_browser_submit_its_form(clean_database):
    """"no-referrer" made real browsers post Origin: null, which the request check refuses."""
    _user("chris@example.test")
    page = _signed_in("chris@example.test").get("/settings/two-factor")
    assert page.headers["referrer-policy"] == "same-origin"
