"""G3 tests for SPEC-rm-attachment: ``upload_requirement_attachment`` and ``list_requirement_attachments``.

Derived from docs/specs/SPEC-rm-attachment.md. The RM is a small respx fake (``Rm``) that reproduces the formats seen
in the G0 spike: GET of the requirement as RDF/XML with an ETag; ``POST {rm}/wrappedResources`` answered 201 with a
``Location``; PUT of the wrapper title and PUT of the requirement (If-Match). Neutral values only.
"""

import re
import sys
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import oslc, server
from elm_mcp.auth import close_client

from .w5_fixtures import BASE, FOREIGN

RM = f"{BASE}/rm"
PA = f"{RM}/process/project-areas/_PA1"
SP = f"{RM}/oslc_rm/_PA1/services.xml"
REQ = f"{RM}/resources/TX_REQ1"
WR = f"{RM}/resources/WR_NEW1"
SHAPE = f"{RM}/types/OT_REQSHAPE"
STREAM = f"{RM}/cm/stream/_S1"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions/FIFO semantics")
NS_TYPES = "http://www.ibm.com/xmlns/rdm/types/"

REQ_XML = f"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
    xmlns:dcterms="http://purl.org/dc/terms/" xmlns:oslc="http://open-services.net/ns/core#"
    xmlns:process="http://jazz.net/ns/process#" xmlns:j.0="{NS_TYPES}">
  <rdf:Description rdf:about="{REQ}">
    <dcterms:title rdf:parseType="Literal">Requirement one</dcterms:title>
    <dcterms:identifier rdf:datatype="http://www.w3.org/2001/XMLSchema#string">11</dcterms:identifier>
    <oslc:instanceShape rdf:resource="{SHAPE}"/>
    <oslc:serviceProvider rdf:resource="{SP}"/>
    <process:projectArea rdf:resource="{PA}"/>
  </rdf:Description>
</rdf:RDF>"""

WR_XML = f"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
    xmlns:dcterms="http://purl.org/dc/terms/" xmlns:jazz_rm="http://jazz.net/ns/rm#"
    xmlns:public_rm_10="http://www.ibm.com/xmlns/rm/public/1.0/">
  <rdf:Description rdf:about="{WR}">
    <dcterms:title rdf:parseType="Literal"></dcterms:title>
    <dcterms:identifier rdf:datatype="http://www.w3.org/2001/XMLSchema#string">12</dcterms:identifier>
    <rdf:type rdf:resource="http://jazz.net/ns/rm#WrapperResource"/>
    <public_rm_10:wrappedResource rdf:resource="{RM}/wrappedResources/WR_NEW1"/>
    <public_rm_10:wrappedResourceContentType rdf:datatype="http://www.w3.org/2001/XMLSchema#string">text/plain</public_rm_10:wrappedResourceContentType>
  </rdf:Description>
</rdf:RDF>"""

RDF = {"Accept": "application/rdf+xml"}


