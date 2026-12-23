"""MCP server for IBM ELM (Engineering Lifecycle Management)."""

import functools
import logging
import os
from collections.abc import Awaitable, Callable
from typing import TypeVar
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import (
    attachments,
    cache,
    history,
    hours,
    hours_write,
    oslc,
    process_admin,
    profile,
    qm,
    qm_write,
    reports,
    rm_attachments,
    timeline_admin,
)
from .config import settings

logger = logging.getLogger(__name__)

mcp = MCPServer("elm-mcp", instructions="IBM ELM (DOORS Next, RTC, ETM) via OSLC")

VALID_DOMAINS = ("rm", "ccm", "qm")

# Creation errors that may come from a stale shape or value (validation): rediscover once and resend once.
_STALE_SHAPE_STATUSES = (400, 409)

_T = TypeVar("_T")


def read_only_mode() -> bool:
    """True when ELM_READ_ONLY is 1/true/yes (case-insensitive): write tools are then not registered."""
    return os.environ.get("ELM_READ_ONLY", "").strip().lower() in {"1", "true", "yes"}


def admin_mode() -> bool:
    """True when ELM_ENABLE_ADMIN is 1/true/yes (case-insensitive): the process administration writes are registered."""
    return os.environ.get("ELM_ENABLE_ADMIN", "").strip().lower() in {"1", "true", "yes"}


def _register(
    func: Callable[..., Awaitable[_T]], read_only: bool, destructive: bool | None = None, admin: bool = False
) -> Callable[..., Awaitable[_T]]:
    """Register an async MCP tool, translating domain errors into ToolError.

    ``read_only`` is published as the MCP ``readOnlyHint`` annotation (part of the versioned
    contract in tests/contract/tools.snapshot.json). ``destructive`` is the ``destructiveHint`` (only
    meaningful for a write tool; None leaves it unset). ``admin`` marks a process administration write
    (SPEC-process-admin): registered only with ELM_ENABLE_ADMIN, and never in ELM_READ_ONLY.

    OSLC/discovery failures surface from oslc.py as ValueError/RuntimeError
    (e.g. "Project not found", "No query capability found"). Without this wrap
    the MCPServer rewraps them as UnexpectedToolError and the diagnostic message
    is dropped — the client only sees "Error executing tool <name>". Re-raising
    as ToolError preserves the message for the user. oslc.py stays free of any
    MCP SDK dependency (the translation happens here, at the tool boundary).
    """

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            return await func(*args, **kwargs)
        except ToolError:
            raise
        except (ValueError, RuntimeError) as exc:
            raise ToolError(str(exc)) from exc

    if not read_only and read_only_mode():
        return wrapper  # ELM_READ_ONLY: the tool is never exposed to the client
    if admin and not admin_mode():
        return wrapper  # process administration is opt-in (ELM_ENABLE_ADMIN)
    annotations = ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive)
    return mcp.tool(annotations=annotations)(wrapper)


def tool(func: Callable[..., Awaitable[_T]]) -> Callable[..., Awaitable[_T]]:
    """Register a WRITE tool (readOnlyHint=False)."""
    return _register(func, read_only=False)


def read_tool(func: Callable[..., Awaitable[_T]]) -> Callable[..., Awaitable[_T]]:
    """Register a READ-ONLY tool (readOnlyHint=True)."""
    return _register(func, read_only=True)


def local_write_tool(func: Callable[..., Awaitable[_T]]) -> Callable[..., Awaitable[_T]]:
    """Register a tool that never writes to the ALM but can create or replace a LOCAL file.

    It is NOT read only (clients must ask before running it) and is flagged destructive (it can overwrite).
    """
    return _register(func, read_only=False, destructive=True)


_ADMIN_NOTE = (
    "Changes the process configuration of the whole team: it affects every member of the project area. "
    'dry_run=True (default) reads and validates everything and returns {"dry_run": true, "would_write", '
    '"warning"} without writing; pass dry_run=False to write. The write is sent once and read back (verified). '
    "Permissions are checked by the server."
)


def admin_tool(destructive: bool) -> Callable[[Callable[..., Awaitable[_T]]], Callable[..., Awaitable[_T]]]:
    """Register a process administration WRITE tool: only with ELM_ENABLE_ADMIN (and not ELM_READ_ONLY)."""

    def decorator(func: Callable[..., Awaitable[_T]]) -> Callable[..., Awaitable[_T]]:
        func.__doc__ = f"{(func.__doc__ or '').rstrip()}\n\n    {_ADMIN_NOTE}\n"  # before registration
        return _register(func, read_only=False, destructive=destructive, admin=True)

    return decorator


@read_tool
async def list_projects(domain: str) -> list[dict]:
    """List projects for a domain (rm=DOORS Next, ccm=RTC, qm=ETM)."""
    domain = domain.lower()
    if domain not in VALID_DOMAINS:
        raise ToolError(f"Invalid domain '{domain}'. Must be one of: {VALID_DOMAINS}")
    return await oslc.list_service_providers(domain)


@read_tool
async def search_requirements(project: str, query: str | None = None, limit: int | None = None) -> dict:
    """Search requirements in a DOORS Next project. Query uses oslc.where syntax.

    The project's configuration (stream) is discovered and sent as Configuration-Context; the first
    stream listed is used. Follows the server's pages until `limit` items (default and maximum 1000).
    Returns {"items": [{"uri", "title", "identifier", "type", "modified", "folder"?}], "truncated": bool,
    "total"?: int, "configuration"?: stream URI}; truncated=True means the query has more items than were
    returned; total (matches reported by the server) and configuration (the stream sent) appear when known.
    """
    results = await oslc.query_resources(
        "rm", project, query, limit=limit if limit is not None else oslc.MAX_QUERY_LIMIT
    )
    result = {"items": list(results), "truncated": getattr(results, "truncated", False)}
    for name in ("total", "configuration"):
        if getattr(results, name, None) is not None:
            result[name] = getattr(results, name)
    return result


@read_tool
async def get_requirement(uri: str) -> dict:
    """Get a single requirement by its OSLC URI."""
    return await oslc.get_resource(uri)


