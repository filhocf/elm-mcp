"""Regenerate tests/contract/tools.snapshot.json from the tools registered on the server.

Usage (from the repository root):

    uv run python scripts/update_contract.py [output-path]

Run it only when a change to the tools is intentional (name, parameters, read-only flag),
then record the change in CHANGELOG.md. Needs no network and no credentials.

It also writes tests/contract/tools.admin.snapshot.json: the opt-in process administration tools, registered
only with ELM_ENABLE_ADMIN=1 (built in a child interpreter with that variable set; SPEC-process-admin).

Format: {"tools": [{"name", "read_only", "parameters": [{"name", "type", "required", "default"?}]}]},
``default`` appears only when the parameter declares one. Tools sorted by name, parameters in declaration order. The format is the one compared by
tests/test_w1_contract.py.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from elm_mcp.server import admin_mode, mcp

SNAPSHOT = Path(__file__).resolve().parent.parent / "tests" / "contract" / "tools.snapshot.json"
ADMIN_SNAPSHOT = SNAPSHOT.with_name("tools.admin.snapshot.json")


def _param_type(schema: dict) -> str:
    """JSON Schema type; anyOf as sorted types joined by '|'; arrays as 'array[item]'."""
    if "anyOf" in schema:
        return "|".join(sorted(_param_type(s) for s in schema["anyOf"]))
    kind = schema.get("type", "any")
    if kind == "array" and "items" in schema:
        return f"array[{_param_type(schema['items'])}]"
    return kind


def _param(name: str, prop: dict, required: bool) -> dict:
    """Contract entry of one parameter; the declared default (even null) is part of the contract."""
    entry = {"name": name, "type": _param_type(prop), "required": required}
    if "default" in prop:
        entry["default"] = prop["default"]
    return entry


async def build_contract() -> dict:
    """Contract of the tools really registered on the server."""
    tools = []
    for tool in sorted(await mcp.list_tools(), key=lambda t: t.name):
        schema = tool.input_schema or {}
        required = set(schema.get("required", []))
        tools.append(
            {
                "name": tool.name,
                "read_only": bool(tool.annotations and tool.annotations.read_only_hint),
                "parameters": [
                    _param(name, prop, name in required) for name, prop in schema.get("properties", {}).items()
                ],
            }
        )
    return {"tools": tools}


def _write(target: Path, contract: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(contract, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {target} ({len(contract['tools'])} tools)")


def admin_contract(default: dict) -> dict:
    """Contract of the tools that only exist with ELM_ENABLE_ADMIN=1 (a child interpreter: registration is at import)."""
    env = {k: v for k, v in os.environ.items() if k != "ELM_READ_ONLY"}
    env["ELM_ENABLE_ADMIN"] = "1"
    out = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--print"], env=env, capture_output=True, text=True, check=True
    )
    known = {t["name"] for t in default["tools"]}
    return {"tools": [t for t in json.loads(out.stdout)["tools"] if t["name"] not in known]}


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--print"]:
        print(json.dumps(asyncio.run(build_contract())))
        return
    if admin_mode():
        sys.exit("Unset ELM_ENABLE_ADMIN: the default contract describes the server without the admin tools.")
    target = Path(args[0]) if args else SNAPSHOT
    contract = asyncio.run(build_contract())
    _write(target, contract)
    if not args:
        _write(ADMIN_SNAPSHOT, admin_contract(contract))


if __name__ == "__main__":
    main()
