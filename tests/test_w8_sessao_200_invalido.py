"""G3 (RED) tests for issue #98: an expired session answered with 200 (empty body or login HTML).

Contract (SPEC-paginacao-sessao, section "Sessao expirada com resposta 200 vazia ou HTML"):

- A GET that expects JSON and receives 200 with an empty or non-JSON body re-authenticates once and
  repeats the read (like a 401).
- A second invalid answer raises the session gate ([sessao]), with no further retry.
- POST/PUT/DELETE are never resent nor re-authenticated because of a 200 empty/HTML answer.
- 204, or an empty 200 where JSON is not expected, does not re-authenticate.
- Paging: only the failed page is repeated.
"""

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import oslc, server
from elm_mcp.auth import close_client, get_client

from .w2_fixtures import BASE, PROJECT, FakePages, ids_of, mock_ccm, mock_login, paginate

URL = f"{BASE}/ccm/oslc/things/1"
JSON_HEADERS = {"Accept": "application/json", "OSLC-Core-Version": "2.0"}
LOGIN_HTML = "<html><body><form action='j_security_check'>login</form></body></html>"
EMPTY = httpx.Response(200, content=b"")
HTML = httpx.Response(200, headers={"content-type": "text/html"}, text=LOGIN_HTML)
HTML_NO_TYPE = httpx.Response(200, content=LOGIN_HTML.encode())
OK_JSON = {"dcterms:title": "Item"}


@pytest.fixture(autouse=True)
async def _cfg(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    yield
    await close_client()


def _thing(router, responses):
    """GET route that answers the given responses in order (fails loudly if asked for more)."""
    route = router.get(URL).mock(side_effect=responses)
    return route


@pytest.mark.parametrize("invalid", [EMPTY, HTML, HTML_NO_TYPE], ids=["empty", "html", "html-without-content-type"])
async def test_json_get_with_200_invalid_body_reauthenticates_once_and_returns_the_json(w2_router, invalid):
    auth = mock_login(w2_router)
    route = _thing(w2_router, [invalid, httpx.Response(200, json=OK_JSON)])
    client = await get_client()
    resp = await oslc.fetch(client, "GET", URL, "read", headers=JSON_HEADERS)
    assert resp.json() == OK_JSON
    assert auth.call_count == 2, "initial login + exactly one re-authentication"
    assert route.call_count == 2


async def test_json_get_with_200_empty_twice_raises_the_session_gate_without_looping(w2_router):
    auth = mock_login(w2_router)
    route = _thing(w2_router, [EMPTY, EMPTY, EMPTY, EMPTY])
    client = await get_client()
    with pytest.raises(ValueError, match=r"\[sessao\]"):
        await oslc.fetch(client, "GET", URL, "read", headers=JSON_HEADERS)
    assert auth.call_count == 2, "exactly one re-login"
    assert route.call_count == 2, "two attempts in total"


async def test_tool_raises_toolerror_with_the_session_gate_when_200_stays_empty(w2_router):
    auth = mock_ccm(w2_router)
    pages = FakePages(w2_router, paginate(1, [3]), failures={1: [EMPTY]}, sticky=True)
    with pytest.raises(ToolError, match=r"\[sessao\]"):
        await server.list_workitems(PROJECT, limit=10)
    assert pages.requested_pages() == [1, 1], "two attempts in total, no loop"
    assert auth.call_count == 2


@pytest.mark.parametrize("invalid", [EMPTY, HTML], ids=["empty", "html"])
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
async def test_writes_with_200_invalid_body_are_not_resent_nor_reauthenticated(w2_router, method, invalid):
    auth = mock_login(w2_router)
    route = w2_router.route(method=method, url=URL).mock(side_effect=[invalid, invalid, invalid])
    client = await get_client()
    kwargs = {} if method == "DELETE" else {"content": b"{}"}
    await oslc._request(client, method, URL, headers=JSON_HEADERS, **kwargs)
    assert route.call_count == 1, "a write must be sent once"
    assert auth.call_count == 1, "no re-authentication for a write answered 200 empty/HTML"


async def test_204_on_a_json_get_does_not_reauthenticate(w2_router):
    auth = mock_login(w2_router)
    route = _thing(w2_router, [httpx.Response(204), httpx.Response(204)])
    client = await get_client()
    resp = await oslc.fetch(client, "GET", URL, "read", headers=JSON_HEADERS)
    assert resp.status_code == 204
    assert route.call_count == 1
    assert auth.call_count == 1


async def test_empty_200_on_a_get_that_does_not_expect_json_does_not_reauthenticate(w2_router):
    """E.g. an attachment download: no JSON Accept header, an empty file is a valid answer."""
    auth = mock_login(w2_router)
    route = _thing(w2_router, [EMPTY, EMPTY])
    client = await get_client()
    resp = await oslc.fetch(client, "GET", URL, "download", headers={"Accept": "*/*"})
    assert resp.content == b""
    assert route.call_count == 1
    assert auth.call_count == 1


async def test_html_200_on_a_get_that_does_not_expect_json_does_not_reauthenticate(w2_router):
    auth = mock_login(w2_router)
    route = _thing(w2_router, [HTML, HTML])
    client = await get_client()
    await oslc.fetch(client, "GET", URL, "download")
    assert route.call_count == 1
    assert auth.call_count == 1


async def test_page_two_answered_200_empty_repeats_only_page_two(w2_router):
    auth = mock_ccm(w2_router)
    pages = FakePages(w2_router, paginate(1, [3, 3, 3]), failures={2: [EMPTY]})
    result = await oslc.query_resources("ccm", PROJECT, None, limit=100)
    assert ids_of(result) == [str(n) for n in range(1, 10)], "no item lost or duplicated"
    assert pages.requested_pages() == [1, 2, 2, 3], "page 1 must not be fetched again"
    assert auth.call_count == 2


async def test_401_still_reauthenticates_once(w2_router):
    auth = mock_login(w2_router)
    route = _thing(w2_router, [httpx.Response(401), httpx.Response(200, json=OK_JSON)])
    client = await get_client()
    resp = await oslc.fetch(client, "GET", URL, "read", headers=JSON_HEADERS)
    assert resp.json() == OK_JSON
    assert auth.call_count == 2
    assert route.call_count == 2


def test_login_redirect_is_still_recognized_as_an_expired_session():
    """httpx follows redirects, so the redirect itself is checked at the predicate (regression guard)."""
    redirect = httpx.Response(302, headers={"location": f"{BASE}/ccm/j_security_check"})
    assert oslc._needs_reauth(redirect) is True
