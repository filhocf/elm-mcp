"""CCM process administration (SPEC-process-admin): teams, members, roles, categories; and valid actions per item.

Teams, members and roles use the documented Process REST (``/ccm/process/...``), the same API as ``list_teams``.
Categories and the valid actions of one work item have no documented API: they use the internal
``IWorkItemRestService`` of the web UI (no IBM support, may change between versions).

Every write here changes configuration shared by the whole project area, so the write tools are registered
only with ``ELM_ENABLE_ADMIN`` (see ``server``), default to ``dry_run=True``, send each write once (a POST is
never resent) and read the resource back (``verified``). Permissions are the server's decision: no role name
of any process is known here.
"""

import json
import re
from urllib.parse import quote, unquote, urlencode, urlparse
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

import httpx

from . import cache, oslc
from .config import settings

WARNING = (
    "This changes the process configuration of the whole team: it affects every member of the project area, "
    "not only you."
)
_NS = "http://jazz.net/xmlns/prod/jazz/process/0.6/"
_J = f"{{{_NS}}}"
_SERVICE = "/ccm/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService"
_XML = {"Content-Type": "application/xml; charset=UTF-8", "Accept": "application/xml"}
_READ_XML = {"Accept": "application/xml"}
_USER_RE = re.compile(r"[^/\\\s?#%]+")
_ID_RE = re.compile(r"\d+")
_MAX_MESSAGE = 300
_IMPLICIT_ROLE = "default"  # Jazz's implicit role of every member: listed by the server, never assigned or removed


# ---------------------------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------------------------
def _parse(text: str, what: str) -> ET.Element:
    if "<!doctype" in text.lower() or "<!entity" in text.lower():
        raise ValueError(f"invalid {what} response: DTD/entity declarations are not accepted")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid {what} response: not well-formed XML ({exc})") from exc


def _check(resp: httpx.Response, operation: str, url: str) -> None:
    """check_response, plus the plain-text reason the Process REST sends on a 4xx (e.g. ``Name was empty.``)."""
    if resp.is_success:
        return
    message = oslc.diagnose_http_error(resp, operation, url)
    if "text/plain" in resp.headers.get("content-type", "") and resp.text.strip():
        message += f" Server said: {resp.text.strip()[:_MAX_MESSAGE]}"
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


async def _project_area(project: str) -> str:
    project_url = await oslc._resolve_project_url("ccm", project)
    pa_id = oslc._project_area_id(project_url)
    if "/contexts/" not in project_url or not oslc._is_safe_id(pa_id):
        raise ValueError(f"cannot extract the project area id from {project_url}")
    return pa_id


def _pa_url(pa_id: str) -> str:
    return f"{oslc._server_origin()}/ccm/process/project-areas/{pa_id}"


def _team_url(pa_id: str, team_id: str) -> str:
    return f"{_pa_url(pa_id)}/team-areas/{team_id}"


async def _teams(client: httpx.AsyncClient, pa_id: str) -> list[dict]:
    """Fresh read (no cache: a write decision must not use a stale list)."""
    url = f"{_pa_url(pa_id)}/team-areas"
    resp = await oslc.fetch(client, "GET", url, "list_teams", headers=_READ_XML)
    return oslc._parse_team_areas(resp.text)


def _resolve_team(teams: list[dict], team: str) -> dict:
    wanted = str(team or "").strip()
    active = [t for t in teams if not t["archived"]]
    for t in active:
        if t["id"] == wanted:
            return t
    found = [t for t in active if t["name"].casefold() == wanted.casefold()]
    if len(found) == 1:
        return found[0]
    names = ", ".join(sorted((t["name"] for t in active), key=str.casefold)) or "none"
    if len(found) > 1:
        raise ValueError(f"Team '{team}' is ambiguous: pass its id. Active teams: {names}.")
    raise ValueError(f"Team '{team}' is not an active team of the project area. Active teams: {names}.")


def _check_name(value: str, what: str) -> str:
    name = str(value or "").strip()
    if not name or "/" in name or not name.isprintable():
        raise ValueError(f"Invalid {what} '{value}': it must be non-empty, printable and without '/'.")
    return name


def _name_taken(teams: list[dict], name: str, except_id: str | None = None) -> None:
    for t in teams:
        if t["id"] != except_id and t["name"].casefold() == name.casefold():
            state = " (archived)" if t["archived"] else ""
            raise ValueError(
                f"The name '{name}' is already used by team '{t['name']}'{state} in the project area. Team names "
                "are kept unique so the tools can resolve a team by name. Nothing was written."
            )


