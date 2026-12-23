"""list_iterations and the plannedFor auto-discovery only use iterations of the requested project area.

The server ignores ``?projectArea=`` and answers with the iterations of every project area, a page
at a time (``oslc:nextPage``). Each iteration says which area owns it in ``rtc_cm:projectArea``. The
recorded shape below mixes two areas over two pages. Tenant-neutral data only.
"""

import httpx
import pytest
import respx

from elm_mcp import oslc, server
from elm_mcp.auth import close_client

from .w2_fixtures import BASE, PA, PROJECT, mock_ccm

OTHER = "_OTHER_AREA"
ITERS = f"{BASE}/ccm/oslc/iterations"


@pytest.fixture(autouse=True)
async def _cfg(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    yield
    await close_client()


def _detail(name: str, area: str, start: str | None = None, end: str | None = None) -> dict:
    d = {
        "dcterms:title": name,
        "dcterms:identifier": name.lower(),
        "rtc_cm:projectArea": {"rdf:resource": f"{BASE}/ccm/oslc/projectareas/{area}"},
    }
    if start:
        d["rtc_cm:startDate"] = start
    if end:
        d["rtc_cm:endDate"] = end
    return d


def _mock_mixed_pages(router: respx.MockRouter) -> None:
    """Page 1: other area, ours. Page 2 (via nextPage): ours, other area (current, dated)."""
    router.get(url__regex=rf"{ITERS}\?projectArea=.*").mock(
        return_value=httpx.Response(
            200,
            json={
                "oslc:results": [{"rdf:resource": f"{ITERS}/_o1"}, {"rdf:resource": f"{ITERS}/_a1"}],
                "oslc:responseInfo": {"oslc:nextPage": {"rdf:resource": f"{ITERS}?page=2"}},
            },
        )
    )
    router.get(f"{ITERS}?page=2").mock(
        return_value=httpx.Response(
            200,
            json={"oslc:results": [{"rdf:resource": f"{ITERS}/_a2"}, {"rdf:resource": f"{ITERS}/_o2"}]},
        )
    )
    details = {
        "_o1": _detail("Other 1", OTHER),
        "_a1": _detail("Backlog", PA),
        "_a2": _detail("Sprint 2", PA, "2000-01-01T00:00:00.000Z", "2999-12-31T00:00:00.000Z"),
        "_o2": _detail("Other 2", OTHER, "2000-01-01T00:00:00.000Z", "2999-12-31T00:00:00.000Z"),
    }
    for key, body in details.items():
        router.get(f"{ITERS}/{key}").mock(return_value=httpx.Response(200, json=body))


async def test_list_iterations_keeps_only_the_requested_project_area(w2_router):
    mock_ccm(w2_router)
    _mock_mixed_pages(w2_router)
    result = await server.list_iterations(PROJECT)
    assert [i["title"] for i in result] == ["Backlog", "Sprint 2"]
    assert [i["uri"] for i in result] == [f"{ITERS}/_a1", f"{ITERS}/_a2"]


async def test_list_iterations_drops_iterations_without_a_project_area(w2_router):
    mock_ccm(w2_router)
    w2_router.get(url__regex=rf"{ITERS}\?projectArea=.*").mock(
        return_value=httpx.Response(200, json={"oslc:results": [{"rdf:resource": f"{ITERS}/_x"}]})
    )
    w2_router.get(f"{ITERS}/_x").mock(return_value=httpx.Response(200, json={"dcterms:title": "Unknown owner"}))
    assert await server.list_iterations(PROJECT) == []


async def test_current_iteration_discovery_ignores_other_areas(w2_router):
    mock_ccm(w2_router)
    _mock_mixed_pages(w2_router)
    # Both Sprint 2 (ours) and Other 2 (foreign) are current; only the one of our area may be picked.
    result = await oslc._find_current_iteration(f"{BASE}/ccm/oslc/contexts/{PA}")
    assert result == f"{ITERS}/_a2"


async def test_current_iteration_is_none_when_only_other_areas_are_current(w2_router):
    mock_ccm(w2_router)
    w2_router.get(url__regex=rf"{ITERS}\?projectArea=.*").mock(
        return_value=httpx.Response(200, json={"oslc:results": [{"rdf:resource": f"{ITERS}/_o2"}]})
    )
    w2_router.get(f"{ITERS}/_o2").mock(
        return_value=httpx.Response(
            200, json=_detail("Other 2", OTHER, "2000-01-01T00:00:00.000Z", "2999-12-31T00:00:00.000Z")
        )
    )
    assert await oslc._find_current_iteration(f"{BASE}/ccm/oslc/contexts/{PA}") is None
