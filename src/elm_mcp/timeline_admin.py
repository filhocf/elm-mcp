"""CCM planning administration (SPEC-iteracoes-liberacoes): iterations (sprints) and releases (deliverables).

There is no documented write API for either. The Process REST (``/ccm/process/.../timelines/.../iterations``)
only reads (POST and PUT answer 405), so the writes use the internal services of the web UI (no IBM support,
may change between versions):

- iterations: ``IProcessWebUIService/projectArea`` (the "Save" of the project area editor). It saves the
  properties of the WHOLE project area, so every property it carries (visibility, process provider, locale) is
  read fresh and sent back unchanged; a missing one makes the tool refuse instead of guessing (measured: an
  incomplete save reset the project area visibility).
- releases: ``IWorkItemRestService/releases`` (the "Releases" page of the same editor), one release per save.

Every write is registered only with ``ELM_ENABLE_ADMIN`` (see ``server``), defaults to ``dry_run=True``, is
sent once (never resent) and is read back (``verified``). Permissions are the server's decision.
"""

import json
import re
from datetime import date, datetime, timezone
from urllib.parse import urlencode

import httpx

from . import cache, oslc
from .config import settings

WARNING = (
    "This changes the planning of the whole project area: iterations and releases are shared by every member "
    "and every plan of the project area, not only yours."
)
_PROCESS_SERVICE = "/ccm/service/com.ibm.team.process.internal.service.web.IProcessWebUIService"
_PROCESS_CHECKS = "/ccm/service/com.ibm.team.process.internal.service.web.IProcessWebUIServiceWithChecks"
_WORKITEM_SERVICE = "/ccm/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService"
_NO_TYPE = "com.ibm.team.process.internal.iteration.type.none"  # the web UI's "<None>" iteration type
_OWNING_APPLICATION = "JTS-Sentinel-Id"  # constant sent by the web UI on every project area save
_CONTEXT_SEP = "~#_~#"  # separator of the iteration path in contextId (timeline id, then iteration ids)
_MAX_MESSAGE = 300
# Properties of the project area that its save carries; all must come from a fresh read (see module doc).
_PA_FLAGS = ("publicVisible", "memberVisible", "specificUserVisible")


# ---------------------------------------------------------------------------------------------
# Shared helpers (same contract as process_admin: one write, never resent; SOAP-in-JSON answers)
# ---------------------------------------------------------------------------------------------
def _check(resp: httpx.Response, operation: str, url: str) -> None:
    if resp.is_success:
        return
    message = oslc.diagnose_http_error(resp, operation, url)
    try:
        detail = resp.json().get("errorMessage")
    except ValueError:
        detail = resp.text.strip() if "text/plain" in resp.headers.get("content-type", "") else None
    if detail:
        message += f" Server said: {str(detail)[:_MAX_MESSAGE]}"
    raise ValueError(message)


async def _send_once(client: httpx.AsyncClient, method: str, url: str, operation: str, **kwargs) -> httpx.Response:
    """One write, never resent: an expired session is reported, the caller decides to call again."""
    resp = await getattr(client, method.lower())(oslc.assert_same_origin(url), **kwargs)
    if oslc._needs_reauth(resp):
        raise ValueError(
            f"[sessao] The session expired during {operation} and the request was not resent. Check the current "
            "state (it may or may not have been applied) and call again."
        )
    _check(resp, operation, url)
    return resp


def _soap_value(resp: httpx.Response, what: str):
    try:
        body = resp.json()
    except ValueError:
        raise ValueError(f"The {what} answer of the server is not JSON.") from None
    fault = (body.get("soapenv:Body") or {}).get("soapenv:Fault") if isinstance(body, dict) else None
    if fault:
        detail = fault.get("faultstring") or fault.get("detail") or fault if isinstance(fault, dict) else fault
        raise ValueError(f"The server refused {what}: {str(detail)[:_MAX_MESSAGE]}")
    try:
        ret = body["soapenv:Body"]["response"]["returnValue"]
    except (KeyError, TypeError):
        raise ValueError(f"The {what} answer of the server has an unexpected shape.") from None
    return ret.get("values", ret.get("value"))