@read_tool
async def list_workitems(
    project: str,
    query: str | None = None,
    limit: int | None = None,
    type: str | None = None,
    state: str | None = None,
    owner: str | None = None,
    planned_for: str | None = None,
    include_hidden: bool = False,
) -> dict:
    """Search work items in an RTC project. Query uses oslc.where syntax.

    Optional filters, applied by the server and combined with `query` using "and":
        type: work item type id, alias or title (e.g. "task", "Story"); resolved by the project's
            discovery and sent as rtc_cm:type="<type id>"
        state: state id (e.g. "com.ibm.team.apt.storyWorkflow.state.s3", see list_workflow) sent as
            rtc_cm:state; a state title is accepted only together with `type` (resolved by that type's
            workflow); otherwise pass the id
        owner: user id (e.g. "jdoe") or user URI, always sent as a URI (dcterms:contributor)
        planned_for: iteration URI (rtc_cm:plannedFor, see list_iterations)
        include_hidden: false (default) leaves out, on the client, the states the local profile lists in
            hidden_states (e.g. closed ones); true returns them too. A `state` filter is never hidden.
    A filter value with a double quote, angle bracket, backslash or non-printable character is refused.
    The raw `query` is combined with the filters only with `and`: `or` is not supported (oslc.where has
    no disjunction), so a `query` containing `or` is not guaranteed to work.

    Follows the server's pages until `limit` items (default 50, maximum 1000).
    Returns {"items": [...], "truncated": bool}; truncated=True means the query has more items.
    """
    clauses = [query] if query else []
    clauses += await oslc.workitem_filters(project, type=type, state=state, owner=owner, planned_for=planned_for)
    query = " and ".join(clauses) or None
    select = "dcterms:title,dcterms:identifier,dcterms:type,oslc_cm:status,dcterms:contributor"
    hidden: set[str] = set()
    warning = None
    if not include_hidden and not state and profile.profile_dir().is_dir():  # no profile directory: no extra request
        project_url = await oslc._resolve_project_url("ccm", project)
        try:
            hidden = profile.hidden_states(profile.load(oslc._project_area_id(project_url)))
        except ValueError as exc:  # a broken profile must not take the listing down
            warning = f"The local profile was ignored (hidden_states not applied): {exc}"
        if hidden:
            select += ",rtc_cm:state"
    results = await oslc.query_resources("ccm", project, query, select=select, limit=limit)
    parsed = []
    for item in results:
        state_uri = oslc._resource_uri(item.get("rtc_cm:state"))
        if hidden and state_uri and oslc._last_segment(state_uri) in hidden:
            continue
        entry = {"rdf:about": item.get("rdf:about", item.get("rdf:resource", ""))}
        if "dcterms:title" in item:
            entry["title"] = item["dcterms:title"]
        if "dcterms:identifier" in item:
            entry["id"] = item["dcterms:identifier"]
        if "dcterms:type" in item:
            t = item["dcterms:type"]
            entry["type"] = t.get("rdf:resource", t) if isinstance(t, dict) else t
        if "oslc_cm:status" in item:
            entry["status"] = item["oslc_cm:status"]
        if "dcterms:contributor" in item:
            c = item["dcterms:contributor"]
            entry["owner"] = c.get("rdf:resource", c) if isinstance(c, dict) else c
        parsed.append(entry)
    result = {"items": parsed, "truncated": getattr(results, "truncated", False)}
    if warning:
        result["warning"] = warning
    return result


@read_tool
async def get_workitem(id: str) -> dict:
    """Get a single work item by ID (constructs URI from CCM base)."""
    uri = f"{settings.elm_url}/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/{id}"
    return await oslc.get_resource(uri)


@read_tool
async def search_testcases(project: str, query: str | None = None) -> dict:
    """Search test cases in an ETM project. Query uses oslc.where syntax.

    One item per test case ({uri, title, identifier, short_id, state, type}). Follows the server's pages
    up to 1000 items. Returns {"items": [...], "truncated": bool}; truncated=True means more items exist.
    """
    return await qm.search_testcases(project, query)


@read_tool
async def list_qm_resources(project: str, type: str, query: str | None = None, limit: int | None = None) -> dict:
    """List ETM resources of one type, one item per resource ({uri, title, identifier, short_id, state, type}).

    Args:
        project: ETM project name
        type: TestPlan | TestCase | TestScript | TestScriptStep | TestSuite | TestExecutionRecord |
            TestSuiteExecutionRecord | TestResult | TestSuiteResult | TestData | Keyword | TestEnvironment |
            BuildRecord | BuildDefinition (case-insensitive)
        query: optional oslc.where
        limit: items to return (default 50, maximum 1000)

    Returns {"items": [...], "truncated": bool, "total": oslc:totalCount or None}.
    """
    return await qm.list_resources(project, type, query, limit)


@read_tool
async def get_qm_resource(uri: str) -> dict:
    """Get one ETM resource: {uri, type, title, identifier, short_id, state, links}.

    `links` groups the destination URIs: validates_requirement (RM), tests_change_request (CCM),
    uses_test_script, runs_test_case, executes_test_script, test_results, ...
    """
    return await qm.get_resource(uri)


@tool
async def create_qm_resource(
    project: str, type: str, title: str, description: str | None = None, if_exists: str = "error"
) -> dict:
    """Create an ETM resource by title (and description), via the creation factory of its type.

    Args:
        project: ETM project name
        type: TestCase | TestPlan | TestSuite | TestScript (case-insensitive)
        title: title of the new resource
        description: optional description
        if_exists: error (default, refuse a duplicate) | return (hand back the existing one) | create (skip the check)

    Only the title and description are sent. TestCase is verified against a real ETM; TestPlan, TestSuite and
    TestScript use the same factory pattern and are to be confirmed in live acceptance. TestExecutionRecord,
    TestResult, native script steps and any other type are deferred (adiado) and refused. The duplicate check
    compares the normalized title among resources of the same type; a POST is never resent after a timeout.

    Returns {"uri", "short_id", "created"} (short_id read back from the server).
    """
    return await qm_write.create_resource(project, type, title, description, if_exists)


@tool
async def update_qm_resource(uri: str, title: str | None = None, description: str | None = None) -> dict:
    """Change the title and/or description of an ETM TestCase, TestPlan, TestSuite or TestScript.

    The resource is re-read and the complete RDF/XML goes back in a PUT with If-Match; everything else
    (links, sections, dates) is preserved byte for byte. A stale ETag is a [conflito] error, never retried.

    Returns {"uri", "updated": ["title", "description"]}.
    """
    return await qm_write.update_resource(uri, title, description)


@tool
async def delete_qm_resource(uri: str) -> dict:
    """Delete an ETM resource via DELETE and confirm by re-reading it (404 or 410).

    Irreversible. If the confirmation read is denied (401/403) the call fails saying the deletion was not
    confirmed. Only ETM resources of the configured server are accepted.

    Returns {"uri", "deleted": true}.
    """
    return await qm_write.delete_resource(uri)


@tool
async def link_test_case(test_case: str, target: str, link_type: str) -> dict:
    """Link an ETM test case to a requirement or a work item, keeping every other property and link.

    Args:
        test_case: URI of the TestCase
        target: URI of the destination, on the same ELM server
        link_type: validatesRequirement (target = RM requirement) | testsChangeRequest (target = CCM work item)

    Writes oslc_qm:<link_type> with the complete PUT + If-Match and confirms by re-reading (final set ==
    expected). Linking an already linked target changes nothing. Live acceptance of the write is pending.

    Returns {"test_case", "target", "link_type", "changed"}.
    """
    return await qm_write.change_link(test_case, target, link_type, add=True)


@tool
async def unlink_test_case(test_case: str, target: str, link_type: str) -> dict:
    """Remove only the `link_type` link from a test case to `target` (the other links are kept).

    Args:
        test_case: URI of the TestCase
        target: URI of the destination to unlink
        link_type: validatesRequirement | testsChangeRequest

    Same PUT + If-Match and confirmation by re-reading as link_test_case. Unlinking a target that is not linked
    is an error. Returns {"test_case", "target", "link_type", "changed"}.
    """
    return await qm_write.change_link(test_case, target, link_type, add=False)


@read_tool
async def get_test_coverage(project: str) -> dict:
    """Traceability per test case: the requirements it validates and the work items it tests.

    Returns {"items": [{uri, title, short_id, requirements, work_items}], "truncated": bool}.
    """
    return await qm.get_test_coverage(project)


@read_tool
async def get_test_results(project: str, test_case: str | None = None) -> dict:
    """Test results with verdict, points per status and the execution record they came from.

    Args:
        project: ETM project name
        test_case: optional test case URI; keeps only the results that report on it

    Returns {"items": [{uri, title, verdict, verdict_name, points, execution_record, test_case}], "truncated": bool}.
    verdict is the URI (fragment) of the verdict resource; verdict_name is its readable last part
    (e.g. "inconclusive"). Zeroed points come as 0.
    """
    return await qm.get_test_results(project, test_case)


@read_tool
async def list_iterations(project: str) -> list[dict]:
    """List the iterations (sprints/releases) of an RTC project with title and dates.

    Only iterations of the requested project area are returned (the server also lists those of every
    other area; they are filtered out). The first call walks the whole server feed and can take a while.
    """
    project_url = await oslc._resolve_project_url("ccm", project)
    return [
        {
            "title": d.get("dcterms:title", ""),
            "identifier": d.get("dcterms:identifier", ""),
            "start_date": (d.get("rtc_cm:startDate") or "")[:10] or None,
            "end_date": (d.get("rtc_cm:endDate") or "")[:10] or None,
            "uri": item["uri"],
        }
        for item in await oslc.project_iterations(project_url)
        for d in [item["detail"]]
    ]