def _check_user(user: str) -> str:
    uid = str(user or "").strip()
    if not _USER_RE.fullmatch(uid):
        raise ValueError(f"Invalid user '{user}': pass the user id (the last segment of /jts/users/<id>).")
    return uid


def _dry(plan: dict) -> dict:
    return {"dry_run": True, "would_write": plan, "warning": WARNING}


def _team_doc(name: str, summary: str, description: str, parent_url: str | None = None) -> bytes:
    parent = f"<jp06:parent-url>{escape(parent_url)}</jp06:parent-url>" if parent_url else ""
    return (
        f'<jp06:team-area xmlns:jp06="{_NS}" jp06:name={quoteattr(name)}>'
        f"<jp06:summary>{escape(summary)}</jp06:summary><jp06:description>{escape(description)}</jp06:description>"
        f"{parent}</jp06:team-area>"
    ).encode()


# ---------------------------------------------------------------------------------------------
# Teams
# ---------------------------------------------------------------------------------------------
async def create_team_area(
    project: str, name: str, parent_team: str | None = None, description: str | None = None, dry_run: bool = True
) -> dict:
    name = _check_name(name, "team name")
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    teams = await _teams(client, pa_id)
    _name_taken(teams, name)
    parent = _resolve_team(teams, parent_team) if parent_team else None
    parent_url = _team_url(pa_id, parent["id"]) if parent else _pa_url(pa_id)
    plan = {
        "project": project,
        "name": name,
        "parent": parent["name"] if parent else project,
        "description": description or "",
    }
    if dry_run:
        return _dry(plan)
    url = f"{_pa_url(pa_id)}/team-areas"
    body = _team_doc(name, "", description or "", parent_url)
    resp = await _send_once(client, "POST", url, "create_team_area", content=body, headers=_XML)
    cache.invalidate(pa_id)
    location = resp.headers.get("location", "")
    team_id = unquote(urlparse(location).path.rstrip("/").rsplit("/", 1)[-1]) if location else ""
    after = await _teams(client, pa_id)
    created = next((t for t in after if t["name"] == name and not t["archived"]), None)
    origin = oslc._server_origin()
    team_id = created["id"] if created else team_id
    return {
        "dry_run": False,
        "created": True,
        "verified": created is not None,
        "id": team_id or None,
        "name": name,
        "uri": f"{origin}/ccm/oslc/teamareas/{team_id}" if team_id else None,
        "process_uri": f"{origin}/ccm/process/team-areas/{team_id}" if team_id else None,
        "warning": WARNING,
    }


async def rename_team_area(project: str, team: str, new_name: str, dry_run: bool = True) -> dict:
    new_name = _check_name(new_name, "new_name")
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    teams = await _teams(client, pa_id)
    current = _resolve_team(teams, team)
    if current["name"] == new_name:
        raise ValueError(f"The team is already called '{new_name}'. Nothing was written.")
    _name_taken(teams, new_name, except_id=current["id"])
    url = _team_url(pa_id, current["id"])
    root = _parse((await oslc.fetch(client, "GET", url, "rename_team_area", headers=_READ_XML)).text, "team-area")
    summary = root.findtext(f"{_J}summary") or ""
    description = root.findtext(f"{_J}description") or ""
    plan = {"project": project, "team": current["name"], "id": current["id"], "new_name": new_name}
    if dry_run:
        return _dry(plan)
    await _send_once(
        client, "PUT", url, "rename_team_area", content=_team_doc(new_name, summary, description), headers=_XML
    )
    cache.invalidate(pa_id)
    after = _parse((await oslc.fetch(client, "GET", url, "rename_team_area", headers=_READ_XML)).text, "team-area")
    return {
        "dry_run": False,
        "renamed": True,
        "verified": after.get(f"{_J}name") == new_name,
        "id": current["id"],
        "old_name": current["name"],
        "name": new_name,
        "warning": WARNING,
    }


