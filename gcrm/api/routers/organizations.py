import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from gcrm.api.auth import require_admin, require_login
from gcrm.api.offer_filter import web_offer_filter
from gcrm.api.redirects import local_redirect
from gcrm.api.routers.deals import panel_context
from gcrm.api.templates import templates
from gcrm.db.connection import db
from gcrm.geo import distance_km_sql
from gcrm.organization_state import (
    PIPELINE_STAGES,
    SUPPRESSION_FLAGS,
)
from gcrm.pipeline_days import days_to_customer
from gcrm.supervisor.organization_opportunity_analysis import analyse_organization_opportunity
from gcrm.tools.db_audit import log_audit
from gcrm.tools.db_contact_dates import contact_span
from gcrm.tools.db_deals import (
    deal_filters,
    deal_sort_sql,
    deals_json_sql,
    organization_deal_join,
    stage_and_status_counts,
)
from gcrm.tools.db_interactions import delete_meeting_note, get_visit_summary
from gcrm.tools.db_linkedin import (
    REACHABLE_PAGE_SIZE,
    get_known_people_for_org,
    get_reachable_fits,
)
from gcrm.tools.db_personal_priorities import set_organization_rating, set_personal_priority
from gcrm.tools.db_personal_ratings import VALUE_HORIZONS
from gcrm.tools.map_pins import pins_for_contact
from gcrm.tools.privacy_retention import erase_organization
from gcrm.tools.revenue import (
    business_revenue,
    owner_total_value,
    revenue_columns_sql,
    revenue_sort_sql,
)
from gcrm.tools.search import geocode
from gcrm.tools.statistics import get_sales

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/organizations", tags=["organizations"], dependencies=[Depends(require_login)])

# The vocabulary lives in gcrm/organization_state.py — every picker and filter on
# the site reads it from there so they cannot drift apart again.

PAGE_SIZE = 100

SORT_COLUMNS = {
    "id":           "c.id",
    "name":         "lower(c.name)",
    "city":         "lower(c.city)",
    "type":         "lower(c.type)",
    "fit":          "c.fit_score",
    "personal_priority": "cup.priority",
    "short_term_value": "cup.short_term_value",
    "long_term_value": "cup.long_term_value",
    "starred":      "c.starred",
    "last_contact": "MAX(i.interaction_date)",
    "created_at":   "c.created_at",
    "distance":     "distance_km",
}

_DISTANCE_KM_SQL = distance_km_sql("c.latitude", "c.longitude")

# Every list query reads the stage and status from the organization's Consulting deal, aliased d.
_DEAL_JOIN = organization_deal_join("c", "d")


class PersonalPriorityBody(BaseModel):
    priority: int | None = None


class ValueRatingBody(BaseModel):
    value: int | None = None  # 3 high, 2 medium, 1 low, 0 zero; null clears it


def _priority_join(user_id: int | None) -> tuple[str, list]:
    if user_id is None:
        return "LEFT JOIN contact_user_priorities cup ON FALSE", []
    return (
        "LEFT JOIN contact_user_priorities cup "
        "ON cup.contact_id = c.id AND cup.user_id = %s",
        [user_id],
    )


def _sort_column(sort: str, offer: str | None) -> str:
    """The ORDER BY expression; status sorts by the shown offer's deal (or every
    offer's, in offer order)."""
    if sort in ("status", "pipeline_stage"):
        return deal_sort_sql("c", "contact_id", offer, sort)
    if sort in ("revenue_collected", "revenue_total"):
        return revenue_sort_sql("c", sort, offer)
    return SORT_COLUMNS.get(sort, "c.created_at")


