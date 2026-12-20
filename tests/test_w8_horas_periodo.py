"""G3 (RED) tests for the period filter of ``get_hours`` (SPEC-horas, section "Filtro por período").

Derived from the SPEC, not from the code. ``get_hours(..., since=None, until=None)``: dates ``YYYY-MM-DD``,
both inclusive, compared on the DATE PART of the entry ``startDate`` (``2025-06-18T12:00:00.000Z`` in the real
fixtures). Entries outside the period are still read (``entries_read``) and counted in
``entries_outside_period``, but never enter the totals. ``period`` = ``{"since", "until"}`` (``None`` when omitted).
"""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import server
from elm_mcp.auth import close_client

from .w5_fixtures import BASE, SEVEN, Alm, E, hours_ms


@pytest.fixture(autouse=True)
async def _cfg(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    yield
    await close_client()


def _day(day: str, time: str = "12:00:00.000Z") -> str:
    return f"{day}T{time}"


def _alm(router) -> Alm:
    """One item, 4 entries of 1 h/2 h/4 h/8 h on Nov 1, 5, 10 and 20 (jdoe, jdoe, asmith, asmith)."""
    alm = Alm(router)
    alm.add_item(
        "100",
        time_spent=hours_ms(15),
        entries=[
            E("_A", hours_ms(1), "jdoe", _day("2026-11-01")),
            E("_B", hours_ms(2), "jdoe", _day("2026-11-05")),
            E("_C", hours_ms(4), "asmith", _day("2026-11-10")),
            E("_D", hours_ms(8), "asmith", _day("2026-11-20")),
        ],
    )
    return alm


def _people(result: dict) -> dict:
    return {g["person"].rsplit("/", 1)[-1]: g["hours"] for g in result["groups"]}


async def test_since_alone_sums_only_entries_from_that_day_on(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-10")
    assert result["total_hours"] == 12.0
    assert _people(result) == {"asmith": 12.0}


async def test_until_alone_sums_only_entries_up_to_that_day(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], until="2026-11-05")
    assert result["total_hours"] == 3.0
    assert _people(result) == {"jdoe": 3.0}


async def test_since_and_until_together_sum_only_the_entries_inside_the_interval(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-02", until="2026-11-15")
    assert result["total_hours"] == 6.0
    assert _people(result) == {"jdoe": 2.0, "asmith": 4.0}


async def test_both_limits_are_inclusive_an_entry_on_since_and_one_on_until_are_counted(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-05", until="2026-11-10")
    assert result["total_hours"] == 6.0
    assert result["entries_outside_period"] == 2


async def test_entries_outside_the_period_are_read_and_reported_but_not_summed(w2_router):
    alm = _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-10", until="2026-11-10")
    assert result["total_hours"] == 4.0
    assert result["entries_read"] == 4
    assert result["entries_outside_period"] == 3
    assert sorted(alm.entry_hits) == ["_A", "_B", "_C", "_D"]


async def test_period_echoes_since_and_until(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-02", until="2026-11-15")
    assert result["period"] == {"since": "2026-11-02", "until": "2026-11-15"}


async def test_period_has_null_where_a_limit_was_omitted(w2_router):
    _alm(w2_router)
    only_since = await server.get_hours(item_ids=["100"], since="2026-11-02")
    only_until = await server.get_hours(item_ids=["100"], until="2026-11-15")
    assert only_since["period"] == {"since": "2026-11-02", "until": None}
    assert only_until["period"] == {"since": None, "until": "2026-11-15"}


async def test_without_period_the_result_is_the_current_one_and_period_is_null_null(w2_router):
    _alm(w2_router)
    plain = await server.get_hours(item_ids=["100"])
    explicit = await server.get_hours(item_ids=["100"], since=None, until=None)
    assert plain["period"] == {"since": None, "until": None}
    assert explicit == plain
    assert plain["total_hours"] == 15.0
    assert plain["entries_read"] == 4
    assert plain["partial"] is False
    assert _people(plain) == {"asmith": 12.0, "jdoe": 3.0}


async def test_group_by_person_with_period_sums_per_person_inside_the_period_only(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], group_by="person", since="2026-11-05", until="2026-11-10")
    assert _people(result) == {"asmith": 4.0, "jdoe": 2.0}


async def test_group_by_item_with_period_sums_per_item_inside_the_period_only(w2_router):
    alm = _alm(w2_router)
    alm.add_item(
        "101",
        estimate=hours_ms(10),
        entries=[E("_E", hours_ms(3), "jdoe", _day("2026-11-05")), E("_F", hours_ms(6), "jdoe", _day("2026-12-01"))],
    )
    result = await server.get_hours(item_ids=["100", "101"], group_by="item", since="2026-11-05", until="2026-11-15")
    rows = {g["id"]: g for g in result["groups"]}
    assert rows["100"]["hours"] == 6.0
    assert rows["101"]["hours"] == 3.0
    assert rows["101"]["estimate_hours"] == 10.0
    assert result["total_hours"] == 9.0
    assert result["entries_outside_period"] == 3


async def test_with_period_an_item_with_time_spent_and_no_entries_does_not_add_its_time_spent(w2_router):
    alm = Alm(w2_router)
    alm.add_item("100", time_spent=hours_ms(5), entries=[])
    result = await server.get_hours(item_ids=["100"], group_by="item", since="2026-11-01", until="2026-11-30")
    row = result["groups"][0]
    assert row["hours"] == 0.0
    assert row["without_entries"] is True
    assert result["total_hours"] == 0.0
    assert result["items_without_entries"] == ["100"]


async def test_without_period_an_item_with_time_spent_and_no_entries_still_adds_its_time_spent(w2_router):
    alm = Alm(w2_router)
    alm.add_item("100", time_spent=hours_ms(5), entries=[])
    result = await server.get_hours(item_ids=["100"], group_by="item")
    assert result["groups"][0]["hours"] == 5.0
    assert result["groups"][0]["without_entries"] is True
    assert result["total_hours"] == 5.0
    assert result["period"] == {"since": None, "until": None}


@pytest.mark.parametrize(
    ("since", "until"),
    [
        ("2026-12-02", "2026-12-01"),
        ("2026-13-01", None),
        (None, "2026-13-01"),
        ("2026-02-30", None),
        ("20/12/2026", None),
        (None, "20/12/2026"),
        ("tomorrow", None),
        (None, "tomorrow"),
        ("", None),
        (None, ""),
        (20261201, None),
        (None, 20261201),
    ],
)
async def test_invalid_or_inverted_period_is_a_tool_error_before_any_request(w2_router, since, until):
    _alm(w2_router)
    with pytest.raises(ToolError):
        await server.get_hours(item_ids=["100"], since=since, until=until)
    assert len(w2_router.calls) == 0


async def test_max_entries_and_partial_are_unchanged_with_a_period(w2_router):
    alm = Alm(w2_router)
    alm.add_item("100", time_spent=None, entries=SEVEN)  # all dated 2025-06-18
    result = await server.get_hours(item_ids=["100"], max_entries=3, since="2025-06-18", until="2025-06-18")
    assert result["entries_read"] == 3
    assert result["unread_entries"] == 4
    assert result["partial"] is True
    assert result["entries_outside_period"] == 0
    assert len(alm.entry_hits) == 3


async def test_an_entry_read_outside_the_period_still_counts_against_max_entries(w2_router):
    alm = _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], max_entries=2, since="2026-11-10")
    assert result["entries_read"] == 2
    assert result["entries_outside_period"] == 2
    assert result["total_hours"] == 0.0
    assert result["partial"] is True
    assert len(alm.entry_hits) == 2


async def test_only_the_date_part_of_the_entry_counts_late_evening_stays_on_its_own_day(w2_router):
    alm = Alm(w2_router)
    alm.add_item("100", entries=[E("_A", hours_ms(2), "jdoe", "2026-11-05T23:30:00")])
    on_day = await server.get_hours(item_ids=["100"], since="2026-11-05", until="2026-11-05")
    next_day = await server.get_hours(item_ids=["100"], since="2026-11-06")
    previous_day = await server.get_hours(item_ids=["100"], until="2026-11-04")
    assert on_day["total_hours"] == 2.0
    assert next_day["total_hours"] == 0.0
    assert previous_day["total_hours"] == 0.0
    assert next_day["entries_outside_period"] == 1


def _undated_alm(router) -> Alm:
    alm = Alm(router)
    alm.add_item(
        "100",
        entries=[
            E("_A", hours_ms(1), "jdoe", _day("2026-11-05")),
            E("_B", hours_ms(2), "jdoe", None),
            E("_C", hours_ms(4), "asmith", "garbage"),
        ],
    )
    return alm


@pytest.mark.parametrize("group_by", ["person", "item"])
async def test_with_a_period_entries_without_a_readable_date_are_counted_apart_and_not_summed(w2_router, group_by):
    _undated_alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-01", group_by=group_by)
    assert result["total_hours"] == 1.0
    assert result["entries_read"] == 3
    assert result["entries_without_date"] == 2
    assert result["entries_outside_period"] == 0


async def test_with_a_period_one_undated_entry_counts_one(w2_router):
    alm = Alm(w2_router)
    alm.add_item("100", entries=[E("_A", hours_ms(1), "jdoe", _day("2026-11-05")), E("_B", hours_ms(2), "jdoe", None)])
    result = await server.get_hours(item_ids=["100"], until="2026-11-30")
    assert result["entries_without_date"] == 1
    assert result["entries_outside_period"] == 0
    assert result["total_hours"] == 1.0


async def test_without_a_period_undated_entries_are_summed_and_the_key_does_not_exist(w2_router):
    _undated_alm(w2_router)
    result = await server.get_hours(item_ids=["100"])
    assert result["total_hours"] == 7.0
    assert "entries_without_date" not in result
    assert result["entries_outside_period"] == 0


async def test_since_equal_to_until_is_a_single_valid_day(w2_router):
    _alm(w2_router)
    result = await server.get_hours(item_ids=["100"], since="2026-11-05", until="2026-11-05")
    assert result["total_hours"] == 2.0
    assert result["entries_outside_period"] == 3


@pytest.mark.parametrize("bad", [" 2026-11-01", "2026-11-01\n", True, "٢٠٢٦-١١-٠١"])
@pytest.mark.parametrize("field", ["since", "until"])
async def test_malformed_limit_edge_cases_are_a_tool_error_before_any_request(w2_router, field, bad):
    _alm(w2_router)
    with pytest.raises(ToolError):
        await server.get_hours(item_ids=["100"], **{field: bad})
    assert len(w2_router.calls) == 0


@pytest.mark.parametrize(
    "stamp",
    ["2026-11-01 12:00", "2026-11-01T23:59:59Z", "2026-11-01T23:30:00+03:00", "2026-11-01T00:30:00-03:00"],
)
async def test_entry_date_is_the_literal_date_part_whatever_the_separator_or_zone(w2_router, stamp):
    alm = Alm(w2_router)
    alm.add_item("100", entries=[E("_A", hours_ms(3), "jdoe", stamp)])
    result = await server.get_hours(item_ids=["100"], since="2026-11-01", until="2026-11-01")
    assert result["total_hours"] == 3.0
    assert result["entries_without_date"] == 0
    assert result["entries_outside_period"] == 0
