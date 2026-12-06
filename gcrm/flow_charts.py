"""The three contract-flow charts, drawn from a get_contract_flow() result: new business per period,
the running total, and money in against the target. In the outlook the first two stop at today and
the third runs twelve months on, with a projection line. 3 months and 1 year draw their whole window,
which starts with this week or month unless slid back: the time ahead holds the projection and the
possible new sales of the plan. Text comes from the translation catalogs; the tooltips carry the
number of deals and the split by status."""
from gcrm.charts import bar_chart, line_chart
from gcrm.flow_math import AHEAD_RANGES
from gcrm.forecast_math import first_booking_month, month_index
from gcrm.i18n import translate
from gcrm.sale_series import shift_months

LABEL_FORMAT = {"week": "%d.%m.", "month": "%m.%Y", "year": "%Y"}
SPLIT_ORDER = ("expected", "booked", "contracted", "collected")
OUTLOOK_WIDTH, OUTLOOK_HEIGHT, OUTLOOK_LABELS = 1400, 340, 14     # drawn wide so its type stays small; up to 37 months to show
NEW_BUSINESS_MONTHS_AHEAD = 6                # with new sales expected, the bars run this far past this month
TICK_STEPS = {"new": 10_000, "running": 20_000, "cash": 20_000}     # outlook: a mark every so many euros
TALL = 260                                   # room for the extra marks


def _undated_item(item: dict, t, money) -> dict:
    """One sale with no due day, as a line with a link to where its due day can be set: an
    organization's Sales card, or the person's deal card."""
    if item["organization_id"] is not None:
        name, href = item["organization_name"], f"/organizations/{item['organization_id']}#sales"
    else:
        name, href = item["person_name"], f"/people/{item['person_id']}#deal-{item['deal_id']}"
    return {"name": name, "href": href, "amount": money(item["amount_eur"]),
            "status": t(f"sale.status.{item['status']}"), "description": item["description"] or ""}


def _year_view(flow: dict, label, t, money) -> tuple[list[dict], list[list]]:
    """Points and table rows for the "total won" chart when new sales are expected: the black running total
    up to today and, from this month on, the blue line of where the calendar year of each month is heading
    (what is known for that year plus the cash the expected new bookings started by then bring that year)."""
    points, rows = [], []
    for b in flow["buckets"]:
        year_total = b["year_total"]
        parts = []
        if not b["future"]:
            parts.append(t("flow.tip.running", label=label(b), total=money(b["cumulative"]), added=money(b["entered_total"])))
        if year_total is not None:
            parts.append(t("flow.part.yearHeading", label=label(b), year=b["start"].year, total=money(year_total),
                           known=money(b["year_known"]), new=money(b["year_new"])))
        tip = " · ".join(parts)
        points.append({"label": label(b), "tip": tip or label(b),
                       "values": [None if b["future"] else float(b["cumulative"]),
                                  None if year_total is None else float(year_total)]})
        rows.append([label(b), "—" if b["future"] else money(b["cumulative"]),
                     "—" if year_total is None else money(year_total)])
    return points, rows


