"""Read, add, change and delete CRM records for a full-access connector key.

Only the tables named in TYPES are reachable. Every call runs inside the key's workspace
(db() switches to the row-secured role, so another workspace's rows do not exist here), and
column names are checked against the schema before they reach SQL. Account, key, session,
backup and sync tables are not listed, and hashed or encrypted columns are never shown.
"""
import json
import re
from dataclasses import dataclass

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json

from gcrm.db.connection import db
from gcrm.linkedin import normalize_company
from gcrm.mcp.field import FieldError, FieldUser
from gcrm.tools.db_audit import log_audit
from gcrm.tools.follow_ups import refresh_deal_projection, validate_association
from gcrm.tools.like import escape_like
from gcrm.tools.privacy_retention import erase_organization, erase_person


@dataclass(frozen=True)
class RecordType:
    table: str
    about: str
    ops: str = "cud"                  # create, update, delete
    remove: str = "hard"              # soft (deleted_at), archive (archived_at), pin (removed_at), hard
    read_only: tuple = ()
    only_on: tuple = ()               # flags a key may switch on but never off
    per_user: bool = False


TYPES = {
    "organizations": RecordType("contacts", "Companies and places (create with add_organization)", ops="ud",
                                remove="soft", only_on=("do_not_contact",),
                                read_only=("company_key", "google_data")),
    "people": RecordType("people", "Persons; contact_id is the organization they work at", remove="soft"),
    "activities": RecordType("interactions", "History entries of an organization", remove="soft"),
    "person_notes": RecordType("people_interactions", "History entries of a person", remove="soft"),
    "deals": RecordType("deals", "One offer pitched to an organization or person", remove="soft",
                        read_only=("next_step", "next_step_date")),
    "follow_ups": RecordType("follow_ups", "Tasks: commitment or check_in"),
    "offers": RecordType("offers", "What Chris sells", remove="archive"),
    "contracts": RecordType("contracts", "Contracts of a deal; deleting one removes its payments too",
                            remove="soft"),
    "contract_links": RecordType("contract_links", "Links to contract files"),
    "sales": RecordType("sales", "Payments of a contract", remove="soft"),
    "subscriptions": RecordType("subscriptions", "Monthly revenue of a deal", remove="soft"),
    "other_income": RecordType("other_income", "Income outside deals", remove="soft"),
    "email_drafts": RecordType("approval_queue", "Drafts waiting for Chris's approval",
                               read_only=("status", "from_email", "agent_run_id", "reviewed_at")),
    "inbox_messages": RecordType("inbox_messages", "Received mail", ops="ud"),
    "consent": RecordType("consent_log", "Legal basis and opt-outs", ops="cu", only_on=("opt_out",),
                          read_only=("erasure_requested", "erasure_date")),
    "research_dossiers": RecordType("research_dossiers", "Research about an organization", remove="soft"),
    "analyses": RecordType("ai_analysis", "AI assessments of an organization", remove="soft"),
    "cities": RecordType("cities", "Cities and market notes"),
    "city_scans": RecordType("city_scans", "Which city and level was scanned"),
    "scan_areas": RecordType("scan_areas", "Map areas to scan"),
    "map_pins": RecordType("map_pins", "Organizations on Chris's saved maps lists", remove="pin"),
    "shows": RecordType("shows", "Events and fairs", remove="soft"),
    "saved_messages": RecordType("saved_linkedin_messages", "Saved LinkedIn texts", per_user=True),
    "booking_types": RecordType("booking_types", "Bookable meeting kinds"),
    "booking_hours": RecordType("booking_hours", "Weekly bookable hours"),
    "booking_blocks": RecordType("booking_blocks", "Times that cannot be booked"),
    "bookings": RecordType("bookings", "Meetings booked by others (read only)", ops=""),
    "agent_runs": RecordType("agent_runs", "Pipeline run history (read only)", ops=""),
    "stage_changes": RecordType("stage_changes", "Pipeline stage history (read only)", ops=""),
    "audit_log": RecordType("audit_log", "Who changed what (read only)", ops=""),
}