def _csrf(client: httpx.AsyncClient) -> str:
    for cookie in client.cookies.jar:
        if cookie.name == "JSESSIONID" and cookie.value:
            return cookie.value
    raise ValueError("[sessao] The session has no JSESSIONID cookie, so the request cannot be authorized.")


def _form_headers(client: httpx.AsyncClient) -> dict:
    return {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Accept": "text/json",
        "X-Requested-With": "XMLHttpRequest",
        "X-Jazz-CSRF-Prevent": _csrf(client),
    }


async def _get(client: httpx.AsyncClient, url: str, params: dict, what: str):
    resp = await oslc.fetch(
        client, "GET", f"{settings.elm_url}{url}", what, params=params, headers={"Accept": "text/json"}
    )
    return _soap_value(resp, what)


async def _project_area(project: str) -> str:
    project_url = await oslc._resolve_project_url("ccm", project)
    pa_id = oslc._project_area_id(project_url)
    if "/contexts/" not in project_url or not oslc._is_safe_id(pa_id):
        raise ValueError(f"cannot extract the project area id from {project_url}")
    return pa_id


def _dry(plan: dict) -> dict:
    return {"dry_run": True, "would_write": plan, "warning": WARNING}


def _check_name(value: str | None, what: str) -> str:
    name = str(value or "").strip()
    if not name or "/" in name or _CONTEXT_SEP in name or not name.isprintable():
        raise ValueError(f"Invalid {what} '{value}': it must be non-empty, printable and without '/'.")
    return name


def _instant(value: str, what: str) -> str:
    """``YYYY-MM-DD`` (midnight, local time of this process) or ISO 8601 with offset -> ``...T..:..:...000Z``."""
    text = str(value or "").strip()
    try:
        if len(text) == 10:
            moment = datetime.combine(date.fromisoformat(text), datetime.min.time()).astimezone()
        else:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.astimezone()
    except ValueError:
        raise ValueError(f"Invalid {what} '{value}': use YYYY-MM-DD or an ISO 8601 date-time with offset.") from None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _check_order(start: str | None, end: str | None) -> None:
    if start and end and end < start:
        raise ValueError(f"The end date {end} is before the start date {start}. Nothing was written.")


# ---------------------------------------------------------------------------------------------
# Iterations: reads
# ---------------------------------------------------------------------------------------------
async def _pa_props(client: httpx.AsyncClient, pa_id: str) -> dict:
    """Fresh read of the project area properties its save carries; refuses when any of them is missing."""
    params = {"processAreaItemId": pa_id, "maxMembers": 1, "checkProcessAuthoringLicenses": "false"}
    value = await _get(
        client, f"{_PROCESS_CHECKS}/projectAreaByUUIDWithLimitedMembersWithChecks", params, "project area"
    )
    value = value if isinstance(value, dict) else {}
    provider = (value.get("processProviderDTO") or {}).get("itemId")
    missing = [k for k in ("stateId", "locale", *_PA_FLAGS) if value.get(k) in (None, "")]
    if not provider:
        missing.append("processProviderDTO.itemId")
    if missing or any(not isinstance(value.get(k), bool) for k in _PA_FLAGS):
        raise ValueError(
            "The project area read did not return every property its save needs ("
            f"{', '.join(missing) or 'visibility flags'}): saving without them would reset the project area "
            "configuration. Nothing was written."
        )
    return {
        "stateId": value["stateId"],
        "locale": value["locale"],
        "provider": provider,
        **{k: value[k] for k in _PA_FLAGS},
    }


