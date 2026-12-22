"""Time sheet writing (SPEC-log-time): ``log_time`` adds ONE entry to the sheet of a Task for the signed-in user.

The only write path the server offers is the internal ``IWorkItemRestService/workItem2`` save of the web UI: the
new total goes in ``timeSpent`` and the entry in an ``addLink`` of the ``timeSheetEntry`` link. Internal services
have no IBM support and can change between versions, so the tool defaults to ``dry_run=True``, sends a single
request, and reads the sheet again to confirm. Process rules of an organization (required state, estimate,
default time code) do NOT belong here.
"""

import json
import math
import re
from urllib.parse import unquote, urlencode

from . import hours as sheet
from . import oslc
from .config import settings

_SERVICE = "/ccm/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService"
_LINK_TYPE = "com.ibm.team.workitem.linktype.timeSheetEntry"
_SAVE_PARAMETERS = (
    "com.ibm.team.workitem.common.internal.updateExtendedRichText2",
    "com.ibm.team.workitem.common.internal.updateBacklinks",
)
_TASK = "task"
_MAX_HOURS = 24
_MAX_MESSAGE = 300
_ID = re.compile(r"\d+")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _validate(id: str, date: str, hours_value, time_code, comment) -> tuple[str, int]:
    """Check the arguments with no request. Returns (work item id, duration in whole milliseconds)."""
    wid = str(id).strip()
    if not _ID.fullmatch(wid):
        raise ValueError(f"Invalid id '{id}': use the numeric work item id.")
    if not isinstance(date, str) or not _DAY.fullmatch(date) or sheet.parse_day(date) != date:
        raise ValueError(f"Invalid date '{date}'. Use YYYY-MM-DD (a real calendar day).")
    if (
        isinstance(hours_value, bool)
        or not isinstance(hours_value, (int, float))
        or not math.isfinite(hours_value)
        or not 0 < hours_value <= _MAX_HOURS
    ):
        raise ValueError(f"Invalid hours '{hours_value}'. Use a number greater than 0 and at most {_MAX_HOURS}.")
    millis = round(hours_value * sheet.MS_PER_HOUR)
    if millis < 1:
        raise ValueError(f"Invalid hours '{hours_value}': it is less than one millisecond.")
    if time_code is not None and (not isinstance(time_code, str) or not time_code.strip()):
        raise ValueError("Invalid time_code: use the label or id of a time code, or omit it.")
    if comment is not None and not isinstance(comment, str):
        raise ValueError("Invalid comment: use text, or omit it.")
    return wid, millis


def _last_segment(value) -> str:
    uri = oslc._resource_uri(value) or ""
    return unquote(uri.rstrip("/").rsplit("/", 1)[-1])


def _owner_of(item: dict) -> str | None:
    for owner in oslc._as_list(item.get("dcterms:contributor")):
        name = _last_segment(owner)
        if name:
            return name
    return None


def _tag(xml: str, name: str) -> str | None:
    found = re.search(rf"<{name}>([^<]+)</{name}>", xml)
    return found.group(1).strip() if found else None


async def _item_context(client, wid: str) -> dict:
    """What the save needs from the Reportable read: itemId and stateId (the item's version UUID) and the project area."""
    resp = await oslc.fetch(
        client,
        "GET",
        f"{settings.elm_url}/ccm/rpt/repository/workitem",
        "log_time",
        params={"fields": f"workitem/workItem[id={wid}]/(itemId|stateId|contextId)"},
        headers={"Accept": "application/xml"},
    )
    context = {name: _tag(resp.text, name) for name in ("itemId", "stateId", "contextId")}
    missing = [name for name, value in context.items() if not value]
    if missing:
        raise ValueError(f"The server did not return {', '.join(missing)} for work item {wid}. Nothing was written.")
    return context