_PROTECTED = {"id", "workspace_id", "user_id", "created_at", "updated_at", "deleted_at", "sync_id"}
_SECRET = re.compile(r"token|hash|password|secret|encrypted|ics_uid")
_URL_COLUMNS = {"website", "linkedin_url", "xing_url", "url", "maps_url", "address_source_url",
                "official_domain"}
_REMOVED_COLUMN = {"soft": "deleted_at", "archive": "archived_at", "pin": "removed_at"}
_ERASABLE = {"organizations": erase_organization, "people": erase_person}
_SNAPSHOT_DAYS = 30


def _require_full(user: FieldUser) -> None:
    if not user.full:
        raise FieldError("This key only has the field tools. Record access needs a full-access key.")


def _type(name: str, op: str = "") -> RecordType:
    record_type = TYPES.get(name)
    if record_type is None:
        raise FieldError(f"Unknown record type. Choose one of: {', '.join(TYPES)}.")
    if op and op not in record_type.ops:
        verb = {"c": "created", "u": "changed", "d": "deleted"}[op]
        raise FieldError(f"{name} cannot be {verb} here.")
    return record_type


def _columns(cur, record_type: RecordType) -> dict[str, str]:
    cur.execute("SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position", (record_type.table,))
    return {row["column_name"]: row["data_type"] for row in cur.fetchall()
            if not _SECRET.search(row["column_name"])}


def _writable(columns: dict, record_type: RecordType) -> list[str]:
    return [c for c in columns if c not in _PROTECTED and c not in record_type.read_only]


def _public(columns: dict, row: dict) -> dict:
    return json.loads(json.dumps({c: row[c] for c in columns if c in row}, default=str))


def _checked(columns: dict, record_type: RecordType, values: dict) -> dict:
    if not isinstance(values, dict) or not values:
        raise FieldError("Give the fields to set as an object.")
    allowed = _writable(columns, record_type)
    wrong = [name for name in values if name not in allowed]
    if wrong:
        raise FieldError(f"Cannot set {', '.join(wrong)}. Settable: {', '.join(allowed)}.")
    result = {}
    for name, value in values.items():
        if name in record_type.only_on and value is not True:
            raise FieldError(f"{name} can only be switched on here; Chris clears it himself.")
        if name in _URL_COLUMNS and value:
            scheme = re.match(r"\s*([a-z][a-z0-9+.-]*):(?!\d)", str(value), re.IGNORECASE)
            if scheme and scheme.group(1).lower() not in ("http", "https"):
                raise FieldError(f"{name} must be a web address (http or https).")
        if columns[name] in ("json", "jsonb") and value is not None:
            value = Json(value)
        result[name] = value
    return result


def _where(record_type: RecordType, user: FieldUser) -> tuple[list, list]:
    """The conditions every statement on this type carries, on top of row security."""
    if record_type.per_user:
        return [sql.SQL("user_id = %s")], [user.user_id]
    return [], []


def _row(cur, record_type: RecordType, user: FieldUser, record_id: int, lock: bool = False) -> dict:
    conditions, params = _where(record_type, user)
    query = sql.SQL("SELECT * FROM {} WHERE {}{}").format(
        sql.Identifier(record_type.table), sql.SQL(" AND ").join([sql.SQL("id = %s"), *conditions]),
        sql.SQL(" FOR UPDATE" if lock else ""))
    cur.execute(query, [record_id, *params])
    row = cur.fetchone()
    if row is None:
        raise FieldError(f"There is no {record_type.table} record #{record_id}.")
    return dict(row)


def _check_links(cur, table: str, values: dict) -> None:
    """Foreign keys ignore row security, so every record a write points at is looked up as this
    workspace first; otherwise a row could be hung on another workspace's organization or deal."""
    cur.execute("SELECT a.attname AS field, c.confrelid::regclass::text AS parent, b.attname AS key "
                "FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
                "JOIN pg_attribute b ON b.attrelid = c.confrelid AND b.attnum = c.confkey[array_position(c.conkey, a.attnum)] "
                "WHERE c.contype = 'f' AND c.conrelid = %s::regclass AND b.attname <> 'workspace_id'", (table,))
    for link in cur.fetchall():
        value = values.get(link["field"])
        if value is None or link["parent"] in ("workspaces", "users"):
            continue
        cur.execute(sql.SQL("SELECT 1 FROM {} WHERE {} = %s").format(
            sql.Identifier(link["parent"]), sql.Identifier(link["key"])), (value,))
        if cur.fetchone() is None:
            raise FieldError(f"There is no {link['parent']} record #{value} for {link['field']}.")


