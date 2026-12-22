"""Behavior of the Report Builder tools (SPEC-reportbuilder-rs): list_reports, get_report, run_report.

Recorded answers (sanitized, tenant-neutral) in tests/fixtures/rs_*. HTTP is mocked with respx.
"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import server
from elm_mcp.auth import close_client

BASE = "https://elm.example.com"
FIX = Path(__file__).parent / "fixtures"
OAUTH_URL = f"{BASE}/jts/oauth-authorize?oauth_token=t0"
TITLES = {"305": "Defects by team", "204": "Test plan status", "101": "Defects by iteration", "50": "Old report"}


def definition(rid: str) -> dict:
    data = json.loads((FIX / "rs_reportdefinition.json").read_text(encoding="utf-8"))
    data["@graph"][0].update({"identifier": rid, "title": TITLES[rid], "@id": f"{BASE}/rs/reportdefinition/{rid}"})
    return data


@pytest.fixture(autouse=True)
async def _isolated(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    yield
    await close_client()


@pytest.fixture
def rs(w2_router):
    w2_router.post(f"{BASE}/jts/j_security_check").mock(return_value=httpx.Response(200))
    w2_router.get(f"{BASE}/rs/application-about").mock(return_value=httpx.Response(200, text="<rdf:RDF/>"))
    w2_router.get(f"{BASE}/rs/reportdefinition").mock(
        return_value=httpx.Response(200, text=(FIX / "rs_reportdefinition_list.json").read_text(encoding="utf-8"))
    )
    for rid in TITLES:
        w2_router.get(f"{BASE}/rs/reportdefinition/{rid}").mock(return_value=httpx.Response(200, json=definition(rid)))
    return w2_router


async def test_list_reports_newest_first_with_limit_and_truncated(rs):
    result = await server.list_reports(limit=2)
    assert [i["id"] for i in result["items"]] == ["305", "204"]
    assert result["items"][0] == {
        "id": "305",
        "title": "Defects by team",
        "creator": "jdoe",
        "visibility": "public",
        "modified": "2024-08-08T10:35:21.874-03:00",
    }
    assert (result["total"], result["truncated"]) == (4, True)


async def test_list_reports_query_filters_by_title_and_reads_the_whole_list(rs):
    result = await server.list_reports(query="defects")
    assert [i["id"] for i in result["items"]] == ["305", "101"]
    assert (result["scanned"], result["truncated"]) == (4, False)


async def test_oauth_401_is_followed_once_and_the_call_repeated(rs):
    ok = httpx.Response(200, text=(FIX / "rs_reportdefinition_list.json").read_text(encoding="utf-8"))
    rs.get(f"{BASE}/rs/reportdefinition").mock(
        side_effect=[httpx.Response(401, headers={"x-jazz-web-oauth-url": OAUTH_URL}), ok]
    )
    oauth = rs.get(OAUTH_URL).mock(return_value=httpx.Response(200, text="ok"))
    result = await server.list_reports(limit=1)
    assert oauth.call_count == 1
    assert result["items"][0]["id"] == "305"


async def test_get_report_summarizes_columns_in_position_order(rs):
    result = await server.get_report("305")
    assert result["title"] == "Defects by team"
    assert result["visualization"] == "Table-Visualization"
    assert result["query_id"] == "319"
    assert [c["name"] for c in result["columns"]] == ["REFERENCE_ID", "TEAM_NAME", None]
    assert result["columns"][0] == {"name": "REFERENCE_ID", "title": "Id", "type": "integer"}
    assert result["columns"][2] == {"name": None, "title": "Row count", "type": "integer", "aggregate": "count"}
    assert result["parameters"] == [{"variable": "ProjectIds", "title": "Limit the scope"}]


async def test_run_report_returns_columns_rows_and_truncated(rs):
    route = rs.get(f"{BASE}/rs/query/319/dataservice").mock(
        return_value=httpx.Response(200, text=(FIX / "rs_dataservice.xml").read_text(encoding="utf-8"))
    )
    result = await server.run_report("305", limit=2)
    assert route.calls.last.request.url.params["limit"] == "3"  # one extra row detects truncation
    assert route.calls.last.request.url.params["report"] == "305"
    assert result["columns"] == ["REFERENCE_ID", "TEAM_NAME", "TAGS"]
    assert result["rows"] == [
        {"REFERENCE_ID": "1001", "TEAM_NAME": "/Team A", "TAGS": ""},
        {"REFERENCE_ID": "1002", "TEAM_NAME": "/Team B", "TAGS": "ui"},
    ]
    assert result["truncated"] is True
    assert (await server.run_report("305", limit=5))["truncated"] is False


async def test_run_report_timeout_is_a_clear_tool_error(rs):
    rs.get(f"{BASE}/rs/query/319/dataservice").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ToolError, match="heavy.*smaller limit"):
        await server.run_report("305", limit=5, timeout=1)

    async def hang(request):
        await asyncio.sleep(5)

    rs.get(f"{BASE}/rs/query/319/dataservice").mock(side_effect=hang)
    with pytest.raises(ToolError, match="heavy"):
        await server.run_report("305", limit=5, timeout=0.1)


async def test_missing_report_builder_is_signalled(w2_router):
    w2_router.post(f"{BASE}/jts/j_security_check").mock(return_value=httpx.Response(200))
    w2_router.get(f"{BASE}/rs/reportdefinition").mock(return_value=httpx.Response(404))
    w2_router.get(f"{BASE}/rs/application-about").mock(return_value=httpx.Response(404))
    with pytest.raises(ToolError, match="Report Builder.*not installed"):
        await server.list_reports()


async def test_run_report_rejects_a_non_numeric_id(rs):
    with pytest.raises(ToolError, match="Invalid report id"):
        await server.run_report("305/../x")
