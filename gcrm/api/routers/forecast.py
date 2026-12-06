"""Forecast: what is coming in and when, by month, quarter or year, against a target.

Everyone signed in can look; only an admin changes the plan (the income needed per month,
and other income that covers part of it). Every handler works inside the signed-in
account's own workspace.
"""
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from gcrm.api.auth import require_admin, require_login
from gcrm.api.offer_filter import web_offer_filter
from gcrm.api.redirects import local_redirect
from gcrm.api.session_workspace import session_workspace_id
from gcrm.api.templates import eur, hours_text, templates
from gcrm.dates import parse_day
from gcrm.flow_charts import build_flow_charts
from gcrm.flow_math import AHEAD_RANGES, DEFAULT_FLOW, FLOW_RANGES, bucket_end
from gcrm.forecast_math import GRANULARITIES
from gcrm.i18n import DEFAULT_LANGUAGE
from gcrm.tools.contract_flow import get_contract_flow
from gcrm.tools.forecast import get_forecast
from gcrm.tools.income_plan import (
    add_other_income,
    delete_other_income,
    save_expected_new_hours,
    save_monthly_need,
    save_weekly_capacity,
    set_other_income_confirmed,
    update_other_income,
)
from gcrm.tools.weekly_hours import get_weekly_hours
from gcrm.weekly_charts import build_weekly_hours_chart
from gcrm.workspace_context import workspace_scope

router = APIRouter(tags=["forecast"], dependencies=[Depends(require_login)])


WINDOW_FORMAT = {"week": "%d.%m.%Y", "month": "%m.%Y"}


def flow_slider(contract_flow: dict) -> dict | None:
    """What the Contract flow slider needs, for a window that starts now and can slide back (None for the
    other ranges, and when the business is too young to go back): how far back it is and can go, which
    weeks or months it shows, and for the page script the current bucket, its size and the window length."""
    if contract_flow["range"] not in AHEAD_RANGES or not contract_flow["max_back"]:
        return None
    granularity, buckets = contract_flow["granularity"], contract_flow["buckets"]
    fmt = WINDOW_FORMAT[granularity]
    shown = f"{buckets[0]['start']:{fmt}} – {bucket_end(granularity, buckets[-1]['start']):{fmt}}"
    return {"back": contract_flow["back"], "max_back": contract_flow["max_back"], "shown": shown,
            "unit": granularity, "current": contract_flow["current"].isoformat(), "count": len(buckets)}


def period_label(granularity: str, start: date) -> str:
    """Month 11.2026, quarter Q4 2026, year 2026: the same in every language."""
    if granularity == "month":
        return f"{start:%m.%Y}"
    if granularity == "quarter":
        return f"Q{(start.month - 1) // 3 + 1} {start.year}"
    return str(start.year)


@router.get("/forecast", response_class=HTMLResponse)
def forecast_page(
    request: Request,
    view: str = Query(default="month"),
    flow: str = Query(default=DEFAULT_FLOW),
    back: str = Query(default="0"),
    offer: Optional[str] = Query(default=None),
):
    view = view if view in GRANULARITIES else "month"
    flow = flow if flow in FLOW_RANGES else DEFAULT_FLOW
    weeks_or_months_back = int(back) if back.isdigit() and len(back) <= 5 else 0        # nonsense: start now
    active_offer, offers = web_offer_filter(request, offer)
    workspace_id = session_workspace_id(request)
    with workspace_scope(workspace_id):
        forecast = get_forecast(workspace_id, view, date.today(), active_offer)
        contract_flow = get_contract_flow(workspace_id, flow, date.today(), active_offer, weeks_or_months_back)
        weekly = get_weekly_hours(workspace_id, date.today(), offer=active_offer)
    lang = request.session.get("ui_language", DEFAULT_LANGUAGE)
    flow_charts = build_flow_charts(contract_flow, lang, eur)
    hours_chart = build_weekly_hours_chart(weekly, lang, lambda value: f"{hours_text(value)} h")
    flow_has_data = any(b["cumulative"] for b in contract_flow["buckets"])
    labels = {p["start"]: period_label(view, p["start"]) for p in forecast["periods"]}
    tile_labels = {t["key"]: period_label(t["granularity"], t["start"]) for t in forecast["tiles"]}
    return templates.TemplateResponse("forecast.html", {
        "request": request, "forecast": forecast, "view": view, "views": GRANULARITIES, "labels": labels,
        "flow": flow, "flow_ranges": FLOW_RANGES, "flow_charts": flow_charts, "flow_has_data": flow_has_data,
        "flow_slider": flow_slider(contract_flow), "flow_back": contract_flow["back"],
        "hours_chart": hours_chart,
        "tile_labels": tile_labels, "offers": offers, "active_offer": active_offer, "today": date.today().isoformat(),
        "is_admin": request.session.get("role") == "admin",
    })


def _back(view: str):
    return local_redirect("/forecast", view=view if view in GRANULARITIES else "month")


@router.post("/forecast/need", dependencies=[Depends(require_admin)])
def save_need(request: Request, monthly_need: str = Form(...), start_month: str = Form(""),
              view: str = Form("month")):
    """Set the income needed per month from sales, and the first month it applies to (blank:
    every month)."""
    try:
        amount = Decimal(monthly_need.replace(",", ".").strip())
        first = parse_day(start_month) if start_month.strip() else None
        if start_month.strip() and first is None:
            raise ValueError("enter the first month like 01.10.2026")
        with workspace_scope(session_workspace_id(request)):
            save_monthly_need(amount, first)
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error) or "Enter the amount you need per month")
    return _back(view)