def _insert(cur, table: str, values: dict) -> dict:
    cur.execute(sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, values)),
        sql.SQL(", ").join([sql.Placeholder()] * len(values))), list(values.values()))
    return dict(cur.fetchone())


def _set(cur, record_type: RecordType, record_id: int, values: dict, columns: dict) -> dict:
    assignments = [sql.SQL("{} = %s").format(sql.Identifier(c)) for c in values]
    if "updated_at" in columns:
        assignments.append(sql.SQL("updated_at = clock_timestamp()"))
    cur.execute(sql.SQL("UPDATE {} SET {} WHERE id = %s RETURNING *").format(
        sql.Identifier(record_type.table), sql.SQL(", ").join(assignments)), [*values.values(), record_id])
    return dict(cur.fetchone())


def _after_write(cur, record_type: RecordType, columns: dict, before: dict | None, after: dict | None) -> None:
    """Rules the app keeps in code rather than in the database."""
    if record_type.table != "follow_ups":
        return
    if after is not None:
        try:
            validate_association(cur, after, after["deal_id"], after["contact_person_id"])
        except ValueError as error:
            raise FieldError(str(error)) from error
        if before is None or before["status"] != after["status"]:
            cur.execute("UPDATE follow_ups SET completed_at = CASE WHEN status = 'completed' THEN NOW() END, "
                        "dismissed_at = CASE WHEN status = 'dismissed' THEN NOW() END WHERE id = %s", (after["id"],))
    for deal_id in {(before or {}).get("deal_id"), (after or {}).get("deal_id")} - {None}:
        refresh_deal_projection(cur, deal_id)


def _journal(cur, user: FieldUser, type_name: str, op: str, record_id: int, row: dict, said: str) -> None:
    cur.execute("DELETE FROM mcp_actions WHERE user_id = %s AND kind = 'record' "
                "AND created_at < NOW() - %s * INTERVAL '1 day'", (user.user_id, _SNAPSHOT_DAYS))
    cur.execute("INSERT INTO mcp_actions (user_id, kind, target_id, before, summary) VALUES (%s, 'record', %s, %s, %s)",
                (user.user_id, record_id, Json({"type": type_name, "op": op, "row": row},
                                               dumps=lambda data: json.dumps(data, default=str)), said))


def _database_refusal(error: psycopg2.Error) -> FieldError:
    return FieldError(f"The database refused it: {error.diag.message_primary or 'invalid value'}")


# --- reading ---------------------------------------------------------------------

def describe_data(user: FieldUser, record_type: str = "") -> dict:
    _require_full(user)
    if not record_type:
        return {"record_types": {name: {"about": t.about, "can": [word for letter, word in
                (("c", "create"), ("u", "update"), ("d", "delete")) if letter in t.ops]}
                for name, t in TYPES.items()}}
    definition = _type(record_type)
    with db() as conn:
        cur = conn.cursor()
        columns = _columns(cur, definition)
        cur.execute("SELECT pg_get_constraintdef(oid) AS rule FROM pg_constraint WHERE contype IN ('c', 'f') "
                    "AND conrelid = %s::regclass", (definition.table,))
        rules = [row["rule"] for row in cur.fetchall()]
    return {"record_type": record_type, "about": definition.about, "fields": columns,
            "settable": _writable(columns, definition) if set(definition.ops) & {"c", "u"} else [], "rules": rules}