async def _timelines(client: httpx.AsyncClient, pa_id: str) -> list[dict]:
    params = {"uuid": pa_id, "includeArchived": "true", "processAreaContext": 1}
    values = await _get(client, f"{_PROCESS_SERVICE}/projectDevelopmentLines", params, "timelines")
    return [t for t in values or [] if isinstance(t, dict) and t.get("itemId")]


async def _iterations(client: httpx.AsyncClient, timeline_id: str) -> list[dict]:
    params = {"uuid": timeline_id, "includeArchived": "true"}
    return await _get(client, f"{_PROCESS_SERVICE}/iterations", params, "iterations") or []


def _flatten(items: list[dict], timeline: dict, parent: dict | None = None, path: tuple = ()) -> list[dict]:
    """Every iteration as ``{"it", "parent", "path", "timeline"}`` (path = iteration ids from the timeline)."""
    out = []
    for it in items:
        here = (*path, it.get("id", ""))
        out.append({"it": it, "parent": parent, "path": here, "timeline": timeline})
        out += _flatten(it.get("iterations") or [], timeline, it, here)
    return out


async def _all_iterations(client: httpx.AsyncClient, pa_id: str) -> tuple[list[dict], list[dict]]:
    timelines = await _timelines(client, pa_id)
    entries: list[dict] = []
    for tl in timelines:
        entries += _flatten(await _iterations(client, tl["itemId"]), tl)
    return timelines, entries


def _resolve_timeline(timelines: list[dict], timeline: str | None) -> dict:
    active = [t for t in timelines if not t.get("archived")]
    if timeline is None:
        found = [t for t in active if t.get("projectTimeline")] or active[:1]
        if not found:
            raise ValueError("The project area has no active timeline.")
        return found[0]
    wanted = str(timeline).strip()
    for t in active:
        if wanted in (t["itemId"], t.get("id")) or wanted.casefold() == str(t.get("label", "")).strip("<>").casefold():
            return t
    names = ", ".join(str(t.get("id")) for t in active) or "none"
    raise ValueError(f"Timeline '{timeline}' is not an active timeline of the project area. Active timelines: {names}.")


def _resolve_iteration(entries: list[dict], ref: str, timeline: dict | None = None) -> dict:
    """By item id (also the last segment of the OSLC uri from list_iterations), identifier or unique name."""
    wanted = str(ref or "").strip()
    if wanted.startswith(("http://", "https://")):
        wanted = wanted.rstrip("/").rsplit("/", 1)[-1]
    pool = [e for e in entries if timeline is None or e["timeline"]["itemId"] == timeline["itemId"]]
    for e in pool:
        if e["it"]["itemId"] == wanted:
            return e
    for key in ("id", "label"):
        found = [e for e in pool if str(e["it"].get(key, "")).casefold() == wanted.casefold()]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise ValueError(f"Iteration '{ref}' is ambiguous: pass its item id (the last segment of its uri).")
    raise ValueError(f"Iteration '{ref}' was not found in the project area (list_iterations shows them).")


async def _iteration_type(client: httpx.AsyncClient, pa_id: str, ref: str) -> str:
    params = {"processAreaItemId": pa_id, "processAreaContext": 1, "includeArchived": "false"}
    types = await _get(client, f"{_PROCESS_SERVICE}/iterationTypes", params, "iteration types") or []
    wanted = str(ref).strip()
    for t in types:
        if wanted in (t.get("itemId"), t.get("id")) or wanted.casefold() == str(t.get("label", "")).casefold():
            return t["itemId"]
    names = ", ".join(str(t.get("id")) for t in types) or "none"
    raise ValueError(f"Iteration type '{ref}' is not defined in the process. Defined types: {names}.")


_RPT_FOUNDATION = "/ccm/rpt/repository/foundation"