def _paying_months(typed: str) -> int | None:
    """Months each booking pays: blank is 1, a whole number is that many, "i" or "∞" is for ever (None)."""
    text = typed.strip().lower()
    if not text:
        return 1
    if text in ("i", "\u221e"):
        return None
    if not text.isdigit():
        raise ValueError("enter a whole number of months, or i for no end")
    return int(text)


@router.post("/forecast/capacity", dependencies=[Depends(require_admin)])
def save_capacity(request: Request, weekly_capacity: str = Form(""), view: str = Form("month")):
    """Set the hours a week that can be worked (blank: no limit line on the weekly-hours chart)."""
    try:
        with workspace_scope(session_workspace_id(request)):
            save_weekly_capacity(_number(weekly_capacity))
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error) or "Enter the hours a week you can work")
    return local_redirect("/forecast", view=view if view in GRANULARITIES else "month", flow="outlook")


def _number(typed: str) -> Decimal | None:
    """A decimal typed with a comma or a point; None when blank."""
    text = typed.replace(",", ".").strip()
    return Decimal(text) if text else None


def _campaign_months(typed: str) -> int | None:
    """Months the campaign runs: blank is no end, a whole number is that many."""
    text = typed.strip()
    if not text:
        return None
    if not text.isdigit():
        raise ValueError("enter a whole number of months for the campaign, or leave it empty")
    return int(text)


def _delay_months(typed: str) -> int:
    """Months from booking to first payment: blank is 1, a whole number is that many (0: the same month)."""
    text = typed.strip()
    if not text:
        return 1
    if not text.isdigit():
        raise ValueError("enter a whole number of months before the first payment")
    return int(text)


@router.post("/forecast/new-sales", dependencies=[Depends(require_admin)])
def save_new_sales(request: Request, expected_new_hours: str = Form(""), expected_new_rate: str = Form(""),
                   new_sales_months: str = Form(""),
                   new_sales_delay: str = Form(""), new_sales_campaign: str = Form(""), view: str = Form("month")):
    """Set the new sales expected each month as hours of work a week at a rate per hour (both blank: no
    assumption), and for how
    many months each booking keeps paying (blank: 1, a one-off; "i" or "∞": for ever). Only the
    Outlook chart draws it, so the page comes back on the Outlook."""
    try:
        hours, rate = _number(expected_new_hours), _number(expected_new_rate)
        with workspace_scope(session_workspace_id(request)):
            save_expected_new_hours(hours, rate, _paying_months(new_sales_months),
                                    _delay_months(new_sales_delay), _campaign_months(new_sales_campaign))
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error) or "Enter an amount of 0 or more")
    return local_redirect("/forecast", view=view if view in GRANULARITIES else "month", flow="outlook")


def _income_fields(label: str, amount_eur: str, first_received_on: str, covers_from: str):
    """(label, amount, first payment day, first covered month or None) from an income form."""
    day = parse_day(first_received_on)
    if day is None:
        raise ValueError("enter the day the first payment arrives, like 01.12.2026")
    covers = parse_day(covers_from) if covers_from.strip() else None
    if covers_from.strip() and covers is None:
        raise ValueError("enter the first month it covers, like 01.10.2026")
    return label, Decimal(amount_eur.replace(",", ".").strip()), day, covers


@router.post("/forecast/other-income", dependencies=[Depends(require_admin)])
def add_income(
    request: Request,
    label: str = Form(""),
    amount_eur: str = Form(...),
    first_received_on: str = Form(...),
    covers_from: str = Form(""),
    payments: int = Form(1),
    confirmed: str = Form(""),
    view: str = Form("month"),
):
    """Add other income: an amount a month, so many months, the first paid on a day and covering
    the months from `covers_from` (blank: the month of the first payment)."""
    try:
        name, amount, day, covers = _income_fields(label, amount_eur, first_received_on, covers_from)
        with workspace_scope(session_workspace_id(request)):
            add_other_income(name, amount, day, payments, confirmed == "1", covers)
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error) or "Check the amount and the dates")
    return _back(view)


@router.post("/forecast/other-income/{line_id}/edit", dependencies=[Depends(require_admin)])
def edit_income(
    request: Request,
    line_id: int,
    label: str = Form(""),
    amount_eur: str = Form(...),
    first_received_on: str = Form(...),
    covers_from: str = Form(""),
    payments: int = Form(1),
    confirmed: str = Form(""),
    view: str = Form("month"),
):
    """Change a line of other income."""
    try:
        name, amount, day, covers = _income_fields(label, amount_eur, first_received_on, covers_from)
        with workspace_scope(session_workspace_id(request)):
            changed = update_other_income(line_id, name, amount, day, payments, confirmed == "1", covers)
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(status_code=400, detail=str(error) or "Check the amount and the dates")
    if not changed:
        raise HTTPException(status_code=404, detail="Not found")
    return _back(view)


@router.post("/forecast/other-income/{line_id}/confirmed", dependencies=[Depends(require_admin)])
def confirm_income(request: Request, line_id: int, confirmed: str = Form(""), view: str = Form("month")):
    with workspace_scope(session_workspace_id(request)):
        if not set_other_income_confirmed(line_id, confirmed == "1"):
            raise HTTPException(status_code=404, detail="Not found")
    return _back(view)


@router.post("/forecast/other-income/{line_id}/delete", dependencies=[Depends(require_admin)])
def remove_income(request: Request, line_id: int, view: str = Form("month")):
    with workspace_scope(session_workspace_id(request)):
        if not delete_other_income(line_id):
            raise HTTPException(status_code=404, detail="Not found")
    return _back(view)