# ---------------------------------------------------------------------------------------------
# Members and roles
# ---------------------------------------------------------------------------------------------
async def _team_roles(client: httpx.AsyncClient, team_url: str) -> list[dict]:
    resp = await oslc.fetch(client, "GET", f"{team_url}/roles", "team_roles", headers=_READ_XML)
    roles = []
    for el in _parse(resp.text, "roles").findall(f"{_J}role"):
        rid = (el.findtext(f"{_J}id") or "").strip()
        url = (el.findtext(f"{_J}url") or "").strip()
        if rid and url:
            oslc.assert_same_origin(url)
            roles.append({"id": rid, "label": (el.findtext(f"{_J}label") or rid).strip(), "url": url})
    return roles


def _resolve_roles(available: list[dict], wanted: list[str] | None) -> list[str]:
    chosen: list[str] = []
    for value in wanted or []:
        key = str(value or "").strip().casefold()
        found = {r["id"] for r in available if key in (r["id"].casefold(), r["label"].casefold())}
        if len(found) != 1:
            labels = ", ".join(f"'{r['label']}' ({r['id']})" for r in available) or "none"
            problem = "is ambiguous" if found else "does not exist in the process of this team"
            raise ValueError(f"Role '{value}' {problem}. Available roles: {labels}. Nothing was written.")
        rid = found.pop()
        if rid not in chosen:
            chosen.append(rid)
    return chosen


async def _member_roles(client: httpx.AsyncClient, member_url: str) -> list[str] | None:
    """Role ids of a team member (inherited ones included), or None when the user is not a member."""
    resp = await oslc._request(client, "GET", member_url, headers=_READ_XML)
    if resp.status_code == 404:
        return None
    _check(resp, "team_member", member_url)
    roles = []
    for el in _parse(resp.text, "member").iter(f"{_J}role-url"):
        rid = unquote((el.text or "").strip().rstrip("/").rsplit("/", 1)[-1])
        if rid and rid not in roles:
            roles.append(rid)
    return roles


async def _member_context(project: str, team: str, user: str) -> tuple:
    uid = _check_user(user)
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    target = _resolve_team(await _teams(client, pa_id), team)
    team_url = _team_url(pa_id, target["id"])
    member_url = f"{team_url}/members/{quote(uid, safe='')}"
    return uid, client, target, team_url, member_url


def _user_url(uid: str) -> str:
    return f"{settings.elm_url}/jts/users/{quote(uid, safe='')}"


def _assignments(roles: list[dict], ids: list[str]) -> str:
    urls = {r["id"]: r["url"] for r in roles}
    return "".join(
        f"<jp06:role-assignment><jp06:role-url>{escape(urls[i])}</jp06:role-url></jp06:role-assignment>" for i in ids
    )


async def add_team_member(
    project: str, team: str, user: str, roles: list[str] | None = None, dry_run: bool = True
) -> dict:
    uid, client, target, team_url, member_url = await _member_context(project, team, user)
    resp = await oslc._request(client, "GET", _user_url(uid), headers={"Accept": "application/rdf+xml"})
    if resp.status_code == 404:
        raise ValueError(f"User '{uid}' not found on the server. Nothing was written.")
    _check(resp, "add_team_member", _user_url(uid))
    if await _member_roles(client, member_url) is not None:
        raise ValueError(
            f"'{uid}' is already a member of team '{target['name']}'. Use set_member_roles to change the roles. "
            "Nothing was written."
        )
    available = await _team_roles(client, team_url)
    role_ids = _resolve_roles(available, roles)
    plan = {"project": project, "team": target["name"], "user": uid, "roles": role_ids}
    if dry_run:
        return _dry(plan)
    body = (
        f'<jp06:members xmlns:jp06="{_NS}"><jp06:member><jp06:user-url>{escape(_user_url(uid))}</jp06:user-url>'
        f"<jp06:role-assignments>{_assignments(available, role_ids)}</jp06:role-assignments>"
        "</jp06:member></jp06:members>"
    ).encode()
    await _send_once(client, "POST", f"{team_url}/members", "add_team_member", content=body, headers=_XML)
    after = await _member_roles(client, member_url)
    return {
        "dry_run": False,
        "added": True,
        "verified": after is not None and set(role_ids) <= set(after),
        "team": target["name"],
        "user": uid,
        "roles": after or [],
        "warning": WARNING,
    }


