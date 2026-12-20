import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg2.errors import InsufficientPrivilege
from starlette.middleware.sessions import SessionMiddleware

from gcrm.api import auth
from gcrm.api.body_limit import BodyLimitMiddleware
from gcrm.api.browser_headers import BrowserHeadersMiddleware
from gcrm.api.browser_sessions import refresh_browser_session
from gcrm.api.csrf import accepts_browser_write
from gcrm.api.redirects import local_path
from gcrm.api.routers import (
    account,
    activity,
    agent_keys,
    api_account,
    api_activity,
    api_approvals,
    api_areas,
    api_auth,
    api_cards,
    api_deals,
    api_documents,
    api_field,
    api_help,
    api_inbox,
    api_organizations,
    api_people,
    api_people_interactions,
    api_pipeline,
    api_push,
    api_recon,
    api_record_edit,
    api_research,
    api_saved_messages,
    api_search,
    api_signs,
    api_sync,
    api_voice,
    approval,
    areas,
    backups,
    booking_admin,
    booking_public,
    contact_dates,
    contact_feed,
    contracts,
    deals,
    drafts,
    follow_ups,
    forecast,
    help,
    inbox,
    income_calculator,
    legal,
    marketing,
    offers,
    offline_changes,
    organization_create,
    organizations,
    people,
    research,
    statistics,
    two_factor,
    users,
)
from gcrm.audit_context import CorrelationIdFilter, audit_scope
from gcrm.config import SESSION_COOKIE_SECURE, SESSION_SECRET
from gcrm.i18n import SUPPORTED_LANGUAGES
from gcrm.tools.backup_schedule import start_backup_loop
from gcrm.tools.statistics_history import start_snapshot_loop
from gcrm.workspace_context import require_workspace_scope, set_workspace_id

# The remote MCP connector (Claude from anywhere, gcrm/mcp/remote.py). Its own failure
# domain: if it cannot load, the web app and phone API still start, without /mcp.
try:
    from gcrm.mcp import remote as remote_mcp
except Exception:  # pragma: no cover - logged and survived, never fatal
    logging.getLogger(__name__).exception("remote MCP not loaded; /mcp is unavailable")
    remote_mcp = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Keep the daily pipeline log while the app runs (PIPELINE_SNAPSHOTS=off to
    skip, e.g. in a one-off container) and send the scheduled data backups
    (BACKUP_SCHEDULER=off to skip). A failing snapshot or backup is logged, never fatal.
    Also runs the remote MCP's session manager, which /mcp needs."""
    if os.getenv("PIPELINE_SNAPSHOTS", "on") != "off":
        start_snapshot_loop()
    if os.getenv("BACKUP_SCHEDULER", "on") != "off":
        start_backup_loop()
    if remote_mcp is None:
        yield
        return
    async with remote_mcp.running():
        yield


app = FastAPI(title="EngCRM Supervisor", docs_url=None, redoc_url=None, lifespan=lifespan)
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
AUTHENTICATION_PATHS = frozenset({"/login", "/logout", "/signup", "/forgot-password", "/reset-password"})
for handler in logging.getLogger().handlers:
    handler.addFilter(CorrelationIdFilter())


@app.exception_handler(InsufficientPrivilege)
async def unavailable_workspace_record(request: Request, error: InsufficientPrivilege):
    logging.getLogger(__name__).warning("workspace access refused: request=%s", request.state.correlation_id)
    return JSONResponse({"detail": "Record unavailable in this workspace"}, status_code=403)


@app.middleware("http")
async def add_correlation_id(request: Request, call_next):
    """Attach a request ID to every HTTP response and downstream audit event.

    Also handles a `?lang=de`/`?lang=en` query param as a pre-login language
    toggle (login/forgot-password/reset-password/Impressum have no account
    yet to read a preference from). Any page can carry this param; a signed-
    in user's account-level preference (set on login) simply overwrites it
    the moment they authenticate.
    """
    supplied = request.headers.get("x-request-id", "")
    # Echoed in responses and written to audit records: accept only a short, plain token.
    correlation_id = supplied if REQUEST_ID.fullmatch(supplied) else uuid4().hex[:16]
    request.state.correlation_id = correlation_id
    session = request.session
    lang = request.query_params.get("lang")
    if lang in SUPPORTED_LANGUAGES:
        session["ui_language"] = lang
    set_workspace_id(None)
    require_workspace_scope(False)
    if not request.url.path.startswith(("/api/", "/mcp")):
        try:
            identity = await refresh_browser_session(request, auth.ADMIN_PASSWORD)
        except Exception:
            logging.getLogger(__name__).exception("browser session lookup unavailable")
            return JSONResponse({"detail": "Authentication temporarily unavailable"}, status_code=503)
        if identity and request.url.path not in AUTHENTICATION_PATHS:
            set_workspace_id(identity["workspace_id"])
    if not await accepts_browser_write(request):
        return JSONResponse({"detail": "Please reload the page and try again."}, status_code=403)
    actor = session.get("email") or "anonymous"
    with audit_scope(actor, "user", correlation_id):
        response = await call_next(request)
    response.headers["X-Request-ID"] = correlation_id
    return response

