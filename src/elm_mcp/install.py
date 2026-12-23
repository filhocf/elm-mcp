"""First-class install helpers: ``skills list|install`` and ``configure`` (MCP client config)."""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from importlib import metadata
from pathlib import Path

AGENTS = ("kiro", "opencode", "hermes")
SERVER_NAME = "elm"
_FRONTMATTER_VERSION = re.compile(r"^\s+version:\s*[\"']?([^\"'\s]+)", re.MULTILINE)


class InstallError(Exception):
    """A user-facing failure; the CLI prints the message and exits non-zero."""


# --------------------------------------------------------------------------- skills


def packaged_skills_dir() -> Path:
    """Directory holding the skills: the wheel data, or ``skills/`` of a source checkout."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "skills", here.parent.parent / "skills"):
        if candidate.is_dir() and any(candidate.glob("*/SKILL.md")):
            return candidate
    raise InstallError("No packaged skills found; reinstall elm-mcp.")


def package_version() -> str:
    try:
        return metadata.version("elm-mcp")
    except metadata.PackageNotFoundError:
        return "unknown"


def list_skills() -> list[tuple[str, str]]:
    """Return ``(name, skill version)`` for each packaged skill, sorted by name."""
    found = []
    for skill_md in sorted(packaged_skills_dir().glob("*/SKILL.md")):
        match = _FRONTMATTER_VERSION.search(skill_md.read_text(encoding="utf-8").split("\n---", 1)[0])
        found.append((skill_md.parent.name, match.group(1) if match else "unknown"))
    return found


def _hermes_home() -> Path:
    override = os.environ.get("HERMES_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".hermes"


def default_skills_dir(agent: str) -> Path:
    """Global skills folder of ``agent`` (see docs/specs/SPEC-first-class-install.md for the sources)."""
    if agent == "kiro":
        return Path.home() / ".kiro" / "skills"
    if agent == "opencode":
        return Path.home() / ".config" / "opencode" / "skills"
    if agent == "hermes":
        return _hermes_home() / "skills"
    raise InstallError(f"Unknown agent {agent!r}; use one of: {', '.join(AGENTS)}.")


def _tree(path: Path) -> dict[str, bytes]:
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def install_skills(agent: str, dest: Path | None = None, force: bool = False) -> list[str]:
    """Copy the packaged skills into ``dest`` (default: the agent's global folder); return report lines."""
    target = Path(dest).expanduser() if dest else default_skills_dir(agent)
    lines = []
    for skill_md in sorted(packaged_skills_dir().glob("*/SKILL.md")):
        source = skill_md.parent
        out = target / source.name
        if out.exists():
            if _tree(out) == _tree(source):
                lines.append(f"skipped {source.name}: already up to date")
                continue
            if not force:
                lines.append(f"skipped {source.name}: differs from the installed copy (use --force to overwrite)")
                continue
            shutil.rmtree(out)
            verb = "overwrote"
        else:
            verb = "installed"
        shutil.copytree(source, out)
        lines.append(f"{verb} {source.name} -> {out}")
    return lines


# ------------------------------------------------------------------------ configure


def default_config_path(client: str) -> Path:
    if client == "kiro":
        return Path.home() / ".kiro" / "settings" / "mcp.json"
    if client == "opencode":
        base = Path.home() / ".config" / "opencode"
        jsonc = base / "opencode.jsonc"
        return jsonc if jsonc.exists() and not (base / "opencode.json").exists() else base / "opencode.json"
    if client == "hermes":
        return _hermes_home() / "config.yaml"
    raise InstallError(f"Unknown client {client!r}; use one of: {', '.join(AGENTS)}.")


@dataclass
class ConfigureResult:
    path: Path
    changed: bool
    message: str
    diff: str
    backup: Path | None = None


def _json_block(client: str) -> dict:
    if client == "opencode":
        return {"type": "local", "command": ["uvx", "elm-mcp"]}
    return {"command": "uvx", "args": ["elm-mcp"]}


_JSON_KEY = {"kiro": "mcpServers", "opencode": "mcp"}


def _edit_json(client: str, text: str, force: bool, path: Path) -> str:
    if text.strip():
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InstallError(
                f"{path} is not plain JSON ({exc.msg}; comments and trailing commas are not supported). "
                f"Not modified. Add this under the {_JSON_KEY[client]!r} key yourself:\n"
                + json.dumps({SERVER_NAME: _json_block(client)}, indent=2)
            ) from exc
        if not isinstance(data, dict):
            raise InstallError(f"{path} does not hold a JSON object. Not modified.")
    else:
        data = {}
    servers = data.setdefault(_JSON_KEY[client], {})
    if not isinstance(servers, dict):
        raise InstallError(f"{path}: {_JSON_KEY[client]!r} is not an object. Not modified.")
    block = _json_block(client)
    if SERVER_NAME in servers and servers[SERVER_NAME] != block and not force:
        raise InstallError(f"{path} already has a different {SERVER_NAME!r} server. Use --force to replace it.")
    servers[SERVER_NAME] = block
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


_YAML_ENTRY = ('{i}{name}:\n{i}{i}command: "uvx"\n{i}{i}args: ["elm-mcp"]\n').format


def _edit_yaml(text: str, force: bool, path: Path) -> str:
    """Minimal text edit of a Hermes config: add one entry under a top-level ``mcp_servers:`` block."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    top = [n for n, ln in enumerate(lines) if re.match(r"mcp_servers\s*:", ln)]
    if not top:
        sep = "\n" if lines and lines[-1].strip() else ""
        return "".join(lines) + sep + "mcp_servers:\n" + _YAML_ENTRY(i="  ", name=SERVER_NAME)
    start = top[0]
    if lines[start].split("#")[0].strip() != "mcp_servers:":
        raise InstallError(
            f"{path}: 'mcp_servers' is not a block mapping (inline or empty value). Not modified. Add under it:\n"
            + _YAML_ENTRY(i="  ", name=SERVER_NAME)
        )
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0] in " \t#"):
        end += 1
    body = lines[start + 1 : end]
    indent = next((re.match(r"\s*", ln).group() for ln in body if ln.strip() and not ln.lstrip().startswith("#")), "  ")
    existing = [n for n, ln in enumerate(body) if re.match(rf"{re.escape(indent)}{SERVER_NAME}\s*:", ln)]
    entry = _YAML_ENTRY(i=indent, name=SERVER_NAME)
    if existing:
        first = existing[0]
        last = first + 1
        while last < len(body) and (not body[last].strip() or len(re.match(r"\s*", body[last]).group()) > len(indent)):
            last += 1
        if "".join(body[first:last]).strip() == entry.strip():
            return text
        if not force:
            raise InstallError(f"{path} already has a different {SERVER_NAME!r} server. Use --force to replace it.")
        body[first:last] = [entry]
        return "".join(lines[: start + 1] + body + lines[end:])
    last_content = max((n for n, ln in enumerate(body) if ln.strip()), default=-1)
    body.insert(last_content + 1, entry)
    return "".join(lines[: start + 1] + body + lines[end:])


def configure_client(
    client: str, path: Path | None = None, dry_run: bool = False, force: bool = False
) -> ConfigureResult:
    """Add the elm-mcp server block to the client's config, keeping the rest of the file."""
    if client not in AGENTS:
        raise InstallError(f"Unknown client {client!r}; use one of: {', '.join(AGENTS)}.")
    target = Path(path).expanduser() if path else default_config_path(client)
    old = target.read_text(encoding="utf-8") if target.exists() else ""
    new = _edit_yaml(old, force, target) if client == "hermes" else _edit_json(client, old, force, target)
    diff = "".join(
        difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"{target} (current)", f"{target} (new)")
    )
    if new == old:
        return ConfigureResult(target, False, f"{target}: the {SERVER_NAME!r} server is already configured.", "")
    if dry_run:
        return ConfigureResult(target, False, f"Dry run: {target} not modified.", diff)
    backup = None
    if target.exists():
        backup = target.with_name(f"{target.name}.bak-{datetime.now():%Y%m%d%H%M%S}")
        shutil.copy2(target, backup)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(new, encoding="utf-8", newline="\n")
    return ConfigureResult(target, True, f"Configured {SERVER_NAME!r} in {target}.", diff, backup)