def list_records(user: FieldUser, record_type: str, filters: dict | None = None, search: str = "",
                 limit: int = 50, offset: int = 0, include_removed: bool = False,
                 fields: list | None = None) -> dict:
    _require_full(user)
    definition = _type(record_type)
    with db() as conn:
        cur = conn.cursor()
        columns = _columns(cur, definition)
        wrong = [name for name in fields or [] if name not in columns]
        if wrong:
            raise FieldError(f"No field {', '.join(wrong)}. Fields: {', '.join(columns)}.")
        conditions, params = _where(definition, user)
        for name, value in (filters or {}).items():
            if name not in columns:
                raise FieldError(f"No field {name}. Fields: {', '.join(columns)}.")
            if value is None:
                conditions.append(sql.SQL("{} IS NULL").format(sql.Identifier(name)))
            else:
                conditions.append(sql.SQL("{} = %s").format(sql.Identifier(name)))
                params.append(value)
        removed = _REMOVED_COLUMN.get(definition.remove)
        if removed and not include_removed:
            conditions.append(sql.SQL("{} IS NULL").format(sql.Identifier(removed)))
        texts = [c for c, kind in columns.items() if kind in ("text", "character varying")]
        if search.strip() and texts:
            conditions.append(sql.SQL("({})").format(sql.SQL(" OR ").join(
                sql.SQL("{} ILIKE %s ESCAPE '!'").format(sql.Identifier(c)) for c in texts)))
            params += [f"%{escape_like(search.strip())}%"] * len(texts)
        where = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions) if conditions else sql.SQL("")
        order = sql.Identifier("id" if "id" in columns else next(iter(columns)))
        limit, offset = max(1, min(int(limit), 200)), max(0, int(offset))
        try:
            cur.execute(sql.SQL("SELECT COUNT(*) AS n FROM {}{}").format(sql.Identifier(definition.table), where),
                        params)
            total = cur.fetchone()["n"]
            cur.execute(sql.SQL("SELECT * FROM {}{} ORDER BY {} DESC LIMIT %s OFFSET %s").format(
                sql.Identifier(definition.table), where, order), [*params, limit, offset])
            rows = cur.fetchall()
        except psycopg2.Error as error:
            raise _database_refusal(error) from error
    wanted = [c for c in columns if not fields or c in fields or c == "id"]
    end = offset + len(rows)
    return {"total": total, "returned": len(rows), "next_offset": end if end < total else None,
            "records": [_public(wanted, row) for row in rows]}


def find_records(user: FieldUser, record_type: str, names: list, per_name: int = 5) -> dict:
    """Look several names up at once, across every record of the type. Deleted ones are
    included and carry their deletion date, so "it is not there" is never a guess."""
    _require_full(user)
    definition = _type(record_type)
    wanted = [str(n).strip() for n in names or [] if str(n).strip()]
    if not 0 < len(wanted) <= 50:
        raise FieldError("Give between 1 and 50 names.")
    with db() as conn:
        cur = conn.cursor()
        columns = _columns(cur, definition)
        if "name" not in columns:
            raise FieldError(f"{record_type} have no name. Use list_records with search.")
        conditions, params = _where(definition, user)
        where = sql.SQL(" AND ").join([sql.SQL("name ILIKE %s ESCAPE '!'"), *conditions])
        removed = _REMOVED_COLUMN.get(definition.remove)
        # live before deleted, an exact name before a longer one containing it
        order = sql.SQL("{}lower(name) = lower(%s) DESC, length(name), id").format(
            sql.SQL("({} IS NOT NULL), ").format(sql.Identifier(removed)) if removed else sql.SQL(""))
        results, missing = {}, []
        for name in wanted:
            cur.execute(sql.SQL("SELECT *, COUNT(*) OVER () AS matches FROM {} WHERE {} ORDER BY {} LIMIT %s").format(
                sql.Identifier(definition.table), where, order),
                [f"%{escape_like(name)}%", *params, name, max(1, min(int(per_name), 20))])
            rows = cur.fetchall()
            if not rows:
                missing.append(name)
                continue
            matched = [_filled(columns, row) for row in rows]
            if record_type in _RATING_TABLES:
                for record in matched:
                    record["my_ratings"] = _ratings(cur, user, record_type, record["id"])
            results[name] = {"matches": rows[0]["matches"], "records": matched}
    answer = {"found": results, "not_found": missing}
    if record_type in _RATING_TABLES:
        answer["rating_scale"] = _RATING_SCALE
    return answer