@read_tool
async def get_plan_items(project: str, plan: str | None = None, item_ids: list[str] | None = None) -> dict:
    """Get hierarchical view of Items de Backlog with their child Tarefas expanded.

    RTC/EWM hierarchy: Plan → Sprint → Item de Backlog (grouper) → Tarefa (actual work).
    This tool resolves the hierarchy in one call, avoiding N+1 queries.

    Two modes:
    - item_ids: expand specific IBs by ID (fastest, use when you know the IDs)
    - plan: match iteration by title substring, then find IBs planned for it

    Args:
        project: Project name (e.g., "MY PROJECT (KEY)")
        plan: Iteration title substring to match (e.g., "Entrega 5"). Optional.
        item_ids: List of IB IDs to expand directly (e.g., ["622299", "622289"]). Optional.
    """
    if not plan and not item_ids:
        return {"error": "Provide either 'plan' (iteration name) or 'item_ids' (list of IB IDs)"}

    iteration_info = None
    truncated = False

    if item_ids:
        # Direct mode: expand given IB IDs
        ib_ids_to_fetch = item_ids
    else:
        # Iteration mode: find matching iteration, then get IBs
        iterations = await list_iterations(project)
        matched = [i for i in iterations if plan.lower() in i["title"].lower()]
        if not matched:
            return {
                "error": f"No iteration matching '{plan}'",
                "available": [i["title"] for i in iterations if i["start_date"]],
            }
        iteration_info = matched[0]
        iter_uri = iteration_info["uri"]

        # Get all IBs (type=story) and filter by plannedFor
        all_items = await oslc.query_resources(
            "ccm", project, None, select="dcterms:title,dcterms:identifier,dcterms:type", limit=oslc.MAX_QUERY_LIMIT
        )
        truncated = getattr(all_items, "truncated", False)
        ib_ids_to_fetch = []
        for item in all_items:
            item_type = item.get("dcterms:type", "")
            if isinstance(item_type, dict):
                item_type = item_type.get("rdf:resource", "")
            if "story" in str(item_type).lower():
                ib_id = item.get("dcterms:identifier", "")
                if ib_id:
                    ib_ids_to_fetch.append(ib_id)

    # Fetch each IB and build hierarchy
    result_items = []
    for ib_id in ib_ids_to_fetch:
        try:
            full = await get_workitem(ib_id)
        except Exception as exc:  # noqa: BLE001 — skip unreadable items, keep building the plan
            logger.debug("get_plan_items: skipping work item %s (%s)", ib_id, exc)
            continue

        # If filtering by iteration, check plannedFor
        if iteration_info:
            planned = full.get("rtc_cm:plannedFor", {})
            planned_uri = planned.get("rdf:resource", "") if isinstance(planned, dict) else str(planned)
            if iter_uri not in planned_uri:
                continue

        # Extract children
        children_raw = full.get("rtc_cm:com.ibm.team.workitem.linktype.parentworkitem.children", [])
        children = []
        for child in children_raw:
            raw_title = child.get("dcterms:title", "")
            child_id = raw_title.split(":")[0].strip() if ":" in raw_title else ""
            child_title = raw_title.split(": ", 1)[1] if ": " in raw_title else raw_title
            children.append({"id": child_id, "title": child_title, "uri": child.get("rdf:resource", "")})

        status = full.get("oslc_cm:status", "")
        owner = full.get("dcterms:contributor", {})
        if isinstance(owner, dict):
            owner = owner.get("rdf:resource", "").split("/")[-1]

        result_items.append(
            {
                "id": ib_id,
                "type": "Item de Backlog",
                "title": full.get("dcterms:title", ""),
                "status": status,
                "owner": owner,
                "children_count": len(children),
                "children": children,
            }
        )

    result = {"items_count": len(result_items), "items": result_items, "truncated": truncated}
    if iteration_info:
        result["iteration"] = iteration_info["title"]
        result["start_date"] = iteration_info["start_date"]
        result["end_date"] = iteration_info["end_date"]
    return result


@read_tool
async def list_time(id: str) -> dict:
    """List the time sheet entries of a work item: {"id", "entries", "total_hours"}.

    Each entry is {"entry_uri", "person", "date", "hours", "time_code"}; `person` is the creator URI. Time
    comes from the server in milliseconds and is returned in hours (2 decimals; null time is 0). An item
    without a sheet or entries returns an empty list. Read only.
    """
    return await hours.list_time(id)


@read_tool
async def get_hours(
    item_ids: list[str] | None = None,
    plan: str | None = None,
    project: str | None = None,
    group_by: str = "person",
    max_entries: int = 500,
    since: str | None = None,
    until: str | None = None,
) -> dict:
    """Hours of work items and their direct children (same selection as get_plan_items), read from the time sheets.

    Args:
        item_ids: IDs of the work items (e.g. backlog items); their direct children are included
        plan: iteration title substring (needs `project`), as in get_plan_items
        project: project name; only needed with `plan`
        group_by: "person" (sum per `dcterms:creator`) or "item" (sum per work item, with `estimate_hours`)
        max_entries: ceiling of sheet entries read in all (default 500, from 1 to 5000)
        since: first day of the period, inclusive, format YYYY-MM-DD (no lower limit when omitted)
        until: last day of the period, inclusive, format YYYY-MM-DD (no upper limit when omitted)

    Cost: 2N+1 GETs for N work items (item + sheet each, plus one for the first read of the selection) and
    one GET per entry read, so up to 5000 entries. An entry listed by two items is read and counted once.
    Entries are read with at most 8 requests at a time. Returns {"group_by", "groups", "total_hours",
    "items_counted", "entries_read", "partial", "unread_entries", "items_without_entries", "errors",
    "truncated"}. `partial` is true when `max_entries` left entries unread (`unread_entries`) or when an entry
    failed to read. An entry that cannot be read goes to `errors` (`{"entry_uri", "error"}`) and is left out
    of the totals. In "item"
    mode a work item with `timeSpent` but no entries uses its `timeSpent` and is marked `without_entries`.
    With `since`/`until` only entries whose literal date (no time zone conversion) is inside the period are
    summed; entries read outside it are counted in `entries_outside_period` (always present, 0 without a
    period), entries without a readable date in `entries_without_date` (only with a period), `period` echoes
    the limits, and an item's own `timeSpent` is never used as a stand-in. `estimate_hours` is unaffected.
    Read only.
    """
    if group_by not in hours.GROUP_BY:
        raise ToolError(f"Invalid group_by '{group_by}'. Must be one of: {hours.GROUP_BY}")
    if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
        raise ToolError("max_entries must be an integer >= 1")
    if max_entries > hours.MAX_ENTRIES_CEILING:
        raise ToolError(f"max_entries must be at most {hours.MAX_ENTRIES_CEILING}")
    try:
        hours.validate_period(since, until)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if not item_ids and not plan:
        raise ToolError("Provide either 'item_ids' (work item IDs) or 'plan' (iteration name, with 'project')")
    if not item_ids and not project:
        raise ToolError("'plan' needs 'project'")
    selection = await get_plan_items(project or "", plan=plan, item_ids=item_ids)
    if "error" in selection:
        raise ToolError(selection["error"])
    ids: list[str] = []
    for ib in selection["items"]:
        ids.append(ib["id"])
        ids.extend(child["id"] for child in ib["children"])
    ids = [i for i in dict.fromkeys(ids) if i]
    result = await hours.collect_hours(ids, group_by, max_entries, since, until)
    result["truncated"] = selection["truncated"]
    return result