async def set_member_roles(project: str, team: str, user: str, roles: list[str], dry_run: bool = True) -> dict:
    uid, client, target, team_url, member_url = await _member_context(project, team, user)
    current = await _member_roles(client, member_url)
    if current is None:
        raise ValueError(
            f"'{uid}' is not a member of team '{target['name']}'. Use add_team_member first. Nothing was written."
        )
    available = await _team_roles(client, team_url)
    wanted = _resolve_roles(available, roles)
    known = {r["id"] for r in available} - {_IMPLICIT_ROLE}
    add = [r for r in wanted if r not in current]
    remove = sorted(r for r in current if r in known and r not in wanted)
    plan = {"project": project, "team": target["name"], "user": uid, "roles": wanted, "add": add, "remove": remove}
    if dry_run:
        return _dry(plan)
    if add:
        body = f'<jp06:role-assignments xmlns:jp06="{_NS}">{_assignments(available, add)}</jp06:role-assignments>'
        await _send_once(
            client,
            "POST",
            f"{member_url}/role-assignments",
            "set_member_roles",
            content=body.encode("utf-8"),
            headers=_XML,
        )
    for rid in remove:
        url = f"{member_url}/role-assignments/{quote(rid, safe='')}"
        await oslc.fetch(client, "DELETE", url, "set_member_roles")
    after = await _member_roles(client, member_url) or []
    return {
        "dry_run": False,
        "changed": bool(add or remove),
        "verified": set(wanted) <= set(after),
        "team": target["name"],
        "user": uid,
        "roles": after,
        "added": add,
        "removed": [r for r in remove if r not in after],
        "inherited": [r for r in remove if r in after],
        "warning": WARNING,
    }


async def remove_team_member(project: str, team: str, user: str, dry_run: bool = True) -> dict:
    uid, client, target, _, member_url = await _member_context(project, team, user)
    current = await _member_roles(client, member_url)
    if current is None:
        raise ValueError(f"'{uid}' is not a member of team '{target['name']}'. Nothing was written.")
    notes = []
    if uid.casefold() == settings.elm_user.casefold():
        notes.append("You are removing the signed-in user (yourself) from this team.")
    plan = {"project": project, "team": target["name"], "user": uid, "current_roles": current, "notes": notes}
    if dry_run:
        return _dry(plan)
    await oslc.fetch(client, "DELETE", member_url, "remove_team_member")
    after = await _member_roles(client, member_url)
    return {
        "dry_run": False,
        "removed": True,
        "verified": after is None,
        "team": target["name"],
        "user": uid,
        "warning": WARNING,
    }


# ---------------------------------------------------------------------------------------------
# Categories (internal service)
# ---------------------------------------------------------------------------------------------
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


async def _internal_get(client: httpx.AsyncClient, method: str, params: dict, what: str):
    url = f"{settings.elm_url}{_SERVICE}/{method}"
    resp = await oslc.fetch(client, "GET", url, what, params=params, headers={"Accept": "text/json"})
    return _soap_value(resp, what)


def _form_headers(client: httpx.AsyncClient) -> dict:
    return {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Accept": "text/json",
        "X-Requested-With": "XMLHttpRequest",
        "X-Jazz-CSRF-Prevent": _csrf(client),
    }


async def _categories(client: httpx.AsyncClient, pa_id: str) -> list[dict]:
    values = await _internal_get(client, "workItemCategories", {"projectAreaItemId": pa_id}, "categories")
    return [c for c in oslc._as_list(values) if isinstance(c, dict) and c.get("categoryId")]


def _segments(category_id: str) -> list[str]:
    return [s for s in str(category_id).split("/") if s]


def _resolve_category(categories: list[dict], category: str) -> dict:
    wanted = str(category or "").strip()
    active = [c for c in categories if not c.get("isArchived")]
    path = "/" + "/".join(_segments(wanted)) + "/"
    roots = [c["categoryId"] for c in active if len(_segments(c["categoryId"])) == 1]
    for c in active:
        if c.get("itemId") == wanted or c["categoryId"].casefold() == path.casefold():
            return c
    under_root = [c for c in active for r in roots if c["categoryId"].casefold() == (r + path[1:]).casefold()]
    if len(under_root) == 1:
        return under_root[0]
    by_name = [c for c in active if str(c.get("name") or "").casefold() == wanted.casefold()]
    if len(by_name) == 1:
        return by_name[0]
    if len(by_name) > 1 or len(under_root) > 1:
        options = "; ".join(c["categoryId"] for c in (by_name or under_root))
        raise ValueError(f"Category '{category}' is ambiguous: pass its path. Candidates: {options}.")
    raise ValueError(f"Category '{category}' is not an active category of the project area.")


