"""Report Builder (Jazz Reporting Service, ``/rs``) reading: list and describe report definitions, run one report.

Read only. The service sits behind its own "web" OAuth on top of the JTS form session: a 401 that carries the
``x-jazz-web-oauth-url`` header is solved by following that URL with the current session, then the call is repeated once.
Running a report is expensive on the server: ``run_report`` asks for at most ``limit`` + 1 rows and has a hard deadline.
"""

import asyncio
import re
from xml.etree import ElementTree as ET

import httpx

from . import oslc
from .auth import get_client
from .config import settings

OAUTH_HEADER = "x-jazz-web-oauth-url"
_DIGITS = re.compile(r"\d+")
MAX_RUN_LIMIT = 1000
# Definitions inspected per ``list_reports(query=...)`` call: the list endpoint returns URLs only, so titles cost one GET each.
SCAN_CAP = 400
_FETCH_CONCURRENCY = 4
_JSON = {"Accept": "application/json"}


def _check_id(report_id: str) -> str:
    rid = str(report_id).strip()
    if not _DIGITS.fullmatch(rid):
        raise ValueError(f"Invalid report id '{report_id}': expected the numeric id of a report definition.")
    return rid


async def _rs_get(url: str, **kwargs) -> httpx.Response:
    """GET on the Report Builder: completes the Jazz web OAuth once on a 401 with ``x-jazz-web-oauth-url``."""
    client = await get_client()
    oslc.assert_same_origin(url)
    resp = await client.get(url, **kwargs)
    if resp.status_code != 401:
        if not oslc._needs_reauth(resp):
            return resp
        resp = await oslc._request(client, "GET", url, **kwargs)  # expired JTS session: log in again, resend once
    oauth_url = resp.headers.get(OAUTH_HEADER)
    if resp.status_code == 401 and oauth_url:
        await client.get(oslc.assert_same_origin(oauth_url))
        resp = await client.get(url, **kwargs)
    return resp


async def _ensure_installed(resp: httpx.Response) -> None:
    """On a 404, tell a missing Report Builder (no ``/rs/application-about``) from a missing resource."""
    if resp.status_code != 404:
        return
    about = await _rs_get(f"{settings.elm_url}/rs/application-about")
    if about.status_code == 404:
        raise ValueError(
            "[nao-instalado] The Report Builder (Jazz Reporting Service, /rs) is not installed on this server "
            "(404 on /rs/application-about)."
        )


async def _get_definition_graph(report_id: str) -> list[dict]:
    url = f"{settings.elm_url}/rs/reportdefinition/{report_id}"
    resp = await _rs_get(url, headers=_JSON)
    await _ensure_installed(resp)
    oslc.check_response(resp, "read report", url)
    graph = resp.json().get("@graph")
    if not isinstance(graph, list) or not graph or graph[0].get("@type") != "ReportDefinition":
        raise ValueError(f"Report {report_id}: the server answer is not a report definition.")
    return graph


def _user(url: object) -> str | None:
    return url.rstrip("/").rsplit("/", 1)[-1] if isinstance(url, str) and url else None


def _summary(head: dict) -> dict:
    return {
        "id": str(head.get("identifier", "")),
        "title": head.get("title"),
        "creator": _user(head.get("creator")),
        "visibility": head.get("visibility"),
        "modified": head.get("modified"),
    }