def get_record(user: FieldUser, record_type: str, record_id: int) -> dict:
    _require_full(user)
    definition = _type(record_type)
    with db() as conn:
        cur = conn.cursor()
        result = {"record": _public(_columns(cur, definition), _row(cur, definition, user, record_id))}
        if record_type in _RELATED:
            result["my_ratings"] = _ratings(cur, user, record_type, record_id)
            result["rating_scale"] = _RATING_SCALE
            result["related"] = _related(cur, user, record_type, record_id)
    return result


# --- everything about one organization or person ----------------------------------

_RATING_TABLES = {"organizations": ("contact_user_priorities", "contact_id"),
                  "people": ("person_user_priorities", "person_id")}
_RATING_SCALE = ("priority: 1 best to 6 forget it (people 1 to 5). "
                 "short_term_value and long_term_value: 3 high, 2 medium, 1 low, 0 zero. Missing = not rated.")
_PER_SECTION = 30
# section -> column that points at the organization / at the person ("deal" = reached through its deals)
_RELATED = {
    "organizations": {"people": ("contact_id", "linked_contact_id"), "deals": ("contact_id",),
                      "follow_ups": ("contact_id",), "activities": ("contact_id",),
                      "email_drafts": ("contact_id",), "inbox_messages": ("matched_contact_id",),
                      "consent": ("contact_id",), "research_dossiers": ("contact_id",),
                      "analyses": ("contact_id",), "map_pins": ("contact_id",), "shows": ("venue_contact_id",),
                      "bookings": ("contact_id",), "contracts": "deal", "sales": "deal", "subscriptions": "deal"},
    "people": {"person_notes": ("person_id",), "deals": ("person_id",), "follow_ups": ("person_id", "contact_person_id"),
               "email_drafts": ("person_id",), "bookings": ("person_id",), "contracts": "deal",
               "sales": "deal", "subscriptions": "deal"},
}


def _filled(columns, row: dict) -> dict:
    """The row without its empty fields."""
    return {k: v for k, v in _public(columns, row).items() if v not in (None, "", [], {}, False)}


def _ratings(cur, user: FieldUser, record_type: str, record_id: int) -> dict:
    """The key owner's own priority and values; other users' ratings stay theirs."""
    table, column = _RATING_TABLES[record_type]
    cur.execute(sql.SQL("SELECT priority, short_term_value, long_term_value FROM {} WHERE user_id = %s "
                        "AND {} = %s").format(sql.Identifier(table), sql.Identifier(column)),
                (user.user_id, record_id))
    row = cur.fetchone()
    return {k: v for k, v in dict(row or {}).items() if v is not None}


def _related(cur, user: FieldUser, record_type: str, record_id: int) -> dict:
    """Every section of live rows linked to the record, newest first."""
    found, deal_ids = {}, []
    for section, links in _RELATED[record_type].items():
        definition = TYPES[section]
        columns = _columns(cur, definition)
        if links == "deal":
            conditions, params = [sql.SQL("deal_id = ANY(%s)")], [deal_ids]
        else:
            conditions = [sql.SQL("(") + sql.SQL(" OR ").join(
                sql.SQL("{} = %s").format(sql.Identifier(c)) for c in links) + sql.SQL(")")]
            params = [record_id] * len(links)
        removed = _REMOVED_COLUMN.get(definition.remove)
        if removed:
            conditions.append(sql.SQL("{} IS NULL").format(sql.Identifier(removed)))
        cur.execute(sql.SQL("SELECT *, COUNT(*) OVER () AS section_total FROM {} WHERE {} ORDER BY id DESC LIMIT %s")
                    .format(sql.Identifier(definition.table), sql.SQL(" AND ").join(conditions)),
                    [*params, _PER_SECTION])
        rows = cur.fetchall()
        if not rows:
            continue
        if section == "deals":
            deal_ids = [row["id"] for row in rows]
        records_found = [_filled(columns, row) for row in rows]
        if section == "people":
            for person in records_found:
                ratings = _ratings(cur, user, "people", person["id"])
                if ratings:
                    person["my_ratings"] = ratings
        found[section] = {"total": rows[0]["section_total"], "records": records_found}
    return found


# --- writing ---------------------------------------------------------------------