@read_tool
async def list_attachments(id: str) -> list[dict]:
    """List the attachments of a work item: [{"uri", "name", "identifier", "format", "creator", "created"}].

    `name` has no identifier prefix; `size` appears when the server reports it. Only metadata is read (JSON),
    never the content. Read only.
    """
    return await attachments.list_attachments(id)


@local_write_tool
async def download_attachment(id: str, attachment: str, dest: str, overwrite: bool = False) -> dict:
    """Download an attachment of a work item to a LOCAL file; it never writes to the ALM.

    Args:
        id: work item ID
        attachment: the attachment identifier, its exact name, or its URI (see list_attachments)
        dest: an existing directory (the file takes the server's name, base name only) or a file path
        overwrite: replace an existing file (default False: an existing file is refused)

    Writes a LOCAL file with content from the ALM, so it is NOT a read-only tool and `overwrite=True` can
    replace an existing file. It never writes to the ALM (only GET requests). If ELM_DOWNLOAD_DIR is set,
    `dest` must be inside that directory (symlinks and `..` resolved), otherwise the call is refused. The size
    is capped by ELM_MAX_DOWNLOAD_MB (default 50) and the whole download by ELM_DOWNLOAD_TIMEOUT seconds
    (default 300); a refused, failed or expired download leaves no file. The file mode is 0666 minus the umask.
    Returns {"path", "size"}.
    """
    return await attachments.download_attachment(id, attachment, dest, overwrite)


@tool
async def upload_attachment(id: str, path: str, name: str | None = None) -> dict:
    """Upload a LOCAL file and attach it to a work item (writes to the ALM).

    Args:
        id: work item ID
        path: the local file; it must be a regular file inside ELM_UPLOAD_DIR (symlinks and `..` resolved)
        name: attachment name (default: the base name of `path`; blank counts as not given; base name only,
            control characters removed, at most 255 bytes UTF-8)

    Refused unless ELM_UPLOAD_DIR is set (reading a local file to send it to the server is off by default).
    The size is capped by ELM_MAX_UPLOAD_MB (default 10), checked before the file is read. The content type
    comes from the extension (else application/octet-stream). The file is sent once; if the link to the work
    item then fails, the error gives the attachment URI (left without link, it is not resent). Uploading the
    same file again creates another attachment; `same_name_exists` is true when the item already had one with
    that name. Returns {"id", "name", "uri", "size", "type", "linked": true}.
    """
    return await attachments.upload_attachment(id, path, name)


@tool
async def upload_requirement_attachment(requirement_uri: str, path: str, name: str | None = None) -> dict:
    """Upload a LOCAL file and attach it to a requirement of a DOORS Next (RM) project (writes to the ALM).

    The file is stored as a wrapper-resource artifact (a requirement of its own that wraps the bytes) and linked
    to the requirement with an Embedding link. Read it back with list_requirement_attachments or get_requirement.

    Args:
        requirement_uri: OSLC URI of the requirement (from search_requirements or create_requirement)
        path: the local file; it must be a regular file inside ELM_UPLOAD_DIR (symlinks and `..` resolved)
        name: artifact title (default: the base name of `path`; blank counts as not given; base name only,
            control characters removed, at most 255 bytes UTF-8)

    Refused unless ELM_UPLOAD_DIR is set. The size is capped by ELM_MAX_UPLOAD_MB (default 10), checked before the
    file is read. The artifact gets the requirement's own type, or the shape URI in ELM_RM_ATTACHMENT_TYPE when set.
    The file is sent once; if setting the title or the link then fails, the error gives the artifact URI (left
    without link, it is not resent). Uploading the same file again creates another artifact. Returns
    {"id", "name", "uri", "size", "type", "linked": true}.
    """
    return await rm_attachments.upload_requirement_attachment(requirement_uri, path, name)


@read_tool
async def list_requirement_attachments(requirement_uri: str) -> list[dict]:
    """List the files attached to a requirement of a DOORS Next (RM) project.

    Reads the requirement's Embedding links and returns those whose target is a file (wrapper resource), in link
    order, at most the first 100 links: [{"uri", "name", "identifier", "type", "download_uri"}].

    Args:
        requirement_uri: OSLC URI of the requirement
    """
    return await rm_attachments.list_requirement_attachments(requirement_uri)


@tool
async def log_time(
    id: str,
    date: str,
    hours: float,
    time_code: str | None = None,
    comment: str | None = None,
    dry_run: bool = True,
    allow_duplicate: bool = False,
) -> dict:
    """Log hours on a Task's time sheet (Time Tracking) for the signed-in user (writes to the ALM).

    Args:
        id: numeric work item ID; the item must be of type `task` and owned by the signed-in user (the server
            only lets the owner add entries; there is no way to log for someone else)
        date: the day worked, YYYY-MM-DD
        hours: duration in hours, greater than 0 and at most 24 (e.g. 1.5)
        time_code: label or id of a time code the server offers for the project area (case-insensitive); the
            server's own list is used, nothing is hardcoded. If omitted, the only code the server offers is
            used; with several codes the call is refused and lists them
        comment: optional text stored as the comment of the entry's link
        dry_run: True (default) checks everything and returns what WOULD be written, without writing. Pass
            False to write.
        allow_duplicate: False (default) refuses an entry identical to one already on the sheet (same user, day,
            duration and code), so a repeated call does not log twice; True logs it anyway

    Checks before any write: the type, the owner, the time code, and that the sheet has no identical entry
    (same user, day, duration and code). One save request is sent, never resent; the sheet is then read again
    to confirm. It uses an internal EWM service (no IBM support, may change between versions). Process rules of
    your organization (state, estimate, default code) are NOT checked here.
    Returns {"dry_run": true, "would_write": {...}} or {"dry_run": false, "logged": true, "verified",
    "entry_uri", "id", "date", "hours", "time_code", "user", "comment", "item_total_hours"}; `verified` is false
    if the new entry was not found when the sheet was read back (check list_time).
    """
    return await hours_write.log_time(id, date, hours, time_code, comment, dry_run, allow_duplicate)


@tool
async def create_workitem(
    project: str,
    title: str,
    type: str = "task",
    description: str | None = None,
    parent_id: str | None = None,
    owner: str | None = None,
    filed_against: str | None = None,
    custom_fields: dict | None = None,
    if_exists: str = "error",
    verbose: bool = False,
) -> dict:
    """Create a work item in an RTC project via OSLC.

    Before creating, a work item of the same type, title and parent is looked up (see if_exists). The server
    compares the title EXACTLY (case and inner spaces count; only leading/trailing spaces of the request are
    dropped); the returned titles are then compared ignoring case and repeated spaces, which only matters when
    the server returned them. Required fields the call leaves out are filled from the local profile
    (defaults of the type, see `elm-mcp profile draft`); any still missing are refused, listed.
    Returns {"id", "uri", "title", "type", "state", "created"} (plus "warning" when the server answered the
    request with an error but the item was found afterwards). `id` is dcterms:identifier, `uri` rdf:about,
    `type` dcterms:type, `state` oslc_cm:status; a key the server did not give is None. With verbose=True the
    whole work item as the server returned it, plus `created: true`. An existing item (if_exists="return")
    comes from the duplicate check: `created` is false; `type` comes from the duplicate check and `state` from one tolerant extra read of the item (None if it fails).

    Args:
        project: Project name (e.g., "MY PROJECT (KEY)")
        title: Work item title (required)
        type: Any work item type of the project (default: "task"): the id or title shown by list_types, or a short alias such as task or story. An unknown type is refused listing the available ones.
        description: HTML description (optional)
        parent_id: Parent work item ID (optional)
        owner: Username of the owner, stored in dcterms:contributor (optional, e.g., "jdoe")
        filed_against: Category URI (optional). If not provided, the property is not sent and the server applies its own default. Valid values: list_fields (property filedAgainst, allowedValues).
        custom_fields: Dict of extra RDF fields to inject (e.g., {"rtc_ext:campo": "valor"}); wins over the profile
        if_exists: What to do when the same work item already exists. "error" (default) refuses naming it; "return" returns it
            with created=false and writes nothing; "create" creates anyway. If the duplicate check itself fails the creation
            is refused (except "create"), also when the check was truncated (more than 1000 candidates). A timeout
            after the request was sent never resends it: the check runs again. After a 400/409 the check also runs
            again before the single resend, and a work item that appeared meanwhile is returned instead.
        verbose: Return the whole work item (about 125 keys) instead of the short summary (default: False)
    """
    result = await _create_workitem(
        project, title, type, description, parent_id, owner, filed_against, custom_fields, if_exists
    )
    if verbose:
        return result
    summary = oslc.compact_workitem(result, "created")
    if result.get("created") is False or "warning" in result:  # from the duplicate check: it has no state
        await oslc.fill_compact(summary)
    return summary