# CORS for the mobile app — it authenticates with a bearer JWT (no cookies),
# so allowing all origins is safe here.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["*"],
)

# Session secret + cookie-secure flag are resolved in gcrm.config (fail-closed in
# production). https_only must be true when the app is served over HTTPS.
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    https_only=SESSION_COOKIE_SECURE,
    same_site="lax",
)
# Inside BrowserHeaders (so a 413 still carries the security headers) and outside the session
# and CSRF layers (so an oversized body is refused before either reads it).
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(BrowserHeadersMiddleware)

UI_DIR = Path(__file__).parent.parent / "ui"
app.mount("/static", StaticFiles(directory=str(UI_DIR / "static")), name="static")
if remote_mcp is not None:
    app.mount("/mcp", remote_mcp.asgi_app(), name="mcp")
    app.add_middleware(remote_mcp.BareMcpPath)

app.include_router(auth.router)
app.include_router(legal.router)
app.include_router(booking_public.router)
app.include_router(booking_admin.router)
app.include_router(account.router)
app.include_router(agent_keys.router)
app.include_router(backups.router)
app.include_router(forecast.router)
app.include_router(contracts.router)
app.include_router(income_calculator.router)
app.include_router(two_factor.router)
app.include_router(approval.router)
app.include_router(offline_changes.router)
app.include_router(activity.router)
app.include_router(organization_create.router)
app.include_router(organizations.router)
app.include_router(people.router)
app.include_router(deals.router)
app.include_router(offers.router)
app.include_router(research.router)
app.include_router(statistics.router)
app.include_router(areas.router)
app.include_router(inbox.router)
app.include_router(marketing.router)
app.include_router(drafts.router)
app.include_router(users.router)
app.include_router(help.router)

# Mobile JSON API (bearer-JWT, under /api/*)
app.include_router(api_auth.router)
app.include_router(api_sync.router)
app.include_router(api_account.router)
app.include_router(api_push.router)
app.include_router(api_approvals.router)
app.include_router(api_inbox.router)
app.include_router(api_organizations.router)
app.include_router(api_record_edit.router)
app.include_router(api_activity.router)
app.include_router(api_research.router)
app.include_router(api_cards.router)
app.include_router(api_signs.router)
app.include_router(api_documents.router)
app.include_router(api_voice.router)
app.include_router(api_deals.router)
app.include_router(api_people.router)
app.include_router(api_people_interactions.router)
app.include_router(api_search.router)
app.include_router(contact_feed.router)
app.include_router(follow_ups.router)
app.include_router(contact_dates.router)
app.include_router(api_pipeline.router)
app.include_router(api_areas.router)
app.include_router(api_recon.router)
app.include_router(api_help.router)
app.include_router(api_saved_messages.router)
app.include_router(api_field.router)


@app.get("/contacts/{rest:path}", include_in_schema=False)
def contacts_moved_to_organizations(rest: str, request: Request):
    """Keep every /contacts link working: bookmarks, the printed briefs people
    carry to visits, and any page still open in a browser tab when this shipped.

    Only the web UI moved. The mobile API stays on /api/contacts, because
    installed apps cannot be asked to update on our schedule."""
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=local_path(f"/organizations/{rest}{query}", "/organizations/"), status_code=301)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return RedirectResponse(url="/approvals/")


def run():
    import uvicorn

    from gcrm.config import HOST, PORT
    uvicorn.run("gcrm.api.main:app", host=HOST, port=PORT, reload=True)


if __name__ == "__main__":
    run()
