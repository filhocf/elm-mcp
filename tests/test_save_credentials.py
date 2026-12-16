"""save_credentials: the credentials file is private to the user on POSIX (mode) and on Windows (ACL)."""

import json
import os
import stat
import subprocess
import sys

import pytest

from elm_mcp.cli import save_credentials

CREDS = {"url": "https://elm.example", "username": "u", "password": "cA=="}


def test_writes_the_json(tmp_path):
    path = tmp_path / "c.json"
    save_credentials(CREDS, str(path))
    assert json.loads(path.read_text()) == CREDS


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_posix_mode_is_0600_even_over_an_existing_wide_file(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{}")
    os.chmod(path, 0o666)
    assert save_credentials(CREDS, str(path)) == "chmod 600"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL")
def test_windows_acl_is_restricted_to_the_current_user(tmp_path):
    path = tmp_path / "c.json"
    assert save_credentials(CREDS, str(path)) == "ACL restrita ao usuário atual"
    acl = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
    # Administrators/SYSTEM always keep access; what must be gone is every broad group.
    for broad in ("Everyone", "BUILTIN\\Users", "Authenticated Users", "INTERACTIVE"):
        assert broad.lower() not in acl.lower(), acl
    assert os.environ["USERNAME"].lower() in acl.lower(), acl