async def _create_workitem(
    project: str,
    title: str,
    type: str,
    description: str | None,
    parent_id: str | None,
    owner: str | None,
    filed_against: str | None,
    custom_fields: dict | None,
    if_exists: str,
) -> dict:
    oslc.check_if_exists(if_exists)
    project_url = await oslc._resolve_project_url("ccm", project)
    try:
        return await _create_workitem_once(
            project, project_url, title, type, description, parent_id, owner, filed_against, custom_fields, if_exists
        )
    except oslc.WriteRejected as exc:
        if exc.status_code not in _STALE_SHAPE_STATUSES:
            raise
        seen = getattr(exc, "before", [])
    # 400/409 may mean a stale shape or value: drop the project area's discovery, rediscover and resend ONCE
    # (SPEC-cache-shape). A second refusal is reported as it came. Extension point for the local profile
    # (SPEC-perfil-template): the discovery fallback plugs into cache.get_or_fetch(fallback=...).
    cache.invalidate(oslc._project_area_id(project_url))
    project_url = await oslc._resolve_project_url("ccm", project)
    # The server may have created the item before answering 400/409: the duplicate check runs again
    # (items already seen before the first POST do not count) and the POST is resent only if nothing new shows up.
    return await _create_workitem_once(
        project,
        project_url,
        title,
        type,
        description,
        parent_id,
        owner,
        filed_against,
        custom_fields,
        if_exists,
        known=seen,
    )


async def _create_workitem_once(
    project: str,
    project_url: str,
    title: str,
    type: str,
    description: str | None,
    parent_id: str | None,
    owner: str | None,
    filed_against: str | None,
    custom_fields: dict | None,
    if_exists: str,
    known: list[dict] | None = None,
) -> dict:
    factory = oslc._resolve_ccm_type(await oslc._list_ccm_creation_factories(project_url), type)
    type_id = factory["id"]
    project_area_id = oslc._project_area_id(project_url)
    payload: dict = {
        "dcterms:title": title,
        "dcterms:type": "http://open-services.net/ns/cm#ChangeRequest",
        "rtc_cm:type": {"rdf:resource": f"{settings.elm_url}/ccm/oslc/types/{project_area_id}/{type_id}"},
    }
    if description:
        payload["dcterms:description"] = description
    if parent_id:
        payload["rtc_cm:com.ibm.team.workitem.linktype.parentworkitem.parent"] = [
            {"rdf:resource": f"{settings.elm_url}/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/{parent_id}"}
        ]
    if owner:
        payload["dcterms:contributor"] = {"rdf:resource": f"{settings.elm_url}/jts/users/{quote(owner, safe='')}"}
    if filed_against:
        payload["rtc_cm:filedAgainst"] = {"rdf:resource": filed_against}
    # Inject custom fields (project-specific customizations); they win over the local profile
    if custom_fields:
        payload.update(oslc.normalize_custom_fields(custom_fields))
    for key, value in profile.type_defaults(profile.load(project_area_id), type_id).items():
        payload.setdefault(key, value)
    # Auto-discover current iteration
    if "rtc_cm:plannedFor" not in payload:
        planned_for = await oslc._find_current_iteration(project_url)
        if planned_for:
            payload["rtc_cm:plannedFor"] = {"rdf:resource": planned_for}
    missing = await oslc.missing_required_fields(factory, payload)
    if missing:
        raise ValueError(
            f"Required fields missing for type '{type_id}': {', '.join(missing)}. Pass them in custom_fields or "
            "define defaults for the type in the local profile (elm-mcp profile draft <project>)."
        )

    async def find() -> list[dict]:
        return await oslc.find_workitem_duplicates(project, title, type_id, parent_id)

    async def create() -> dict:
        return await oslc.create_resource("ccm", project, payload, factory=factory, project_url=project_url)

    return await oslc.create_idempotent(if_exists, find, create, "work item", known=known)


@tool
async def update_workitem(
    id: str,
    title: str | None = None,
    description: str | None = None,
    owner: str | None = None,
    estimate_hours: float | None = None,
    planned_for: str | None = None,
    custom_fields: dict | None = None,
    verbose: bool = False,
) -> dict:
    """Update fields of an existing work item via a partial OSLC PUT (only the given fields are sent).

    Returns {"id", "uri", "title", "type", "state", "updated": true} read back after the PUT (a key the server
    did not give is None); with verbose=True the whole re-read work item.

    Args:
        id: Work item ID (number)
        title: New title (optional)
        description: New description (optional)
        owner: Username to assign (e.g., "jdoe")
        estimate_hours: Estimate in hours (e.g., 8 = 8h)
        planned_for: Iteration URI (e.g., from get_workitem response)
        custom_fields: Dict of extra properties to send (each key is listed in oslc.properties)
        verbose: Return the whole re-read work item instead of the short summary (default: False)
    """
    payload: dict = {}
    if title is not None:
        payload["dcterms:title"] = title
    if description is not None:
        payload["dcterms:description"] = description
    if owner is not None:
        payload["dcterms:contributor"] = {"rdf:resource": f"{settings.elm_url}/jts/users/{quote(owner, safe='')}"}
    if estimate_hours is not None:
        payload["rtc_cm:estimate"] = int(estimate_hours * 3600000)
    if planned_for is not None:
        payload["rtc_cm:plannedFor"] = {"rdf:resource": planned_for}
    if custom_fields:
        payload.update(oslc.normalize_custom_fields(custom_fields))
    if not payload:
        raise ToolError("At least one field must be provided")
    uri = f"{settings.elm_url}/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/{id}"
    item = await oslc.update_resource(uri, payload)
    return item if verbose else oslc.compact_workitem({**item, "updated": True}, "updated")


@tool
async def add_child_workitem(
    parent_id: str,
    title: str,
    project: str,
    type: str = "task",
    description: str | None = None,
    owner: str | None = None,
    if_exists: str = "error",
    filed_against: str | None = None,
    custom_fields: dict | None = None,
    verbose: bool = False,
) -> dict:
    """Create a child work item under a parent in an RTC project (same duplicate check as create_workitem).

    if_exists: "error" (default) refuses a work item of the same type, title and parent; "return" returns it
    with created=false; "create" creates anyway.
    filed_against, custom_fields: passed to create_workitem unchanged (same meaning, see there).
    verbose: as in create_workitem. Returns the same short summary {"id", "uri", "title", "type", "state", "created"}.
    """
    return await create_workitem(
        project=project,
        title=title,
        type=type,
        description=description,
        parent_id=parent_id,
        owner=owner,
        filed_against=filed_against,
        custom_fields=custom_fields,
        if_exists=if_exists,
        verbose=verbose,
    )