async def list_reports(query: str | None = None, limit: int = 50) -> dict:
    """``{"items": [{id, title, creator, visibility, modified}], "total", "scanned", "truncated"}``, newest id first.

    The service lists definition URLs only, so titles come from one GET per definition: without ``query`` only the
    first ``limit`` are read; with ``query`` (case-insensitive text in the title) definitions are read until ``limit``
    match or ``SCAN_CAP`` were inspected. ``truncated`` is true when definitions were left unread.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1.")
    url = f"{settings.elm_url}/rs/reportdefinition"
    resp = await _rs_get(url, headers=_JSON, timeout=120.0)
    await _ensure_installed(resp)
    oslc.check_response(resp, "list reports", url)
    members = resp.json().get("memberReportDefinition") or []
    tails = (m.rsplit("/", 1)[-1] for m in members if isinstance(m, str))
    ids = sorted((i for i in tails if _DIGITS.fullmatch(i)), key=int, reverse=True)
    needle = query.casefold().strip() if query else ""
    sem = asyncio.Semaphore(_FETCH_CONCURRENCY)

    async def head_of(rid: str) -> dict | None:
        async with sem:
            r = await _rs_get(f"{url}/{rid}", headers=_JSON)
        if not r.is_success:
            return None  # not readable by this user
        try:
            graph = r.json()["@graph"]
            return graph[0] if graph[0].get("@type") == "ReportDefinition" else None
        except (ValueError, KeyError, IndexError, AttributeError):
            return None

    items: list[dict] = []
    scanned = 0
    budget = SCAN_CAP if needle else limit
    while scanned < min(budget, len(ids)) and len(items) < limit:
        batch = ids[scanned : min(scanned + 20, budget)]
        scanned += len(batch)
        for head in await asyncio.gather(*(head_of(i) for i in batch)):
            if head is None or (needle and needle not in str(head.get("title", "")).casefold()):
                continue
            items.append(_summary(head))
    return {"items": items[:limit], "total": len(ids), "scanned": scanned, "truncated": scanned < len(ids)}


async def get_report(report_id: str) -> dict:
    """Summary of a report definition: title, creator, visibility, visualization, columns and parameters."""
    rid = _check_id(report_id)
    graph = await _get_definition_graph(rid)
    head = graph[0]
    items = sorted(
        (n for n in graph if n.get("@type") == "ReportQueryDataItem"), key=lambda n: n.get("dataItemPosition", 0)
    )
    params = [n for n in graph if n.get("@type") == "ReportParameter"]
    result = _summary(head)
    result.update(
        {
            "description": head.get("description"),
            "visualization": _fragment(head.get("reportVisualizationKind")),
            "query_id": _query_id(head),
            "columns": [
                {
                    "name": n.get("reportQueryDisplayValueVariable"),
                    "title": n.get("title"),
                    "type": _fragment(n.get("dataItemType")),
                    **({"aggregate": n["aggregateFunction"]} if n.get("aggregateFunction") else {}),
                }
                for n in items
            ],
            "parameters": [{"variable": p.get("reportQueryVariable"), "title": p.get("title")} for p in params],
        }
    )
    return result


def _fragment(value: object) -> str | None:
    """Last ``#`` fragment of a URI; the server sends a list when a definition has several kinds (first one)."""
    if isinstance(value, list):
        value = value[0] if value else None
    return str(value).rsplit("#", 1)[-1] if value else None


def _query_id(head: dict) -> str | None:
    q = head.get("reportQuery")
    return q.rstrip("/").rsplit("/", 1)[-1] if isinstance(q, str) and q else None


def _parse_rows(xml_text: str) -> tuple[list[str], list[dict]]:
    root = ET.fromstring(xml_text)
    if root.tag.rsplit("}", 1)[-1] != "results":
        raise ValueError("The dataservice answer is not a <results> document.")
    columns: list[str] = []
    rows: list[dict] = []
    for result in root:
        row: dict = {}
        for cell in result:
            name = cell.tag.rsplit("}", 1)[-1]
            row[name] = cell.text or ""
            if name not in columns:
                columns.append(name)
        rows.append(row)
    return columns, rows


async def run_report(report_id: str, limit: int = 100, timeout: float = 300) -> dict:
    """Run a report through its dataservice: ``{"columns": [...], "rows": [{column: text}], "truncated"}``.

    ``limit`` (1..1000) caps the rows; ``truncated`` is true when the report has more. Raises ValueError when the
    Report Builder is missing, the report is not found or not visible to this user, or ``timeout`` seconds pass.
    """
    rid = _check_id(report_id)
    if not 1 <= limit <= MAX_RUN_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_RUN_LIMIT}.")
    if timeout <= 0:
        raise ValueError("timeout must be greater than 0 seconds.")
    query_id = _query_id((await _get_definition_graph(rid))[0])
    if not query_id or not _DIGITS.fullmatch(query_id):
        raise ValueError(f"Report {rid} has no query to run.")
    url = f"{settings.elm_url}/rs/query/{query_id}/dataservice"
    params = {"report": rid, "limit": str(limit + 1), "basicAuthenticationEnabled": "true"}
    try:
        resp = await asyncio.wait_for(
            _rs_get(url, params=params, headers={"Accept": "application/xml"}, timeout=timeout), timeout
        )
    except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
        raise ValueError(
            f"Report {rid} did not answer within {timeout:g} s: it is heavy on the server. "
            "Retry with a smaller limit or a longer timeout."
        ) from exc
    oslc.check_response(resp, "run report", f"{url}?report={rid}")
    try:
        columns, rows = _parse_rows(resp.text)
    except ET.ParseError as exc:
        raise ValueError(f"Report {rid}: the dataservice answer is not valid XML.") from exc
    return {"columns": columns, "rows": rows[:limit], "truncated": len(rows) > limit}
