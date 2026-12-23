"""G3 tests for SPEC-iteracoes-liberacoes: writing iterations and releases (opt-in) and ``list_releases``.

The fake is a small stateful CCM serving the internal services the web UI uses: the project area properties,
timelines, iteration tree and iteration types of ``IProcessWebUIService`` (saved by ``.../projectArea``) and the
releases of ``IWorkItemRestService``. Like the real server (measured), a save that moves a child without
updating its old parent leaves it under both. A request without a route raises. Tenant-neutral data only.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import server
from elm_mcp.timeline_admin import _NO_TYPE as NO_TYPE
from elm_mcp.auth import close_client

from . import f1_fixtures as f

BASE = f.BASE
PROJECT = f.PROJECT
PA = "_PA0000000000000000000A"
SP_URL = f"{BASE}/ccm/oslc/contexts/{PA}/workitems/services.xml"
PROC = f"{BASE}/ccm/service/com.ibm.team.process.internal.service.web.IProcessWebUIService"
CHECKS = f"{BASE}/ccm/service/com.ibm.team.process.internal.service.web.IProcessWebUIServiceWithChecks"
WI = f"{BASE}/ccm/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService"
ROOT = Path(__file__).resolve().parent.parent
TL = "_TL1"
ADMIN_TOOLS = {"create_iteration", "update_iteration", "create_release", "update_release"}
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


class PlanningAlm:
    """Stateful fake of the planning part of the project area editor."""

    def __init__(self, router):
        self.pa = {
            "stateId": "_PAS1",
            "locale": "en_US",
            "publicVisible": False,
            "memberVisible": True,
            "specificUserVisible": False,
            "processProviderDTO": {"itemId": "_PROVIDER"},
        }
        self.timeline = {"itemId": TL, "stateId": "_TLS1", "id": "Main", "label": "<Main>", "projectTimeline": True}
        # itemId -> iteration; ``kids`` keeps the children list exactly as the server stores it
        self.its = {
            "_I1": self._it("_I1", "rel1", "Release 1", TL, None, None),
            "_I2": self._it("_I2", "s1", "Sprint 1", "_I1", "2027-01-04T03:00:00.000Z", "2027-01-15T03:00:00.000Z"),
            "_I3": self._it("_I3", "rel2", "Release 2", TL, None, None),
        }
        self.kids = {TL: ["_I1", "_I3"], "_I1": ["_I2"], "_I2": [], "_I3": []}
        self.releases = [
            {
                "itemId": "_R1",
                "sequenceValue": 1,
                "isArchived": False,
                "name": "1.0",
                "description": "",
                "isFiltered": False,
            },
            {
                "itemId": "_R2",
                "sequenceValue": 2,
                "isArchived": True,
                "name": "0.9",
                "description": "old",
                "isFiltered": False,
                "creationDate": 1800000000000,
            },
        ]
        self.types = {"_I2": "_TYSPRINT"}  # itemId -> iteration type; the others have none
        self.rpt_status = 200
        self.saves: list[dict] = []
        self.save_response = None
        self.release_response = None
        self.n = 0
        router.post(f"{BASE}/jts/j_security_check").mock(
            return_value=httpx.Response(200, headers={"Set-Cookie": "JSESSIONID=sess-1; Path=/"})
        )
        router.get(f"{BASE}/ccm/rootservices").mock(return_value=httpx.Response(200, text=f.ROOTSERVICES_XML))
        router.get(f"{BASE}/ccm/oslc/workitems/catalog").mock(return_value=httpx.Response(200, text=_catalog()))
        router.get(f"{CHECKS}/projectAreaByUUIDWithLimitedMembersWithChecks").mock(side_effect=self._pa)
        router.get(f"{PROC}/projectDevelopmentLines").mock(side_effect=self._lines)
        router.get(f"{PROC}/iterations").mock(side_effect=self._iterations)
        router.get(f"{PROC}/iterationTypes").mock(
            return_value=httpx.Response(
                200, json=_soap([{"itemId": "_TYSPRINT", "id": "sprint", "label": "Sprint"}], "values")
            )
        )
        router.post(f"{PROC}/projectArea").mock(side_effect=self._save)
        router.get(f"{BASE}/ccm/rpt/repository/foundation").mock(side_effect=self._rpt)
        router.get(f"{WI}/releases").mock(side_effect=self._rel_list)
        router.post(f"{WI}/releases").mock(side_effect=self._rel_post)

    @staticmethod
    def _it(item_id, ident, label, parent, start, end):
        return {
            "itemId": item_id,
            "stateId": f"{item_id}S",
            "id": ident,
            "label": label,
            "parentItemId": parent,
            "startDate": start,
            "endDate": end,
            "archived": False,
            "hasDeliverable": True,
        }

    def _pa(self, request):
        assert request.url.params["processAreaItemId"] == PA
        return httpx.Response(200, json=_soap(self.pa))

    def _lines(self, request):
        return httpx.Response(200, json=_soap([self.timeline], "values"))

    def _tree(self, parent):
        return [
            {**self.its[i], "iterations": self._tree(i)} if self.kids[i] else dict(self.its[i])
            for i in self.kids[parent]
        ]

    def _iterations(self, request):
        assert request.url.params["uuid"] == TL
        return httpx.Response(200, json=_soap(self._tree(TL), "values"))

    def _rpt(self, request):
        """Reportable REST: the only read that returns an iteration's type (empty element when it has none)."""
        item = request.url.params["fields"].split("itemId=")[1].split("]")[0]
        if self.rpt_status != 200 or item not in self.its:
            return httpx.Response(self.rpt_status if self.rpt_status != 200 else 200, text="<foundation/>")
        tipo = f"<itemId>{self.types[item]}</itemId>" if item in self.types else ""
        xml = f"<foundation><iteration><itemId>{item}</itemId><iterationType>{tipo}</iterationType></iteration></foundation>"
        return httpx.Response(200, text=xml)

    def _save(self, request):
        assert request.headers.get("x-jazz-csrf-prevent") == "sess-1"
        form = parse_qs(request.content.decode(), keep_blank_values=True)
        self.saves.append(form)
        if self.save_response is not None:
            return self.save_response
        if form["stateId"] != [self.pa["stateId"]]:
            return httpx.Response(409, json={"errorMessage": "CRJAZ6057E stale", "errorCode": 409})
        for raw in form.get("jsonIterations", []):
            if "iterationTypeItemId" not in json.loads(raw):  # measured on the live server: 500, nothing written
                return httpx.Response(500, json={"errorClass": "java.lang.NullPointerException", "errorCode": 500})
        for raw in form.get("jsonIterations", []):
            obj = json.loads(raw)
            if obj["itemId"] == "new0":
                self.n += 1
                new_id = f"_NEW{self.n}"
                it = self._it(new_id, obj["id"], obj["name"], obj["parentItemId"], obj["startDate"], obj["endDate"])
                self.its[new_id] = it
                self.kids[new_id] = []
                self.kids[obj["parentItemId"]].append(new_id)
                continue
            it = self.its[obj["itemId"]]
            it.update(label=obj["name"], startDate=obj["startDate"], endDate=obj["endDate"], archived=obj["archived"])
            it["stateId"] += "x"
            self.kids[obj["itemId"]] = [k for k in obj["iterations"] if k in self.its]
            if it["parentItemId"] != obj["parentItemId"]:
                it["parentItemId"] = obj["parentItemId"]
                if obj["itemId"] not in self.kids[obj["parentItemId"]]:
                    self.kids[obj["parentItemId"]].append(obj["itemId"])  # old parent untouched unless sent
        self.pa["stateId"] += "x"
        return httpx.Response(200, json=_soap(PA))

    def _rel_list(self, request):
        assert request.url.params["projectAreaItemId"] == PA
        return httpx.Response(200, json=_soap([dict(r) for r in self.releases] or None, "values"))

    def _rel_post(self, request):
        assert request.headers.get("x-jazz-csrf-prevent") == "sess-1"
        if self.release_response is not None:
            return self.release_response
        form = parse_qs(request.content.decode())
        assert form["projectAreaItemId"] == [PA]
        for r in json.loads(form["releases"][0]):
            assert r["isModified"] is True
            r = {k: v for k, v in r.items() if k not in ("isModified", "configurationURI")}
            if "itemId" not in r:
                self.releases.append({**r, "itemId": f"_RNEW{len(self.releases)}"})
            else:
                idx = next(i for i, x in enumerate(self.releases) if x["itemId"] == r["itemId"])
                self.releases[idx] = {**self.releases[idx], **r}
        return httpx.Response(200, json=_soap(None))