async def _current_type(client: httpx.AsyncClient, item_id: str) -> str:
    """The iteration type the save must carry back. Measured: a save without ``iterationTypeItemId`` answers 500
    (NullPointerException) and writes nothing; sending "<None>" would erase a real type. No process read returns the
    type, the Reportable REST does. A failed read refuses: nothing is written."""
    params = {"fields": f"foundation/iteration[itemId={item_id}]/(itemId|iterationType/itemId)"}
    resp = await client.get(
        f"{settings.elm_url}{_RPT_FOUNDATION}", params=params, headers={"Accept": "application/xml"}
    )
    found = resp.status_code == 200 and f"<itemId>{item_id}</itemId>" in resp.text
    if not found:
        raise ValueError(
            f"Could not read the current type of iteration {item_id} (HTTP {resp.status_code}): the save must send it "
            "back or the server fails. Nothing was written."
        )
    m = re.search(r"<iterationType>\s*<itemId>([^<]+)</itemId>", resp.text)
    return m.group(1).strip() if m else _NO_TYPE


def _context_id(timeline: dict, path: tuple) -> str:
    return _CONTEXT_SEP.join((timeline["id"], *path))


def _iteration_json(entry: dict, **changes) -> dict:
    """The iteration object of the save, from a fresh read (children by item id), with ``changes`` applied."""
    it, tl, parent = entry["it"], entry["timeline"], entry["parent"]
    context = _context_id(tl, entry["path"])
    body = {
        "itemId": it["itemId"],
        "stateId": it["stateId"],
        "timelineItemId": tl["itemId"],
        "timelineStateId": tl["stateId"],
        "parentItemId": parent["itemId"] if parent else tl["itemId"],
        "parentStateId": parent["stateId"] if parent else tl["stateId"],
        "id": it["id"],
        "contextId": context,
        "originalContextId": context,
        "name": it.get("label", ""),
        "hasDeliverable": bool(it.get("hasDeliverable")),
        "archived": bool(it.get("archived")),
        "startDate": it.get("startDate"),
        "endDate": it.get("endDate"),
        "current": False,
        "iterations": [c["itemId"] for c in it.get("iterations") or []],
    }
    body.update(changes)
    return body


async def _save(client: httpx.AsyncClient, pa_id: str, props: dict, objects: list[dict], operation: str) -> None:
    form = [
        ("itemId", pa_id),
        ("stateId", props["stateId"]),
        ("owningApplicationKey", _OWNING_APPLICATION),
        ("jsonMembers", "{}"),
        ("jsonAdmins", "{}"),
        ("processLocale", props["locale"]),
        *(("jsonIterations", json.dumps(o, separators=(",", ":"), ensure_ascii=False)) for o in objects),
        *((k, "true" if props[k] else "false") for k in _PA_FLAGS),
        ("internalProcessProviderUUID", props["provider"]),
    ]
    url = f"{settings.elm_url}{_PROCESS_SERVICE}/projectArea"
    resp = await _send_once(
        client, "POST", url, operation, content=urlencode(form).encode(), headers=_form_headers(client)
    )
    _soap_value(resp, operation)
    cache.invalidate(pa_id)


def _summary(entry: dict) -> dict:
    it = entry["it"]
    return {
        "id": it["itemId"],
        "identifier": it.get("id"),
        "name": it.get("label"),
        "start_date": it.get("startDate"),
        "end_date": it.get("endDate"),
        "archived": bool(it.get("archived")),
        "parent": entry["parent"]["label"] if entry["parent"] else None,
        "timeline": entry["timeline"].get("id"),
        "uri": f"{oslc._server_origin()}/ccm/oslc/iterations/{it['itemId']}",
    }