def _build_organization_filters(
    status, type, q, has_contact, personal_priority="", workspace_id=None, stage="", suppressed="",
    linkedin="", offer=None, on_map="",
):
    """Build the WHERE clause + bound params for the contact list from the query
    filters. The name/city search is a parenthesized OR so it can't leak past an
    AND — don't regress that. With an `offer`, only organizations pitched it are
    listed and stage/status are that deal's; without one, any deal counts."""
    conditions = ["c.deleted_at IS NULL"]
    deal_conditions, params = deal_filters("c", "contact_id", offer, stage, status)
    conditions += deal_conditions
    if suppressed in SUPPRESSION_FLAGS:
        conditions.append(f"c.{suppressed} = TRUE")
    if type:
        conditions.append("lower(c.type) = lower(%s)")
        params.append(type)
    if q:
        conditions.append("(lower(c.name) LIKE %s OR lower(c.city) LIKE %s)")
        params += [f"%{q.lower()}%", f"%{q.lower()}%"]
    if has_contact == "1":
        conditions.append("c.id IN (SELECT DISTINCT contact_id FROM interactions)")
    elif has_contact == "0":
        conditions.append("c.id NOT IN (SELECT DISTINCT contact_id FROM interactions)")
    if personal_priority in {"1", "2", "3", "4", "5", "6"}:
        conditions.append("cup.priority = %s")
        params.append(int(personal_priority))
    elif personal_priority == "unrated":
        conditions.append("cup.priority IS NULL")
    if linkedin == "1":
        conditions.append(
            "EXISTS (SELECT 1 FROM people lp WHERE lp.contact_id = c.id "
            "AND lp.is_linkedin_contact AND lp.deleted_at IS NULL)"
        )
    if on_map == "1":
        conditions.append("EXISTS (SELECT 1 FROM map_pins mp WHERE mp.contact_id = c.id AND mp.removed_at IS NULL)")
    elif on_map == "0":
        conditions.append(
            "NOT EXISTS (SELECT 1 FROM map_pins mp WHERE mp.contact_id = c.id AND mp.removed_at IS NULL)"
        )
    if workspace_id is not None:
        conditions.append("c.workspace_id = %s")
        params.append(workspace_id)

    where = "WHERE " + " AND ".join(conditions)
    return where, params


def _fetch_organizations_page(where, params, sort_col, sort_dir, offset, user_id=None, workspace_id=None,
                              offer=None):
    """Run the count + page queries for the given filters, and gather the option
    lists for the filter bar. Returns (contacts, status_counts, stage_counts,
    types, total).

    The status and stage options are the full vocabulary with a count each, not
    the distinct values present in the data. The old DISTINCT query meant the
    filter only ever offered statuses some row already had — with three statuses
    in use it looked like the CRM had three statuses, and a stage nobody had
    reached yet was unreachable and invisible."""
    with db() as conn:
        cur = conn.cursor()
        priority_join, priority_params = _priority_join(user_id)
        query_params = priority_params + params

        cur.execute(
            f"SELECT COUNT(DISTINCT c.id) AS cnt FROM contacts c {priority_join} {where}",
            query_params,
        )
        total = cur.fetchone()["cnt"]

        cur.execute(
            f"""
            SELECT
                c.id, c.name, c.city, c.country, c.type,
                {deals_json_sql("c", "contact_id", offer)} AS deals,
                {revenue_columns_sql("c", offer)},
                c.do_not_contact, c.email_bounced, c.research_exhausted,
                c.email, c.website, c.fit_score, c.notes, c.flagged, c.starred,
                c.created_at, cup.priority AS personal_priority,
                cup.short_term_value, cup.long_term_value,
                MAX(i.interaction_date) AS last_contact,
                MIN(i.interaction_date) AS first_contact,
                (SELECT MAX(sc.changed_at) FROM stage_changes sc
                  WHERE sc.entity_type = 'organization' AND sc.entity_id = c.id
                    AND sc.to_stage = 'customer') AS customer_since,
                (SELECT COUNT(*) FROM people lp
                  WHERE lp.contact_id = c.id AND lp.is_linkedin_contact AND lp.deleted_at IS NULL
                ) AS linkedin_connection_count,
                (SELECT COUNT(*) FROM map_pins mp WHERE mp.contact_id = c.id AND mp.removed_at IS NULL) AS map_pin_count,
                (SELECT COALESCE(json_agg(json_build_object('id', kp.id, 'name', kp.name)
                          ORDER BY CASE kp.source WHEN 'card_capture' THEN 0 WHEN 'manual' THEN 1 ELSE 2 END,
                                   kp.name), '[]'::json)
                   FROM people kp WHERE kp.contact_id = c.id AND kp.deleted_at IS NULL
                ) AS known_people,
                ({_DISTANCE_KM_SQL}) AS distance_km
            FROM contacts c
            {priority_join}
            LEFT JOIN interactions i ON i.contact_id = c.id
            {where}
            GROUP BY c.id, cup.priority, cup.short_term_value, cup.long_term_value
            ORDER BY {sort_col} {sort_dir} NULLS LAST, c.id ASC
            LIMIT {PAGE_SIZE} OFFSET {offset}
            """,
            query_params,
        )
        organizations = [dict(row) for row in cur.fetchall()]
        for organization in organizations:
            organization["days_to_customer"] = days_to_customer(
                organization["deals"], organization["first_contact"], organization["customer_since"])

        stage_counts, status_counts = stage_and_status_counts(cur, "contacts", "c", "contact_id", offer, workspace_id)
        workspace_filter = " AND workspace_id = %s" if workspace_id is not None else ""
        workspace_params = [workspace_id] if workspace_id is not None else []
        cur.execute(
            f"SELECT DISTINCT type FROM contacts "
            f"WHERE type IS NOT NULL AND type != ''{workspace_filter} ORDER BY type",
            workspace_params,
        )
        types = [row["type"] for row in cur.fetchall()]

    return organizations, status_counts, stage_counts, types, total