@pytest.fixture(autouse=True)
async def _cfg(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    monkeypatch.delenv("ELM_UPLOAD_DIR", raising=False)
    monkeypatch.delenv("ELM_MAX_UPLOAD_MB", raising=False)
    monkeypatch.delenv("ELM_RM_ATTACHMENT_TYPE", raising=False)

    async def stream(_project_url):
        return STREAM

    monkeypatch.setattr(oslc, "_find_rm_configuration", stream)
    yield
    await close_client()


@pytest.fixture
def updir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "up"
    d.mkdir()
    monkeypatch.setenv("ELM_UPLOAD_DIR", str(d))
    return d


class Rm:
    """Stateful fake of the RM calls plus the form login."""

    def __init__(self, router, req_xml: str = REQ_XML, req_etag: str | None = '"req-1"', location: str | None = WR):
        self.router = router
        self.docs = {REQ: req_xml, WR: WR_XML}
        self.etags = {REQ: req_etag, WR: '"wr-1"'}
        self.location = location
        self.events: list[str] = []
        self.posts: list[httpx.Request] = []
        self.puts: list[httpx.Request] = []
        self.fail_put: dict[str, httpx.Response | Exception] = {}
        self.post_response: httpx.Response | None = None
        router.post(f"{BASE}/jts/j_security_check").mock(return_value=httpx.Response(200))
        for uri in (REQ, WR):
            router.get(uri).mock(side_effect=self._get)
            router.put(uri).mock(side_effect=self._put)
        router.post(f"{RM}/wrappedResources").mock(side_effect=self._post)
        self.foreign = router.route(host="evil.example.org").mock(return_value=httpx.Response(200, text=""))

    def _get(self, request):
        uri = str(request.url)
        self.events.append(f"GET {uri.rsplit('/', 1)[-1]}")
        headers = {"Content-Type": "application/rdf+xml"}
        if self.etags[uri]:
            headers["ETag"] = self.etags[uri]
        return httpx.Response(200, text=self.docs[uri], headers=headers)

    def _put(self, request):
        uri = str(request.url)
        self.events.append(f"PUT {uri.rsplit('/', 1)[-1]}")
        self.puts.append(request)
        if uri in self.fail_put:
            answer = self.fail_put[uri]
            if isinstance(answer, Exception):
                raise answer
            return answer
        assert request.headers["if-match"] == self.etags[uri]
        self.docs[uri] = request.content.decode()
        self.etags[uri] = f'"{uri[-4:]}-{len(self.puts)}"'
        return httpx.Response(200, text="")

    def _post(self, request):
        self.events.append("POST")
        self.posts.append(request)
        if self.post_response is not None:
            return self.post_response
        headers = {"Location": self.location} if self.location else {}
        return httpx.Response(201, text="<rdf:RDF/>", headers=headers)

    def sequence(self) -> list[str]:
        return list(self.events)

    def network_calls(self) -> list:
        return [c for c in self.router.calls if not c.request.url.path.endswith("/j_security_check")]


@pytest.fixture
def rm(w2_router) -> Rm:
    return Rm(w2_router)


def write(d: Path, name: str, data: bytes = b"hello upload\n") -> Path:
    p = d / name
    p.write_bytes(data)
    return p


# ======================================================================
# 1. success: sequence, POST shape, title, link, return
# ======================================================================
async def test_upload_runs_get_post_title_then_link_and_returns_the_artifact(rm, updir):
    f = write(updir, "doc.txt", b"x" * 22)
    result = await server.upload_requirement_attachment(REQ, str(f))
    assert rm.sequence() == ["GET TX_REQ1", "POST", "GET WR_NEW1", "PUT WR_NEW1", "GET WR_NEW1", "PUT TX_REQ1"]
    assert result == {"id": "12", "name": "doc.txt", "uri": WR, "size": 22, "type": "text/plain", "linked": True}


async def test_post_goes_to_wrapped_resources_with_raw_bytes_and_discovered_parameters(rm, updir):
    data = b"PK\x03\x04" + bytes(range(256)) + b"\x00\xff"
    await server.upload_requirement_attachment(REQ, str(write(updir, "plan.docx", data)))
    post = rm.posts[0]
    assert str(post.url).split("?")[0] == f"{RM}/wrappedResources"
    query = parse_qs(post.url.query.decode())
    assert query == {"projectURL": [PA], "configuration.context": [STREAM], "artifactType": [SHAPE]}
    assert post.headers["content-type"] == DOCX
    assert post.content == data


async def test_configuration_context_is_left_out_when_the_project_has_no_stream(rm, updir, monkeypatch):
    async def none(_project_url):
        return None

    monkeypatch.setattr(oslc, "_find_rm_configuration", none)
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert "configuration.context" not in parse_qs(rm.posts[0].url.query.decode())


async def test_artifact_type_comes_from_the_environment_when_set(rm, updir, monkeypatch):
    other = f"{RM}/types/OT_OTHER"
    monkeypatch.setenv("ELM_RM_ATTACHMENT_TYPE", other)
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert parse_qs(rm.posts[0].url.query.decode())["artifactType"] == [other]


async def test_title_is_the_clean_name_and_name_overrides_the_base_name(rm, updir):
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")), name="  Vision <v1>.txt ")
    title = re.search(r"<dcterms:title[^>]*>([^<]*)</dcterms:title>", rm.docs[WR]).group(1)
    assert title == "Vision &lt;v1&gt;.txt"


async def test_link_adds_embedding_and_keeps_the_rest_of_the_requirement(rm, updir):
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    new = rm.docs[REQ]
    assert re.search(rf'<[\w.]+:Embedding[^>]*rdf:resource="{re.escape(WR)}"', new)
    assert NS_TYPES in new
    for kept in ("Requirement one", f'rdf:resource="{SHAPE}"', f'rdf:resource="{PA}"'):
        assert kept in new
    assert new.count("</rdf:Description>") == 1


async def test_link_uses_the_etag_read_before_the_upload(rm, updir):
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert rm.puts[-1].headers["if-match"] == '"req-1"'
    assert rm.puts[-1].headers["content-type"].startswith("application/rdf+xml")


async def test_existing_embeddings_are_preserved(rm, updir):
    rm.docs[REQ] = REQ_XML.replace(
        "</rdf:Description>", f'<j.0:Embedding rdf:resource="{RM}/resources/WR_OLD"/></rdf:Description>'
    )
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert f"{RM}/resources/WR_OLD" in rm.docs[REQ]
    assert WR in rm.docs[REQ]


# ======================================================================
# 2. local file safeguards (same as upload_attachment): nothing goes out
# ======================================================================
async def test_without_upload_dir_it_is_disabled_before_any_request(rm, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("x")
    with pytest.raises(ToolError, match="disabled"):
        await server.upload_requirement_attachment(REQ, "a.txt")
    assert rm.network_calls() == []


async def test_path_outside_the_upload_dir_is_refused(rm, updir, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("s")
    with pytest.raises(ToolError, match="outside ELM_UPLOAD_DIR"):
        await server.upload_requirement_attachment(REQ, str(outside))
    with pytest.raises(ToolError, match="outside ELM_UPLOAD_DIR"):
        await server.upload_requirement_attachment(REQ, str(updir / ".." / "secret.txt"))
    assert rm.network_calls() == []


@POSIX_ONLY
async def test_symlink_pointing_outside_is_refused(rm, updir, tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("s")
    (updir / "link.txt").symlink_to(target)
    with pytest.raises(ToolError, match="outside ELM_UPLOAD_DIR"):
        await server.upload_requirement_attachment(REQ, str(updir / "link.txt"))
    assert rm.network_calls() == []


@POSIX_ONLY
async def test_fifo_and_directory_and_missing_file_are_refused(rm, updir):
    import os

    os.mkfifo(updir / "pipe")
    (updir / "dir").mkdir()
    for name in ("pipe", "dir", "missing.txt"):
        with pytest.raises(ToolError, match="Cannot upload"):
            await server.upload_requirement_attachment(REQ, str(updir / name))
    assert rm.network_calls() == []


async def test_file_above_the_limit_is_refused_before_reading(rm, updir, monkeypatch):
    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", "1")
    big = write(updir, "big.bin", b"\0" * (1024 * 1024 + 1))
    with pytest.raises(ToolError, match="ELM_MAX_UPLOAD_MB"):
        await server.upload_requirement_attachment(REQ, str(big))
    assert rm.network_calls() == []


async def test_empty_name_after_cleaning_is_refused_before_any_request(rm, updir):
    with pytest.raises(ToolError, match="name is empty"):
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")), name="..")
    assert rm.network_calls() == []


async def test_name_with_path_and_control_characters_is_reduced_to_the_base_name(rm, updir):
    await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")), name="../x/\x07v\u202eis.txt")
    assert '<dcterms:title rdf:parseType="Literal">vis.txt</dcterms:title>' in rm.docs[WR]


# ======================================================================
# 3. requirement checks
# ======================================================================
@pytest.mark.parametrize("uri", ["file:///etc/passwd", "ftp://x/y", "TX_REQ1", f"{REQ}>"])
async def test_requirement_uri_must_be_http_without_markup(rm, updir, uri):
    with pytest.raises(ToolError):
        await server.upload_requirement_attachment(uri, str(write(updir, "a.txt")))
    assert rm.network_calls() == []


async def test_requirement_in_another_origin_is_refused(rm, updir):
    with pytest.raises(ToolError, match="outside the configured ELM server"):
        await server.upload_requirement_attachment(f"{FOREIGN}/rm/resources/TX_X", str(write(updir, "a.txt")))
    assert rm.foreign.call_count == 0
    assert rm.network_calls() == []


async def test_requirement_without_etag_is_refused_before_the_upload(w2_router, updir):
    rm = Rm(w2_router, req_etag=None)
    with pytest.raises(ToolError, match="ETag"):
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert rm.posts == []


async def test_requirement_without_project_area_is_refused_before_the_upload(w2_router, updir):
    rm = Rm(w2_router, req_xml=re.sub(r"<process:projectArea[^>]*/>", "", REQ_XML))
    with pytest.raises(ToolError, match="project area"):
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert rm.posts == []


# ======================================================================
# 4. failures after the bytes left: the orphan is named, nothing is resent
# ======================================================================
async def test_response_without_location_names_a_possible_orphan_and_links_nothing(w2_router, updir):
    rm = Rm(w2_router, location=None)
    with pytest.raises(ToolError, match=r"orphan.*a\.txt"):
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert rm.puts == []


async def test_location_in_another_origin_is_not_followed(w2_router, updir):
    rm = Rm(w2_router, location=f"{FOREIGN}/rm/resources/WR_X")
    with pytest.raises(ToolError, match="outside the configured ELM server"):
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert rm.foreign.call_count == 0
    assert rm.puts == []


async def test_post_rejected_by_the_server_raises_and_does_not_link(rm, updir):
    rm.post_response = httpx.Response(400, text="bad")
    with pytest.raises(ToolError):
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert rm.puts == []
    assert len(rm.posts) == 1


@pytest.mark.parametrize("failing", [REQ, WR])
async def test_link_or_title_failure_names_the_artifact_and_does_not_resend(rm, updir, failing):
    rm.fail_put[failing] = httpx.Response(412, text="precondition")
    with pytest.raises(ToolError) as exc:
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert WR in str(exc.value)
    assert "not linked" in str(exc.value)
    assert len(rm.posts) == 1


async def test_network_error_on_the_link_names_the_artifact(rm, updir):
    rm.fail_put[REQ] = httpx.ReadTimeout("slow")
    with pytest.raises(ToolError) as exc:
        await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert WR in str(exc.value)
    assert "not linked" in str(exc.value)
    assert len(rm.posts) == 1


async def test_session_expiry_on_the_post_reauthenticates_once_and_resends_once(rm, updir):
    calls = {"n": 0}

    def post(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401, text="expired")
        return httpx.Response(201, text="<rdf:RDF/>", headers={"Location": WR})

    rm.router.post(f"{RM}/wrappedResources").mock(side_effect=post)
    result = await server.upload_requirement_attachment(REQ, str(write(updir, "a.txt")))
    assert result["linked"] is True
    assert calls["n"] == 2


async def test_no_absolute_local_path_in_requests_or_errors(rm, updir):
    f = write(updir, "a.txt")
    await server.upload_requirement_attachment(REQ, str(f))
    for call in rm.router.calls:
        assert str(updir) not in str(call.request.url)
        assert str(updir).encode() not in call.request.content


# ======================================================================
# 5. list_requirement_attachments
# ======================================================================
def req_with(*targets: str, prefix: str = "j.0") -> str:
    xml = REQ_XML.replace("j.0", prefix)
    links = "".join(f'<{prefix}:Embedding rdf:resource="{t}"/>' for t in targets)
    return xml.replace("</rdf:Description>", links + "</rdf:Description>")


async def test_list_returns_wrapper_resources_linked_by_embedding(w2_router):
    rm = Rm(w2_router)
    rm.docs[WR] = WR_XML.replace(
        '<dcterms:title rdf:parseType="Literal"></dcterms:title>',
        '<dcterms:title rdf:parseType="Literal">doc.txt</dcterms:title>',
    )
    rm.docs[REQ] = req_with(WR)
    assert await server.list_requirement_attachments(REQ) == [
        {
            "uri": WR,
            "name": "doc.txt",
            "identifier": "12",
            "type": "text/plain",
            "download_uri": f"{RM}/wrappedResources/WR_NEW1",
        }
    ]


async def test_list_accepts_any_namespace_prefix(w2_router):
    rm = Rm(w2_router)
    rm.docs[REQ] = req_with(WR, prefix="rdm")
    assert [a["uri"] for a in await server.list_requirement_attachments(REQ)] == [WR]


async def test_list_ignores_embedded_artifacts_that_are_not_files(w2_router):
    rm = Rm(w2_router)
    text = f"{RM}/resources/TX_TEXT"
    rm.docs[text] = REQ_XML.replace(REQ, text)
    rm.etags[text] = '"t"'
    w2_router.get(text).mock(side_effect=rm._get)
    rm.docs[REQ] = req_with(text, WR)
    assert [a["uri"] for a in await server.list_requirement_attachments(REQ)] == [WR]


async def test_list_without_embedding_is_empty(w2_router):
    Rm(w2_router)
    assert await server.list_requirement_attachments(REQ) == []


async def test_list_names_the_target_it_could_not_read(w2_router):
    rm = Rm(w2_router)
    missing = f"{RM}/resources/WR_GONE"
    w2_router.get(missing).mock(return_value=httpx.Response(404, text="gone"))
    rm.docs[REQ] = req_with(missing)
    with pytest.raises(ToolError, match="WR_GONE"):
        await server.list_requirement_attachments(REQ)


async def test_list_in_another_origin_is_refused(w2_router):
    rm = Rm(w2_router)
    with pytest.raises(ToolError, match="outside the configured ELM server"):
        await server.list_requirement_attachments(f"{FOREIGN}/rm/resources/TX_X")
    assert rm.foreign.call_count == 0


# ======================================================================
# 6. registration
# ======================================================================
async def test_tools_are_registered_with_the_right_read_only_flags():
    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert tools["upload_requirement_attachment"].annotations.read_only_hint is False
    assert tools["list_requirement_attachments"].annotations.read_only_hint is True


def test_upload_requirement_attachment_is_hidden_in_read_only_mode():
    import json
    import os
    import subprocess

    env = {**os.environ, "ELM_READ_ONLY": "1"}
    code = (
        "import asyncio, json\nfrom elm_mcp import server\n"
        "print(json.dumps(sorted(t.name for t in asyncio.run(server.mcp.list_tools()))))"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    names = json.loads(out.stdout.strip().splitlines()[-1])
    assert "upload_requirement_attachment" not in names
    assert "list_requirement_attachments" in names