@tool
async def transition_workitem(id: str, action: str) -> str:
    """Transition a work item's workflow state by executing a workflow action.

    Args:
        id: Work item ID
        action: Id (or id suffix, e.g. "a27") of a workflow action of the item's workflow.
            A unique case-insensitive substring also works (e.g. "start" for an id such as
            "...action.startWorking"). Words like start/resolve/close/reopen only work where
            the workflow's action ids contain them. If it does not resolve to exactly one
            action, the error lists the available action ids.

    Returns "Work item {id}: {previous state} -> {new state} (action: {action id})".
    """
    uri = f"{settings.elm_url}/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/{id}"
    result = await oslc.transition_workitem(uri, action)
    return f"Work item {id}: {result['from']} -> {result['to']} (action: {result['action']})"


@tool
async def add_comment(id: str, text: str) -> dict:
    """Add a comment to a work item and confirm it appears in the discussion.

    Args:
        id: Work item ID (number)
        text: Comment text

    Returns the new comment {"id", "author", "created", "text", "html"}: `html` is the body as the server stores
    it (escaped, line breaks as <br/>), `text` the readable one (what was sent). If the server accepts the POST but
    the comment does not appear, the call fails WITHOUT resending it (check the item before retrying).
    """
    return await oslc.add_comment(id, text)


@read_tool
async def list_comments(id: str) -> list[dict]:
    """List the comments of a work item in thread order: [{"id", "author", "created", "text", "html"}].

    `html` is the body as the server stores it; `text` the readable one (<br> as newline, other tags removed,
    entities decoded, trimmed).
    """
    return await oslc.list_comments(id)


@tool
async def link_workitems(source: str, target: str, link_type: str) -> dict:
    """Link work item `source` to `target`, keeping the existing links of that type.

    Args:
        source: Work item ID that receives the link
        target: Work item ID linked to
        link_type: parent | blocks | depends_on | related | duplicate_of | resolves
            ("parent" replaces the current parent: a work item has one parent)

    Confirmed by re-reading the source. Returns {"source", "target", "link_type", "property", "changed"}.
    """
    return await oslc.link_workitems(source, target, link_type)


@tool
async def unlink_workitems(source: str, target: str, link_type: str) -> dict:
    """Remove only the `link_type` link from `source` to `target` (other links are kept).

    Args:
        source: Work item ID that holds the link
        target: Work item ID to unlink
        link_type: parent | blocks | depends_on | related | duplicate_of | resolves

    Confirmed by re-reading the source. Returns {"source", "target", "link_type", "property", "changed"}.
    """
    return await oslc.unlink_workitems(source, target, link_type)


@tool
async def link_artifacts(source_uri: str, target_uri: str, link_type: str) -> dict:
    """Link a work item to an artifact of another domain (requirement, test case...), keeping the other links.

    Args:
        source_uri: URI of the work item that receives the link
        target_uri: URI of the destination (RM or QM), on the same ELM server
        link_type: implementsRequirement | tracksRequirement | affectsRequirement | testedByTestCase |
            relatedTestCase | relatedTestScript | relatedTestPlan | relatedTestExecutionRecord |
            affectsPlanItem | affectedByDefect | affectsTestResult | blocksTestExecutionRecord |
            relatedChangeRequest

    Partial PUT of oslc_cm:<link_type> with If-Match, confirmed by re-reading the source. Writing is to be
    confirmed in live acceptance. Returns {"source_uri", "target_uri", "link_type", "property", "changed"}.
    """
    return await oslc.link_artifacts(source_uri, target_uri, link_type)


@tool
async def unlink_artifacts(source_uri: str, target_uri: str, link_type: str) -> dict:
    """Remove only the `link_type` link from the work item `source_uri` to `target_uri` (others are kept).

    Same link types as link_artifacts. Confirmed by re-reading the source.
    Returns {"source_uri", "target_uri", "link_type", "property", "changed"}.
    """
    return await oslc.unlink_artifacts(source_uri, target_uri, link_type)


@tool
async def set_field(id: str, field: str, value: str) -> dict:
    """Set one field of a work item via a partial PUT (If-Match).

    Args:
        id: Work item ID (number)
        field: Prefixed property (e.g. "rtc_cm:storyPoints", "dcterms:title") or the shape's
            property name (e.g. "storyPoints", see list_fields)
        value: The value. For an enumerated field: the literal title (e.g. "5 pts") or literal id;
            a value outside allowedValues is refused listing the valid ones.

    Returns {"id", "field", "value", "warnings"}; warnings say when "Unassigned" was written to a
    required attribute (the server treats it as empty).
    """
    return await oslc.set_field(id, field, value)


@read_tool
async def list_workflow(project: str, type: str, refresh: bool = False) -> dict:
    """List the workflow of a work item type: states (id, title, group) and action ids.

    Args:
        project: Project name
        type: Type id, title or short alias (as in list_types / create_workitem)
        refresh: true ignores the discovery cache (ELM_CACHE_TTL, default 300 s) and reloads it

    Returns {"type", "workflow", "states": [{"id", "title", "group"}], "actions": [...]}.
    The action ids are the values accepted by transition_workitem.
    """
    with cache.refresh_scope(refresh):
        return await oslc.list_workflow(project, type)


@tool
async def create_requirement(
    project: str,
    title: str,
    content: str,
    folder: str | None = None,
    type: str | None = None,
    if_exists: str = "error",
    content_format: str = "html",
) -> dict:
    """Create a requirement in a DOORS Next (RM) project via OSLC.

    The content is converted per content_format to XHTML (one root div, active content removed) and stored in
    jazz_rm:primaryText. If the server refuses a large body with 403, the requirement is created empty and the
    content is applied by PUT (the result then has content_applied; false means created WITHOUT the content).
    Before creating, a requirement of the same type, title and folder is looked up in the project's configuration
    (see if_exists). The server compares the title EXACTLY (case and inner spaces count; only leading/trailing
    spaces of the request are dropped). Without `folder`, a requirement in any folder counts as a duplicate
    (accepted false positive): pass `folder`, or use if_exists="return"/"create". A truncated check (more than
    1000 candidates) refuses the creation.
    Returns {"uri", "identifier", "created"}, uri and identifier read back from the server.

    Args:
        project: RM project name (e.g., "MY RM PROJECT")
        title: Requirement title (required)
        content: Requirement content, in the format given by content_format
        folder: Folder URI to link the requirement to (nav:parent), optional
        type: REQUIRED. Requirement type: the shape URI or the type title, both as shown by
            list_types("rm", project). Without it, or with an unknown title, the call is refused
            listing the valid types (the server would answer 403 CRRRS6404E).
        if_exists: What to do when the same requirement already exists. "error" (default) refuses naming its URI and
            identifier; "return" returns it with created=false and writes nothing; "create" creates anyway. If the
            duplicate check itself fails the creation is refused (except "create"). A timeout after the request was
            sent never resends it: the check runs again.
        content_format: "html" (default, sanitized to XHTML), "xhtml" (only validated, refused if not well-formed)
            or "markdown" (headings, lists, tables, code, emphasis, links, images by http/https URL; raw HTML is
            escaped).
    """
    oslc.check_if_exists(if_exists)
    return await oslc.create_requirement(
        project, title, content, folder=folder, shape=type, if_exists=if_exists, content_format=content_format
    )


@tool
async def update_requirement(
    uri: str,
    title: str | None = None,
    content: str | None = None,
    content_format: str = "html",
) -> dict:
    """Update a requirement in DOORS Next (RM) via OSLC PUT with ETag.

    Args:
        uri: OSLC URI of the requirement to update
        title: New title (optional)
        content: New content, in the format given by content_format (optional)
        content_format: "html" (default, sanitized to XHTML), "xhtml" (only validated) or "markdown"
    """
    return await oslc.update_requirement(uri, title=title, xhtml=content, content_format=content_format)