@router.get("/", response_class=HTMLResponse)
def organization_list(
    request: Request,
    status: str = Query(default=""),
    stage: str = Query(default=""),
    suppressed: str = Query(default=""),
    type: str = Query(default=""),
    q: str = Query(default=""),
    has_contact: str = Query(default=""),
    personal_priority: str = Query(default=""),
    linkedin: str = Query(default=""),
    on_map: str = Query(default=""),
    offer: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    sort: str = Query(default="created_at"),
    dir: str = Query(default="desc"),
):
    offset = (page - 1) * PAGE_SIZE
    active_offer, offers = web_offer_filter(request, offer)
    sort_col = _sort_column(sort, active_offer)
    sort_dir = "DESC" if dir == "desc" else "ASC"

    user_id = request.session.get("user_id")
    workspace_id = request.session.get("workspace_id")
    where, params = _build_organization_filters(
        status, type, q, has_contact, personal_priority, workspace_id, stage, suppressed, linkedin,
        active_offer, on_map,
    )
    organizations, status_counts, stage_counts, types, total = _fetch_organizations_page(
        where, params, sort_col, sort_dir, offset, user_id, workspace_id, active_offer,
    )

    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    # The whole-business revenue is a bonus on this page: if it can't be read, the list still renders.
    try:
        business = business_revenue(workspace_id, active_offer)
    except Exception:
        logger.exception("business revenue lookup failed")
        business = None

    return templates.TemplateResponse("organizations.html", {
        "request": request,
        "organizations": organizations,
        "business_revenue": business,
        "status_counts": status_counts,
        "stage_counts": stage_counts,
        "pipeline_stages": PIPELINE_STAGES,
        "suppression_flags": SUPPRESSION_FLAGS,
        "types": types,
        "active_status": status,
        "active_stage": stage,
        "active_suppressed": suppressed,
        "active_type": type,
        "query": q,
        "has_contact": has_contact,
        "personal_priority": personal_priority,
        "linkedin": linkedin,
        "on_map": on_map,
        "offers": offers,
        "active_offer": active_offer,
        "page": page,
        "total_pages": total_pages,
        "total": total,
        "sort": sort,
        "dir": dir,
    })