def _category_body(cat: dict, **changes) -> dict:
    body = {
        "name": cat.get("name"),
        "categoryId": cat.get("categoryId"),
        "description": cat.get("description") or "",
        "isFiltered": bool(cat.get("isFiltered")),
        "isArchived": bool(cat.get("isArchived")),
        "isReadAccessEnabled": bool(cat.get("isReadAccessEnabled")),
        "itemId": cat.get("itemId"),
        "associatedTeamAreas": list(cat.get("associatedTeamAreas") or []),
        "defaultTeamArea": cat.get("defaultTeamArea"),
    }
    body.update(changes)
    body["isModified"] = True
    return body


async def _save_categories(client: httpx.AsyncClient, pa_id: str, categories: list[dict], operation: str) -> None:
    form = {"projectAreaItemId": pa_id, "categories": json.dumps(categories, ensure_ascii=False, separators=(",", ":"))}
    url = f"{settings.elm_url}{_SERVICE}/workItemCategories"
    resp = await _send_once(client, "POST", url, operation, content=urlencode(form), headers=_form_headers(client))
    _soap_value(resp, operation)


def _find_category(categories: list[dict], category_id: str) -> dict | None:
    return next((c for c in categories if c["categoryId"] == category_id and not c.get("isArchived")), None)


async def create_category(
    project: str,
    name: str,
    team: str,
    parent_category: str | None = None,
    description: str | None = None,
    dry_run: bool = True,
) -> dict:
    name = _check_name(name, "category name")
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    target = _resolve_team(await _teams(client, pa_id), team)
    categories = await _categories(client, pa_id)
    if parent_category:
        parent = _resolve_category(categories, parent_category)
    else:
        roots = [c for c in categories if len(_segments(c["categoryId"])) == 1 and not c.get("isArchived")]
        if len(roots) != 1:
            found = ", ".join(c["categoryId"] for c in roots) or "none"
            raise ValueError(
                f"The project area has {len(roots)} root categories ({found}): pass parent_category. "
                "Nothing was written."
            )
        parent = roots[0]
    category_id = f"{parent['categoryId']}{name}/"
    if any(c["categoryId"].casefold() == category_id.casefold() for c in categories):
        raise ValueError(f"The category '{category_id}' already exists. Nothing was written.")
    plan = {"project": project, "category": category_id, "team": target["name"], "default_team": target["name"]}
    if dry_run:
        return _dry(plan)
    new = {
        "name": name,
        "categoryId": category_id,
        "description": description or "",
        "isFiltered": False,
        "isArchived": False,
        "isReadAccessEnabled": False,
        "itemId": "0",
        "associatedTeamAreas": [target["id"]],
        "defaultTeamArea": target["id"],
        "isModified": True,
    }
    await _save_categories(client, pa_id, [new], "create_category")
    cache.invalidate(pa_id)
    created = _find_category(await _categories(client, pa_id), category_id)
    return {
        "dry_run": False,
        "created": True,
        "verified": created is not None and target["id"] in (created.get("associatedTeamAreas") or []),
        "category": category_id,
        "id": created.get("itemId") if created else None,
        "team": target["name"],
        "warning": WARNING,
    }


