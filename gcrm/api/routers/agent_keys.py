"""Settings page where an admin makes and revokes keys for the MCP connector (/mcp).

A new key is shown once, on the response that made it; only its hash is stored. Making one
needs the current password, so an unattended signed-in browser cannot mint access."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from gcrm.api.auth import require_admin
from gcrm.api.rate_limit import rate_limit_auth
from gcrm.api.redirects import local_redirect
from gcrm.api.security import verify_password
from gcrm.api.templates import templates
from gcrm.i18n import DEFAULT_LANGUAGE
from gcrm.i18n import translate as t
from gcrm.mcp.tokens import create_token, list_tokens, revoke_token
from gcrm.tools.db_users import get_user_by_email

router = APIRouter(prefix="/settings/agent-keys", dependencies=[Depends(require_admin)])


def _account(request: Request) -> dict:
    """The signed-in person: a key always acts as one user, so the shared admin login has none."""
    if request.session.get("user_id") is None:
        raise HTTPException(400, "Use an individual account to make agent keys")
    user = get_user_by_email(request.session["email"])
    if not user or user["id"] != request.session["user_id"]:
        raise HTTPException(401, "Account unavailable")
    return user


def _page(request: Request, user: dict, new_key: str = "", error: str = ""):
    language = request.session.get("ui_language", DEFAULT_LANGUAGE)
    response = templates.TemplateResponse(
        "agent_keys.html",
        {"request": request, "keys": list_tokens(user["id"]), "new_key": new_key,
         "error": t(error, language) if error else ""},
        status_code=400 if error else 200,
    )
    response.headers["Content-Security-Policy"] = (
        f"default-src 'none'; script-src 'nonce-{request.state.csp_nonce}'; style-src 'self'; font-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "same-origin"  # "no-referrer" makes the form send Origin: null, which is refused
    response.headers["X-Frame-Options"] = "DENY"
    return response


@router.get("", response_class=HTMLResponse)
def page(request: Request):
    return _page(request, _account(request))


@router.post("", response_class=HTMLResponse)
def create(request: Request, current_password: str = Form(...), label: str = Form(""), full: str = Form(""),
           _throttle: None = Depends(rate_limit_auth)):
    user = _account(request)
    if not 0 < len(label.strip()) <= 60:
        return _page(request, user, error="agentKeys.nameRequired")
    if not verify_password(current_password, user["password_hash"]):
        return _page(request, user, error="agentKeys.wrongPassword")
    return _page(request, user, new_key=create_token(user["id"], label, "full" if full else "field"))


@router.post("/{key_id}/revoke")
def revoke(request: Request, key_id: int):
    if not revoke_token(key_id, _account(request)["id"]):
        raise HTTPException(404, "No live key with that number")
    return local_redirect("/settings/agent-keys")