@router.get("/reachable", response_class=HTMLResponse)
def reachable_fits(request: Request, page: int = Query(default=1, ge=1)):
    """The warm-intro work list: organizations that are a fit and where you know
    someone on LinkedIn, best fit first. You reach these yourself — the outreach
    agent never drafts a cold email to them."""
    load_failed = False
    try:
        result = get_reachable_fits(page, request.session.get("workspace_id"))
    except Exception:
        logger.exception("reachable fits failed")
        result, load_failed = {"total": 0, "rows": []}, True
    total_pages = max(1, -(-result["total"] // REACHABLE_PAGE_SIZE))
    return templates.TemplateResponse("reachable.html", {
        "request": request,
        "rows": result["rows"],
        "total": result["total"],
        "page": min(page, total_pages),
        "total_pages": total_pages,
        "load_failed": load_failed,
    })


@router.get("/print", response_class=HTMLResponse)
def organization_print(
    request: Request,
    status: str = Query(default=""),
    type: str = Query(default=""),
    q: str = Query(default=""),
    personal_priority: str = Query(default=""),
    stage: str = Query(default=""),
    offer: Optional[str] = Query(default=None),
    sort: str = Query(default="created_at"),
    dir: str = Query(default="desc"),
):
    active_offer, _ = web_offer_filter(request, offer)
    sort_col = _sort_column(sort, active_offer)
    sort_dir = "DESC" if dir == "desc" else "ASC"

    # Same filters as the list view (no has_contact toggle on the print page).
    user_id = request.session.get("user_id")
    workspace_id = request.session.get("workspace_id")
    priority_join, priority_params = _priority_join(user_id)
    where, params = _build_organization_filters(
        status, type, q, "", personal_priority, workspace_id, stage, offer=active_offer,
    )

    with db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                c.id, c.name, c.city, c.country, c.type,
                {deals_json_sql("c", "contact_id", active_offer)} AS deals,
                c.do_not_contact, c.email_bounced, c.research_exhausted,
                c.email, c.website, c.fit_score, c.notes,
                cup.priority AS personal_priority,
                cup.short_term_value, cup.long_term_value,
                MAX(i.interaction_date) AS last_contact,
                ({_DISTANCE_KM_SQL}) AS distance_km
            FROM contacts c
            {priority_join}
            LEFT JOIN interactions i ON i.contact_id = c.id
            {where}
            GROUP BY c.id, cup.priority, cup.short_term_value, cup.long_term_value
            ORDER BY {sort_col} {sort_dir} NULLS LAST, c.id ASC
            """,
            priority_params + params,
        )
        organizations = [dict(row) for row in cur.fetchall()]

    active_filters = []
    if active_offer:
        active_filters.append(f"offer: {active_offer}")
    if stage:
        active_filters.append(f"stage: {stage}")
    if status:
        active_filters.append(f"status: {status}")
    if type:
        active_filters.append(f"type: {type}")
    if q:
        active_filters.append(f"search: {q}")
    if personal_priority:
        active_filters.append(f"personal priority: {personal_priority}")

    return templates.TemplateResponse("organizations_print.html", {
        "request": request,
        "organizations": organizations,
        "active_filters": active_filters,
        "total": len(organizations),
        "now": date.today().isoformat(),
    })


def _safe_visit_summary(contact_id: int) -> dict:
    """The visit summary is a bonus on a page: if it can't be read, the page
    still renders without it."""
    try:
        return get_visit_summary(contact_id)
    except Exception:
        logger.exception("visit summary failed for contact %s", contact_id)
        return {}


@router.get("/{contact_id}/brief", response_class=HTMLResponse)
def organization_brief(contact_id: int, request: Request):
    with db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT c.*, d.pipeline_stage, d.status FROM contacts c {_DEAL_JOIN} "
            "WHERE c.id = %s AND c.deleted_at IS NULL",
            (contact_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        organization = dict(row)
        cur.execute(
            "SELECT interaction_date, method, direction, summary, outcome, next_action, next_action_date FROM interactions WHERE contact_id = %s ORDER BY interaction_date DESC LIMIT 5",
            (contact_id,),
        )
        interactions = [dict(row) for row in cur.fetchall()]
    return templates.TemplateResponse("organization_brief.html", {
        "request": request,
        "organization": organization,
        "interactions": interactions,
        "visit_summary": _safe_visit_summary(contact_id),
    })


@router.get("/{contact_id}", response_class=HTMLResponse)
def organization_detail(contact_id: int, request: Request, saved: bool = Query(default=False)):
    with db() as conn:
        cur = conn.cursor()
        user_id = request.session.get("user_id")
        workspace_id = request.session.get("workspace_id")
        priority_join, priority_params = _priority_join(user_id)
        workspace_filter = "AND c.workspace_id = %s" if workspace_id is not None else ""
        cur.execute(
            f"""
            SELECT c.*, d.pipeline_stage, d.status, cup.priority AS personal_priority,
                   cup.short_term_value, cup.long_term_value,
                   ({_DISTANCE_KM_SQL}) AS distance_km
            FROM contacts c
            {_DEAL_JOIN}
            {priority_join}
            WHERE c.id = %s
              AND c.deleted_at IS NULL
              {workspace_filter}
            """,
            priority_params + [contact_id] + ([workspace_id] if workspace_id is not None else []),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Contact not found")
        organization = dict(row)
        cur.execute(
            "SELECT i.id, i.interaction_date, i.method, i.direction, i.summary, i.outcome, i.next_action, "
            "i.next_action_date, i.duration_minutes, i.attitude, i.my_read, i.materials_left, o.name AS offer "
            "FROM interactions i "
            "LEFT JOIN offers o ON o.id = i.offer_id WHERE i.contact_id = %s AND i.deleted_at IS NULL "
            "ORDER BY i.interaction_date DESC, i.id DESC LIMIT 20",
            (contact_id,),
        )
        interactions = [dict(row) for row in cur.fetchall()]
        cur.execute(
            """
            SELECT fit_reasoning, suggested_approach, priority_score, opportunity_score,
                   confidence_score, evidence, recommended_services, discovery_questions,
                   analysis_date
            FROM ai_analysis
            WHERE contact_id = %s AND deleted_at IS NULL AND analysis_kind = 'opportunity'
            ORDER BY analysis_date DESC, id DESC
            LIMIT 1
            """,
            (contact_id,),
        )
        opportunity_analysis = cur.fetchone()
    # The walk-in notice is a bonus on this page: if the lookup fails, the page
    # still renders without it.
    try:
        linkedin = get_known_people_for_org(contact_id)
    except Exception:
        logger.exception("known people lookup failed for contact %s", contact_id)
        linkedin = {"linked": [], "possible": []}
    # Sales are a bonus here too: if they can't be read, the page still renders.
    try:
        sales = get_sales(contact_id)
    except Exception:
        logger.exception("sales lookup failed for contact %s", contact_id)
        sales = []
    # Map pins are a bonus here too: if they can't be read, the page still renders.
    try:
        map_pins = pins_for_contact(contact_id)
    except Exception:
        logger.exception("map pins lookup failed for contact %s", contact_id)
        map_pins = []
    visit_summary = _safe_visit_summary(contact_id)
    # Total value is a bonus at the top of this page: if it can't be read, the page still renders.
    try:
        total_value = owner_total_value("organization", contact_id)
    except Exception:
        logger.exception("total value lookup failed for contact %s", contact_id)
        total_value = None
    # The contact span is a bonus too: if it can't be read, the page still renders without it.
    try:
        span = contact_span("organization", contact_id)
    except Exception:
        logger.exception("contact span lookup failed for contact %s", contact_id)
        span = None
    return templates.TemplateResponse("organization_detail.html", {
        "request": request,
        "organization": organization,
        "contact_span": span,
        "total_value": total_value,
        "interactions": interactions,
        "sales": sales,
        "map_pins": map_pins,
        "visit_summary": visit_summary,
        "linkedin": linkedin,
        "opportunity_analysis": dict(opportunity_analysis) if opportunity_analysis else None,
        "suppression_flags": SUPPRESSION_FLAGS,
        "saved": saved,
        "opportunity_flash": request.session.pop("opportunity_flash", None),
        **panel_context(request, "organization", contact_id, f"/organizations/{contact_id}"),
    })


@router.put("/{contact_id}/personal-priority")
def update_personal_priority(
    contact_id: int,
    body: PersonalPriorityBody,
    request: Request,
):
    """Set or clear the signed-in user's private priority for one contact."""
    user_id = request.session.get("user_id")
    workspace_id = request.session.get("workspace_id")
    if user_id is None or workspace_id is None:
        raise HTTPException(status_code=403, detail="Personal account required")
    if body.priority is not None and body.priority not in range(1, 7):
        raise HTTPException(status_code=400, detail="Priority must be between 1 and 6")

    organization_found, stored_priority = set_personal_priority(
        user_id,
        workspace_id,
        contact_id,
        body.priority,
    )
    if not organization_found:
        raise HTTPException(status_code=404, detail="Contact not found")

    outcome = "cleared" if stored_priority is None else f"set:{stored_priority}"
    log_audit(
        None,
        None,
        "contact.personal_priority_changed",
        f"contact:{contact_id}",
        outcome,
    )
    return {"personal_priority": stored_priority}


@router.put("/{contact_id}/value/{horizon}")
def update_value_rating(
    contact_id: int,
    horizon: str,
    body: ValueRatingBody,
    request: Request,
):
    """Set or clear the signed-in user's private short- or long-term value
    rating for one contact."""
    rating = VALUE_HORIZONS.get(horizon)
    if rating is None:
        raise HTTPException(status_code=404, detail="Unknown value rating")
    user_id = request.session.get("user_id")
    workspace_id = request.session.get("workspace_id")
    if user_id is None or workspace_id is None:
        raise HTTPException(status_code=403, detail="Personal account required")
    if body.value is not None and body.value not in range(0, 4):
        raise HTTPException(status_code=400, detail="Value must be between 0 and 3")

    organization_found, stored = set_organization_rating(
        user_id, workspace_id, contact_id, rating, body.value,
    )
    if not organization_found:
        raise HTTPException(status_code=404, detail="Contact not found")

    outcome = "cleared" if stored is None else f"set:{stored}"
    log_audit(None, None, f"contact.{rating}_changed", f"contact:{contact_id}", outcome)
    return {rating: stored}


@router.post("/{contact_id}/opportunity-analysis")
def analyse_selected_organization(
    contact_id: int,
    request: Request,
    _admin: str = Depends(require_admin),
):
    """Run a fresh analysis for exactly one contact; it never sends outreach."""
    log_audit(None, None, "contact.opportunity_analysis_requested", f"contact:{contact_id}", "started")
    try:
        result = analyse_organization_opportunity(contact_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Contact not found")
    except Exception as error:
        log_audit(None, None, "contact.opportunity_analysis_requested", f"contact:{contact_id}", "failed")
        request.session["opportunity_flash"] = {"error": str(error)}
        return local_redirect(f"/organizations/{contact_id}")
    log_audit(None, None, "contact.opportunity_analysis_requested", f"contact:{contact_id}", "completed")
    request.session["opportunity_flash"] = {"summary": result.get("summary", "Analysis complete")}
    return local_redirect(f"/organizations/{contact_id}")


def _persist_organization_edit(contact_id, text_fields, fit_score, flags=None):
    """Normalize blank strings to NULL, parse the numeric fit_score, and write the
    contact row. text_fields maps column name -> submitted string; flags maps
    suppression column -> bool, written as-is since a false flag is meaningful.
    The stage and status are edited on the Deals panel."""
    def empty_none(value):
        if isinstance(value, float):  # coordinates, not typed text
            return value
        return value if value and value.strip() else None

    score = None
    if fit_score and fit_score.strip():
        try:
            score = int(fit_score)
        except ValueError:
            pass

    updates = {column: empty_none(value) for column, value in text_fields.items()}
    updates["fit_score"] = score
    updates.update(flags or {})

    assignments = ", ".join(f"{column} = %s" for column in updates)
    values = list(updates.values()) + [contact_id]
    with db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE contacts SET {assignments}, updated_at = NOW() "
            f"WHERE id = %s AND deleted_at IS NULL",
            values,
        )


def _moved_position(contact_id: int, address: str, city: str, country: str) -> dict:
    """New map coordinates when the edit changed the address or town, so the pin and the
    distance sort follow the move; cleared when the new place is not found (better none
    than the old one). Nothing when neither changed."""
    with db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT address, city FROM contacts WHERE id = %s AND deleted_at IS NULL", (contact_id,))
        row = cur.fetchone()
    if row is None or ((address or "").strip() == (row["address"] or "") and (city or "").strip() == (row["city"] or "")):
        return {}
    query = ", ".join(part.strip() for part in (address, city) if part and part.strip())
    position = geocode(query, (country or "DE").strip() or "DE") if query else None
    return {"latitude": position[0] if position else None, "longitude": position[1] if position else None}


@router.post("/{contact_id}/edit")
def organization_edit(
    contact_id: int,
    request: Request,
    name: str = Form(""),
    city: str = Form(""),
    address: str = Form(""),
    country: str = Form(""),
    type: str = Form(""),
    do_not_organization: bool = Form(False),
    email_bounced: bool = Form(False),
    research_exhausted: bool = Form(False),
    fit_score: Optional[str] = Form(None),
    email: str = Form(""),
    phone: str = Form(""),
    website: str = Form(""),
    preferred_contact_method: str = Form(""),
    decision_maker: str = Form(""),
    best_visit_time: str = Form(""),
    access_notes: str = Form(""),
    space_notes: str = Form(""),
    price_sensitivity: str = Form(""),
    notes: str = Form(""),
    _admin: str = Depends(require_admin),
):
    text_fields = {
        "name": name, "city": city, "address": address, "country": country, "type": type,
        "email": email, "phone": phone, "website": website,
        "preferred_contact_method": preferred_contact_method, "decision_maker": decision_maker,
        "best_visit_time": best_visit_time, "access_notes": access_notes,
        "space_notes": space_notes, "price_sensitivity": price_sensitivity, "notes": notes,
    }
    flags = {
        "do_not_contact": do_not_organization,
        "email_bounced": email_bounced,
        "research_exhausted": research_exhausted,
    }
    text_fields.update(_moved_position(contact_id, address, city, country))
    _persist_organization_edit(contact_id, text_fields, fit_score, flags)
    log_audit(None, None, "contact.edited", f"contact:{contact_id}", "updated")
    return local_redirect(f"/organizations/{contact_id}", saved="1")


@router.post("/{contact_id}/delete")
def delete_organization(contact_id: int, request: Request, _admin: str = Depends(require_admin)):
    if not erase_organization(contact_id):
        raise HTTPException(status_code=404, detail="Contact not found")
    # Bounce back to whichever list the admin deleted from — but only if the
    # Referer is one of our own paths; see gcrm/api/redirects.py.
    return local_redirect(request.headers.get("referer", ""), fallback="/organizations/")


@router.post("/{contact_id}/interactions/{interaction_id}/delete")
def remove_interaction(contact_id: int, interaction_id: int, _admin: str = Depends(require_admin)):
    """Soft-delete one wrong entry from the interaction history (the row stays in the database)."""
    if not delete_meeting_note(contact_id, interaction_id):
        raise HTTPException(status_code=404, detail="Interaction not found")
    return local_redirect(f"/organizations/{contact_id}", saved="1")


@router.post("/{contact_id}/unflag")
def unflag_organization(contact_id: int, request: Request, _admin: str = Depends(require_admin)):
    with db() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE contacts SET flagged = FALSE WHERE id = %s", (contact_id,))
    log_audit(None, None, "contact.unflagged", f"contact:{contact_id}", "updated")
    return local_redirect(request.headers.get("referer", ""), fallback="/organizations/")


@router.post("/{contact_id}/star", response_class=HTMLResponse)
def toggle_star(contact_id: int, request: Request, _admin: str = Depends(require_admin)):
    """Toggle a contact's favourite star and return the refreshed button (HTMX swap)."""
    with db() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE contacts SET starred = NOT starred WHERE id = %s RETURNING starred",
            (contact_id,),
        )
        row = cur.fetchone()
    starred = bool(row["starred"]) if row else False
    log_audit(None, None, "contact.star_changed", f"contact:{contact_id}", str(starred).lower())
    return templates.TemplateResponse(
        "partials/star_button.html",
        {"request": request, "c": {"id": contact_id, "starred": starred}},
    )
