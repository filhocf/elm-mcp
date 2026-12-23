"""Change history of work items and requirements (SPEC-history). Read only: every call is one GET.

Work items (EWM): the Reportable REST API answers one ``itemHistory`` element per saved version, newest first,
each with the full state of the item at that version. The server does not say which field changed, so a change
is the difference between a version and the one before it; the oldest version is the creation, not a change.

Requirements (DOORS Next): ``publish/resources?history=true`` answers one ``changeLog`` per save (author, date)
with ``changeEntry`` rows (field, old value, new value). A rich text attribute carries only a revision URL
(``...?revision=<id>``), reported as the revision id. The content of an old revision has no documented endpoint,
so it is not read here.
"""

import re
from itertools import pairwise
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

import httpx

from . import oslc
from .config import settings

DEFAULT_LIMIT = 50
MAX_LIMIT = 500
MAX_VALUE_CHARS = 500
_ID = re.compile(r"[0-9]+")
_REVISION = re.compile(r"[?&]revision=([^&#]+)")
_XML = {"Accept": "application/xml"}

# (output name, element path) of the work item fields compared between two versions, in output order.
_WI_FIELDS = (
    ("summary", "summary"),
    ("description", "description"),
    ("state", "state"),
    ("owner", "owner"),
    ("type", "type"),
    ("priority", "priority"),
    ("severity", "severity"),
    ("planned_for", "target"),
    ("filed_against", "category"),
    ("due_date", "dueDate"),
    ("tags", "tags"),
)
_WI_QUERY = (
    "(id|itemHistory/(modified|summary|description|dueDate|tags|modifiedBy/(userId|name)|state/(id|name)"
    "|owner/(userId|name)|type/(id|name)|priority/(id|name)|severity/(id|name)|target/(id|name)"
    "|category/(id|name)))"
)

_DS = "{http://jazz.net/xmlns/alm/rm/datasource/v0.1}"
_RRM = "{*}"  # the report API namespace of the common elements (title, creator...): matched by local name
_HIST = "{http://jazz.net/xmlns/alm/rm/history/v0.1}"
_ATTR = "{http://jazz.net/xmlns/alm/rm/attribute/v0.1}"


def check_limit(limit) -> int:
    """The limit when it is an integer from 1 to MAX_LIMIT (a bool is not one), else ValueError."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"Invalid limit '{limit}': expected an integer from 1 to {MAX_LIMIT}.")
    return limit


def _clip(value: str | None) -> str | None:
    """Text for a from/to value: None when empty, cut at MAX_VALUE_CHARS with an ellipsis."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    return value if len(value) <= MAX_VALUE_CHARS else value[:MAX_VALUE_CHARS] + "…"


def _parse(text: str, what: str) -> ET.Element:
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        raise ValueError(f"The server answer for the {what} history is not XML.") from None


async def _get(url: str, operation: str, **kwargs) -> httpx.Response:
    client = await oslc.get_client()
    try:
        return await oslc.fetch(client, "GET", url, operation, headers=_XML, **kwargs)
    except httpx.TimeoutException:
        raise ValueError(
            f"The server did not answer in time reading the history ({operation}). "
            "It may not serve history for this kind of resource (module artifacts, for example)."
        ) from None


# ---- work items ---------------------------------------------------------------------------------------------


def _person(element: ET.Element | None) -> str | None:
    if element is None:
        return None
    return _clip(element.findtext("name")) or _clip(element.findtext("userId"))


def _wi_value(version: ET.Element, path: str) -> str | None:
    element = version.find(path)
    if element is None:
        return None
    if path in ("owner", "modifiedBy"):
        return _person(element)
    if element.find("name") is not None:  # state, type, priority, severity, target, category
        return _clip(element.findtext("name")) or _clip(element.findtext("id"))
    return _clip(element.text)