@pytest.fixture(autouse=True)
async def _isolated(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    monkeypatch.delenv("ELM_CACHE_TTL", raising=False)
    yield
    await close_client()


@pytest.fixture
def alm(w2_router):
    return PlanningAlm(w2_router)


def _writes(router) -> list:
    return [
        c.request for c in router.calls if c.request.method in WRITES and "j_security_check" not in str(c.request.url)
    ]


def _objects(form: dict) -> list[dict]:
    return [json.loads(x) for x in form["jsonIterations"]]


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


def test_planning_writes_are_not_registered_by_default_but_list_releases_is():
    tools = _tools()
    assert not ADMIN_TOOLS & set(tools)
    assert tools["list_releases"] == [True, False]


@pytest.mark.parametrize("value", ["1", "true", " YES "])
def test_enable_admin_registers_the_planning_writes(value):
    tools = _tools(ELM_ENABLE_ADMIN=value)
    assert ADMIN_TOOLS <= set(tools)
    assert all(tools[name][0] is False for name in ADMIN_TOOLS)
    assert tools["update_iteration"][1] is True and tools["update_release"][1] is True
    assert tools["create_iteration"][1] is False and tools["create_release"][1] is False


@pytest.mark.parametrize("value", ["0", "no", ""])
def test_other_values_keep_the_planning_writes_off(value):
    assert not ADMIN_TOOLS & set(_tools(ELM_ENABLE_ADMIN=value))


def test_read_only_mode_wins_over_enable_admin():
    tools = _tools(ELM_ENABLE_ADMIN="1", ELM_READ_ONLY="1")
    assert not ADMIN_TOOLS & set(tools)
    assert "list_releases" in tools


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


def test_every_planning_write_defaults_to_dry_run_and_warns_in_its_description():
    import inspect

    for name in ADMIN_TOOLS:
        func = getattr(server, name)
        assert inspect.signature(func).parameters["dry_run"].default is True, name
        assert "whole team" in (func.__doc__ or "").lower(), name


# ======================================================================
# 2. Iterations: create
# ======================================================================
async def test_create_iteration_dry_run_writes_nothing(alm, w2_router):
    dry = await server.create_iteration(PROJECT, "Release 3", "2027-03-01T00:00:00Z", "2027-03-31T00:00:00Z")
    assert dry["dry_run"] is True
    assert dry["would_write"]["timeline"] == "Main" and dry["would_write"]["parent"] is None
    assert dry["would_write"]["start_date"] == "2027-03-01T00:00:00.000Z"
    assert _writes(w2_router) == []


async def test_create_iteration_sends_the_project_area_properties_read_fresh(alm, w2_router):
    alm.pa["publicVisible"] = True  # any value must go back as read, never a default
    result = await server.create_iteration(
        PROJECT, "Release 3", "2027-03-01T00:00:00Z", "2027-03-31T00:00:00Z", dry_run=False
    )
    (form,) = alm.saves
    assert form["itemId"] == [PA] and form["stateId"] == ["_PAS1"]
    assert form["publicVisible"] == ["true"] and form["memberVisible"] == ["true"]
    assert form["specificUserVisible"] == ["false"]
    assert form["internalProcessProviderUUID"] == ["_PROVIDER"] and form["processLocale"] == ["en_US"]
    (obj,) = _objects(form)
    assert obj["itemId"] == "new0" and obj["parentItemId"] == TL and obj["parentStateId"] == "_TLS1"
    assert obj["contextId"] == "Main~#_~#Release 3" and obj["id"] == "Release 3"
    assert result["verified"] is True and result["id"] == "_NEW1"
    assert result["uri"] == f"{BASE}/ccm/oslc/iterations/_NEW1"


async def test_create_iteration_refuses_when_a_project_area_property_is_missing(alm, w2_router):
    del alm.pa["memberVisible"]
    with pytest.raises(ToolError, match="memberVisible"):
        await server.create_iteration(PROJECT, "Release 3", dry_run=False)
    assert _writes(w2_router) == []


async def test_create_iteration_under_a_parent_with_type_and_identifier(alm, w2_router):
    result = await server.create_iteration(
        PROJECT,
        "Sprint 2",
        "2027-01-18",
        "2027-01-29",
        parent="Release 1",
        identifier="s2",
        iteration_type="Sprint",
        dry_run=False,
    )
    (obj,) = _objects(alm.saves[0])
    assert obj["parentItemId"] == "_I1" and obj["parentStateId"] == "_I1S"
    assert obj["contextId"] == "Main~#_~#rel1~#_~#s2" and obj["iterationTypeItemId"] == "_TYSPRINT"
    assert result["verified"] is True and result["parent"] == "Release 1"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "Sprint 1", "parent": "rel1"},  # sibling name taken
        {"name": "x", "parent": "rel1", "identifier": "S1"},  # sibling identifier taken
        {"name": "a/b"},
        {"name": "x", "start_date": "2027-02-01", "end_date": "2027-01-01"},
        {"name": "x", "start_date": "tomorrow"},
        {"name": "x", "parent": "nope"},
        {"name": "x", "timeline": "Other"},
        {"name": "x", "iteration_type": "Epic"},
    ],
)
async def test_create_iteration_refusals_write_nothing(alm, w2_router, kwargs):
    with pytest.raises(ToolError):
        await server.create_iteration(PROJECT, dry_run=False, **kwargs)
    assert _writes(w2_router) == []