@tool
async def delete_requirement(uri: str) -> dict:
    """Delete a requirement in DOORS Next (RM) via OSLC DELETE and confirm by re-reading it.

    Irreversible. The deletion is confirmed when the re-read answers 404 or 410; if the
    requirement is still readable the call fails.

    Args:
        uri: OSLC URI of the requirement to delete

    Returns {"uri", "deleted": true}.
    """
    return await oslc.delete_requirement(uri)


@read_tool
async def list_types(domain: str, project: str, refresh: bool = False) -> list[dict]:
    """List resource types available in a project area.

    Args:
        domain: rm (DOORS Next) | ccm (RTC) | qm (ETM)
        project: Project name (as shown by list_projects)
        refresh: true ignores the discovery cache (ELM_CACHE_TTL, default 300 s) and reloads it

    Returns [{"title", "shape_uri", "resource_type"}] for rm/qm. For ccm, one item per
    creation factory of a work item type:
    [{"title", "id", "factory_title", "factory_uri", "shape_uri", "resource_type"}]
    ("id" is valid for list_fields and create_workitem, which also take the title or a short alias.)
    """
    domain = domain.lower()
    if domain not in VALID_DOMAINS:
        raise ToolError(f"Invalid domain '{domain}'. Must be one of: {VALID_DOMAINS}")
    with cache.refresh_scope(refresh):
        return await oslc.list_resource_shapes(domain, project)


@read_tool
async def list_fields(domain: str, project: str, type: str, refresh: bool = False) -> dict:
    """List required/optional fields of a type, with allowedValues when enumerated.

    Args:
        domain: rm | ccm | qm
        project: Project name
        type: Shape title (as shown by list_types); matched case-insensitively.
            For ccm: the type id or title from list_types, or a short alias (task, story...).
        refresh: true ignores the discovery cache (ELM_CACHE_TTL, default 300 s) and reloads it

    Returns {"type", "shape_uri", "required":[...], "optional":[...]}; each field has
    name, title, occurs, read_only, property_uri, range_uri and allowed_values.
    """
    domain = domain.lower()
    if domain not in VALID_DOMAINS:
        raise ToolError(f"Invalid domain '{domain}'. Must be one of: {VALID_DOMAINS}")
    with cache.refresh_scope(refresh):
        return await oslc.list_fields(domain, project, type)


@read_tool
async def inspect_workitem(id: str) -> dict:
    """Read a real work item and derive its shape/factory and filled fields.

    Args:
        id: Work item ID (number)

    Returns {"id", "type", "shape_uri", "factory_uri", "fields":{...}}.
    """
    return await oslc.inspect_workitem(id)


@read_tool
async def list_folders(project: str) -> list[dict]:
    """List RM (DOORS Next) folders for a project. Returns [{"title", "uri"}]."""
    return await oslc.list_folders(project)


@read_tool
async def list_teams(project: str, include_archived: bool = False, refresh: bool = False) -> dict:
    """List the team areas (times) of a CCM (RTC) project area.

    Args:
        project: Project area name (as shown by list_projects)
        include_archived: true also returns archived teams (default false)
        refresh: true ignores the discovery cache (ELM_CACHE_TTL, default 300 s) and reloads it

    Returns {"items": [{"name", "id", "uri", "process_uri", "archived"}], "total"}, sorted by name.
    "uri" is the rtc_cm:teamArea value, meant for create_workitem(custom_fields=...) and
    update_workitem(custom_fields=...) as {"rtc_cm:teamArea": {"rdf:resource": uri}}. Writing the team this way
    is NOT validated live yet (pending live acceptance).
    """
    return await oslc.list_teams(project, include_archived, refresh)


@read_tool
async def get_workitem_history(id: str, limit: int = 50) -> dict:
    """Who changed what and when on a work item: field changes between saved versions, newest first.

    Args:
        id: work item ID
        limit: Maximum changes returned (1 to 500, default 50)

    Returns {"id", "versions", "changes": [{"date", "author", "field", "from", "to"}], "truncated"}. `field` is one of
    summary, description, state, owner, type, priority, severity, planned_for, filed_against, due_date, tags;
    from/to are text (null when empty, long text cut at 500 characters). The first version is the creation,
    not a change. One read of the Reportable API; `truncated` true means older changes were left out.
    """
    return await history.get_workitem_history(id, limit)


@read_tool
async def get_requirement_history(uri: str, limit: int = 50) -> dict:
    """Who changed what and when on a requirement (DOORS Next), newest first.

    Args:
        uri: Requirement URI (from search_requirements); a ?revision= suffix is ignored
        limit: Maximum changes returned (1 to 500, default 50)

    Returns {"uri", "id", "title", "type", "changes": [{"date", "author", "field", "action", "from", "to",
    "rich_text"?}], "truncated"}. `action` is added/modified/removed. For rich text attributes (such as the
    main text) the server gives only revision ids: from/to are those ids and `rich_text` is true; the content
    of an old revision is not available through a documented endpoint. Module artifacts may time out on
    the server, which is reported as an error.
    """
    return await history.get_requirement_history(uri, limit)


@read_tool
async def list_reports(query: str | None = None, limit: int = 50) -> dict:
    """List Report Builder (Jazz Reporting Service) report definitions, newest first.

    Args:
        query: Optional text to find in the report title (case-insensitive)
        limit: Maximum reports returned (default 50)

    Returns {"items": [{"id", "title", "creator", "visibility", "modified"}], "total", "scanned", "truncated"}.
    The service lists only URLs, so each title costs one read: without query only the first ``limit`` definitions
    are read; with query, up to 400 are inspected. ``truncated`` true means definitions were left unread.
    """
    return await reports.list_reports(query, limit)


@read_tool
async def get_report(id: str) -> dict:
    """Describe a Report Builder report definition (does not run it).

    Args:
        id: Numeric id of the report definition (from list_reports)

    Returns {"id", "title", "description", "creator", "visibility", "modified", "visualization", "query_id",
    "columns": [{"name", "title", "type", "aggregate"?}], "parameters": [{"variable", "title"}]}.
    """
    return await reports.get_report(id)


@read_tool
async def run_report(id: str, limit: int = 100, timeout: float = 300) -> dict:
    """Run a Report Builder report and return its rows. Running is expensive on the server: use a small limit first.

    Args:
        id: Numeric id of the report definition (from list_reports)
        limit: Maximum rows (1 to 1000, default 100)
        timeout: Seconds to wait for the server (default 300)

    Returns {"columns": [names], "rows": [{column: text}], "truncated"}. The report runs with its saved defaults;
    a private report of another user is refused by the server.
    """
    return await reports.run_report(id, limit, timeout)


# ---------------------------------------------------------------------------------------------
# Process administration (SPEC-process-admin). The write tools exist only with ELM_ENABLE_ADMIN=1.
# ---------------------------------------------------------------------------------------------
@read_tool
async def list_workitem_actions(id: str) -> dict:
    """List the workflow actions valid for ONE work item in its current state, with their required fields.

    Unlike list_workflow (every action of the type), this asks the server which actions apply now.
    Args:
        id: numeric work item ID

    Returns {"id", "state": {"id", "title"}, "required_fields": [...], "actions": [{"id", "title",
    "required_fields": [...]}]}. required_fields are attribute ids as the server reports them (for an action: the
    ones required to run it). The action ids are accepted by transition_workitem. Uses an internal EWM service
    (a query, nothing is written; no IBM support, may change between versions).
    """
    return await process_admin.list_workitem_actions(id)