def run_skills(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="elm-mcp skills")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="list the packaged skills")
    inst = sub.add_parser("install", help="copy the skills into an agent's global skills folder")
    inst.add_argument("--agent", required=True, choices=AGENTS)
    inst.add_argument("--dest", help="target folder (default: the agent's global skills folder)")
    inst.add_argument("--force", action="store_true", help="overwrite skills that differ")
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            print(f"elm-mcp {package_version()}")
            for name, version in list_skills():
                print(f"{name}  {version}")
            return 0
        for line in install_skills(args.agent, Path(args.dest) if args.dest else None, args.force):
            print(line)
        return 0
    except InstallError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def run_configure(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="elm-mcp configure")
    parser.add_argument("--client", required=True, choices=AGENTS)
    parser.add_argument("--file", help="config file to edit (default: the client's global config)")
    parser.add_argument("--dry-run", action="store_true", help="show the diff without writing")
    parser.add_argument("--force", action="store_true", help="replace a different existing 'elm' entry")
    args = parser.parse_args(argv)
    try:
        result = configure_client(args.client, Path(args.file) if args.file else None, args.dry_run, args.force)
    except InstallError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if result.diff:
        print(result.diff, end="")
    print(result.message)
    if result.backup:
        print(f"Backup: {result.backup}")
    return 0