# ---------------------------------------------------------------------------------------------
# Iterations: writes
# ---------------------------------------------------------------------------------------------
async def create_iteration(
    project: str,
    name: str,
    start_date: str | None = None,
    end_date: str | None = None,
    parent: str | None = None,
    timeline: str | None = None,
    identifier: str | None = None,
    iteration_type: str | None = None,
    dry_run: bool = True,
) -> dict:
    name = _check_name(name, "iteration name")
    ident = _check_name(identifier, "identifier") if identifier is not None else name
    start = _instant(start_date, "start_date") if start_date else None
    end = _instant(end_date, "end_date") if end_date else None
    _check_order(start, end)
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    timelines, entries = await _all_iterations(client, pa_id)
    if parent:
        parent_entry = _resolve_iteration(entries, parent)
        tl = parent_entry["timeline"]
        if timeline is not None and _resolve_timeline(timelines, timeline)["itemId"] != tl["itemId"]:
            raise ValueError(f"The parent iteration '{parent}' is not in timeline '{timeline}'. Nothing was written.")
        siblings, path = parent_entry["it"].get("iterations") or [], parent_entry["path"]
    else:
        parent_entry, tl = None, _resolve_timeline(timelines, timeline)
        siblings, path = [e["it"] for e in entries if e["timeline"] is tl and e["parent"] is None], ()
    for s in siblings:
        if str(s.get("id", "")).casefold() == ident.casefold() or str(s.get("label", "")).casefold() == name.casefold():
            raise ValueError(
                f"An iteration '{s.get('label')}' (identifier '{s.get('id')}') already exists at that place. Nothing was "
                "written."
            )
    type_id = await _iteration_type(client, pa_id, iteration_type) if iteration_type else _NO_TYPE
    plan = {
        "project": project,
        "name": name,
        "identifier": ident,
        "start_date": start,
        "end_date": end,
        "parent": parent_entry["it"]["label"] if parent_entry else None,
        "timeline": tl.get("id"),
        "iteration_type": iteration_type,
    }
    props = await _pa_props(client, pa_id)  # read in the dry run too: a missing property is refused there
    if dry_run:
        return _dry(plan)
    p_it = parent_entry["it"] if parent_entry else None
    context = _context_id(tl, (*path, ident))
    new = {
        "itemId": "new0",
        "stateId": "new",
        "timelineItemId": tl["itemId"],
        "timelineStateId": tl["stateId"],
        "parentItemId": p_it["itemId"] if p_it else tl["itemId"],
        "parentStateId": p_it["stateId"] if p_it else tl["stateId"],
        "iterationTypeItemId": type_id,
        "id": ident,
        "contextId": context,
        "originalContextId": context,
        "name": name,
        "hasDeliverable": True,  # the web UI default ("a release is scheduled for this iteration")
        "archived": False,
        "startDate": start,
        "endDate": end,
        "current": False,
        "iterations": [],
    }
    await _save(client, pa_id, props, [new], "create_iteration")
    _, after = await _all_iterations(client, pa_id)
    parent_id = p_it["itemId"] if p_it else tl["itemId"]
    created = next(
        (e for e in after if e["it"].get("id") == ident and e["it"].get("parentItemId") == parent_id),
        None,
    )
    verified = bool(created) and created["it"].get("label") == name
    verified = verified and created["it"].get("startDate") == start and created["it"].get("endDate") == end
    return {
        "dry_run": False,
        "created": True,
        "verified": verified,
        **(_summary(created) if created else {"id": None, "name": name, "identifier": ident}),
        "warning": WARNING,
    }


def _descendant_ids(it: dict) -> set[str]:
    out = set()
    for child in it.get("iterations") or []:
        out |= {child["itemId"], *_descendant_ids(child)}
    return out