@admin_tool(destructive=False)
async def create_team_area(
    project: str, name: str, parent_team: str | None = None, description: str | None = None, dry_run: bool = True
) -> dict:
    """Create a team area in a CCM project area, under the project area or under parent_team (Process REST).

    Args:
        project: project area name
        name: team name; refused when empty, with '/', or used by another team of the project area
        parent_team: name or id of an active team (default: the project area itself)
        description: optional description
        dry_run: True (default) only shows what would be written

    Returns (dry_run=False) {"created", "verified", "id", "name", "uri", "process_uri", "warning"}.
    """
    return await process_admin.create_team_area(project, name, parent_team, description, dry_run)


@admin_tool(destructive=True)
async def rename_team_area(project: str, team: str, new_name: str, dry_run: bool = True) -> dict:
    """Rename a team area, keeping its summary and description (Process REST).

    Args:
        project: project area name
        team: name or id of an active team
        new_name: refused when empty, with '/', equal to the current name or used by another team

    Returns (dry_run=False) {"renamed", "verified", "id", "old_name", "name", "warning"}.
    """
    return await process_admin.rename_team_area(project, team, new_name, dry_run)


@admin_tool(destructive=False)
async def add_team_member(
    project: str, team: str, user: str, roles: list[str] | None = None, dry_run: bool = True
) -> dict:
    """Add a user to a team area with the given process roles (Process REST).

    Args:
        project: project area name
        team: name or id of an active team
        user: user id (last segment of /jts/users/<id>); must exist and not be a member yet
        roles: role ids or labels of the team's process (see the refusal message for the list); none = only the
            process's implicit role

    Returns (dry_run=False) {"added", "verified", "team", "user", "roles", "warning"}.
    """
    return await process_admin.add_team_member(project, team, user, roles, dry_run)


@admin_tool(destructive=True)
async def set_member_roles(project: str, team: str, user: str, roles: list[str], dry_run: bool = True) -> dict:
    """Make the roles of a team member exactly ``roles``: adds the missing ones, removes the others (Process REST).

    Roles the user holds in a parent area (e.g. the project area) are inherited: they stay and are reported in
    "inherited". Returns (dry_run=False) {"changed", "verified", "roles", "added", "removed", "inherited",
    "warning"}; dry_run shows "add" and "remove".
    """
    return await process_admin.set_member_roles(project, team, user, roles, dry_run)


@admin_tool(destructive=True)
async def remove_team_member(project: str, team: str, user: str, dry_run: bool = True) -> dict:
    """Remove a user from a team area (Process REST). The dry run warns when it is the signed-in user.

    Observed: if the user is added again later, roles held before may come back.
    Returns (dry_run=False) {"removed", "verified", "team", "user", "warning"}.
    """
    return await process_admin.remove_team_member(project, team, user, dry_run)


@admin_tool(destructive=False)
async def create_category(
    project: str,
    name: str,
    team: str,
    parent_category: str | None = None,
    description: str | None = None,
    dry_run: bool = True,
) -> dict:
    """Create a work item category (Filed Against) associated with a team, which is also its default team.

    Args:
        project: project area name
        name: category name, without '/'
        team: name or id of an active team
        parent_category: path ("/Root/Parent/" or without the root), id or unique name; default: the root
            category (required when the project area has more than one root)

    Uses an internal EWM service (no IBM support, may change between versions).
    Returns (dry_run=False) {"created", "verified", "category", "id", "team", "warning"}.
    """
    return await process_admin.create_category(project, name, team, parent_category, description, dry_run)


@admin_tool(destructive=True)
async def assign_team_to_category(project: str, category: str, team: str, dry_run: bool = True) -> dict:
    """Associate a team with an existing work item category.

    A category keeps ONE team per development line: the team of the same line is REPLACED (the dry run lists
    "teams_leaving"); teams of other lines stay. Uses an internal EWM service (no IBM support, may change).
    Returns (dry_run=False) {"assigned", "verified", "category", "team", "teams_leaving", "warning"}.
    """
    return await process_admin.assign_team_to_category(project, category, team, dry_run)


# ---------------------------------------------------------------------------------------------
# Planning administration (SPEC-iteracoes-liberacoes). The write tools exist only with ELM_ENABLE_ADMIN=1.
# ---------------------------------------------------------------------------------------------
@read_tool
async def list_releases(project: str, include_archived: bool = False) -> list[dict]:
    """List the releases (deliverables) of a CCM project area, the values of the work item "Found In" field.

    Args:
        project: project area name
        include_archived: also list archived releases

    Returns [{"id", "name", "description", "release_date", "archived", "sequence"}], in the order of the project
    area editor; release_date is an ISO 8601 UTC instant or null. Uses an internal EWM service (a query, nothing is
    written; no IBM support, may change between versions).
    """
    return await timeline_admin.list_releases(project, include_archived)


@admin_tool(destructive=False)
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
    """Create an iteration (sprint, release iteration) in a timeline of a CCM project area.

    Args:
        project: project area name
        name: display name, without '/'
        start_date, end_date: YYYY-MM-DD (midnight, local time of the server process) or ISO 8601 with offset
        parent: parent iteration (item id, uri from list_iterations, identifier or unique name); default: the top
            of the timeline
        timeline: timeline id or name (default: the project timeline); must match the parent's when both are given
        identifier: iteration id, unique among its siblings (default: the name)
        iteration_type: id or label of an iteration type of the process (default: none)

    Uses an internal EWM service: it saves the project area, whose visibility and process are read fresh and sent
    back unchanged. Returns (dry_run=False) {"created", "verified", "id", "identifier", "name", "start_date",
    "end_date", "archived", "parent", "timeline", "uri", "warning"}.
    """
    return await timeline_admin.create_iteration(
        project, name, start_date, end_date, parent, timeline, identifier, iteration_type, dry_run
    )


@admin_tool(destructive=True)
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
    """Change an iteration: name, dates, parent (move inside its timeline), archived, iteration type.

    Args:
        project: project area name
        iteration: item id, uri from list_iterations, identifier or unique name
        parent: new parent iteration, or the timeline id/name to move it to the top; children move with it
        archived: True archives (the iteration stays, hidden from plans), False restores
        iteration_type: id or label of an iteration type; not read back (the server does not report it)

    None keeps a value. The identifier never changes. Uses an internal EWM service (see create_iteration).
    Returns (dry_run=False) {"updated", "verified", ...same fields as create_iteration..., "warning"}.
    """
    return await timeline_admin.update_iteration(
        project, iteration, name, start_date, end_date, parent, archived, iteration_type, dry_run
    )


@admin_tool(destructive=False)
async def create_release(
    project: str, name: str, description: str | None = None, release_date: str | None = None, dry_run: bool = True
) -> dict:
    """Create a release (deliverable) in a CCM project area; names are kept unique (archived ones included).

    Args:
        project: project area name
        name: release name, without '/'
        description: optional description
        release_date: YYYY-MM-DD or ISO 8601 with offset (optional)

    Uses an internal EWM service (no IBM support, may change). Returns (dry_run=False) {"created", "verified",
    "id", "name", "description", "release_date", "archived", "sequence", "warning"}.
    """
    return await timeline_admin.create_release(project, name, description, release_date, dry_run)


@admin_tool(destructive=True)
async def update_release(
    project: str,
    release: str,
    name: str | None = None,
    description: str | None = None,
    release_date: str | None = None,
    archived: bool | None = None,
    dry_run: bool = True,
) -> dict:
    """Change a release: name, description, release date or archived (None keeps a value).

    Args:
        project: project area name
        release: release id or name (list_releases)
        archived: True archives (the release stays on the items that use it), False restores

    Uses an internal EWM service (no IBM support, may change). Returns (dry_run=False) {"updated", "verified",
    "id", "name", "description", "release_date", "archived", "sequence", "warning"}.
    """
    return await timeline_admin.update_release(project, release, name, description, release_date, archived, dry_run)


def main():
    """Entry point for the MCP server."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