async def get_workitem_history(id: str, limit: int = DEFAULT_LIMIT) -> dict:
    """Field changes of a work item, newest first: [{"date", "author", "field", "from", "to"}]."""
    wid = str(id) if isinstance(id, (str, int)) and not isinstance(id, bool) else ""
    if not _ID.fullmatch(wid):
        raise ValueError(f"Invalid work item id '{id}': expected the numeric id.")
    check_limit(limit)
    resp = await _get(
        f"{settings.elm_url}/ccm/rpt/repository/workitem",
        "get_workitem_history",
        params={"fields": f"workitem/workItem[id={wid}]/{_WI_QUERY}"},
    )
    versions = _parse(resp.text, "work item").findall("./workItem/itemHistory")
    if not versions:
        raise ValueError(f"Work item {wid} not found, or the server returned no history for it.")
    changes: list[dict] = []
    for newer, older in pairwise(versions):  # newest first: each pairs with the previous save
        date, author = _clip(newer.findtext("modified")), _wi_value(newer, "modifiedBy")
        for name, path in _WI_FIELDS:
            before, after = _wi_value(older, path), _wi_value(newer, path)
            if before != after:
                changes.append({"date": date, "author": author, "field": name, "from": before, "to": after})
    return {"id": wid, "versions": len(versions), "changes": changes[:limit], "truncated": len(changes) > limit}


# ---- requirements -------------------------------------------------------------------------------------------


def _check_requirement_uri(uri) -> str:
    """The artifact URI without query or fragment, when it is on the configured server under /rm/."""
    if not isinstance(uri, str) or not uri.strip():
        raise ValueError("Pass the requirement URI (from search_requirements).")
    oslc.assert_same_origin(uri)
    clean = uri.strip().split("#")[0].split("?")[0]
    if not urlparse(clean).path.startswith("/rm/"):
        raise ValueError(f"'{uri}' is not a DOORS Next (/rm/) resource URI.")
    return clean


def _entry_value(entry: ET.Element, tag: str) -> tuple[str | None, bool]:
    """(value, is a revision id) of the old/new value of a change entry."""
    element = entry.find(_HIST + tag)
    if element is None:
        return None, False
    text = (element.text or "").strip()
    if element.get("type") == "url":
        found = _REVISION.search(text)
        if found:
            return found.group(1), True
    return _clip(text), False


async def get_requirement_history(uri: str, limit: int = DEFAULT_LIMIT) -> dict:
    """Changes of a requirement, newest first: [{"date", "author", "field", "action", "from", "to"}]."""
    clean = _check_requirement_uri(uri)
    check_limit(limit)
    resp = await _get(
        f"{settings.elm_url}/rm/publish/resources",
        "get_requirement_history",
        params={"resourceURI": clean, "history": "true"},
    )
    root = _parse(resp.text, "requirement")
    artifact = root.find(_DS + "artifact")
    if root.tag != _DS + "dataSource" or artifact is None:
        if root.tag == _DS + "dataSource":
            raise ValueError(f"'{clean}' is not an artifact with a change history (the server found none).")
        raise ValueError("The server answer for the requirement history is not a report data source.")
    object_type = artifact.find(f"{_RRM}collaboration/{_RRM}attributes/{_ATTR}objectType")
    changes: list[dict] = []
    for log in artifact.iterfind(f"{_DS}aggregatedContent/{_HIST}history/{_HIST}changeLog"):
        date = _clip(log.findtext(f"{_RRM}modified"))
        author = _clip(log.findtext(f"{_RRM}creator/{_RRM}title"))
        for entry in log.iterfind(_HIST + "changeEntry"):
            before, rich_old = _entry_value(entry, "oldValue")
            after, rich_new = _entry_value(entry, "value")
            row = {
                "date": date,
                "author": author,
                "field": _clip(entry.findtext(_RRM + "title")) or entry.get(_HIST + "changeEvent"),
                "action": (entry.get(_HIST + "eventType") or "").lower() or None,
                "from": before,
                "to": after,
            }
            if rich_old or rich_new:
                row["rich_text"] = True
            changes.append(row)
    return {
        "uri": clean,
        "id": _clip(artifact.findtext(_RRM + "identifier")),
        "title": _clip(artifact.findtext(_RRM + "title")),
        "type": object_type.get(_ATTR + "name") if object_type is not None else None,
        "changes": changes[:limit],
        "truncated": len(changes) > limit,
    }