# ======================================================================
# 3. Iterations: update
# ======================================================================
async def test_update_iteration_renames_and_moves_dates_and_reads_back(alm, w2_router):
    dry = await server.update_iteration(PROJECT, "s1", name="Sprint 1b", end_date="2027-01-22T03:00:00Z")
    assert dry["would_write"]["changes"] == {"name": "Sprint 1b", "endDate": "2027-01-22T03:00:00.000Z"}
    assert _writes(w2_router) == []
    result = await server.update_iteration(
        PROJECT, f"{BASE}/ccm/oslc/iterations/_I2", name="Sprint 1b", end_date="2027-01-22T03:00:00Z", dry_run=False
    )
    (obj,) = _objects(alm.saves[0])
    assert obj["itemId"] == "_I2" and obj["stateId"] == "_I2S" and obj["parentItemId"] == "_I1"
    assert obj["startDate"] == "2027-01-04T03:00:00.000Z"  # kept
    assert obj["iterationTypeItemId"] == "_TYSPRINT"  # not asked: sent back as it is (without it the server 500s)
    assert result["verified"] is True and result["name"] == "Sprint 1b"


async def test_update_iteration_moves_under_another_parent_with_both_parents_in_the_save(alm, w2_router):
    result = await server.update_iteration(PROJECT, "Sprint 1", parent="Release 2", dry_run=False)
    objs = {o["itemId"]: o for o in _objects(alm.saves[0])}
    assert objs["_I1"]["iterations"] == [] and objs["_I3"]["iterations"] == ["_I2"]
    assert objs["_I2"]["parentItemId"] == "_I3" and objs["_I2"]["contextId"] == "Main~#_~#rel2~#_~#s1"
    assert result["verified"] is True and result["parent"] == "Release 2"
    assert alm.kids["_I1"] == [] and alm.kids["_I3"] == ["_I2"]