async def _time_codes(client, project_area: str) -> list[tuple[str, str]]:
    """The (id, label) pairs the server offers for the project area."""
    resp = await oslc.fetch(
        client,
        "GET",
        f"{settings.elm_url}{_SERVICE}/timeCodes",
        "log_time",
        params={"projectAreaItemId": project_area},
        headers={"Accept": "text/json"},
    )
    try:
        values = resp.json()["soapenv:Body"]["response"]["returnValue"]["values"]
    except (KeyError, TypeError, ValueError):
        raise ValueError("The time codes answer of the server has an unexpected shape. Nothing was written.") from None
    codes = []
    for value in oslc._as_list(values):
        if isinstance(value, dict) and value.get("timeCodeLabel"):
            codes.append((str(value.get("timeCodeId") or ""), str(value["timeCodeLabel"])))
    return codes


def _choose_code(codes: list[tuple[str, str]], wanted: str | None) -> tuple[str, str]:
    """(id, label) of the requested code, or of the only one offered when none was requested."""
    offered = ", ".join(f"'{label}'" for _, label in codes) or "none"
    if wanted is None:
        if len(codes) == 1:
            return codes[0]
        raise ValueError(f"Pass time_code: the server offers {len(codes)} time codes ({offered}); none was chosen.")
    key = wanted.strip().casefold()
    for code_id, label in codes:
        if key in (label.casefold(), code_id.casefold()):
            return code_id, label
    raise ValueError(f"Unknown time_code '{wanted}'. The server offers: {offered}.")


async def _sheet(client, item: dict) -> list[dict]:
    """The entries of the item's sheet (each one GET). A failed read stops the call: nothing is written blindly."""
    uris = await sheet._sheet_entry_uris(client, item)
    entries = []
    for result in await sheet._read_entries(client, uris):
        if isinstance(result, BaseException):
            raise ValueError(f"Could not read the time sheet to check for duplicates ({result}). Nothing was written.")  # noqa: TRY004 - ValueError becomes a ToolError
        entries.append(result)
    return entries


def _same_entry(entry: dict, day: str, millis: int, code: tuple[str, str], user: str) -> bool:
    person = _last_segment(entry["person"]).casefold()
    entry_code = str(entry["time_code"] or "").casefold()
    return (
        person == user.casefold()
        and sheet.parse_day(entry["date"]) == day
        and entry["ms"] == millis
        and entry_code in (code[0].casefold(), code[1].casefold())
    )


def _csrf_token(client) -> str:
    """The session cookie value, which Jazz expects in X-Jazz-CSRF-Prevent."""
    for cookie in client.cookies.jar:
        if cookie.name == "JSESSIONID" and cookie.value:
            return cookie.value
    raise ValueError(
        "[sessao] The session has no JSESSIONID cookie, so the save cannot be authorized. Nothing was written."
    )


def _save_error(body) -> str | None:
    """The server's failure text when the save report has severity >= 4 (it comes inside an HTTP 200); else None."""
    try:
        report = body["soapenv:Body"]["response"]["returnValue"]["value"]
        severity = report["severity"]
    except (KeyError, TypeError):
        raise ValueError(
            "The save answer was not understood, so it is unknown whether the entry was written. "
            "Check list_time before trying again."
        ) from None
    if not isinstance(severity, int) or severity < 4:
        return None
    infos = [i.get("description") for i in oslc._as_list(report.get("infos")) if isinstance(i, dict)]
    text = report.get("message") or " ".join(str(i) for i in infos if i) or f"severity {severity}"
    return str(text)[:_MAX_MESSAGE]


