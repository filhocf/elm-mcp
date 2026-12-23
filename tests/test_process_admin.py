"""G3 tests for SPEC-process-admin: CCM process administration (opt-in) and ``list_workitem_actions``.

The fake is a small stateful CCM: the Process REST (team areas, members, role assignments, roles, users) and the
internal ``IWorkItemRestService`` (categories, team timelines, work item DTO, editable properties). A request
without a route raises, so nothing here can reach a real server. Tenant-neutral data only.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import server
from elm_mcp.auth import close_client

from . import f1_fixtures as f

BASE = f.BASE
PROJECT = f.PROJECT
PA = "_PA0000000000000000000A"
SP_URL = f"{BASE}/ccm/oslc/contexts/{PA}/workitems/services.xml"
PROC = f"{BASE}/ccm/process/project-areas/{PA}"
NS = "http://jazz.net/xmlns/prod/jazz/process/0.6/"
WI = f"{BASE}/ccm/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService"
ROOT = Path(__file__).resolve().parent.parent
ADMIN_TOOLS = {
    "create_team_area",
    "rename_team_area",
    "add_team_member",
    "set_member_roles",
    "remove_team_member",
    "create_category",
    "assign_team_to_category",
}
# The server lists the implicit "default" role too; it is never assigned or removed.
ROLES = [
    ("Team Member", "Team Member"),
    ("Scrum Master", "Scrum Master"),
    ("po", "Product Owner"),
    ("default", "default"),
]
WRITES = ("POST", "PUT", "DELETE")


def _soap(value, key="value") -> dict:
    return {"soapenv:Body": {"response": {"returnValue": {key: value}}}}


def _catalog() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><oslc:ServiceProviderCatalog '
        'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:oslc="http://open-services.net/ns/core#"><oslc:serviceProvider><oslc:ServiceProvider '
        f'rdf:about="{SP_URL}"><dcterms:title>{PROJECT}</dcterms:title></oslc:ServiceProvider>'
        "</oslc:serviceProvider></oslc:ServiceProviderCatalog>"
    )


class ProcessAlm:
    """Stateful fake. ``writes`` records every POST/PUT/DELETE that changes state."""

    def __init__(self, router):
        self.router = router
        self.writes: list[httpx.Request] = []
        self.teams = {
            "_TA": {"name": "Team Alpha", "summary": "s-a", "description": "d-a", "archived": False},
            "_TB": {"name": "Team Beta", "summary": "", "description": "", "archived": False},
            "_TOLD": {"name": "Old Team", "summary": "", "description": "", "archived": True},
        }
        self.users = {"jdoe", "asmith", "bwong"}
        self.inherited = {"jdoe": {"Scrum Master"}}  # role the user holds in the project area
        self.members = {("_TA", "asmith"): {"Team Member"}}
        self.lines = {"_TA": "_LINE1", "_TB": "_LINE1", "_TC": "_LINE2"}
        self.categories = [
            {"itemId": "_CROOT", "name": "Root", "categoryId": "/Root/", "description": "", "isArchived": False},
            {
                "itemId": "_C1",
                "name": "Billing",
                "categoryId": "/Root/Billing/",
                "description": "",
                "isArchived": False,
                "isFiltered": False,
                "isReadAccessEnabled": False,
                "associatedTeamAreas": ["_TA", "_TC"],
                "defaultTeamArea": "_TA",
            },
        ]
        self.ignore_member_post = False
        self.category_post_response = None
        self.created = 0
        router.post(f"{BASE}/jts/j_security_check").mock(
            return_value=httpx.Response(200, headers={"Set-Cookie": "JSESSIONID=sess-1; Path=/"})
        )
        router.get(f"{BASE}/ccm/rootservices").mock(return_value=httpx.Response(200, text=f.ROOTSERVICES_XML))
        router.get(f"{BASE}/ccm/oslc/workitems/catalog").mock(return_value=httpx.Response(200, text=_catalog()))
        router.get(f"{PROC}/team-areas").mock(side_effect=self._team_list)
        router.post(f"{PROC}/team-areas").mock(side_effect=self._team_create)
        router.route(url__regex=rf"^{re.escape(PROC)}/team-areas/[^/]+$").mock(side_effect=self._team)
        router.route(url__regex=rf"^{re.escape(PROC)}/team-areas/[^/]+/roles$").mock(side_effect=self._roles)
        router.route(url__regex=rf"^{re.escape(PROC)}/team-areas/[^/]+/members$").mock(side_effect=self._members)
        router.route(url__regex=rf"^{re.escape(PROC)}/team-areas/[^/]+/members/[^/]+$").mock(side_effect=self._member)
        router.route(url__regex=rf"^{re.escape(PROC)}/team-areas/[^/]+/members/[^/]+/role-assignments(/[^/]+)?$").mock(
            side_effect=self._assignments
        )
        router.get(url__regex=rf"^{re.escape(BASE)}/jts/users/[^/]+$").mock(side_effect=self._user)
        router.get(f"{WI}/workItemCategories").mock(side_effect=self._cat_list)
        router.post(f"{WI}/workItemCategories").mock(side_effect=self._cat_post)
        router.get(f"{WI}/workItemTeamAreas").mock(side_effect=self._lines)

    # ---- Process REST ----------------------------------------------------------------------------
    def _team_xml(self, tid: str, t: dict) -> str:
        return (
            f'<jp06:team-area jp06:name="{t["name"]}"><jp06:summary>{t["summary"]}</jp06:summary>'
            f"<jp06:description>{t['description']}</jp06:description><jp06:url>{PROC}/team-areas/{tid}</jp06:url>"
            f"<jp06:archived>{'true' if t['archived'] else 'false'}</jp06:archived></jp06:team-area>"
        )

    def _team_list(self, request):
        body = "".join(self._team_xml(tid, t) for tid, t in self.teams.items())
        return httpx.Response(200, text=f'<jp06:team-areas xmlns:jp06="{NS}">{body}</jp06:team-areas>')

    def _team_create(self, request):
        self.writes.append(request)
        text = request.content.decode()
        name = re.search(r'jp06:name="([^"]*)"', text).group(1)
        self.created += 1
        tid = f"_TNEW{self.created}"
        self.teams[tid] = {"name": name, "summary": "", "description": "", "archived": False}
        return httpx.Response(201, headers={"Location": f"{PROC}/team-areas/{tid}"})

    def _team(self, request):
        tid = str(request.url).rsplit("/", 1)[1]
        if tid not in self.teams:
            return httpx.Response(404)
        if request.method == "PUT":
            self.writes.append(request)
            text = request.content.decode()
            self.teams[tid]["name"] = re.search(r'jp06:name="([^"]*)"', text).group(1)
            return httpx.Response(200)
        xml = self._team_xml(tid, self.teams[tid]).replace("<jp06:team-area ", f'<jp06:team-area xmlns:jp06="{NS}" ')
        return httpx.Response(200, text=xml)

    def _roles(self, request):
        tid = str(request.url).split("/team-areas/")[1].split("/")[0]
        body = "".join(
            f"<jp06:role><jp06:url>{PROC}/team-areas/{tid}/roles/{rid.replace(' ', '%20')}</jp06:url>"
            f"<jp06:id>{rid}</jp06:id><jp06:label>{label}</jp06:label></jp06:role>"
            for rid, label in ROLES
        )
        return httpx.Response(200, text=f'<jp06:roles xmlns:jp06="{NS}">{body}</jp06:roles>')

    def _roles_of(self, tid: str, user: str) -> list[str]:
        return sorted(self.members[(tid, user)] | self.inherited.get(user, set())) + ["default"]

    def _member_xml(self, tid: str, user: str) -> str:
        ras = "".join(
            f"<jp06:role-assignment><jp06:role-url>{PROC}/roles/{r.replace(' ', '%20')}</jp06:role-url>"
            "</jp06:role-assignment>"
            for r in self._roles_of(tid, user)
        )
        return f'<jp06:member xmlns:jp06="{NS}"><jp06:role-assignments>{ras}</jp06:role-assignments></jp06:member>'

    def _members(self, request):
        assert request.method == "POST"
        self.writes.append(request)
        tid = str(request.url).split("/team-areas/")[1].split("/")[0]
        text = request.content.decode()
        if self.ignore_member_post:
            return httpx.Response(200)
        user = unquote(re.search(r"<jp06:user-url>[^<]*/jts/users/([^<]+)</jp06:user-url>", text).group(1))
        roles = {unquote(r) for r in re.findall(r"<jp06:role-url>[^<]*/roles/([^<]+)</jp06:role-url>", text)}
        self.members[(tid, user)] = roles
        return httpx.Response(201, headers={"Location": f"{PROC}/team-areas/{tid}/members/{user}"})

    def _member(self, request):
        tid = str(request.url).split("/team-areas/")[1].split("/")[0]
        user = unquote(str(request.url).rsplit("/", 1)[1])
        if (tid, user) not in self.members:
            return httpx.Response(404)
        if request.method == "DELETE":
            self.writes.append(request)
            del self.members[(tid, user)]
            return httpx.Response(200)
        return httpx.Response(200, text=self._member_xml(tid, user))

    def _assignments(self, request):
        self.writes.append(request)
        parts = str(request.url).split("/team-areas/")[1].split("/")
        tid, user = parts[0], unquote(parts[2])
        if request.method == "POST":
            text = request.content.decode()
            for r in re.findall(r"<jp06:role-url>[^<]*/roles/([^<]+)</jp06:role-url>", text):
                self.members[(tid, user)].add(unquote(r))
            return httpx.Response(201)
        assert request.method == "DELETE"
        self.members[(tid, user)].discard(unquote(parts[4]))  # inherited roles stay: they are not here
        return httpx.Response(200)

    def _user(self, request):
        assert "rdf+xml" in request.headers.get("accept", "")
        user = unquote(str(request.url).rsplit("/", 1)[1])
        return httpx.Response(200, text="<rdf:RDF/>") if user in self.users else httpx.Response(404)

    # ---- internal work item service ---------------------------------------------------------------
    def _cat_list(self, request):
        assert request.url.params.get("projectAreaItemId") == PA
        return httpx.Response(200, json=_soap(self.categories, "values"))

    def _cat_post(self, request):
        self.writes.append(request)
        assert request.headers.get("x-jazz-csrf-prevent") == "sess-1"
        if self.category_post_response is not None:
            return self.category_post_response
        form = parse_qs(request.content.decode())
        assert form["projectAreaItemId"] == [PA]
        for cat in json.loads(form["categories"][0]):
            assert cat["isModified"] is True
            if cat["itemId"] == "0":
                self.categories.append({**cat, "itemId": f"_CNEW{len(self.categories)}"})
            else:
                idx = next(i for i, c in enumerate(self.categories) if c["itemId"] == cat["itemId"])
                self.categories[idx] = {**self.categories[idx], **cat}
        return httpx.Response(200, json=_soap({"ok": True}))

    def _lines(self, request):
        values = [{"itemId": t, "timelineId": line} for t, line in self.lines.items()]
        return httpx.Response(200, json=_soap(values, "values"))

    def form(self, request) -> dict:
        return parse_qs(request.content.decode())


@pytest.fixture(autouse=True)
async def _isolated(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    monkeypatch.delenv("ELM_CACHE_TTL", raising=False)
    yield
    await close_client()


@pytest.fixture
def alm(w2_router):
    return ProcessAlm(w2_router)


def _writes(router) -> list:
    return [
        c.request for c in router.calls if c.request.method in WRITES and "j_security_check" not in str(c.request.url)
    ]


# ======================================================================
# 1. Registration (fresh interpreter: tools are registered at import time)
# ======================================================================
_LIST = (
    "import asyncio, json\n"
    "from elm_mcp.server import mcp\n"
    "tools = asyncio.run(mcp.list_tools())\n"
    "print(json.dumps({t.name: [bool(t.annotations and t.annotations.read_only_hint),"
    " bool(t.annotations and t.annotations.destructive_hint)] for t in tools}))\n"
)


def _tools(**env_values) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("ELM_READ_ONLY", "ELM_ENABLE_ADMIN")}
    env.update(env_values)
    out = subprocess.run([sys.executable, "-c", _LIST], env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_admin_tools_are_not_registered_by_default():
    tools = _tools()
    assert not ADMIN_TOOLS & set(tools)
    assert tools["list_workitem_actions"] == [True, False]


@pytest.mark.parametrize("value", ["1", "true", " YES "])
def test_enable_admin_registers_the_write_tools(value):
    tools = _tools(ELM_ENABLE_ADMIN=value)
    assert ADMIN_TOOLS <= set(tools)
    assert all(tools[name][0] is False for name in ADMIN_TOOLS)
    assert tools["remove_team_member"][1] is True
    assert tools["create_team_area"][1] is False


@pytest.mark.parametrize("value", ["0", "no", "maybe", ""])
def test_other_values_keep_admin_off(value):
    assert not ADMIN_TOOLS & set(_tools(ELM_ENABLE_ADMIN=value))


def test_read_only_mode_wins_over_enable_admin():
    tools = _tools(ELM_ENABLE_ADMIN="1", ELM_READ_ONLY="1")
    assert not ADMIN_TOOLS & set(tools)
    assert "list_workitem_actions" in tools


def test_admin_contract_snapshot_matches_the_registered_tools():
    snapshot = ROOT / "tests" / "contract" / "tools.admin.snapshot.json"
    expected = json.loads(snapshot.read_text(encoding="utf-8"))
    code = (
        "import asyncio, importlib.util, json, sys\n"
        f"spec = importlib.util.spec_from_file_location('u', {str(ROOT / 'scripts' / 'update_contract.py')!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "print(json.dumps(asyncio.run(m.build_contract())))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "ELM_READ_ONLY"}
    env["ELM_ENABLE_ADMIN"] = "1"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    actual = [t for t in json.loads(out.stdout.strip().splitlines()[-1])["tools"] if t["name"] in ADMIN_TOOLS]
    assert {"tools": [t for t in expected["tools"] if t["name"] in ADMIN_TOOLS]} == {"tools": actual}


def test_every_admin_write_defaults_to_dry_run_and_warns_in_its_description():
    import inspect

    for name in ADMIN_TOOLS:
        func = getattr(server, name)
        assert inspect.signature(func).parameters["dry_run"].default is True, name
        assert "whole team" in (func.__doc__ or "").lower() or "every member" in (func.__doc__ or ""), name


# ======================================================================
# 2. Teams
# ======================================================================
async def test_create_team_dry_run_writes_nothing(alm, w2_router):
    result = await server.create_team_area(PROJECT, "Team Gamma")
    assert result["dry_run"] is True
    assert result["would_write"]["name"] == "Team Gamma"
    assert result["would_write"]["parent"] == PROJECT
    assert "every member" in result["warning"]
    assert _writes(w2_router) == []


async def test_create_team_posts_the_process_rest_document_and_reads_back(alm, w2_router):
    result = await server.create_team_area(PROJECT, "Team <Gamma>", description="d & e", dry_run=False)
    (post,) = _writes(w2_router)
    body = post.content.decode()
    assert post.headers["content-type"].startswith("application/xml")
    assert 'jp06:name="Team &lt;Gamma&gt;"' in body
    assert "<jp06:description>d &amp; e</jp06:description>" in body
    assert f"<jp06:parent-url>{PROC}</jp06:parent-url>" in body
    assert result["dry_run"] is False
    assert result["id"] == "_TNEW1"
    assert result["verified"] is True


async def test_create_team_under_a_parent_team(alm, w2_router):
    await server.create_team_area(PROJECT, "Child", parent_team="team alpha", dry_run=False)
    (post,) = _writes(w2_router)
    assert f"<jp06:parent-url>{PROC}/team-areas/_TA</jp06:parent-url>" in post.content.decode()


@pytest.mark.parametrize("name", ["", "  ", "a/b", "TEAM BETA", "old team"])
async def test_create_team_refuses_bad_or_taken_names(alm, w2_router, name):
    with pytest.raises(ToolError):
        await server.create_team_area(PROJECT, name, dry_run=False)
    assert _writes(w2_router) == []


async def test_unknown_team_lists_the_active_ones(alm, w2_router):
    with pytest.raises(ToolError, match="Team Alpha.*Team Beta"):
        await server.rename_team_area(PROJECT, "Nope", "X", dry_run=False)
    with pytest.raises(ToolError):
        await server.rename_team_area(PROJECT, "Old Team", "X", dry_run=False)  # archived
    assert _writes(w2_router) == []


async def test_rename_keeps_summary_and_description(alm, w2_router):
    assert (await server.rename_team_area(PROJECT, "_TA", "Team A2"))["dry_run"] is True
    assert _writes(w2_router) == []
    result = await server.rename_team_area(PROJECT, "_TA", "Team A2", dry_run=False)
    (put,) = _writes(w2_router)
    body = put.content.decode()
    assert put.method == "PUT"
    assert 'jp06:name="Team A2"' in body and "<jp06:summary>s-a</jp06:summary>" in body
    assert "<jp06:description>d-a</jp06:description>" in body
    assert result["verified"] is True


@pytest.mark.parametrize("new", ["Team Alpha", "team beta", "", "x/y"])
async def test_rename_refuses_same_taken_or_bad_name(alm, w2_router, new):
    with pytest.raises(ToolError):
        await server.rename_team_area(PROJECT, "Team Alpha", new, dry_run=False)
    assert _writes(w2_router) == []


# ======================================================================
# 3. Members and roles
# ======================================================================
async def test_add_member_resolves_roles_by_label_and_posts_a_members_document(alm, w2_router):
    dry = await server.add_team_member(PROJECT, "Team Beta", "bwong", roles=["product owner"])
    assert dry["dry_run"] is True and dry["would_write"]["roles"] == ["po"]
    assert _writes(w2_router) == []
    result = await server.add_team_member(PROJECT, "Team Beta", "bwong", roles=["product owner"], dry_run=False)
    (post,) = _writes(w2_router)
    body = post.content.decode()
    assert body.count("<jp06:members") == 1 and "<jp06:member>" in body
    assert f"<jp06:user-url>{BASE}/jts/users/bwong</jp06:user-url>" in body
    assert f"{PROC}/team-areas/_TB/roles/po</jp06:role-url>" in body
    assert result["verified"] is True
    assert "po" in result["roles"]


async def test_add_member_refuses_unknown_user_existing_member_and_unknown_role(alm, w2_router):
    with pytest.raises(ToolError, match="not found"):
        await server.add_team_member(PROJECT, "Team Beta", "ghost", dry_run=False)
    with pytest.raises(ToolError, match="set_member_roles"):
        await server.add_team_member(PROJECT, "Team Alpha", "asmith", dry_run=False)
    with pytest.raises(ToolError, match="Product Owner"):
        await server.add_team_member(PROJECT, "Team Beta", "bwong", roles=["Boss"], dry_run=False)
    assert _writes(w2_router) == []


async def test_add_member_not_verified_when_the_server_ignores_the_post(alm, w2_router):
    alm.ignore_member_post = True
    result = await server.add_team_member(PROJECT, "Team Beta", "bwong", dry_run=False)
    assert result["verified"] is False


async def test_set_member_roles_adds_and_removes_and_reports_inherited(alm, w2_router):
    alm.members[("_TA", "jdoe")] = {"Team Member"}
    dry = await server.set_member_roles(PROJECT, "Team Alpha", "jdoe", ["po"])
    assert dry["would_write"]["add"] == ["po"]
    assert dry["would_write"]["remove"] == ["Scrum Master", "Team Member"]
    assert _writes(w2_router) == []
    result = await server.set_member_roles(PROJECT, "Team Alpha", "jdoe", ["po"], dry_run=False)
    methods = sorted((r.method, unquote(str(r.url).rsplit("/", 1)[1])) for r in _writes(w2_router))
    assert methods == [("DELETE", "Scrum Master"), ("DELETE", "Team Member"), ("POST", "role-assignments")]
    assert result["inherited"] == ["Scrum Master"]
    assert "po" in result["roles"] and "Team Member" not in result["roles"]
    assert result["verified"] is True


async def test_set_member_roles_refuses_a_non_member(alm, w2_router):
    with pytest.raises(ToolError, match="add_team_member"):
        await server.set_member_roles(PROJECT, "Team Beta", "bwong", ["po"], dry_run=False)
    assert _writes(w2_router) == []


async def test_remove_member_warns_about_self_and_deletes(alm, w2_router):
    alm.members[("_TB", "jdoe")] = set()
    dry = await server.remove_team_member(PROJECT, "Team Beta", "jdoe")
    assert "signed-in user" in " ".join(dry["would_write"]["notes"])
    assert _writes(w2_router) == []
    result = await server.remove_team_member(PROJECT, "Team Beta", "jdoe", dry_run=False)
    (delete,) = _writes(w2_router)
    assert delete.method == "DELETE" and str(delete.url).endswith("/team-areas/_TB/members/jdoe")
    assert result["verified"] is True
    with pytest.raises(ToolError, match="not a member"):
        await server.remove_team_member(PROJECT, "Team Beta", "jdoe", dry_run=False)


async def test_server_refusal_becomes_a_tool_error(alm, w2_router):
    w2_router.post(f"{PROC}/team-areas").mock(return_value=httpx.Response(400, text="Parent URL was empty."))
    with pytest.raises(ToolError, match="Parent URL was empty"):
        await server.create_team_area(PROJECT, "Team Gamma", dry_run=False)


# ======================================================================
# 4. Categories (internal service)
# ======================================================================
async def test_create_category_under_the_discovered_root(alm, w2_router):
    dry = await server.create_category(PROJECT, "Payments", "Team Beta")
    assert dry["would_write"]["category"] == "/Root/Payments/"
    assert _writes(w2_router) == []
    result = await server.create_category(PROJECT, "Payments", "Team Beta", dry_run=False)
    (post,) = _writes(w2_router)
    (cat,) = json.loads(alm.form(post)["categories"][0])
    assert cat["itemId"] == "0" and cat["categoryId"] == "/Root/Payments/"
    assert cat["associatedTeamAreas"] == ["_TB"] and cat["defaultTeamArea"] == "_TB"
    assert result["verified"] is True


async def test_create_category_under_a_parent_and_refusals(alm, w2_router):
    await server.create_category(PROJECT, "Invoices", "Team Beta", parent_category="Billing", dry_run=False)
    (post,) = _writes(w2_router)
    assert json.loads(alm.form(post)["categories"][0])[0]["categoryId"] == "/Root/Billing/Invoices/"
    for bad in ("", "a/b", "Billing"):
        with pytest.raises(ToolError):
            await server.create_category(PROJECT, bad, "Team Beta", dry_run=False)
    assert len(_writes(w2_router)) == 1


async def test_create_category_with_two_roots_needs_a_parent(alm, w2_router):
    alm.categories.append({"itemId": "_CR2", "name": "Other", "categoryId": "/Other/", "isArchived": False})
    with pytest.raises(ToolError, match="parent_category"):
        await server.create_category(PROJECT, "Payments", "Team Beta", dry_run=False)
    assert _writes(w2_router) == []


async def test_assign_team_replaces_the_team_of_the_same_line(alm, w2_router):
    dry = await server.assign_team_to_category(PROJECT, "/Root/Billing/", "Team Beta")
    assert dry["would_write"]["teams_leaving"] == ["Team Alpha"]
    assert _writes(w2_router) == []
    result = await server.assign_team_to_category(PROJECT, "Billing", "Team Beta", dry_run=False)
    (post,) = _writes(w2_router)
    (cat,) = json.loads(alm.form(post)["categories"][0])
    assert cat["itemId"] == "_C1"
    assert sorted(cat["associatedTeamAreas"]) == ["_TB", "_TC"]
    assert cat["defaultTeamArea"] == "_TB"
    assert result["verified"] is True


async def test_assign_refuses_a_team_already_associated(alm, w2_router):
    with pytest.raises(ToolError, match="already"):
        await server.assign_team_to_category(PROJECT, "Billing", "Team Alpha", dry_run=False)
    assert _writes(w2_router) == []


async def test_category_save_failure_inside_http_200_is_an_error(alm, w2_router):
    fault = {"soapenv:Body": {"soapenv:Fault": {"faultstring": "CRJAZ0000E nope"}}}
    alm.category_post_response = httpx.Response(200, json=fault)
    with pytest.raises(ToolError, match="CRJAZ0000E"):
        await server.create_category(PROJECT, "Payments", "Team Beta", dry_run=False)


# ======================================================================
# 5. list_workitem_actions (read only)
# ======================================================================
STATE = f"{BASE}/ccm/oslc/workflows/{PA}/states/wf.story/wf.story.s1"


def _mock_item(router, *, actions=True):
    item_url = f"{BASE}/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/42"
    router.post(f"{BASE}/jts/j_security_check").mock(
        return_value=httpx.Response(200, headers={"Set-Cookie": "JSESSIONID=sess-1; Path=/"})
    )
    router.get(item_url).mock(
        return_value=httpx.Response(200, json={"dcterms:identifier": "42", "rtc_cm:state": {"rdf:resource": STATE}})
    )
    router.get(STATE).mock(return_value=httpx.Response(200, json={"dcterms:title": "New"}))
    router.get(f"{WI}/workItemDTO2").mock(return_value=httpx.Response(200, json=_soap({"itemId": "_WI42"})))
    calls = []

    def editable(request):
        calls.append(request)
        form = parse_qs(request.content.decode())
        assert form["itemId"] == ["_WI42"] and form["projectAreaItemId"] == [PA]
        assert request.headers.get("x-jazz-csrf-prevent") == "sess-1"
        action = form.get("workflowActionId", [None])[0]
        required = {None: ["summary"], "wf.a1": ["summary", "owner"], "wf.a2": ["summary", "resolution"]}[action]
        items = [{"id": "wf.a1", "label": "Start"}, {"id": "wf.a2", "label": "Resolve"}]
        value = {"requiredProperties": required, "allValues": [{"attributeName": "actionValues", "uiItems": items}]}
        if not actions:
            value["allValues"] = []
        return httpx.Response(200, json=_soap(value))

    router.post(f"{WI}/getWorkItemEditableProperties").mock(side_effect=editable)
    return calls


async def test_list_workitem_actions_returns_valid_actions_with_required_fields(w2_router):
    calls = _mock_item(w2_router)
    result = await server.list_workitem_actions("42")
    assert result == {
        "id": "42",
        "state": {"id": "wf.story.s1", "title": "New"},
        "required_fields": ["summary"],
        "actions": [
            {"id": "wf.a1", "title": "Start", "required_fields": ["summary", "owner"]},
            {"id": "wf.a2", "title": "Resolve", "required_fields": ["summary", "resolution"]},
        ],
    }
    assert len(calls) == 3


async def test_list_workitem_actions_without_the_action_set_is_an_error(w2_router):
    _mock_item(w2_router, actions=False)
    with pytest.raises(ToolError, match="valid actions"):
        await server.list_workitem_actions("42")


async def test_list_workitem_actions_refuses_a_non_numeric_id(w2_router):
    with pytest.raises(ToolError):
        await server.list_workitem_actions("4/2")