def _projection_chart(flow: dict, t, label, money, outlook: bool) -> dict:
    """Money in so far (solid), the projection from today on (a smooth dotted line), the same plus the
    new sales the owner expects each month (a smooth blue line, only when entered) and the target
    (dashed): by month up to twelve months ahead, drawn wide, in the outlook; across the window, by week
    or month, in 3 months and 1 year."""
    weekly = flow["granularity"] == "week"
    has_target = flow["has_target"]
    expected_new = flow.get("expected_new")
    today = flow["today"]
    points, rows = [], []
    for b in flow["buckets"]:
        future = b["future"]
        current = not future and b["start"] <= today <= b["end"]
        parts = []
        if not future:
            parts.append(t("flow.part.inSoFar", amount=money(b["cum_money_in"])))
        if future or current:
            parts.append(t("flow.part.projectedWeek" if weekly else "flow.part.projected", amount=money(b["projection"])))
            if b["with_new"] is not None:
                parts.append(t("flow.part.withNew", amount=money(b["with_new"])))
        if has_target:
            parts.append(t("flow.part.target", amount=money(b["cum_target"])))
        if future or current:
            parts.append(t("flow.part.thisWeek" if weekly else "flow.part.thisMonth",
                           sales=money(b["proj_sales"]), other=money(b["proj_other"])))
        values = [None if future else float(b["cum_money_in"]),
                  None if b["projection"] is None else float(b["projection"])]
        cells = ["—" if future else money(b["cum_money_in"]), "—" if b["projection"] is None else money(b["projection"])]
        if expected_new:
            values.append(None if b["with_new"] is None else float(b["with_new"]))
            cells.append("—" if b["with_new"] is None else money(b["with_new"]))
        if has_target:
            values.append(float(b["cum_target"]))
            cells.append(money(b["cum_target"]))
        points.append({"label": label(b), "values": values, "tip": f"{label(b)}: " + " · ".join(parts)})
        rows.append([label(b)] + cells)
    title = t("flow.chart.outlook" if has_target else "flow.chart.outlookOnly")
    series = ["chart-line", "chart-line chart-line--projection chart-line--smooth"]
    if expected_new:
        series.append("chart-line chart-line--assumed chart-line--smooth")
    if has_target:
        series.append("chart-line chart-line--ref")
    note = t(("flow.note.outlook" if has_target else "flow.note.outlookOnly") if outlook else
             ("flow.note.ahead" if has_target else "flow.note.aheadOnly"))
    if expected_new:
        months = flow.get("expected_new_months", 1)
        key = "flow.note.assumedForever" if months is None else "flow.note.assumedMonths" if months > 1 else "flow.note.assumed"
        delay = flow.get("expected_new_delay", 1)
        when = t("flow.when.same" if delay == 0 else "flow.when.next" if delay == 1 else "flow.when.later", delay=delay)
        note += " " + t(key, amount=money(expected_new), months=months, when=when)
        if flow.get("expected_new_campaign"):
            note += " " + t("flow.note.campaignStops", months=flow["expected_new_campaign"])
        if weekly:
            note += " " + t("flow.note.spreadByWeek")
    undated = flow.get("undated")
    extra = t("flow.undated", count=undated["count"], amount=money(undated["total"])) if undated and undated["count"] else ""
    items = [_undated_item(item, t, money) for item in (undated or {}).get("items", [])]
    size = ({"height": OUTLOOK_HEIGHT, "width": OUTLOOK_WIDTH, "tick_step": TICK_STEPS["cash"], "max_labels": OUTLOOK_LABELS}
            if outlook else {})
    return {"key": "cash", "title": title, "note": note,
            "rows": rows, "extra": extra, "undated_items": items, "wide": outlook,
            "svg": line_chart(points, series, title, tick_label=money, **size)}


def _money_in_chart(buckets: list[dict], has_target: bool, t, label, money) -> dict:
    """Money in so far against the target (dashed, with a plan), both running from the start of the window,
    for the whole business, which only looks back."""
    points, rows = [], []
    for b in buckets:
        split = {"label": label(b), "money_in": money(b["cum_money_in"]), "target": money(b["cum_target"]),
                 "sales": money(b["sales_in"]), "other": money(b["other_in"])}
        key = "flow.tip.cash" if has_target else "flow.tip.cashNoTarget"
        values = [float(b["cum_money_in"])] + ([float(b["cum_target"])] if has_target else [])
        points.append({"label": label(b), "values": values, "tip": t(key, **split)})
        rows.append([label(b), money(b["cum_money_in"])] + ([money(b["cum_target"])] if has_target else []))
    title = t("flow.chart.cash" if has_target else "flow.chart.cashOnly")
    series = ["chart-line", "chart-line chart-line--ref"] if has_target else ["chart-line"]
    return {"key": "cash", "title": title, "note": t("flow.note.cash" if has_target else "flow.note.cashOnly"),
            "rows": rows, "extra": "", "undated_items": [], "wide": False,
            "svg": line_chart(points, series, title, tick_label=money)}


def _won_ahead(flow: dict, label, t, money) -> tuple[list[dict], list[list]]:
    """Points and table rows for the "total won" chart of a window that looks ahead: the black running total
    up to today and, with possible new sales in the plan, the blue line of that total plus the new sales
    booked by then, from the current period on."""
    expected_new = flow.get("expected_new")
    points, rows = [], []
    for b in flow["buckets"]:
        won = None if b["future"] else b["cumulative"]
        with_new = b["won_with_new"] if expected_new else None
        parts = [] if won is None else [t("flow.tip.running", label=label(b), total=money(won), added=money(b["entered_total"]))]
        if with_new is not None:
            parts.append(t("flow.part.withNew", amount=money(with_new)))
        tip = " · ".join(parts)
        values = [None if won is None else float(won)]
        row = [label(b), "—" if won is None else money(won), money(b["entered_total"])]
        if expected_new:
            values.append(None if with_new is None else float(with_new))
            row.append("—" if with_new is None else money(with_new))
        points.append({"label": label(b), "values": values,
                       "tip": tip if won is not None else f"{label(b)}: {tip}" if tip else label(b)})
        rows.append(row)
    return points, rows


