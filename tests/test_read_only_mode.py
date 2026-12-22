"""Behavior of ELM_READ_ONLY (docs/specs/SPEC-read-only-mode.md).

The server registers tools at import time, so each case lists the tools in a fresh interpreter.
No network and no credentials.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SNAPSHOT = Path(__file__).parent / "contract" / "tools.snapshot.json"

_LIST = (
    "import asyncio, json\n"
    "from elm_mcp.server import mcp\n"
    "tools = asyncio.run(mcp.list_tools())\n"
    "print(json.dumps({t.name: bool(t.annotations and t.annotations.read_only_hint) for t in tools}))\n"
)


def _tools(value: str | None) -> dict[str, bool]:
    env = {k: v for k, v in os.environ.items() if k != "ELM_READ_ONLY"}
    if value is not None:
        env["ELM_READ_ONLY"] = value
    out = subprocess.run([sys.executable, "-c", _LIST], env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def _snapshot() -> dict[str, bool]:
    return {t["name"]: t["read_only"] for t in json.loads(SNAPSHOT.read_text())["tools"]}


def test_default_registers_every_tool():
    assert _tools(None) == _snapshot()


@pytest.mark.parametrize("value", ["1", "true", "YES", " True "])
def test_enabled_values_hide_every_write_tool(value):
    tools = _tools(value)
    expected = {name for name, read_only in _snapshot().items() if read_only}
    assert expected, "snapshot must contain read tools"
    assert set(tools) == expected
    assert all(tools.values())
    assert "download_attachment" not in tools
    assert "create_workitem" not in tools


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "maybe"])
def test_other_values_keep_every_tool(value):
    assert _tools(value) == _snapshot()