def create_record(user: FieldUser, record_type: str, values: dict) -> dict:
    _require_full(user)
    definition = _type(record_type, "c")
    try:
        with db() as conn:
            cur = conn.cursor()
            columns = _columns(cur, definition)
            values = _checked(columns, definition, values)
            if "user_id" in columns and definition.per_user:
                values["user_id"] = user.user_id
            if "workspace_id" in columns:
                values["workspace_id"] = user.workspace_id
            _check_links(cur, definition.table, values)
            row = _insert(cur, definition.table, values)
            _after_write(cur, definition, columns, None, row)
            said = f"Created {record_type} #{row['id']}."
            _journal(cur, user, record_type, "created", row["id"], {}, said)
            row = _row(cur, definition, user, row["id"])
    except psycopg2.Error as error:
        raise _database_refusal(error) from error
    log_audit(None, None, "mcp.record_created", f"{record_type}:{row['id']}", ", ".join(values)[:200])
    return {"saved": True, "record": _public(columns, row), "said": said}


def update_record(user: FieldUser, record_type: str, record_id: int, values: dict) -> dict:
    _require_full(user)
    definition = _type(record_type, "u")
    try:
        with db() as conn:
            cur = conn.cursor()
            columns = _columns(cur, definition)
            values = _checked(columns, definition, values)
            before = _row(cur, definition, user, record_id, lock=True)
            if definition.table == "contacts" and "name" in values and before.get("company_key"):
                values["company_key"] = normalize_company(values["name"])
            _check_links(cur, definition.table, values)
            after = _set(cur, definition, record_id, values, columns)
            _after_write(cur, definition, columns, before, after)
            said = f"Changed {', '.join(values)} on {record_type} #{record_id}."
            _journal(cur, user, record_type, "updated", record_id, {c: before[c] for c in values}, said)
            after = _row(cur, definition, user, record_id)
    except psycopg2.Error as error:
        raise _database_refusal(error) from error
    log_audit(None, None, "mcp.record_updated", f"{record_type}:{record_id}", ", ".join(values)[:200])
    return {"saved": True, "record": _public(columns, after), "said": said}


def _linked(cur, table: str, record_id: int) -> dict:
    """How many rows point at this one, per table."""
    cur.execute("SELECT c.conrelid::regclass::text AS child, a.attname AS field FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                "WHERE c.contype = 'f' AND c.confrelid = %s::regclass AND array_length(c.conkey, 1) = 1", (table,))
    counts = {}
    for link in cur.fetchall():
        cur.execute(sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE {} = %s").format(
            sql.Identifier(link["child"]), sql.Identifier(link["field"])), (record_id,))
        n = cur.fetchone()["n"]
        if n:
            counts[link["child"]] = counts.get(link["child"], 0) + n
    return counts


def delete_record(user: FieldUser, record_type: str, record_id: int, confirm: bool = False) -> dict:
    _require_full(user)
    definition = _type(record_type, "d")
    removed = _REMOVED_COLUMN.get(definition.remove)
    try:
        with db() as conn:
            cur = conn.cursor()
            columns = _columns(cur, definition)
            before = _row(cur, definition, user, record_id, lock=True)
            if removed and before[removed] is not None:
                raise FieldError(f"{record_type} #{record_id} is already deleted.")
            if not confirm:
                effect = ("It is hidden and can be restored." if removed else
                          "The row is removed for good, and linked rows may go with it.")
                if record_type == "people":
                    effect = "It is hidden and can be restored until the next retention clean-up removes it for good."
                return {"deleted": False, "record": _public(columns, before),
                        "linked": _linked(cur, definition.table, record_id),
                        "said": f"Not deleted yet. {effect} Call again with confirm=true to delete "
                                f"{record_type} #{record_id}."}
            if removed:
                cur.execute(sql.SQL("UPDATE {} SET {} = NOW() WHERE id = %s").format(
                    sql.Identifier(definition.table), sql.Identifier(removed)), (record_id,))
                if definition.table == "contracts":   # as on the contract page: its payments go too
                    cur.execute("UPDATE sales SET deleted_at = NOW() WHERE contract_id = %s AND deleted_at IS NULL",
                                (record_id,))
                snapshot = {}
            else:
                cur.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(sql.Identifier(definition.table)),
                            (record_id,))
                _after_write(cur, definition, columns, before, None)
                snapshot = before
            said = f"Deleted {record_type} #{record_id}."
            _journal(cur, user, record_type, "deleted", record_id, snapshot, said)
    except psycopg2.Error as error:
        raise _database_refusal(error) from error
    log_audit(None, None, "mcp.record_deleted", f"{record_type}:{record_id}", definition.remove)
    return {"deleted": True, "said": said}