def _outlook_booking(flow: dict, bucket: dict):
    """The possible new sales booked in an outlook month: the plan's monthly amount from next month on,
    while the campaign runs; otherwise 0."""
    campaign = flow.get("expected_new_campaign")
    first_booking = first_booking_month(flow["today"])
    running = campaign is None or month_index(first_booking, bucket["start"]) < campaign
    return flow["expected_new"] if bucket["end"] >= first_booking and running else 0


def build_flow_charts(flow: dict, lang: str, money) -> list[dict]:
    """[{key, title, note, extra, svg, rows}] for the page. `money` formats an amount in euros."""
    fmt = LABEL_FORMAT[flow["granularity"]]
    outlook = flow.get("range") == "outlook"
    ahead = flow.get("range") in AHEAD_RANGES                                   # the whole window, past and future
    buckets = flow["buckets"] if ahead else [b for b in flow["buckets"] if not b.get("future")]   # else they stop at today
    has_target = flow["has_target"]

    def t(key: str, **params) -> str:
        return translate(key, lang, **params)

    def label(bucket: dict) -> str:
        return bucket["start"].strftime(fmt)

    expected_new = flow.get("expected_new") if outlook or ahead else None
    new_points, new_rows = [], []
    reach = shift_months(flow["today"].replace(day=1), NEW_BUSINESS_MONTHS_AHEAD) if outlook and expected_new else None
    for b in ([b for b in flow["buckets"] if b["start"] <= reach] if reach else buckets):
        split = ", ".join(f"{t('sale.status.' + status)} {money(b['entered'][status])}"
                          for status in SPLIT_ORDER if b["entered"][status])
        parts = [f"{label(b)}: {money(b['entered_total'])}", t("flow.deals", count=b["deals"])]
        point = {"label": label(b), "value": float(b["entered_total"])}
        row = [label(b), money(b["entered_total"]), str(b["deals"])]
        if expected_new:
            blue = _outlook_booking(flow, b) if outlook else b["new_booked"]
            if blue:
                parts.append(t("flow.part.newExpected", amount=money(blue)))
                point["assumed"] = float(blue)
            row.insert(2, money(blue) if blue else "—")
        point["tip"] = " · ".join(parts + ([split] if split else []))
        new_points.append(point)
        new_rows.append(row)

    running_points = [{"label": label(b), "values": [float(b["cumulative"])],
                       "tip": t("flow.tip.running", label=label(b), total=money(b["cumulative"]),
                                added=money(b["entered_total"]))} for b in buckets]
    running_rows = [[label(b), money(b["cumulative"]), money(b["entered_total"])] for b in buckets]
    running_series, running_note = ["chart-line"], t("flow.note.running")
    if outlook and flow.get("expected_new"):
        running_points, running_rows = _year_view(flow, label, t, money)
        running_series.append("chart-line chart-line--assumed chart-line--smooth")
        running_note += " " + t("flow.note.runningYear")
    elif ahead:
        running_points, running_rows = _won_ahead(flow, label, t, money)
        if expected_new:
            running_series.append("chart-line chart-line--assumed chart-line--smooth")
            running_note += " " + t("flow.note.runningAhead")

    new_title = t("flow.chart.new", period=t(f"flow.period.{flow['granularity']}"))
    running_title = t("flow.chart.running")
    cash = (_projection_chart(flow, t, label, money, outlook) if outlook or ahead
            else _money_in_chart(buckets, has_target, t, label, money))
    new_note = t("flow.note.new")
    if expected_new:
        campaign = flow.get("expected_new_campaign")
        new_note += " " + (t("flow.note.newExpectedFor", amount=money(expected_new), months=campaign) if campaign
                           else t("flow.note.newExpected", amount=money(expected_new)))
        if flow["granularity"] == "week":
            new_note += " " + t("flow.note.spreadByWeek")
    steps = TICK_STEPS if outlook else {}
    tall = {"height": TALL} if outlook else {}
    return [
        {"key": "new", "title": new_title, "note": new_note, "rows": new_rows, "extra": "", "undated_items": [], "wide": False,
         "svg": bar_chart(new_points, new_title, tick_label=money, tick_step=steps.get("new"), **tall)},
        {"key": "running", "title": running_title, "note": running_note, "rows": running_rows, "extra": "", "undated_items": [], "wide": False,
         "svg": line_chart(running_points, running_series, running_title, tick_label=money,
                           tick_step=steps.get("running"), **tall)},
        cash,
    ]