async def _save(client, wid: str, context: dict, state_total: int, link: dict, type_id: str) -> None:
    url = oslc.assert_same_origin(f"{settings.elm_url}{_SERVICE}/workItem2")
    form = [
        ("attributeIdentifiers", "timeSpent"),
        ("attributeValues", str(state_total)),
        ("itemId", context["itemId"]),
        ("type", type_id),
        ("stateId", context["stateId"]),
        ("updateLinks", json.dumps(link, ensure_ascii=False, separators=(",", ":"))),
        *(("additionalSaveParameters", p) for p in _SAVE_PARAMETERS),
        ("sanitizeHTML", "true"),
        ("projectAreaItemId", context["contextId"]),
    ]
    resp = await client.post(
        url,
        content=urlencode(form),
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept": "text/json",
            "X-Requested-With": "XMLHttpRequest",
            "X-com-ibm-team-configuration-versions": "LATEST",
            "X-Jazz-CSRF-Prevent": _csrf_token(client),
        },
    )
    if oslc._needs_reauth(resp):
        raise ValueError(
            "[sessao] The session expired during the save and it was not resent. Call log_time again: the "
            "duplicate check prevents a double entry."
        )
    oslc.check_response(resp, "log_time", url)
    try:
        body = resp.json()
    except ValueError:
        body = None
    failure = _save_error(body)
    if failure:
        raise ValueError(f"The server refused the entry: {failure}")


async def log_time(
    id: str,
    date: str,
    hours: float,
    time_code: str | None = None,
    comment: str | None = None,
    dry_run: bool = True,
    allow_duplicate: bool = False,
) -> dict:
    """Add one time sheet entry to Task ``id`` for the signed-in user (see the ``log_time`` tool docstring)."""
    wid, millis = _validate(id, date, hours, time_code, comment)
    user = settings.elm_user
    client = await oslc.get_client()
    item, _ = await oslc._read_item(client, oslc.workitem_uri(wid), "log_time")
    type_id = _last_segment(item.get("rtc_cm:type"))
    if type_id != _TASK:
        raise ValueError(
            f"Work item {wid} is of type '{type_id or 'unknown'}': log_time only logs hours on work items of "
            f"type '{_TASK}'. Nothing was written."
        )
    owner = _owner_of(item)
    if not owner:
        raise ValueError(f"Work item {wid} has no owner: only its owner can log time. Nothing was written.")
    if owner.casefold() != user.casefold():
        raise ValueError(
            f"Work item {wid} is owned by '{owner}' and you are '{user}': the server only lets the owner "
            "log time, and log_time only logs for the signed-in user. Nothing was written."
        )
    context = await _item_context(client, wid)
    code = _choose_code(await _time_codes(client, context["contextId"]), time_code)
    before = await _sheet(client, item)
    for entry in before if not allow_duplicate else ():
        if _same_entry(entry, date, millis, code, user):
            raise ValueError(
                f"An identical entry already exists ({entry['entry_uri']}): same day, duration, time code and "
                "user. Nothing was written. Pass allow_duplicate=True if a second identical entry is intended."
            )
    current = sheet._ms(item.get("rtc_cm:timeSpent"))
    total = int(current + millis)
    plan = {
        "id": wid,
        "date": date,
        "hours": sheet.ms_to_hours(millis),
        "time_code": code[1],
        "user": user,
        "comment": comment,
        "item_total_hours_after": sheet.ms_to_hours(total),
    }
    if dry_run:
        return {"dry_run": True, "would_write": plan}

    work_type = item.get("dcterms:type")
    entry = {
        "startDate": f"{date}T12:00:00.000Z",
        "timeSpent": millis,
        "workType": work_type if isinstance(work_type, str) and work_type else type_id,
        "timeCode": code[1],
        "creator": {"userId": user},
    }
    link = {"cmd": "addLink", "type": _LINK_TYPE, "end": "target", "item": entry}
    if comment:
        link["comment"] = comment
    await _save(client, wid, context, total, link, type_id)
    known = {e["entry_uri"] for e in before}
    created = [
        e
        for e in await _sheet(client, item)
        if e["entry_uri"] not in known and _same_entry(e, date, millis, code, user)
    ]
    verified = len(created) == 1
    return {
        "dry_run": False,
        "logged": True,
        "verified": verified,
        "entry_uri": created[0]["entry_uri"] if verified else None,
        **{k: plan[k] for k in ("id", "date", "hours", "time_code", "user", "comment")},
        "item_total_hours": plan["item_total_hours_after"],
    }