async def update_iteration(
    project: str,
    iteration: str,
    name: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    parent: str | None = None,
    archived: bool | None = None,
    iteration_type: str | None = None,
    dry_run: bool = True,
) -> dict:
    new_name = _check_name(name, "name") if name is not None else None
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    timelines, entries = await _all_iterations(client, pa_id)
    entry = _resolve_iteration(entries, iteration)
    it, tl = entry["it"], entry["timeline"]
    changes: dict = {}
    if new_name is not None and new_name != it.get("label"):
        changes["name"] = new_name
    start = _instant(start_date, "start_date") if start_date else it.get("startDate")
    end = _instant(end_date, "end_date") if end_date else it.get("endDate")
    _check_order(start, end)
    if start != it.get("startDate"):
        changes["startDate"] = start
    if end != it.get("endDate"):
        changes["endDate"] = end
    if archived is not None and bool(archived) != bool(it.get("archived")):
        changes["archived"] = bool(archived)
    if iteration_type is not None:
        changes["iterationTypeItemId"] = await _iteration_type(client, pa_id, iteration_type)
    move_to = None
    if parent is not None:
        move_to = _move_target(timelines, entries, entry, parent)
    if not changes and move_to is None:
        raise ValueError("Nothing to change: every value given is already the current one. Nothing was written.")
    plan = {
        "project": project,
        "iteration": it.get("label"),
        "id": it["itemId"],
        "changes": {k: v for k, v in changes.items() if k != "iterationTypeItemId"}
        | ({"iteration_type": iteration_type} if iteration_type is not None else {}),
        "parent": None if move_to is None else (move_to["it"]["label"] if move_to["it"] else tl.get("id")),
        "children_kept": len(it.get("iterations") or []),
    }
    props = await _pa_props(client, pa_id)  # read in the dry run too: a missing property is refused there
    objects = _update_objects(entries, entry, changes, move_to)
    for obj in objects:  # every iteration in the save carries its type back (read in the dry run too)
        if "iterationTypeItemId" not in obj:
            obj["iterationTypeItemId"] = await _current_type(client, obj["itemId"])
    if dry_run:
        return _dry(plan)
    await _save(client, pa_id, props, objects, "update_iteration")
    _, after = await _all_iterations(client, pa_id)
    now = next((e for e in after if e["it"]["itemId"] == it["itemId"]), None)
    verified = now is not None and all(
        now["it"].get({"name": "label"}.get(k, k)) == v for k, v in changes.items() if k != "iterationTypeItemId"
    )
    if move_to is not None and now is not None:
        target = move_to["it"]["itemId"] if move_to["it"] else tl["itemId"]
        old = entry["parent"]["itemId"] if entry["parent"] else None
        still_under_old = old and any(
            e["it"]["itemId"] == it["itemId"] and e["parent"] and e["parent"]["itemId"] == old for e in after
        )
        verified = verified and now["it"].get("parentItemId") == target and not still_under_old
    return {
        "dry_run": False,
        "updated": True,
        "verified": bool(verified),
        **(_summary(now) if now else {"id": it["itemId"]}),
        "warning": WARNING,
    }


def _move_target(timelines: list[dict], entries: list[dict], entry: dict, parent: str) -> dict | None:
    """The new parent: ``{"it": iteration}`` or ``{"it": None}`` for the top of the same timeline."""
    tl = entry["timeline"]
    wanted = str(parent).strip()
    try:
        target_tl = _resolve_timeline(timelines, wanted)
    except ValueError:
        target_tl = None
    if target_tl is not None:
        if target_tl["itemId"] != tl["itemId"]:
            raise ValueError("Moving an iteration to another timeline is not supported. Nothing was written.")
        if entry["parent"] is None:
            raise ValueError("The iteration is already at the top of its timeline. Nothing was written.")
        return {"it": None}
    target = _resolve_iteration(entries, wanted)
    if target["timeline"]["itemId"] != tl["itemId"]:
        raise ValueError("Moving an iteration to another timeline is not supported. Nothing was written.")
    tid = target["it"]["itemId"]
    if tid == entry["it"]["itemId"] or tid in _descendant_ids(entry["it"]):
        raise ValueError("An iteration cannot be moved under itself or one of its children. Nothing was written.")
    if entry["parent"] and entry["parent"]["itemId"] == tid:
        raise ValueError(f"The iteration is already under '{target['it'].get('label')}'. Nothing was written.")
    return target