async def test_update_iteration_moves_to_the_top_of_the_timeline(alm, w2_router):
    result = await server.update_iteration(PROJECT, "Sprint 1", parent="Main", dry_run=False)
    objs = {o["itemId"]: o for o in _objects(alm.saves[0])}
    assert set(objs) == {"_I1", "_I2"} and objs["_I2"]["parentItemId"] == TL
    assert result["verified"] is True and result["parent"] is None


async def test_update_iteration_archives(alm, w2_router):
    result = await server.update_iteration(PROJECT, "Release 2", archived=True, dry_run=False)
    assert _objects(alm.saves[0])[0]["archived"] is True
    assert result["verified"] is True and result["archived"] is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"iteration": "Release 1", "parent": "Sprint 1"},  # under its own child
        {"iteration": "Release 1", "parent": "Release 1"},
        {"iteration": "Sprint 1", "parent": "Release 1"},  # already there
        {"iteration": "Release 1", "parent": "Main"},  # already at the top
        {"iteration": "Sprint 1", "name": "Sprint 1"},  # nothing to change
        {"iteration": "Sprint 1", "end_date": "2027-01-01"},  # before the start
        {"iteration": "nope", "name": "x"},
    ],
)
async def test_update_iteration_refusals_write_nothing(alm, w2_router, kwargs):
    with pytest.raises(ToolError):
        await server.update_iteration(PROJECT, dry_run=False, **kwargs)
    assert _writes(w2_router) == []


async def test_stale_project_area_is_reported_and_not_resent(alm, w2_router):
    alm.save_response = httpx.Response(409, json={"errorMessage": "CRJAZ6057E stale", "errorCode": 409})
    with pytest.raises(ToolError, match="CRJAZ6057E"):
        await server.update_iteration(PROJECT, "Release 2", name="R2", dry_run=False)
    assert len(alm.saves) == 1