def _restore(cur, definition: RecordType, record_id: int) -> None:
    column = sql.Identifier(_REMOVED_COLUMN[definition.remove])
    if definition.table == "contracts":   # bring back the payments that went with it, not older ones
        cur.execute("UPDATE sales s SET deleted_at = NULL FROM contracts c WHERE c.id = %s "
                    "AND s.contract_id = c.id AND s.deleted_at = c.deleted_at", (record_id,))
    cur.execute(sql.SQL("UPDATE {} SET {} = NULL WHERE id = %s").format(
        sql.Identifier(definition.table), column), (record_id,))


def restore_record(user: FieldUser, record_type: str, record_id: int) -> dict:
    _require_full(user)
    definition = _type(record_type, "d")
    if definition.remove not in _REMOVED_COLUMN:
        raise FieldError(f"{record_type} are removed for good; only undo_last can bring one back.")
    try:
        with db() as conn:
            cur = conn.cursor()
            if _row(cur, definition, user, record_id, lock=True)[_REMOVED_COLUMN[definition.remove]] is None:
                raise FieldError(f"{record_type} #{record_id} is not deleted.")
            _restore(cur, definition, record_id)
    except psycopg2.Error as error:
        raise _database_refusal(error) from error
    log_audit(None, None, "mcp.record_restored", f"{record_type}:{record_id}", "restored")
    return {"restored": True, "said": f"Restored {record_type} #{record_id}."}


def erase_record(user: FieldUser, record_type: str, record_id: int, confirm_name: str = "") -> dict:
    """Permanent erasure (GDPR), as the delete button in the web app does it."""
    _require_full(user)
    if record_type not in _ERASABLE:
        raise FieldError("Only organizations and people can be erased.")
    definition = TYPES[record_type]
    with db() as conn:
        cur = conn.cursor()
        row = _row(cur, definition, user, record_id)
    if confirm_name != row["name"]:
        return {"erased": False, "said": f"Nothing erased. This removes {row['name']} and everything linked "
                                         "for good, with no undo. To go ahead, pass confirm_name with exactly "
                                         "that name."}
    _ERASABLE[record_type](record_id)
    return {"erased": True, "said": f"Erased {row['name']} permanently."}


def undo(user: FieldUser, action: dict) -> None:
    """Take back one journalled record change (called by field.undo_last)."""
    _require_full(user)
    change, record_id = action["before"], action["target_id"]
    definition = TYPES[change["type"]]
    try:
        with db() as conn:
            cur = conn.cursor()
            columns = _columns(cur, definition)
            if change["op"] == "deleted" and definition.remove not in _REMOVED_COLUMN:
                row = _insert(cur, definition.table, {
                    c: Json(v) if columns[c] in ("json", "jsonb") and v is not None else v
                    for c, v in change["row"].items() if c in columns})
                _after_write(cur, definition, columns, None, row)
                return
            before = _row(cur, definition, user, record_id, lock=True)
            if change["op"] == "deleted":
                _restore(cur, definition, record_id)
            elif change["op"] == "updated":
                values = {c: Json(v) if columns[c] in ("json", "jsonb") and v is not None else v
                          for c, v in change["row"].items() if c in columns}
                _after_write(cur, definition, columns, before, _set(cur, definition, record_id, values, columns))
            elif definition.remove in _REMOVED_COLUMN:
                cur.execute(sql.SQL("UPDATE {} SET {} = NOW() WHERE id = %s").format(
                    sql.Identifier(definition.table), sql.Identifier(_REMOVED_COLUMN[definition.remove])),
                    (record_id,))
            else:
                cur.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(sql.Identifier(definition.table)),
                            (record_id,))
                _after_write(cur, definition, columns, before, None)
    except psycopg2.Error as error:
        raise _database_refusal(error) from error