def _entry_of(entries: list[dict], item_id: str) -> dict:
    return next(e for e in entries if e["it"]["itemId"] == item_id)


def _update_objects(entries: list[dict], entry: dict, changes: dict, move_to: dict | None) -> list[dict]:
    """The save objects. A move sends the old parent (without the child), the new parent (with it) and the child.

    Measured: sending only the child with a new parent leaves it listed under both parents.
    """
    it, tl = entry["it"], entry["timeline"]
    if move_to is None:
        return [_iteration_json(entry, **changes)]
    objects = []
    if entry["parent"] is not None:
        old = _iteration_json(_entry_of(entries, entry["parent"]["itemId"]))
        old["iterations"] = [i for i in old["iterations"] if i != it["itemId"]]
        objects.append(old)
    if move_to["it"] is not None:
        new = _iteration_json(move_to)
        new["iterations"] = [*new["iterations"], it["itemId"]]
        objects.append(new)
        path = (*move_to["path"], it["id"])
        parent_ids = {"parentItemId": move_to["it"]["itemId"], "parentStateId": move_to["it"]["stateId"]}
    else:
        path = (it["id"],)
        parent_ids = {"parentItemId": tl["itemId"], "parentStateId": tl["stateId"]}
    context = _context_id(tl, path)
    objects.append(_iteration_json(entry, **changes, **parent_ids, contextId=context, originalContextId=context))
    return objects


# ---------------------------------------------------------------------------------------------
# Releases (deliverables)
# ---------------------------------------------------------------------------------------------
_RELEASES = f"{_WORKITEM_SERVICE}/releases"


async def _releases(client: httpx.AsyncClient, pa_id: str) -> list[dict]:
    params = {"includeArchived": "true", "projectAreaItemId": pa_id}
    return [r for r in await _get(client, _RELEASES, params, "releases") or [] if isinstance(r, dict)]


def _release_date(ms) -> str | None:
    if not isinstance(ms, int | float) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _release_ms(value: str) -> int:
    return int(
        datetime.strptime(_instant(value, "release_date"), "%Y-%m-%dT%H:%M:%S.000Z")
        .replace(tzinfo=timezone.utc)
        .timestamp()
        * 1000
    )


def _release_field(r: dict, key: str):
    value = r.get(key)
    if key == "description":
        return value or ""
    if key == "creationDate":
        return value or 0
    return bool(value) if key == "isArchived" else value


def _release_summary(r: dict) -> dict:
    return {
        "id": r.get("itemId"),
        "name": r.get("name"),
        "description": r.get("description") or "",
        "release_date": _release_date(r.get("creationDate")),
        "archived": bool(r.get("isArchived")),
        "sequence": r.get("sequenceValue"),
    }


async def list_releases(project: str, include_archived: bool = False) -> list[dict]:
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    items = await _releases(client, pa_id)
    items.sort(key=lambda r: r.get("sequenceValue") or 0)
    return [_release_summary(r) for r in items if include_archived or not r.get("isArchived")]


def _resolve_release(items: list[dict], ref: str) -> dict:
    wanted = str(ref or "").strip()
    for r in items:
        if r.get("itemId") == wanted:
            return r
    found = [r for r in items if str(r.get("name", "")).casefold() == wanted.casefold()]
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise ValueError(f"Release '{ref}' is ambiguous: pass its id (list_releases).")
    raise ValueError(f"Release '{ref}' was not found in the project area (list_releases(include_archived=True)).")


def _name_taken(items: list[dict], name: str, except_id: str | None = None) -> None:
    for r in items:
        if r.get("itemId") != except_id and str(r.get("name", "")).casefold() == name.casefold():
            state = " (archived)" if r.get("isArchived") else ""
            raise ValueError(
                f"The release name '{name}' is already used{state} in the project area. Nothing was written."
            )


