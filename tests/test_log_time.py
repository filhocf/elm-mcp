"""G3 tests for SPEC-log-time: ``log_time`` writes ONE time sheet entry (private respx router, tenant-neutral).

The fake is a small stateful CCM server: work item JSON, the Reportable read (itemId/stateId/contextId), the
``timeCodes`` service, the sheet and its entries, and the ``workItem2`` save (the only write). A request
without a route raises, so nothing here can reach a real server.
"""

import copy
import inspect
import json
import re
from urllib.parse import parse_qs

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import server
from elm_mcp.auth import close_client

from .w5_fixtures import BASE, E, entry_uri, hours_ms, item_uri, load, sheet_uri, user

PA = "_PA1"
ITEM_UUID = "_ITEM1"
STATE_UUID = "_STATE1"
SERVICE = f"{BASE}/ccm/service/com.ibm.team.workitem.common.internal.rest.IWorkItemRestService"
SAVE = f"{SERVICE}/workItem2"
CODES_URL = f"{SERVICE}/timeCodes"
RPT = f"{BASE}/ccm/rpt/repository/workitem"
TWO_CODES = [("timecode.literal.l1", "Direct hours"), ("timecode.literal.l2", "Indirect hours")]
OK_REPORT = {
    "soapenv:Body": {"response": {"returnValue": {"value": {"severity": 0, "operationName": "Save Work Item"}}}}
}


def _codes_body(codes) -> dict:
    values = [{"timeCodeId": i, "timeCodeLabel": label} for i, label in codes]
    return {"soapenv:Body": {"response": {"returnValue": {"values": values}}}}


def _failure(message: str, severity: int = 4) -> dict:
    value = {"severity": severity, "operationName": "Save Work Item", "message": message, "infos": []}
    return {"soapenv:Body": {"response": {"returnValue": {"value": value}}}}


class LogTimeAlm:
    """The fake CCM for ``log_time``; ``posts`` records every ``workItem2`` request."""

    def __init__(self, router, *, wid="101", type_id="task", owner="jdoe", spent=None, codes=TWO_CODES, entries=()):
        self.router = router
        self.wid = wid
        self.entries = list(entries)
        self.posts: list[httpx.Request] = []
        self.save_response = httpx.Response(200, json=OK_REPORT)
        self.apply_write = True
        self.item = copy.deepcopy(load("ccm_wi.json"))
        self.item["dcterms:identifier"] = wid
        self.item["dcterms:type"] = "Task"
        self.item["rtc_cm:type"] = {"rdf:resource": f"{BASE}/ccm/oslc/types/{PA}/{type_id}"}
        self.item["dcterms:contributor"] = {"rdf:resource": user(owner)} if owner else None
        self.item["rtc_cm:timeSpent"] = spent
        self.item["rtc_cm:timeSheet"]["rdf:resource"] = sheet_uri(wid)
        self.codes = codes
        router.post(f"{BASE}/jts/j_security_check").mock(
            return_value=httpx.Response(200, headers={"Set-Cookie": "JSESSIONID=sess-123; Path=/"})
        )
        router.get(item_uri(wid)).mock(
            side_effect=lambda r: httpx.Response(200, json=self.item, headers={"ETag": "e1"})
        )
        router.get(CODES_URL).mock(side_effect=self._codes)
        router.get(RPT).mock(side_effect=self._rpt)
        router.get(sheet_uri(wid)).mock(side_effect=self._sheet)
        router.get(
            url__regex=rf"^{re.escape(BASE)}/ccm/resource/itemOid/com\.ibm\.team\.workitem\.TimeSheetEntry/"
        ).mock(side_effect=self._entry)
        router.post(SAVE).mock(side_effect=self._save)

    def _codes(self, request):
        assert request.url.params.get("projectAreaItemId") == PA
        return httpx.Response(200, json=_codes_body(self.codes))

    def _rpt(self, request):
        assert f"workItem[id={self.wid}]" in request.url.params["fields"]
        xml = (
            "<workitem><workItem>"
            f"<itemId>{ITEM_UUID}</itemId><stateId>{STATE_UUID}</stateId><contextId>{PA}</contextId>"
            "</workItem></workitem>"
        )
        return httpx.Response(200, text=xml, headers={"Content-Type": "application/xml"})

    def _sheet(self, request):
        sheet = copy.deepcopy(load("ccm_sheet.json"))
        sheet["rdf:about"] = sheet_uri(self.wid)
        refs = [{"rdf:resource": entry_uri(e.eid)} for e in self.entries]
        if refs:
            sheet["rtc_cm:entry"] = refs
        else:
            sheet.pop("rtc_cm:entry", None)
        return httpx.Response(200, json=sheet)

    def _entry(self, request):
        eid = str(request.url).rsplit("/", 1)[1]
        e = next(x for x in self.entries if x.eid == eid)
        data = copy.deepcopy(load("ccm_entry.json"))
        data["rtc_cm:startDate"] = e.date
        data["rtc_cm:timeCode"] = e.code
        data["rtc_cm:timeSpent"] = e.ms
        data["dcterms:creator"]["rdf:resource"] = user(e.who)
        return httpx.Response(200, json=data)

    def _save(self, request):
        self.posts.append(request)
        resp = self.save_response
        if resp.status_code == 200 and self.apply_write:
            link = json.loads(self.form(request)["updateLinks"][0])
            item = link["item"]
            self.entries.append(
                E(
                    f"_NEW{len(self.entries)}",
                    item["timeSpent"],
                    item["creator"]["userId"],
                    item["startDate"],
                    item["timeCode"],
                )
            )
        return resp

    @staticmethod
    def form(request) -> dict:
        return parse_qs(request.content.decode(), keep_blank_values=True)


