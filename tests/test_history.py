"""Behavior of the history tools (SPEC-history): get_workitem_history, get_requirement_history.

Recorded shapes (sanitized, tenant-neutral) in tests/fixtures/ccm_item_history*.xml and rm_history*.xml.
HTTP is mocked with a private respx router: a request without a route raises, and only GETs are routed.
"""

from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import server
from elm_mcp.auth import close_client

BASE = "https://elm.example.com"
FIX = Path(__file__).parent / "fixtures"
RPT = f"{BASE}/ccm/rpt/repository/workitem"
PUBLISH = f"{BASE}/rm/publish/resources"
REQ = f"{BASE}/rm/resources/TX_req1"


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
async def _isolated(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    yield
    await close_client()


@pytest.fixture
def alm(w2_router):
    w2_router.post(f"{BASE}/jts/j_security_check").mock(return_value=httpx.Response(200))
    return w2_router


def _rpt(alm, text):
    return alm.get(RPT).mock(return_value=httpx.Response(200, text=text, headers={"Content-Type": "application/xml"}))


def _publish(alm, text):
    return alm.get(PUBLISH).mock(
        return_value=httpx.Response(200, text=text, headers={"Content-Type": "application/xml"})
    )


# ---- get_workitem_history -------------------------------------------------------------------------------


async def test_workitem_history_reports_id_versions_and_one_request(alm):
    route = _rpt(alm, fixture("ccm_item_history.xml"))
    result = await server.get_workitem_history("101")
    assert route.call_count == 1
    assert (result["id"], result["versions"], result["truncated"]) == ("101", 5, False)
    assert set(result["changes"][0]) == {"date", "author", "field", "from", "to"}


async def test_workitem_history_exact_rows(alm):
    _rpt(alm, fixture("ccm_item_history.xml"))
    result = await server.get_workitem_history("101")
    rows = [(c["date"][:16], c["author"], c["field"], c["from"], c["to"]) for c in result["changes"]]
    assert rows == [
        ("2026-03-03T10:00", "Ann Smith", "state", "In Progress", "Done"),
        ("2026-03-02T09:00", "Ann Smith", "owner", "John Doe", "Ann Smith"),
        ("2026-03-02T09:00", "Ann Smith", "planned_for", "Sprint 1", "Sprint 2"),
        ("2026-03-02T08:00", "John Doe", "summary", "Login screen", "Login page"),
        ("2026-03-02T08:00", "John Doe", "state", "New", "In Progress"),
        ("2026-03-02T08:00", "John Doe", "priority", "Medium", "High"),
        ("2026-03-01T08:00", "John Doe", "owner", None, "John Doe"),
        ("2026-03-01T08:00", "John Doe", "tags", None, "ui"),
    ]


async def test_workitem_history_asks_for_explicit_reference_fields(alm):
    route = _rpt(alm, fixture("ccm_item_history.xml"))
    await server.get_workitem_history("101")
    request = route.calls[0].request
    fields = parse_qs(request.url.query.decode())["fields"][0]
    assert fields.startswith("workitem/workItem[id=101]/(")
    for part in ("itemHistory/(", "state/(id|name)", "owner/(userId|name)", "target/(id|name)", "category/(id|name)"):
        assert part in fields
    assert request.headers["accept"] == "application/xml"


async def test_workitem_history_limit_keeps_newest_and_flags_truncated(alm):
    _rpt(alm, fixture("ccm_item_history.xml"))
    result = await server.get_workitem_history("101", limit=2)
    assert [c["field"] for c in result["changes"]] == ["state", "owner"]
    assert result["truncated"] is True


async def test_workitem_history_single_version_has_no_changes(alm):
    xml = fixture("ccm_item_history.xml")
    last = xml.split("<itemHistory>")[-1].split("</workItem>")[0]
    _rpt(alm, xml.split("<itemHistory>")[0] + "<itemHistory>" + last + "</workItem></workitem>")
    result = await server.get_workitem_history("101")
    assert (result["versions"], result["changes"], result["truncated"]) == (1, [], False)


async def test_workitem_history_empty_answer_means_not_found(alm):
    _rpt(alm, fixture("ccm_item_history_empty.xml"))
    with pytest.raises(ToolError, match="not found"):
        await server.get_workitem_history("999")


@pytest.mark.parametrize("bad", ["abc", "1/2", "", "12 ", "-3"])
async def test_workitem_history_rejects_a_non_numeric_id_before_any_request(alm, bad):
    route = _rpt(alm, fixture("ccm_item_history.xml"))
    with pytest.raises(ToolError, match="id"):
        await server.get_workitem_history(bad)
    assert route.call_count == 0


@pytest.mark.parametrize("bad", [0, 501, -1, True, "5"])
async def test_history_rejects_a_bad_limit_before_any_request(alm, bad):
    route = _rpt(alm, fixture("ccm_item_history.xml"))
    pub = _publish(alm, fixture("rm_history.xml"))
    with pytest.raises(ToolError, match="limit"):
        await server.get_workitem_history("101", limit=bad)
    with pytest.raises(ToolError, match="limit"):
        await server.get_requirement_history(REQ, limit=bad)
    assert route.call_count == 0 and pub.call_count == 0


async def test_workitem_history_truncates_long_text(alm):
    xml = fixture("ccm_item_history.xml").replace("Show a login form.", "x" * 600, 1)
    _rpt(alm, xml)
    result = await server.get_workitem_history("101", limit=500)
    change = next(c for c in result["changes"] if c["field"] == "description")
    assert len(change["to"]) == 501 and change["to"].endswith("…")


async def test_workitem_history_http_error_is_a_tool_error(alm):
    alm.get(RPT).mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(ToolError):
        await server.get_workitem_history("101")


# ---- get_requirement_history ----------------------------------------------------------------------------


async def test_requirement_history_flat_rows_newest_first(alm):
    route = _publish(alm, fixture("rm_history.xml"))
    result = await server.get_requirement_history(REQ)
    request = route.calls[0].request
    query = parse_qs(request.url.query.decode())
    assert query["resourceURI"] == [REQ] and query["history"] == ["true"]
    assert request.headers["accept"] == "application/xml"
    assert (result["uri"], result["id"], result["title"], result["type"], result["truncated"]) == (
        REQ,
        "7",
        "Login rule v2",
        "Rule",
        False,
    )
    rows = [(c["date"][:10], c["author"], c["field"], c["action"], c["from"], c["to"]) for c in result["changes"]]
    assert rows == [
        ("2026-03-05", "Ann Smith", "Primary Text", "modified", "_rev2", "_rev3"),
        ("2026-03-05", "Ann Smith", "Status", "modified", "Draft", "Approved"),
        ("2026-03-04", "John Doe", "Title", "modified", "Login rule", "Login rule v2"),
        ("2026-03-03", "John Doe", "OBJECT_TYPE", "added", None, "Rule"),
        ("2026-03-03", "John Doe", "FOLDER", "added", None, "Module A"),
        ("2026-03-03", "John Doe", "Primary Text", "added", None, "_rev2"),
        ("2026-03-03", "John Doe", "Title", "added", None, "Login rule"),
    ]


async def test_requirement_history_marks_rich_text_revisions(alm):
    _publish(alm, fixture("rm_history.xml"))
    result = await server.get_requirement_history(REQ)
    rich = [c["field"] for c in result["changes"] if c.get("rich_text")]
    assert rich == ["Primary Text", "Primary Text"]
    assert all("rich_text" not in c for c in result["changes"] if c["field"] in ("Status", "Title"))


async def test_requirement_history_limit_and_truncated(alm):
    _publish(alm, fixture("rm_history.xml"))
    result = await server.get_requirement_history(REQ, limit=3)
    assert len(result["changes"]) == 3 and result["truncated"] is True


async def test_requirement_history_ignores_a_revision_query_in_the_uri(alm):
    route = _publish(alm, fixture("rm_history.xml"))
    await server.get_requirement_history(f"{REQ}?revision=_rev2")
    assert parse_qs(route.calls[0].request.url.query.decode())["resourceURI"] == [REQ]


@pytest.mark.parametrize(
    "uri", ["https://evil.example.org/rm/resources/TX_1", f"{BASE}/ccm/resource/itemName/x/1", "TX_1", "", None]
)
async def test_requirement_history_rejects_foreign_or_non_rm_uri_before_any_request(alm, uri):
    route = _publish(alm, fixture("rm_history.xml"))
    with pytest.raises(ToolError):
        await server.get_requirement_history(uri)
    assert route.call_count == 0


async def test_requirement_history_not_an_artifact(alm):
    _publish(alm, fixture("rm_history_none.xml"))
    with pytest.raises(ToolError, match="not an artifact"):
        await server.get_requirement_history(f"{BASE}/rm/folders/FR_1")


async def test_requirement_history_timeout_is_a_clear_error(alm):
    alm.get(PUBLISH).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ToolError, match="did not answer in time"):
        await server.get_requirement_history(REQ)


async def test_requirement_history_server_400_is_a_tool_error(alm):
    alm.get(PUBLISH).mock(return_value=httpx.Response(400, text="<rdf:RDF/>"))
    with pytest.raises(ToolError):
        await server.get_requirement_history(f"{BASE}/rm/resources/TX_missing")


async def test_requirement_history_garbage_body_is_a_tool_error(alm):
    _publish(alm, "<html>login</html>")
    with pytest.raises(ToolError):
        await server.get_requirement_history(REQ)


# ---- surface ---------------------------------------------------------------------------------------------


async def test_the_history_tools_are_read_only_and_revision_tool_is_absent():
    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert tools["get_workitem_history"].annotations.read_only_hint is True
    assert tools["get_requirement_history"].annotations.read_only_hint is True
    assert "get_requirement_revision" not in tools
