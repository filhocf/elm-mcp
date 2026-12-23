"""CLI for elm-mcp — credential setup and testing."""

import base64
import getpass
import json
import os
import subprocess
import sys

import httpx

from .tls import _tls_verify

CRED_FILE = os.path.expanduser("~/.elm_creds.json")


def login() -> None:
    """Authenticate to ELM and save credentials."""
    url = input("ELM URL (e.g. https://elm.example.com): ").strip()
    if not url:
        print("❌ ELM URL is required.")
        sys.exit(1)
    username = input("Usuário ELM (LDAP): ").strip()
    password = getpass.getpass("Senha ELM: ")

    print(f"\nTestando autenticação em {url}...")
    try:
        client = httpx.Client(verify=_tls_verify(), timeout=30, follow_redirects=True)
        resp = client.post(
            f"{url}/jts/j_security_check",
            data={"j_username": username, "j_password": password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if "X-com-ibm-team-repository-web-auth-msg" in resp.headers:
            print("❌ Autenticação falhou. Verifique usuário/senha.")
            sys.exit(1)

        # Validate by fetching rootservices
        resp = client.get(f"{url}/ccm/rootservices", headers={"Accept": "application/rdf+xml"})
        if resp.status_code != 200:
            print(f"❌ Rootservices retornou {resp.status_code}")
            sys.exit(1)

        print("✅ Autenticação OK!")
    except httpx.ConnectError as e:
        print(f"❌ Erro de conexão: {e}")
        sys.exit(1)
    finally:
        client.close()

    # Save credentials
    creds = {
        "url": url,
        "username": username,
        "password": base64.b64encode(password.encode()).decode(),
    }

    protection = save_credentials(creds, CRED_FILE)
    print(f"✅ Credenciais salvas em {CRED_FILE} (senha em base64, {protection})")


def save_credentials(creds: dict, path: str) -> str:
    """Write ``creds`` as JSON readable only by the current user; return a short description of how."""
    if sys.platform == "win32":
        # POSIX mode bits mean nothing on Windows: drop inherited ACEs and grant only the current user.
        with open(path, "w") as f:
            json.dump(creds, f, indent=2)
        user = os.environ.get("USERNAME", "")
        domain = os.environ.get("USERDOMAIN", "")
        who = f"{domain}\\{user}" if domain else user
        try:
            done = subprocess.run(
                ["icacls", path, "/inheritance:r", "/grant:r", f"{who}:(R,W)"],
                capture_output=True,
                check=False,
                timeout=30,
            )
            if user and done.returncode == 0:
                return "ACL restrita ao usuário atual"
        except (OSError, subprocess.SubprocessError):
            pass
        print(f"⚠️  Não consegui restringir a ACL de {path}; proteja o arquivo manualmente.")
        return "ACL NÃO restringida"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # 0600 from creation: no readable window
    with os.fdopen(fd, "w") as f:
        json.dump(creds, f, indent=2)
    os.chmod(path, 0o600)  # an existing file keeps its old mode through os.open
    return "chmod 600"


def profile_draft(project: str) -> None:
    """Print a profile draft (JSON) for a CCM project, built from the discovery. Only reads (plus the login)."""
    import asyncio

    from . import oslc
    from .auth import close_client

    async def run() -> dict:
        try:
            return await oslc.build_profile_draft(project)
        finally:
            await close_client()

    try:
        draft = asyncio.run(run())
    except (ValueError, RuntimeError, httpx.HTTPError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(draft, indent=2, ensure_ascii=False))


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "login":
        login()
    elif len(sys.argv) > 1 and sys.argv[1] in ("skills", "configure"):
        from . import install

        runner = install.run_skills if sys.argv[1] == "skills" else install.run_configure
        sys.exit(runner(sys.argv[2:]))
    elif len(sys.argv) > 1 and sys.argv[1] == "profile":
        if len(sys.argv) != 4 or sys.argv[2] != "draft":
            print("Uso: elm-mcp profile draft <project>")
            sys.exit(1)
        profile_draft(sys.argv[3])
    elif len(sys.argv) < 2 or sys.argv[1] == "serve":
        from .server import main as serve

        serve()
    else:
        print(
            "Uso: elm-mcp [login|serve|profile draft <project>|skills list|skills install --agent X|configure --client X]"
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