async def _post_release(client: httpx.AsyncClient, pa_id: str, body: dict, operation: str) -> None:
    form = {"projectAreaItemId": pa_id, "releases": json.dumps([body], separators=(",", ":"), ensure_ascii=False)}
    url = f"{settings.elm_url}{_RELEASES}"
    resp = await _send_once(
        client, "POST", url, operation, content=urlencode(form).encode(), headers=_form_headers(client)
    )
    _soap_value(resp, operation)
    cache.invalidate(pa_id)


async def create_release(
    project: str, name: str, description: str | None = None, release_date: str | None = None, dry_run: bool = True
) -> dict:
    name = _check_name(name, "release name")
    ms = _release_ms(release_date) if release_date else 0
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    items = await _releases(client, pa_id)
    _name_taken(items, name)
    plan = {"project": project, "name": name, "description": description or "", "release_date": _release_date(ms)}
    if dry_run:
        return _dry(plan)
    body = {
        "sequenceValue": max((r.get("sequenceValue") or 0 for r in items), default=0) + 1,
        "isArchived": False,
        "isFiltered": False,
        "name": name,
        "description": description or "",
        "creationDate": ms,
        "configurationURI": None,
        "isModified": True,
    }
    await _post_release(client, pa_id, body, "create_release")
    after = await _releases(client, pa_id)
    created = next((r for r in after if r.get("name") == name), None)
    verified = bool(created) and all(_release_field(created, k) == body[k] for k in ("description", "creationDate"))
    return {
        "dry_run": False,
        "created": True,
        "verified": verified,
        **(_release_summary(created) if created else {"id": None, "name": name}),
        "warning": WARNING,
    }


async def update_release(
    project: str,
    release: str,
    name: str | None = None,
    description: str | None = None,
    release_date: str | None = None,
    archived: bool | None = None,
    dry_run: bool = True,
) -> dict:
    new_name = _check_name(name, "name") if name is not None else None
    ms = _release_ms(release_date) if release_date else None
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    items = await _releases(client, pa_id)
    current = _resolve_release(items, release)
    changes: dict = {}
    if new_name is not None and new_name != current.get("name"):
        _name_taken(items, new_name, except_id=current.get("itemId"))
        changes["name"] = new_name
    if description is not None and description != (current.get("description") or ""):
        changes["description"] = description
    if ms is not None and ms != (current.get("creationDate") or 0):
        changes["creationDate"] = ms
    if archived is not None and bool(archived) != bool(current.get("isArchived")):
        changes["isArchived"] = bool(archived)
    if not changes:
        raise ValueError("Nothing to change: every value given is already the current one. Nothing was written.")
    shown = {{"creationDate": "release_date", "isArchived": "archived"}.get(k, k): v for k, v in changes.items()}
    if "release_date" in shown:
        shown["release_date"] = _release_date(ms)
    plan = {"project": project, "release": current.get("name"), "id": current.get("itemId"), "changes": shown}
    if dry_run:
        return _dry(plan)
    body = {
        "itemId": current["itemId"],
        "sequenceValue": current.get("sequenceValue"),
        "isArchived": bool(current.get("isArchived")),
        "isFiltered": bool(current.get("isFiltered")),
        "name": current.get("name"),
        "description": current.get("description") or "",
        "creationDate": current.get("creationDate") or 0,
        "configurationURI": current.get("configurationURI"),
        "isModified": True,
    }
    body.update(changes)
    await _post_release(client, pa_id, body, "update_release")
    after = await _releases(client, pa_id)
    now = next((r for r in after if r.get("itemId") == current["itemId"]), None)
    verified = now is not None and all(_release_field(now, k) == v for k, v in changes.items())
    return {
        "dry_run": False,
        "updated": True,
        "verified": bool(verified),
        **(_release_summary(now) if now else {"id": current["itemId"]}),
        "warning": WARNING,
    }