async def test_save_fault_inside_http_200_is_an_error(alm, w2_router):
    alm.save_response = httpx.Response(200, json={"soapenv:Body": {"soapenv:Fault": {"faultstring": "CRJAZ0000E no"}}})
    with pytest.raises(ToolError, match="CRJAZ0000E"):
        await server.create_iteration(PROJECT, "Release 3", dry_run=False)


async def test_not_verified_when_the_server_ignores_the_save(alm, w2_router):
    alm.save_response = httpx.Response(200, json=_soap(PA))
    result = await server.update_iteration(PROJECT, "Release 2", name="R2", dry_run=False)
    assert result["verified"] is False


# ======================================================================
# 4. Releases
# ======================================================================
async def test_list_releases_hides_archived_by_default(alm, w2_router):
    assert [r["name"] for r in await server.list_releases(PROJECT)] == ["1.0"]
    both = await server.list_releases(PROJECT, include_archived=True)
    assert both[1] == {
        "id": "_R2",
        "name": "0.9",
        "description": "old",
        "release_date": "2027-01-15T08:00:00Z",
        "archived": True,
        "sequence": 2,
    }
    assert _writes(w2_router) == []


async def test_create_release_posts_one_release_and_reads_back(alm, w2_router):
    dry = await server.create_release(PROJECT, "2.0", "next", "2027-06-30T00:00:00Z")
    assert dry["would_write"]["release_date"] == "2027-06-30T00:00:00Z"
    assert _writes(w2_router) == []
    result = await server.create_release(PROJECT, "2.0", "next", "2027-06-30T00:00:00Z", dry_run=False)
    (post,) = _writes(w2_router)
    (rel,) = json.loads(parse_qs(post.content.decode())["releases"][0])
    assert "itemId" not in rel and rel["sequenceValue"] == 3 and rel["creationDate"] == 1814313600000
    assert result["verified"] is True and result["name"] == "2.0"


@pytest.mark.parametrize("name", ["1.0", "0.9", " ", "a/b"])
async def test_create_release_refuses_taken_or_bad_names(alm, w2_router, name):
    with pytest.raises(ToolError):
        await server.create_release(PROJECT, name, dry_run=False)
    assert _writes(w2_router) == []


async def test_update_release_renames_and_archives(alm, w2_router):
    result = await server.update_release(PROJECT, "1.0", name="1.0.1", archived=True, dry_run=False)
    (post,) = _writes(w2_router)
    (rel,) = json.loads(parse_qs(post.content.decode())["releases"][0])
    assert rel["itemId"] == "_R1" and rel["name"] == "1.0.1" and rel["isArchived"] is True
    assert rel["sequenceValue"] == 1  # the rest of the release goes back as read
    assert result["verified"] is True and result["archived"] is True


@pytest.mark.parametrize(
    "kwargs", [{"release": "1.0", "name": "0.9"}, {"release": "1.0", "name": "1.0"}, {"release": "x", "name": "y"}]
)
async def test_update_release_refusals_write_nothing(alm, w2_router, kwargs):
    with pytest.raises(ToolError):
        await server.update_release(PROJECT, dry_run=False, **kwargs)
    assert _writes(w2_router) == []


async def test_release_save_failure_is_an_error(alm, w2_router):
    alm.release_response = httpx.Response(400, json={"errorMessage": "CRJAZ6053E permission", "errorCode": 400})
    with pytest.raises(ToolError, match="CRJAZ6053E"):
        await server.create_release(PROJECT, "2.0", dry_run=False)


async def test_update_iteration_sends_back_the_current_type_of_every_iteration_in_the_save(alm, w2_router):
    await server.update_iteration(PROJECT, "Sprint 1", parent="Release 2", dry_run=False)
    types = {o["itemId"]: o["iterationTypeItemId"] for o in _objects(alm.saves[0])}
    assert types == {"_I1": NO_TYPE, "_I3": NO_TYPE, "_I2": "_TYSPRINT"}  # never "<None>" over a real type


async def test_update_iteration_refuses_when_the_type_cannot_be_read(alm, w2_router):
    alm.rpt_status = 503
    with pytest.raises(ToolError, match="current type"):
        await server.update_iteration(PROJECT, "Release 2", archived=True, dry_run=True)
    assert _writes(w2_router) == []
