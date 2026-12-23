"""First-class install: skills in the wheel, ``skills install|list`` and ``configure``. HOME is a temp dir."""

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from elm_mcp import cli, install

REPO = Path(__file__).resolve().parents[1]
SKILLS = sorted(p.parent.name for p in (REPO / "skills").glob("*/SKILL.md"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    return tmp_path


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["elm-mcp", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


# ------------------------------------------------------------------ wheel


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not available to build the wheel")
def test_wheel_contains_the_seven_skills(tmp_path):
    out = tmp_path / "dist"
    done = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out), str(REPO)], check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    names = zipfile.ZipFile(next(out.glob("*.whl"))).namelist()
    assert len(SKILLS) == 7
    for skill in SKILLS:
        assert f"elm_mcp/skills/{skill}/SKILL.md" in names


# ------------------------------------------------------------------ skills


def test_skills_list_shows_packaged_skills_and_version(home, monkeypatch, capsys):
    assert run(monkeypatch, "skills", "list") == 0
    out = capsys.readouterr().out
    assert "elm-mcp " in out
    for skill in SKILLS:
        assert skill in out
    assert "0.2.0" in out  # elm-qm frontmatter version


@pytest.mark.parametrize(
    ("agent", "rel"),
    [("kiro", ".kiro/skills"), ("opencode", ".config/opencode/skills"), ("hermes", ".hermes/skills")],
)
def test_skills_install_default_dest(home, monkeypatch, capsys, agent, rel):
    assert run(monkeypatch, "skills", "install", "--agent", agent) == 0
    for skill in SKILLS:
        assert (home / rel / skill / "SKILL.md").read_text() == (REPO / "skills" / skill / "SKILL.md").read_text()
    assert capsys.readouterr().out.count("installed") == 7


def test_skills_install_hermes_honours_hermes_home(home, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(home / "hh"))
    assert run(monkeypatch, "skills", "install", "--agent", "hermes") == 0
    assert (home / "hh" / "skills" / "elm-qm" / "SKILL.md").is_file()


def test_skills_install_custom_dest(home, monkeypatch):
    dest = home / "custom"
    assert run(monkeypatch, "skills", "install", "--agent", "kiro", "--dest", str(dest)) == 0
    assert (dest / "elm-qm" / "SKILL.md").is_file()
    assert not (home / ".kiro").exists()


def test_skills_install_keeps_different_skill_without_force(home, monkeypatch, capsys):
    mine = home / ".kiro" / "skills" / "elm-qm" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("my edits")
    assert run(monkeypatch, "skills", "install", "--agent", "kiro") == 0
    assert mine.read_text() == "my edits"
    out = capsys.readouterr().out
    assert "skipped elm-qm: differs" in out
    assert out.count("\ninstalled") + out.startswith("installed") == 6


def test_skills_install_force_overwrites_and_identical_is_skipped(home, monkeypatch, capsys):
    mine = home / ".kiro" / "skills" / "elm-qm" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("my edits")
    assert run(monkeypatch, "skills", "install", "--agent", "kiro", "--force") == 0
    assert mine.read_text() == (REPO / "skills" / "elm-qm" / "SKILL.md").read_text()
    assert "overwrote elm-qm" in capsys.readouterr().out
    assert run(monkeypatch, "skills", "install", "--agent", "kiro") == 0
    assert capsys.readouterr().out.count("already up to date") == 7


def test_skills_install_rejects_unknown_agent(home, monkeypatch):
    assert run(monkeypatch, "skills", "install", "--agent", "emacs") == 2


# --------------------------------------------------------------- configure


def test_configure_kiro_creates_file_without_secrets(home, monkeypatch):
    assert run(monkeypatch, "configure", "--client", "kiro") == 0
    cfg = json.loads((home / ".kiro" / "settings" / "mcp.json").read_text())
    assert cfg == {"mcpServers": {"elm": {"command": "uvx", "args": ["elm-mcp"]}}}


def test_configure_kiro_preserves_rest_and_backs_up(home, monkeypatch):
    path = home / ".kiro" / "settings" / "mcp.json"
    path.parent.mkdir(parents=True)
    original = {"mcpServers": {"other": {"command": "x"}}, "extra": [1, 2]}
    path.write_text(json.dumps(original))
    assert run(monkeypatch, "configure", "--client", "kiro") == 0
    cfg = json.loads(path.read_text())
    assert cfg["mcpServers"]["other"] == {"command": "x"}
    assert cfg["extra"] == [1, 2]
    assert cfg["mcpServers"]["elm"]["command"] == "uvx"
    backups = list(path.parent.glob("mcp.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text()) == original


def test_configure_dry_run_shows_diff_and_writes_nothing(home, monkeypatch, capsys):
    path = home / "mcp.json"
    path.write_text('{"mcpServers": {}}')
    assert run(monkeypatch, "configure", "--client", "kiro", "--file", str(path), "--dry-run") == 0
    out = capsys.readouterr().out
    assert '+      "command": "uvx"' in out
    assert path.read_text() == '{"mcpServers": {}}'
    assert list(home.glob("*.bak-*")) == []


def test_configure_is_idempotent(home, monkeypatch, capsys):
    assert run(monkeypatch, "configure", "--client", "kiro") == 0
    assert run(monkeypatch, "configure", "--client", "kiro") == 0
    assert "already configured" in capsys.readouterr().out
    assert list((home / ".kiro" / "settings").glob("*.bak-*")) == []


def test_configure_refuses_different_existing_entry_without_force(home, monkeypatch, capsys):
    path = home / "mcp.json"
    path.write_text('{"mcpServers": {"elm": {"command": "elm-mcp"}}}')
    assert run(monkeypatch, "configure", "--client", "kiro", "--file", str(path)) == 1
    assert "--force" in capsys.readouterr().err
    assert json.loads(path.read_text())["mcpServers"]["elm"] == {"command": "elm-mcp"}
    assert run(monkeypatch, "configure", "--client", "kiro", "--file", str(path), "--force") == 0
    assert json.loads(path.read_text())["mcpServers"]["elm"] == {"command": "uvx", "args": ["elm-mcp"]}


def test_configure_opencode_json(home, monkeypatch):
    path = home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"theme": "dark", "mcp": {"a": {"type": "remote", "url": "https://x"}}}')
    assert run(monkeypatch, "configure", "--client", "opencode") == 0
    cfg = json.loads(path.read_text())
    assert cfg["theme"] == "dark"
    assert cfg["mcp"]["a"]["url"] == "https://x"
    assert cfg["mcp"]["elm"] == {"type": "local", "command": ["uvx", "elm-mcp"]}


def test_configure_opencode_prefers_existing_jsonc_and_refuses_comments(home, monkeypatch, capsys):
    path = home / ".config" / "opencode" / "opencode.jsonc"
    path.parent.mkdir(parents=True)
    text = '{\n  // my comment\n  "theme": "dark"\n}\n'
    path.write_text(text)
    assert run(monkeypatch, "configure", "--client", "opencode") == 1
    err = capsys.readouterr().err
    assert "comments" in err and '"command"' in err
    assert path.read_text() == text
    assert not (path.parent / "opencode.json").exists()


def test_configure_opencode_jsonc_without_comments_is_edited(home, monkeypatch):
    path = home / ".config" / "opencode" / "opencode.jsonc"
    path.parent.mkdir(parents=True)
    path.write_text('{"theme": "dark"}')
    assert run(monkeypatch, "configure", "--client", "opencode") == 0
    assert json.loads(path.read_text())["mcp"]["elm"]["type"] == "local"


def test_configure_hermes_creates_yaml(home, monkeypatch):
    assert run(monkeypatch, "configure", "--client", "hermes") == 0
    text = (home / ".hermes" / "config.yaml").read_text()
    assert text == 'mcp_servers:\n  elm:\n    command: "uvx"\n    args: ["elm-mcp"]\n'


def test_configure_hermes_inserts_into_existing_block_and_keeps_rest(home, monkeypatch):
    path = home / ".hermes" / "config.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "model: x  # keep\nmcp_servers:\n  mms:\n    url: http://127.0.0.1:8000/mcp\n    headers:\n      A: b\n\nother:\n  k: v\n"
    )
    assert run(monkeypatch, "configure", "--client", "hermes") == 0
    assert path.read_text() == (
        "model: x  # keep\nmcp_servers:\n  mms:\n    url: http://127.0.0.1:8000/mcp\n    headers:\n      A: b\n"
        '  elm:\n    command: "uvx"\n    args: ["elm-mcp"]\n\nother:\n  k: v\n'
    )
    yaml = pytest.importorskip("yaml")
    assert yaml.safe_load(path.read_text())["mcp_servers"]["elm"]["args"] == ["elm-mcp"]


def test_configure_hermes_existing_entry(home, monkeypatch, capsys):
    path = home / "config.yaml"
    path.write_text("mcp_servers:\n  elm:\n    command: elm-mcp\n  z:\n    command: z\n")
    assert run(monkeypatch, "configure", "--client", "hermes", "--file", str(path)) == 1
    assert "--force" in capsys.readouterr().err
    assert run(monkeypatch, "configure", "--client", "hermes", "--file", str(path), "--force") == 0
    assert path.read_text() == 'mcp_servers:\n  elm:\n    command: "uvx"\n    args: ["elm-mcp"]\n  z:\n    command: z\n'
    assert run(monkeypatch, "configure", "--client", "hermes", "--file", str(path)) == 0
    assert "already configured" in capsys.readouterr().out


def test_configure_hermes_inline_mapping_is_refused(home, monkeypatch, capsys):
    path = home / "config.yaml"
    path.write_text("mcp_servers: {}\n")
    assert run(monkeypatch, "configure", "--client", "hermes", "--file", str(path)) == 1
    assert "Not modified" in capsys.readouterr().err
    assert path.read_text() == "mcp_servers: {}\n"


def test_default_paths_use_home(home):
    assert install.default_config_path("kiro") == home / ".kiro" / "settings" / "mcp.json"
    assert install.default_skills_dir("opencode") == home / ".config" / "opencode" / "skills"