@pytest.fixture(autouse=True)
async def _cfg(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    yield
    await close_client()


def test_signature_defaults_to_dry_run_and_is_a_write_tool():
    params = inspect.signature(server.log_time).parameters
    assert list(params) == ["id", "date", "hours", "time_code", "comment", "dry_run", "allow_duplicate"]
    assert params["dry_run"].default is True
    assert params["time_code"].default is None
    assert params["comment"].default is None
    assert params["allow_duplicate"].default is False


async def test_dry_run_shows_what_would_be_written_and_sends_no_write(w2_router):
    alm = LogTimeAlm(w2_router, spent=hours_ms(2))
    result = await server.log_time("101", "2026-03-02", 1.5, time_code="direct hours")
    assert alm.posts == []
    assert result["dry_run"] is True
    plan = result["would_write"]
    assert plan["id"] == "101"
    assert plan["date"] == "2026-03-02"
    assert plan["hours"] == 1.5
    assert plan["time_code"] == "Direct hours"
    assert plan["user"] == "jdoe"
    assert plan["item_total_hours_after"] == 3.5


async def test_default_call_is_a_dry_run(w2_router):
    alm = LogTimeAlm(w2_router)
    result = await server.log_time("101", "2026-03-02", 1, time_code="Direct hours")
    assert result["dry_run"] is True
    assert alm.posts == []


async def test_real_write_sends_one_save_with_the_measured_body(w2_router):
    alm = LogTimeAlm(w2_router, spent=hours_ms(2))
    result = await server.log_time("101", "2026-03-02", 1.5, time_code="Indirect hours", dry_run=False)
    assert len(alm.posts) == 1
    request = alm.posts[0]
    form = alm.form(request)
    assert form["attributeIdentifiers"] == ["timeSpent"]
    assert form["attributeValues"] == [str(hours_ms(3.5))]
    assert form["itemId"] == [ITEM_UUID]
    assert form["stateId"] == [STATE_UUID]
    assert form["type"] == ["task"]
    assert form["projectAreaItemId"] == [PA]
    assert form["sanitizeHTML"] == ["true"]
    assert len(form["additionalSaveParameters"]) == 2
    assert request.headers["X-Jazz-CSRF-Prevent"] == "sess-123"
    assert request.headers["Content-Type"].startswith("application/x-www-form-urlencoded")
    link = json.loads(form["updateLinks"][0])
    assert link["cmd"] == "addLink"
    assert link["type"] == "com.ibm.team.workitem.linktype.timeSheetEntry"
    assert link["end"] == "target"
    assert "name" not in link
    assert link["item"] == {
        "startDate": "2026-03-02T12:00:00.000Z",
        "timeSpent": hours_ms(1.5),
        "workType": "Task",
        "timeCode": "Indirect hours",
        "creator": {"userId": "jdoe"},
    }
    assert result["dry_run"] is False
    assert result["logged"] is True
    assert result["verified"] is True
    assert result["entry_uri"].startswith(f"{BASE}/ccm/resource/itemOid/")


async def test_the_item_without_time_starts_from_zero(w2_router):
    alm = LogTimeAlm(w2_router, spent=None)
    await server.log_time("101", "2026-03-02", 0.25, time_code="Direct hours", dry_run=False)
    assert alm.form(alm.posts[0])["attributeValues"] == [str(hours_ms(0.25))]


async def test_comment_is_sent_as_the_link_comment(w2_router):
    alm = LogTimeAlm(w2_router)
    await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", comment="review", dry_run=False)
    link = json.loads(alm.form(alm.posts[0])["updateLinks"][0])
    assert link["comment"] == "review"


async def test_no_comment_key_without_comment(w2_router):
    alm = LogTimeAlm(w2_router)
    await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert "comment" not in json.loads(alm.form(alm.posts[0])["updateLinks"][0])


async def test_time_code_by_id_is_accepted_and_the_label_is_sent(w2_router):
    alm = LogTimeAlm(w2_router)
    await server.log_time("101", "2026-03-02", 1, time_code="TIMECODE.LITERAL.L2", dry_run=False)
    assert json.loads(alm.form(alm.posts[0])["updateLinks"][0])["item"]["timeCode"] == "Indirect hours"


async def test_unknown_time_code_lists_the_codes_the_server_offers(w2_router):
    alm = LogTimeAlm(w2_router)
    with pytest.raises(ToolError) as exc:
        await server.log_time("101", "2026-03-02", 1, time_code="Overtime", dry_run=False)
    assert "Direct hours" in str(exc.value) and "Indirect hours" in str(exc.value)
    assert alm.posts == []


async def test_omitted_time_code_uses_the_only_code_the_server_offers(w2_router):
    alm = LogTimeAlm(w2_router, codes=[("timecode.literal.l1", "Direct hours")])
    await server.log_time("101", "2026-03-02", 1, dry_run=False)
    assert json.loads(alm.form(alm.posts[0])["updateLinks"][0])["item"]["timeCode"] == "Direct hours"


async def test_omitted_time_code_with_several_codes_is_refused_without_choosing(w2_router):
    alm = LogTimeAlm(w2_router)
    with pytest.raises(ToolError) as exc:
        await server.log_time("101", "2026-03-02", 1, dry_run=False)
    assert "time_code" in str(exc.value) and "Direct hours" in str(exc.value)
    assert alm.posts == []


async def test_omitted_time_code_with_no_codes_is_refused(w2_router):
    alm = LogTimeAlm(w2_router, codes=[])
    with pytest.raises(ToolError, match="time code"):
        await server.log_time("101", "2026-03-02", 1, dry_run=False)
    assert alm.posts == []


async def test_a_type_other_than_task_does_not_accept_hours(w2_router):
    alm = LogTimeAlm(w2_router, type_id="defect")
    with pytest.raises(ToolError) as exc:
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert "defect" in str(exc.value) and "task" in str(exc.value)
    assert alm.posts == []


async def test_the_dry_run_also_refuses_a_wrong_type(w2_router):
    LogTimeAlm(w2_router, type_id="defect")
    with pytest.raises(ToolError, match="task"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours")


async def test_only_the_owner_can_log_time(w2_router):
    alm = LogTimeAlm(w2_router, owner="asmith")
    with pytest.raises(ToolError) as exc:
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert "asmith" in str(exc.value) and "jdoe" in str(exc.value)
    assert alm.posts == []


async def test_an_item_without_owner_is_refused(w2_router):
    alm = LogTimeAlm(w2_router, owner=None)
    with pytest.raises(ToolError, match="owner"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert alm.posts == []


async def test_an_identical_entry_is_refused_and_named(w2_router):
    existing = E("_OLD1", hours_ms(1), "jdoe", "2026-03-02T12:00:00.000Z", "Direct hours")
    alm = LogTimeAlm(w2_router, entries=[existing], spent=hours_ms(1))
    with pytest.raises(ToolError) as exc:
        await server.log_time("101", "2026-03-02", 1, time_code="direct hours", dry_run=False)
    assert "_OLD1" in str(exc.value)
    assert alm.posts == []


async def test_the_duplicate_check_also_applies_to_the_dry_run(w2_router):
    existing = E("_OLD1", hours_ms(1), "jdoe", "2026-03-02T12:00:00.000Z", "Direct hours")
    LogTimeAlm(w2_router, entries=[existing])
    with pytest.raises(ToolError, match="identical"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours")


async def test_allow_duplicate_logs_an_identical_entry_on_purpose(w2_router):
    existing = E("_OLD1", hours_ms(1), "jdoe", "2026-03-02T12:00:00.000Z", "Direct hours")
    alm = LogTimeAlm(w2_router, entries=[existing], spent=hours_ms(1))
    result = await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False,
                                   allow_duplicate=True)
    assert result["logged"] is True
    assert len(alm.posts) == 1


async def test_the_refusal_says_how_to_log_a_second_identical_entry(w2_router):
    existing = E("_OLD1", hours_ms(1), "jdoe", "2026-03-02T12:00:00.000Z", "Direct hours")
    LogTimeAlm(w2_router, entries=[existing])
    with pytest.raises(ToolError, match="allow_duplicate=True"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours")


@pytest.mark.parametrize(
    "other",
    [
        E("_X1", hours_ms(1), "asmith", "2026-03-02T12:00:00.000Z", "Direct hours"),  # other person
        E("_X2", hours_ms(2), "jdoe", "2026-03-02T12:00:00.000Z", "Direct hours"),  # other duration
        E("_X3", hours_ms(1), "jdoe", "2026-03-03T12:00:00.000Z", "Direct hours"),  # other day
        E("_X4", hours_ms(1), "jdoe", "2026-03-02T12:00:00.000Z", "Indirect hours"),  # other code
    ],
)
async def test_an_entry_that_differs_is_not_a_duplicate(w2_router, other):
    alm = LogTimeAlm(w2_router, entries=[other], spent=other.ms)
    result = await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert result["logged"] is True
    assert len(alm.posts) == 1


@pytest.mark.parametrize("date", ["2026-3-2", "2026-02-30", "2026-03-02T10:00:00Z", "02/03/2026", "", None, 20260302])
async def test_an_invalid_date_is_refused_before_any_request(w2_router, date):
    with pytest.raises(ToolError, match="date"):
        await server.log_time("101", date, 1, time_code="Direct hours", dry_run=False)
    assert w2_router.calls.call_count == 0


@pytest.mark.parametrize("hours", [0, -1, 24.5, float("nan"), float("inf"), True, "1", None])
async def test_invalid_hours_are_refused_before_any_request(w2_router, hours):
    with pytest.raises(ToolError, match="hours"):
        await server.log_time("101", "2026-03-02", hours, time_code="Direct hours", dry_run=False)
    assert w2_router.calls.call_count == 0


@pytest.mark.parametrize("kwargs", [{"time_code": 5}, {"comment": 5}, {"time_code": "  "}])
async def test_invalid_text_arguments_are_refused_before_any_request(w2_router, kwargs):
    with pytest.raises(ToolError):
        await server.log_time("101", "2026-03-02", 1, dry_run=False, **kwargs)
    assert w2_router.calls.call_count == 0


async def test_hours_become_whole_milliseconds(w2_router):
    alm = LogTimeAlm(w2_router)
    await server.log_time("101", "2026-03-02", 0.333, time_code="Direct hours", dry_run=False)
    assert json.loads(alm.form(alm.posts[0])["updateLinks"][0])["item"]["timeSpent"] == 1198800


async def test_a_server_failure_inside_an_http_200_is_an_error_with_the_server_message(w2_router):
    alm = LogTimeAlm(w2_router)
    alm.save_response = httpx.Response(200, json=_failure("Only the owner can add entries " + "x" * 600))
    with pytest.raises(ToolError) as exc:
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert "Only the owner can add entries" in str(exc.value)
    assert len(str(exc.value)) < 700
    assert len(alm.posts) == 1


async def test_a_warning_severity_is_not_a_failure(w2_router):
    alm = LogTimeAlm(w2_router)
    alm.save_response = httpx.Response(200, json=_failure("careful", severity=2))
    result = await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert result["logged"] is True


async def test_an_http_error_on_save_carries_the_gate_diagnosis_and_is_not_resent(w2_router):
    alm = LogTimeAlm(w2_router)
    alm.save_response = httpx.Response(500, json={"errorMessage": "boom"})
    with pytest.raises(ToolError, match="500"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert len(alm.posts) == 1


async def test_an_expired_session_on_save_is_reported_and_the_save_is_not_resent(w2_router):
    alm = LogTimeAlm(w2_router)
    alm.save_response = httpx.Response(401)
    with pytest.raises(ToolError, match="(?i)session"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert len(alm.posts) == 1


async def test_an_unreadable_save_answer_is_an_error(w2_router):
    alm = LogTimeAlm(w2_router)
    alm.save_response = httpx.Response(200, text="<html>login</html>")
    with pytest.raises(ToolError):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert len(alm.posts) == 1


async def test_when_the_new_entry_is_not_found_afterwards_the_result_says_unverified(w2_router):
    alm = LogTimeAlm(w2_router)
    alm.apply_write = False
    result = await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert result["logged"] is True
    assert result["verified"] is False
    assert result["entry_uri"] is None


async def test_without_a_session_cookie_nothing_is_written(w2_router):
    alm = LogTimeAlm(w2_router)
    w2_router.routes[0].mock(return_value=httpx.Response(200))  # login that sets no JSESSIONID
    with pytest.raises(ToolError, match="(?i)session"):
        await server.log_time("101", "2026-03-02", 1, time_code="Direct hours", dry_run=False)
    assert alm.posts == []


async def test_the_package_source_has_no_tenant_strings():
    from pathlib import Path

    source = Path(server.__file__).with_name("hours_write.py").read_text(encoding="utf-8").lower()
    for word in ("dataprev", "horas diretas", "horas indiretas", "entrada da planilha", "tarefa"):
        assert word not in source