async def assign_team_to_category(project: str, category: str, team: str, dry_run: bool = True) -> dict:
    pa_id = await _project_area(project)
    client = await oslc.get_client()
    teams = await _teams(client, pa_id)
    target = _resolve_team(teams, team)
    current = _resolve_category(await _categories(client, pa_id), category)
    associated = list(current.get("associatedTeamAreas") or [])
    if target["id"] in associated:
        raise ValueError(
            f"Team '{target['name']}' is already associated with '{current['categoryId']}'. Nothing was written."
        )
    values = await _internal_get(client, "workItemTeamAreas", {"projectAreaItemId": pa_id}, "team timelines")
    lines = {v.get("itemId"): v.get("timelineId") for v in oslc._as_list(values) if isinstance(v, dict)}
    line = lines.get(target["id"])
    leaving = [t for t in associated if lines.get(t) == line]
    kept = [t for t in associated if t not in leaving]
    default = current.get("defaultTeamArea")
    new_default = target["id"] if not default or default in leaving else default
    names = {t["id"]: t["name"] for t in teams}
    plan = {
        "project": project,
        "category": current["categoryId"],
        "team": target["name"],
        "teams_before": [names.get(t, t) for t in associated],
        "teams_after": [names.get(t, t) for t in kept + [target["id"]]],
        "teams_leaving": [names.get(t, t) for t in leaving],
        "default_team_after": names.get(new_default, new_default),
        "note": "A category keeps one team per development line: the team of the same line is replaced.",
    }
    if dry_run:
        return _dry(plan)
    body = _category_body(current, associatedTeamAreas=kept + [target["id"]], defaultTeamArea=new_default)
    await _save_categories(client, pa_id, [body], "assign_team_to_category")
    cache.invalidate(pa_id)
    after = _find_category(await _categories(client, pa_id), current["categoryId"])
    return {
        "dry_run": False,
        "assigned": True,
        "verified": after is not None
        and target["id"] in (after.get("associatedTeamAreas") or [])
        and after.get("defaultTeamArea") == new_default,
        "category": current["categoryId"],
        "team": target["name"],
        "teams_leaving": plan["teams_leaving"],
        "warning": WARNING,
    }


# ---------------------------------------------------------------------------------------------
# Valid workflow actions of one work item (internal service, a query: nothing is written)
# ---------------------------------------------------------------------------------------------
def _find_set(value, name: str) -> list | None:
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("attributeName") == name and isinstance(node.get("uiItems"), list):
                return node["uiItems"]
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


async def _editable(client: httpx.AsyncClient, item_id: str, pa_id: str, action: str | None = None) -> dict:
    form = {
        "includeArchived": "false",
        "contributorLimit": "-2",
        "getTimelineIterationsOnly": "true",
        "includeIterationsWithoutRelease": "true",
        "itemId": item_id,
        "ignoreScriptBasedAttributeAdvisors": "true",
        "projectAreaItemId": pa_id,
    }
    if action:
        form["workflowActionId"] = action
    url = f"{settings.elm_url}{_SERVICE}/getWorkItemEditableProperties"
    resp = await oslc.fetch(
        client, "POST", url, "list_workitem_actions", content=urlencode(form), headers=_form_headers(client)
    )
    value = _soap_value(resp, "list_workitem_actions")
    if not isinstance(value, dict):
        raise ValueError("The editable properties answer of the server has an unexpected shape.")  # noqa: TRY004 - ValueError becomes a ToolError
    return value


async def list_workitem_actions(id: str) -> dict:
    wid = str(id).strip()
    if not _ID_RE.fullmatch(wid):
        raise ValueError(f"Invalid id '{id}': use the numeric work item id.")
    client = await oslc.get_client()
    item, _ = await oslc._read_item(client, oslc.workitem_uri(wid), "list_workitem_actions")
    state_uri = oslc._item_state_uri(item)
    match = oslc._STATE_URI_RE.search(state_uri)
    if match is None:
        raise ValueError(f"Unrecognized workflow state URI '{state_uri}'.")
    pa_id, state_id = match.group(1), unquote(match.group(3))
    state = await oslc._get_json(client, state_uri)
    dto = await _internal_get(
        client,
        "workItemDTO2",
        {
            "id": wid,
            "includeAttributes": "false",
            "includeLinks": "false",
            "includeApprovals": "false",
            "includeHistory": "false",
            "includeLinkHistory": "false",
        },
        "work item",
    )
    item_id = dto.get("itemId") if isinstance(dto, dict) else None
    if not item_id:
        raise ValueError(f"The server did not return the internal id of work item {wid}.")
    now = await _editable(client, item_id, pa_id)
    items = _find_set(now, "actionValues")
    if items is None:
        raise ValueError(
            f"The server did not return the valid actions of work item {wid} in its current state. Use list_workflow "
            "for the actions of the whole type."
        )
    actions = []
    for entry in items:
        if isinstance(entry, dict) and entry.get("id"):
            props = await _editable(client, item_id, pa_id, entry["id"])
            actions.append(
                {
                    "id": entry["id"],
                    "title": entry.get("label"),
                    "required_fields": [str(p) for p in oslc._as_list(props.get("requiredProperties"))],
                }
            )
    return {
        "id": wid,
        "state": {"id": state_id, "title": state.get("dcterms:title")},
        "required_fields": [str(p) for p in oslc._as_list(now.get("requiredProperties"))],
        "actions": actions,
    }
