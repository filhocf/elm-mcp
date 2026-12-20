"""G3 (RED) tests for SPEC-attachment-upload (issue #97): ``upload_attachment(id, path, name=None)``.

Derived from docs/specs/SPEC-attachment-upload.md, not from code. The tool does not exist yet, so every test
fails today (``server.upload_attachment`` is reached by attribute INSIDE each test: one failure per test).

The ALM is a small respx fake (``Upload``) that reproduces the formats seen in the G0 spike:
  * GET of the work item as JSON with an ETag and, for the project area, ``rtc_cm:projectArea`` /
    ``process:projectArea`` (a UUID that differs from the discovery one, to prove it comes from the item);
  * POST multipart to ``.../IAttachmentRestService/?projectId=<uuid>&multiple=true`` answered 200 ``text/html``
    with the JSON inside ``<textarea>``;
  * PUT (partial, ``?oslc.properties=``) of the work item conditioned on ``If-Match``.
Neutral values only (https://elm.example.com, jdoe, fictitious UUIDs).
"""

import asyncio
import builtins
import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
import respx
from mcp.server.mcpserver.exceptions import ToolError

from elm_mcp import attachments, server
from elm_mcp.auth import close_client

from . import w2_fixtures as w2
from .w5_fixtures import BASE, FOREIGN, att_uri

LINK = "rtc_cm:com.ibm.team.workitem.linktype.attachment.attachment"
SERVICE = f"{BASE}/ccm/service/com.ibm.team.workitem.service.internal.rest.IAttachmentRestService/"
PA_UUID = "_ItemPa9UuidXyz"
NEW_URI = att_uri("_NEWATT1")
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ETAG = '"etag-7"'
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions/FIFO semantics")


@pytest.fixture(autouse=True)
async def _cfg(monkeypatch):
    monkeypatch.setattr("elm_mcp.config.settings.elm_url", BASE)
    monkeypatch.delenv("ELM_UPLOAD_DIR", raising=False)
    monkeypatch.delenv("ELM_MAX_UPLOAD_MB", raising=False)
    yield
    await close_client()


@pytest.fixture
def updir(tmp_path, monkeypatch) -> Path:
    """The directory ELM_UPLOAD_DIR points to."""
    d = tmp_path / "up"
    d.mkdir()
    monkeypatch.setenv("ELM_UPLOAD_DIR", str(d))
    return d


def upload_html(url: str = NEW_URI, name: str = "teste.txt", size: int = 22, mime: str = "text/plain") -> str:
    body = {"files": [{"size": size, "name": name, "id": 145407, "type": mime, "uuid": "_NEWATT1", "url": url}]}
    return "<html><body><textarea>" + json.dumps(body).replace("/", "\\/") + "</textarea></body></html>"


class Upload:
    """Stateful fake of the three calls (GET item, POST upload, PUT link) plus the form login."""

    def __init__(self, router: respx.MockRouter, existing=(), upload_response=None, put_response=None):
        self.router = router
        self.item = w2.item_json("100")
        self.item["rtc_cm:projectArea"] = {"rdf:resource": f"{BASE}/ccm/process/project-areas/{PA_UUID}"}
        self.item["process:projectArea"] = {"rdf:resource": f"{BASE}/ccm/process/project-areas/{PA_UUID}"}
        if existing:
            self.item[LINK] = list(existing)
        self.upload_response = upload_response or httpx.Response(
            200, text=upload_html(), headers={"Content-Type": "text/html;charset=ISO-8859-1"}
        )
        self.put_response = put_response or httpx.Response(200, json=self.item)
        self.get_queue: list[httpx.Response] = []
        self.post_queue: list[httpx.Response] = []
        self.gets: list[httpx.Request] = []
        self.posts: list[httpx.Request] = []
        self.puts: list[httpx.Request] = []
        self.login = router.post(f"{BASE}/jts/j_security_check").mock(return_value=httpx.Response(200))
        for url in (w2.item_uri("100"), w2.item_alias_uri("100")):
            router.get(url).mock(side_effect=self._get)
            router.put(url).mock(side_effect=self._put)
        router.post(SERVICE).mock(side_effect=self._post)
        self.meta: dict[str, httpx.Response | Exception] = {}
        self.meta_hits: list[str] = []
        self.events: list[str] = []
        self.delay = 0.0
        self.inflight = 0
        self.peak = 0
        router.get(url__regex=rf"^{re.escape(BASE)}/ccm/resource/itemOid/com\.ibm\.team\.workitem\.Attachment/").mock(
            side_effect=self._meta
        )
        self.foreign = router.route(host="evil.example.org").mock(return_value=httpx.Response(200, json={}))

    def _get(self, request):
        self.gets.append(request)
        if self.get_queue:
            return self.get_queue.pop(0)
        return httpx.Response(200, json=self.item, headers={"ETag": ETAG})

    async def _meta(self, request):
        aid = request.url.path.rsplit("/", 1)[-1]
        self.meta_hits.append(aid)
        self.events.append("META")
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
        finally:
            self.inflight -= 1
        answer = self.meta.get(aid, httpx.Response(404, text="unknown"))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def add_attachment(self, aid: str, name: str, ident: int = 1001, link_title: str | None = None) -> dict:
        """Real ALM format: the link title is the attachment URI; the name lives in the attachment metadata."""
        uri = att_uri(aid)
        self.meta[aid] = httpx.Response(
            200, json={"dcterms:identifier": ident, "dcterms:title": f"{ident}: {name}", "dcterms:format": "text/plain"}
        )
        link = {"rdf:resource": uri, "dcterms:title": uri if link_title is None else link_title}
        self.item.setdefault(LINK, [])
        if isinstance(self.item[LINK], list):
            self.item[LINK].append(link)
        return link

    def _post(self, request):
        self.events.append("POST")
        self.posts.append(request)
        if self.post_queue:
            return self.post_queue.pop(0)
        return self.upload_response

    def _put(self, request):
        self.puts.append(request)
        if isinstance(self.put_response, Exception):
            raise self.put_response
        return self.put_response

    def sequence(self) -> list[str]:
        """Methods of every request except the form login, in order."""
        return [c.request.method for c in self.router.calls if not c.request.url.path.endswith("/j_security_check")]

    def network_calls(self) -> list:
        return [c for c in self.router.calls if not c.request.url.path.endswith("/j_security_check")]


@pytest.fixture
def alm(w2_router) -> Upload:
    return Upload(w2_router)


def multipart(request: httpx.Request) -> tuple[str, str, bytes]:
    """(filename, part content-type, bytes) of the single file part of a multipart request."""
    ctype = request.headers["content-type"]
    assert ctype.startswith("multipart/form-data")
    boundary = ctype.split("boundary=")[1].strip('"').encode()
    parts = [p for p in request.content.split(b"--" + boundary) if b"filename=" in p]
    assert len(parts) == 1
    head, _, rest = parts[0].partition(b"\r\n\r\n")
    head_text = head.decode("utf-8")
    filename = unquote(re.search(r'filename="([^"]*)"', head_text).group(1))
    mime = re.search(r"(?im)^content-type:\s*(\S+)", head_text).group(1)
    return filename, mime, rest[:-2] if rest.endswith(b"\r\n") else rest


def write(d: Path, name: str, data: bytes = b"hello upload\n") -> Path:
    p = d / name
    p.write_bytes(data)
    return p


# ======================================================================
# 1. success: .txt and .docx, exact sequence, project id, ETag, links
# ======================================================================
async def test_upload_txt_runs_get_then_post_then_put_and_returns_the_attachment(alm, updir):
    f = write(updir, "teste.txt", b"x" * 22)
    result = await server.upload_attachment("100", str(f))
    assert alm.sequence() == ["GET", "POST", "PUT"]
    assert result["id"] == 145407
    assert result["name"] == "teste.txt"
    assert result["uri"] == NEW_URI
    assert result["size"] == 22
    assert result["type"] == "text/plain"
    assert result["linked"] is True


async def test_upload_docx_sends_the_ooxml_mime_filename_and_identical_bytes(alm, updir):
    data = b"PK\x03\x04" + bytes(range(256)) * 8 + b"\x00\xff"
    f = write(updir, "relatorio.docx", data)
    alm.upload_response = httpx.Response(200, text=upload_html(name="relatorio.docx", size=len(data), mime=DOCX_MIME))
    result = await server.upload_attachment("100", str(f))
    filename, mime, content = multipart(alm.posts[0])
    assert filename == "relatorio.docx"
    assert mime == DOCX_MIME
    assert content == data
    assert result["type"] == DOCX_MIME
    assert result["size"] == len(data)


@pytest.mark.parametrize(
    ("label", "data"),
    [("ctrl_z", b"AB\x1aCD" * 50), ("crlf", b"line1\r\nline2\r\n\r\nend")],
)
async def test_bytes_that_break_text_mode_are_sent_identically(alm, updir, label, data):
    """Guard (already green on Linux): 0x1a truncates and CRLF is rewritten on Windows text mode."""
    f = write(updir, f"{label}.docx", data)
    alm.upload_response = httpx.Response(200, text=upload_html(name=f.name, size=len(data), mime=DOCX_MIME))
    await server.upload_attachment("100", str(f))
    assert multipart(alm.posts[0])[2] == data


@pytest.fixture
def open_flags(monkeypatch):
    """Records the flags of every os.open (as seen from attachments); 0x8000 is stripped before the real call."""
    seen: list[int] = []
    real = os.open

    def spy(path, flags, *args, **kwargs):
        seen.append(flags)
        return real(path, flags & ~0x8000, *args, **kwargs)

    monkeypatch.setattr(attachments.os, "open", spy)
    return seen


async def test_upload_opens_the_file_with_o_binary_when_the_platform_has_it(alm, updir, monkeypatch, open_flags):
    """RED: _read_upload ORs no os.O_BINARY, so Windows opens in text mode (cuts at 0x1a)."""
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)  # simulates Windows
    f = write(updir, "a.txt", b"AB\x1aCD")
    await server.upload_attachment("100", str(f))
    assert open_flags, "os.open was not used to read the upload"
    assert all(fl & 0x8000 for fl in open_flags)


async def test_upload_without_o_binary_on_posix_passes_only_existing_flags(alm, updir, monkeypatch, open_flags):
    """Guard (green on Linux): without os.O_BINARY the upload works and no 0x8000 bit is invented."""
    monkeypatch.delattr(os, "O_BINARY", raising=False)
    f = write(updir, "a.txt", b"AB\x1aCD")
    result = await server.upload_attachment("100", str(f))
    assert result["linked"] is True
    assert open_flags
    assert not any(fl & 0x8000 for fl in open_flags)


async def test_upload_posts_to_the_service_with_the_project_id_of_the_work_item_and_multiple_true(alm, updir):
    await server.upload_attachment("100", str(write(updir, "a.txt")))
    params = alm.posts[0].url.params
    assert params["projectId"] == PA_UUID
    assert params["multiple"] == "true"
    assert "category" not in params
    assert alm.posts[0].url.path.endswith("IAttachmentRestService/")


async def test_upload_link_put_uses_the_etag_in_if_match_and_a_partial_property_update(alm, updir):
    await server.upload_attachment("100", str(write(updir, "a.txt")))
    put = alm.puts[0]
    assert put.headers["If-Match"] == ETAG
    assert put.url.params["oslc.properties"] == LINK
    body = json.loads(put.content)
    assert body[LINK] == [{"rdf:resource": NEW_URI}]


async def test_upload_keeps_the_existing_attachment_links_and_appends_the_new_one(w2_router, updir):
    old = [
        {"rdf:resource": att_uri("_OLD1"), "dcterms:title": "1001: old1.txt"},
        {"rdf:resource": att_uri("_OLD2"), "dcterms:title": "1002: old2.txt"},
    ]
    alm = Upload(w2_router, existing=old)
    await server.upload_attachment("100", str(write(updir, "new.txt")))
    links = json.loads(alm.puts[0].content)[LINK]
    assert links[:2] == old
    assert links[-1] == {"rdf:resource": NEW_URI}
    assert len(links) == 3


async def test_upload_returns_exactly_the_documented_keys(alm, updir):
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert {"id", "name", "uri", "size", "type", "linked"} <= set(result)


# ======================================================================
# 2. upload response parsing
# ======================================================================
@pytest.mark.parametrize(
    "text",
    [
        '<html><body><textarea>{"files": []}</textarea></body></html>',
        '<html><body><textarea>{"files": [{"name": "a.txt", "id": 1}]}</textarea></body></html>',
        '<html><body><textarea>{"nofiles": 1}</textarea></body></html>',
        "<html><body>Upload done</body></html>",
        "<html><body><textarea>{not json</textarea></body></html>",
        "",
    ],
    ids=["empty-files", "no-url", "no-files-key", "no-textarea", "invalid-json", "empty-body"],
)
async def test_unreadable_upload_response_raises_and_never_links(alm, updir, text):
    alm.upload_response = httpx.Response(200, text=text, headers={"Content-Type": "text/html"})
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert alm.puts == []


# ======================================================================
# 3. link failure after upload: orphan reported, no re-upload
# ======================================================================
@pytest.mark.parametrize("status", [409, 412, 500])
async def test_link_failure_names_the_orphan_uri_and_does_not_resend_the_file(w2_router, updir, status):
    alm = Upload(w2_router, put_response=httpx.Response(status, text="boom"))
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    msg = str(exc.value)
    assert NEW_URI in msg
    assert re.search(r"(?i)not linked|unlinked|without (a )?link|orphan|sem liga|órfão", msg)
    assert len(alm.posts) == 1


# ======================================================================
# 4. confinement
# ======================================================================
async def test_without_elm_upload_dir_it_refuses_before_reading_the_file_or_the_network(w2_router, tmp_path):
    f = write(tmp_path, "a.txt")
    with pytest.raises(ToolError, match="ELM_UPLOAD_DIR"):
        await server.upload_attachment("100", str(f))
    assert len(w2_router.calls) == 0


async def test_refusal_without_elm_upload_dir_never_opens_the_file(w2_router, tmp_path, monkeypatch):
    f = write(tmp_path, "a.txt")
    opened = _spy_opens(monkeypatch, f)
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(f))
    assert opened == []


async def test_path_with_dotdot_escaping_the_upload_dir_is_refused(alm, updir):
    outside = write(updir.parent, "secret.txt")
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(updir / ".." / outside.name))
    assert alm.network_calls() == []


async def test_absolute_path_outside_the_upload_dir_is_refused(alm, updir):
    outside = write(updir.parent, "secret.txt")
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(outside))
    assert alm.network_calls() == []


async def test_symlink_inside_the_upload_dir_pointing_outside_is_refused(alm, updir):
    outside = write(updir.parent, "secret.txt")
    link = updir / "innocent.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not available")
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(link))
    assert alm.network_calls() == []


async def test_file_inside_a_subdirectory_of_the_upload_dir_is_accepted(alm, updir):
    sub = updir / "sub"
    sub.mkdir()
    result = await server.upload_attachment("100", str(write(sub, "a.txt")))
    assert result["linked"] is True


async def test_upload_dir_given_with_a_dotdot_segment_still_accepts_files_inside_it(alm, updir, monkeypatch):
    monkeypatch.setenv("ELM_UPLOAD_DIR", str(updir / "sub" / ".."))
    (updir / "sub").mkdir()
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["linked"] is True


# ======================================================================
# 5. only a readable regular file
# ======================================================================
async def test_missing_file_is_refused_without_network(alm, updir):
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(updir / "nope.txt"))
    assert alm.network_calls() == []


async def test_directory_is_refused_without_network(alm, updir):
    (updir / "adir").mkdir()
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(updir / "adir"))
    assert alm.network_calls() == []


@POSIX_ONLY
async def test_fifo_is_refused_without_network_and_without_opening_it(alm, updir):
    fifo = updir / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(fifo))
    assert alm.network_calls() == []


@POSIX_ONLY
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads everything")
async def test_unreadable_file_is_refused_without_network(alm, updir):
    f = write(updir, "locked.txt")
    f.chmod(0o000)
    try:
        with pytest.raises(ToolError):
            await server.upload_attachment("100", str(f))
    finally:
        f.chmod(0o600)
    assert alm.network_calls() == []


# ======================================================================
# 6. size limit, checked before reading
# ======================================================================
def _spy_opens(monkeypatch, target: Path) -> list:
    """Record every attempt to open/read ``target`` through the usual Python entry points."""
    opened: list = []
    real = {
        "builtins.open": builtins.open,
        "io.open": io.open,
        "Path.open": Path.open,
        "Path.read_bytes": Path.read_bytes,
        "Path.read_text": Path.read_text,
        "os.open": os.open,
    }

    def hit(p) -> None:
        with contextlib.suppress(TypeError, ValueError, OSError):
            if Path(os.fspath(p)).resolve() == target.resolve():
                opened.append(str(p))

    def w_open(file, *a, **k):
        hit(file)
        return real["builtins.open"](file, *a, **k)

    def w_ioopen(file, *a, **k):
        hit(file)
        return real["io.open"](file, *a, **k)

    def w_pathopen(self, *a, **k):
        hit(self)
        return real["Path.open"](self, *a, **k)

    def w_rb(self, *a, **k):
        hit(self)
        return real["Path.read_bytes"](self, *a, **k)

    def w_rt(self, *a, **k):
        hit(self)
        return real["Path.read_text"](self, *a, **k)

    def w_osopen(path, *a, **k):
        hit(path)
        return real["os.open"](path, *a, **k)

    monkeypatch.setattr(builtins, "open", w_open)
    monkeypatch.setattr(io, "open", w_ioopen)
    monkeypatch.setattr(Path, "open", w_pathopen)
    monkeypatch.setattr(Path, "read_bytes", w_rb)
    monkeypatch.setattr(Path, "read_text", w_rt)
    monkeypatch.setattr(os, "open", w_osopen)
    return opened


async def test_file_above_elm_max_upload_mb_is_refused_before_reading_it(alm, updir, monkeypatch):
    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", "0.001")  # ~1048 bytes
    f = write(updir, "big.bin", b"z" * 2000)
    opened = _spy_opens(monkeypatch, f)
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(f))
    assert opened == []
    assert alm.network_calls() == []


async def test_file_below_elm_max_upload_mb_is_accepted(alm, updir, monkeypatch):
    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", "0.001")
    result = await server.upload_attachment("100", str(write(updir, "small.txt", b"z" * 500)))
    assert result["linked"] is True


async def test_default_limit_is_10_mb_and_checks_the_size_without_reading(alm, updir, monkeypatch):
    f = updir / "huge.bin"
    with f.open("wb") as fh:  # sparse: only stat knows it is big
        fh.truncate(11 * 1024 * 1024)
    opened = _spy_opens(monkeypatch, f)
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(f))
    assert opened == []
    assert alm.network_calls() == []


@pytest.mark.parametrize("value", ["abc", "0", "-5", "nan", ""])
async def test_invalid_or_non_positive_limit_falls_back_to_the_10_mb_default(alm, updir, monkeypatch, value):
    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", value)
    small = write(updir, "small.txt", b"z" * 2000)  # 0 / negative taken literally would refuse this
    assert (await server.upload_attachment("100", str(small)))["linked"] is True
    huge = updir / "huge.bin"
    with huge.open("wb") as fh:
        fh.truncate(11 * 1024 * 1024)
    with pytest.raises(ToolError):  # and the default 10 still caps
        await server.upload_attachment("100", str(huge))


# ======================================================================
# 7. file name
# ======================================================================
async def _sent_name(alm: Upload, updir: Path, file_name: str = "orig.txt", name: str | None = None) -> str:
    f = write(updir, file_name)
    if name is None:
        await server.upload_attachment("100", str(f))
    else:
        await server.upload_attachment("100", str(f), name)
    return multipart(alm.posts[0])[0]


async def test_explicit_name_wins_over_the_file_name(alm, updir):
    assert await _sent_name(alm, updir, "orig.txt", name="custom.txt") == "custom.txt"


async def test_default_name_is_the_base_name_of_the_path(alm, updir):
    assert await _sent_name(alm, updir, "orig.txt") == "orig.txt"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("a/b/c.docx", "c.docx"),
        ("..\\x.docx", "x.docx"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\d\\e.txt", "e.txt"),
    ],
)
async def test_explicit_name_keeps_only_the_base_name(alm, updir, given, expected):
    assert await _sent_name(alm, updir, "orig.txt", name=given) == expected


async def test_control_characters_are_removed_from_the_name(alm, updir):
    assert await _sent_name(alm, updir, "orig.txt", name="a\x00b\r\nc\x1f\x7f.txt") == "abc.txt"


@pytest.mark.parametrize("bad", ["dir/", "\x00\x01\x02", "..\\"])
async def test_name_that_ends_up_empty_is_refused_without_network(alm, updir, bad):
    f = write(updir, "orig.txt")
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(f), bad)
    assert alm.network_calls() == []


@pytest.mark.parametrize("blank", ["", "   ", "\t"], ids=["empty", "spaces", "tab"])
async def test_blank_name_counts_as_not_given_and_uses_the_file_base_name(alm, updir, blank):
    assert await _sent_name(alm, updir, "orig.txt", name=blank) == "orig.txt"


async def test_accent_and_space_in_the_name_are_preserved(alm, updir):
    assert await _sent_name(alm, updir, "orig.txt", name="relatório ação final.docx") == "relatório ação final.docx"


@pytest.mark.parametrize("char", ["a", "á", "日"], ids=["1-byte", "2-byte", "3-byte"])
async def test_name_longer_than_255_utf8_bytes_is_limited_never_cutting_a_character(alm, updir, char):
    sent = await _sent_name(alm, updir, "orig.txt", name=char * 300 + ".txt")
    assert 0 < len(sent.encode("utf-8")) <= 255
    assert sent.encode("utf-8").decode("utf-8") == sent  # whole characters only
    assert set(sent.removesuffix(".txt")) <= {char}


async def test_name_of_exactly_255_bytes_is_not_changed(alm, updir):
    name = "n" * 251 + ".txt"
    assert len(name.encode()) == 255
    assert await _sent_name(alm, updir, "orig.txt", name=name) == name


# ======================================================================
# 8. content type
# ======================================================================
@pytest.mark.parametrize(
    ("file_name", "expected"),
    [
        ("a.txt", "text/plain"),
        ("a.docx", DOCX_MIME),
        ("a.zzqq", "application/octet-stream"),
        ("noext", "application/octet-stream"),
    ],
)
async def test_content_type_comes_from_the_extension_with_octet_stream_fallback(alm, updir, file_name, expected):
    await server.upload_attachment("100", str(write(updir, file_name)))
    assert multipart(alm.posts[0])[1] == expected


async def test_content_type_is_deduced_from_the_explicit_name_when_given(alm, updir):
    await server.upload_attachment("100", str(write(updir, "orig.zzqq")), "doc.docx")
    assert multipart(alm.posts[0])[1] == DOCX_MIME


@pytest.fixture
def no_os_mime(monkeypatch):
    """Simulates an OS (e.g. Windows CI) whose mimetypes registry knows no extension."""
    import mimetypes

    monkeypatch.setattr(mimetypes, "guess_type", lambda *a, **k: (None, None))


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
FIXED_TABLE = [
    ("a.docx", DOCX_MIME),
    ("a.xlsx", XLSX_MIME),
    ("a.pptx", PPTX_MIME),
    ("a.pdf", "application/pdf"),
    ("a.txt", "text/plain"),
    ("a.md", "text/markdown"),
    ("a.csv", "text/csv"),
    ("a.json", "application/json"),
    ("a.zip", "application/zip"),
    ("a.png", "image/png"),
    ("a.jpg", "image/jpeg"),
    ("a.jpeg", "image/jpeg"),
    ("a.gif", "image/gif"),
    ("a.svg", "image/svg+xml"),
    ("a.html", "text/html"),
]


@pytest.mark.parametrize(("file_name", "expected"), FIXED_TABLE)
async def test_fixed_table_gives_the_type_when_the_os_registry_knows_nothing(
    alm, updir, no_os_mime, file_name, expected
):
    await server.upload_attachment("100", str(write(updir, file_name)))
    assert multipart(alm.posts[0])[1] == expected


async def test_xml_is_an_xml_type_not_octet_stream_when_the_os_registry_knows_nothing(alm, updir, no_os_mime):
    await server.upload_attachment("100", str(write(updir, "a.xml")))
    assert multipart(alm.posts[0])[1] in ("application/xml", "text/xml")


@pytest.mark.parametrize(
    ("file_name", "expected"), [("A.DOCX", DOCX_MIME), ("R.PdF", "application/pdf"), ("X.JPG", "image/jpeg")]
)
async def test_fixed_table_ignores_extension_case_without_os_registry(alm, updir, no_os_mime, file_name, expected):
    await server.upload_attachment("100", str(write(updir, file_name)))
    assert multipart(alm.posts[0])[1] == expected


async def test_fixed_table_wins_over_the_os_registry(alm, updir, monkeypatch):
    import mimetypes

    monkeypatch.setattr(mimetypes, "guess_type", lambda *a, **k: ("application/x-os-says-otherwise", None))
    await server.upload_attachment("100", str(write(updir, "a.docx")))
    assert multipart(alm.posts[0])[1] == DOCX_MIME


async def test_extension_outside_the_table_uses_the_os_registry(alm, updir, monkeypatch):
    import mimetypes

    monkeypatch.setattr(mimetypes, "guess_type", lambda *a, **k: ("application/x-foo", None))
    await server.upload_attachment("100", str(write(updir, "a.foo")))
    assert multipart(alm.posts[0])[1] == "application/x-foo"


@pytest.mark.parametrize("file_name", ["a.zzzq", "noext"])
async def test_unknown_everywhere_falls_back_to_octet_stream(alm, updir, no_os_mime, file_name):
    await server.upload_attachment("100", str(write(updir, file_name)))
    assert multipart(alm.posts[0])[1] == "application/octet-stream"


async def test_explicit_name_extension_picks_the_type_without_os_registry(alm, updir, no_os_mime):
    await server.upload_attachment("100", str(write(updir, "orig.zzqq")), "doc.docx")
    assert multipart(alm.posts[0])[1] == DOCX_MIME


# ======================================================================
# 9. duplicate name
# ======================================================================
async def test_same_name_attachment_is_still_sent_and_flagged(alm, updir):
    # REWRITTEN (live acceptance): the link title is the attachment URI; the name comes from the metadata GET.
    alm.add_attachment("_OLD1", "report.docx", 1001)
    result = await server.upload_attachment("100", str(write(updir, "report.docx")))
    assert result["same_name_exists"] is True
    assert len(alm.posts) == 1
    assert len(alm.puts) == 1


async def test_same_name_is_true_only_for_the_name_present_among_two_attachments(alm, updir):
    alm.add_attachment("_A", "a.txt", 1001)
    alm.add_attachment("_B", "b.txt", 1002)
    assert (await server.upload_attachment("100", str(write(updir, "a.txt"))))["same_name_exists"] is True
    assert (await server.upload_attachment("100", str(write(updir, "c.txt"))))["same_name_exists"] is False


async def test_return_always_has_same_name_exists_false_when_no_match(alm, updir):
    alm.add_attachment("_A", "a.txt")
    result = await server.upload_attachment("100", str(write(updir, "c.txt")))
    assert "same_name_exists" in result
    assert result["same_name_exists"] is False


async def test_same_name_is_none_above_100_attachments_and_reads_at_most_100_metadata(alm, updir):
    for i in range(101):
        alm.add_attachment(f"_N{i}", f"f{i}.txt", 2000 + i)
    result = await server.upload_attachment("100", str(write(updir, "f0.txt")))
    assert result["same_name_exists"] is None
    assert len(alm.meta_hits) <= 100
    assert len(alm.posts) == 1
    assert len(alm.puts) == 1


@pytest.mark.parametrize(
    "failure",
    [httpx.Response(500, text="boom"), httpx.ReadTimeout("slow")],
    ids=["http-500", "timeout"],
)
async def test_same_name_is_none_when_a_metadata_read_fails_but_the_upload_happens(alm, updir, failure):
    alm.add_attachment("_A", "a.txt", 1001)
    alm.add_attachment("_B", "b.txt", 1002)
    alm.meta["_B"] = failure
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["same_name_exists"] is None
    assert len(alm.posts) == 1
    assert len(alm.puts) == 1


async def test_metadata_reads_happen_before_the_upload_post(alm, updir):
    alm.add_attachment("_A", "a.txt", 1001)
    alm.add_attachment("_B", "b.txt", 1002)
    await server.upload_attachment("100", str(write(updir, "c.txt")))
    assert alm.events.count("META") == 2
    assert alm.events.index("POST") > max(i for i, e in enumerate(alm.events) if e == "META")


async def test_metadata_reads_run_concurrently_with_at_most_8_in_flight(alm, updir):
    alm.delay = 0.02
    for i in range(30):
        alm.add_attachment(f"_C{i}", f"f{i}.txt", 3000 + i)
    await server.upload_attachment("100", str(write(updir, "zzz.txt")))
    assert len(alm.meta_hits) == 30
    assert 2 <= alm.peak <= 8


async def test_same_name_comparison_is_case_sensitive(alm, updir):
    alm.add_attachment("_A", "A.TXT", 1001)
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["same_name_exists"] is False


async def test_same_name_compares_the_cleaned_name_not_the_raw_one(alm, updir):
    alm.add_attachment("_A", "a.txt", 1001)
    result = await server.upload_attachment("100", str(write(updir, "orig.bin")), "a\x00\x07.txt")
    assert result["same_name_exists"] is True


async def test_same_name_strips_the_id_prefix_of_the_metadata_title(alm, updir):
    alm.add_attachment("_A", "x.txt", 42)
    alm.meta["_A"] = httpx.Response(200, json={"dcterms:identifier": 42, "dcterms:title": "42: x.txt"})
    result = await server.upload_attachment("100", str(write(updir, "x.txt")))
    assert result["same_name_exists"] is True


async def test_link_title_is_not_used_as_the_attachment_name(alm, updir):
    alm.add_attachment("_A", "z.txt", 1001, link_title="a.txt")
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["same_name_exists"] is False


async def test_item_without_attachments_is_false_and_reads_no_metadata(alm, updir):
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["same_name_exists"] is False
    assert alm.meta_hits == []


async def test_a_single_link_as_object_not_list_works(alm, updir):
    link = alm.add_attachment("_A", "a.txt", 1001)
    alm.item[LINK] = link
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["same_name_exists"] is True
    assert alm.meta_hits == ["_A"]


# ======================================================================
# 10. re-authentication
# ======================================================================
async def test_401_on_the_upload_post_relogs_once_and_resends_once(alm, updir):
    alm.post_queue = [httpx.Response(401, text="expired")]
    data = b"payload-after-relogin"
    result = await server.upload_attachment("100", str(write(updir, "a.txt", data)))
    assert result["linked"] is True
    assert len(alm.posts) == 2
    assert alm.login.call_count == 2  # the initial login of get_client + exactly one relogin
    assert multipart(alm.posts[1])[2] == data  # the resend carries the full body
    assert len(alm.puts) == 1


async def test_second_401_on_the_upload_post_is_an_error_after_a_single_resend(alm, updir):
    alm.upload_response = httpx.Response(401, text="expired")
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert len(alm.posts) == 2
    assert alm.login.call_count == 2  # the initial login of get_client + exactly one relogin
    assert alm.puts == []


async def test_empty_200_on_the_initial_work_item_read_reauthenticates(alm, updir):
    alm.get_queue = [httpx.Response(200, text="", headers={"ETag": ETAG})]
    result = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert result["linked"] is True
    assert alm.login.call_count == 2  # the initial login of get_client + exactly one relogin
    assert len(alm.gets) == 2
    assert len(alm.posts) == 1


# ======================================================================
# 11. origin
# ======================================================================
async def test_attachment_url_on_another_origin_is_refused_and_never_linked_or_requested(alm, updir):
    bad = f"{FOREIGN}/ccm/resource/itemOid/com.ibm.team.workitem.Attachment/_X"
    alm.upload_response = httpx.Response(200, text=upload_html(url=bad))
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert alm.puts == []
    assert alm.foreign.call_count == 0


# ======================================================================
# 12. secrets
# ======================================================================
async def test_error_message_has_no_absolute_local_path_nor_auth_headers(alm, updir):
    alm.upload_response = httpx.Response(500, text="server exploded")
    f = write(updir, "a.txt")
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(f))
    msg = str(exc.value)
    assert str(updir) not in msg
    assert str(f) not in msg
    assert not re.search(r"(?i)authorization|cookie|x-jazz-csrf|not-a-real-password", msg)


async def test_link_failure_message_has_no_absolute_local_path(w2_router, updir):
    Upload(w2_router, put_response=httpx.Response(412, text="stale"))
    f = write(updir, "a.txt")
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(f))
    assert str(updir) not in str(exc.value)


async def test_refusal_messages_show_only_the_base_name_of_the_local_file(alm, updir, monkeypatch):
    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", "0.001")
    f = write(updir, "big.bin", b"z" * 2000)
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(f))
    assert str(updir) not in str(exc.value)


async def test_result_and_logs_carry_no_absolute_local_path(alm, updir, caplog):
    caplog.set_level("DEBUG")
    f = write(updir, "a.txt")
    result = await server.upload_attachment("100", str(f))
    assert str(updir) not in json.dumps(result)
    assert str(updir) not in caplog.text
    assert not re.search(r"(?i)authorization|j_password|not-a-real-password", caplog.text)


# ======================================================================
# 13. registration and contract
# ======================================================================
async def test_upload_attachment_is_registered_as_a_write_tool():
    tools = {t.name: t for t in await server.mcp.list_tools()}
    tool = tools["upload_attachment"]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is False


async def test_contract_snapshot_lists_upload_attachment_as_a_write_tool_with_its_parameters():
    snap = json.loads((Path(__file__).parent / "contract" / "tools.snapshot.json").read_text(encoding="utf-8"))
    entry = {t["name"]: t for t in snap["tools"]}["upload_attachment"]
    assert entry["read_only"] is False
    params = {p["name"]: p for p in entry["parameters"]}
    assert list(params) == ["id", "path", "name"]
    assert params["id"]["required"] is True
    assert params["path"]["required"] is True
    assert params["name"]["required"] is False


# ======================================================================
# 10. Robustez (G5, rodada 1) - SPEC "Robustez (G5, rodada 1)"
# ======================================================================
SECRET = b"TOP-SECRET-OUTSIDE-BYTES"


def _swap_after_validation(monkeypatch, action) -> None:
    """Run ``action()`` right after the validation (``_upload_source``) accepted the path: a deterministic TOCTOU."""
    from elm_mcp import attachments

    real = attachments._upload_source

    def wrapped(path):
        result = real(path)
        action()
        return result

    monkeypatch.setattr(attachments, "_upload_source", wrapped)


@POSIX_ONLY
async def test_file_swapped_for_a_symlink_after_validation_never_sends_the_outside_bytes(
    alm, updir, tmp_path, monkeypatch
):
    out = tmp_path / "out"
    out.mkdir()
    secret = write(out, "secret.txt", SECRET)
    target = write(updir, "swap.txt", b"x")

    def swap():
        target.unlink()
        target.symlink_to(secret)

    _swap_after_validation(monkeypatch, swap)
    with contextlib.suppress(ToolError):
        await server.upload_attachment("100", str(target))
    assert all(SECRET not in post.content for post in alm.posts)


class _ReadSpy:
    """Wraps a binary file object recording how many bytes each read hands back."""

    def __init__(self, fh, log: list):
        self._fh, self._log = fh, log

    def read(self, *a, **k):
        data = self._fh.read(*a, **k)
        self._log.append(len(data))
        return data

    def __enter__(self):
        self._fh.__enter__()
        return self

    def __exit__(self, *a):
        return self._fh.__exit__(*a)

    def __getattr__(self, attr):
        return getattr(self._fh, attr)


def _spy_reads(monkeypatch, target: Path) -> list:
    log: list = []
    real_open, real_fdopen, real_read = io.open, os.fdopen, os.read

    def w_open(file, *a, **k):
        fh = real_open(file, *a, **k)
        is_target = isinstance(file, (str, os.PathLike)) and Path(os.fspath(file)).name == target.name
        return _ReadSpy(fh, log) if is_target else fh

    def w_pathopen(self, *a, **k):
        return w_open(self, *a, **k)

    def w_fdopen(fd, *a, **k):
        return _ReadSpy(real_fdopen(fd, *a, **k), log)

    def w_read(fd, n):
        data = real_read(fd, n)
        log.append(len(data))
        return data

    monkeypatch.setattr(builtins, "open", w_open)
    monkeypatch.setattr(io, "open", w_open)
    monkeypatch.setattr(Path, "open", w_pathopen)
    monkeypatch.setattr(os, "fdopen", w_fdopen)
    monkeypatch.setattr(os, "read", w_read)
    return log


async def test_file_that_grows_after_the_stat_is_refused_and_never_read_beyond_limit_plus_one(alm, updir, monkeypatch):
    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", "1")
    limit = 1024 * 1024
    target = write(updir, "grow.txt", b"x" * 10)

    def grow():
        target.write_bytes(b"y" * (limit + 2 * 1024 * 1024))

    _swap_after_validation(monkeypatch, grow)
    log = _spy_reads(monkeypatch, target)
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(target))
    assert alm.posts == []
    assert sum(log) <= limit + 1


# --- deny by default -----------------------------------------------------------------------------
async def test_without_elm_upload_dir_the_cwd_is_not_an_implicit_root(w2_router, tmp_path, monkeypatch):
    f = write(tmp_path, "a.txt")
    monkeypatch.chdir(tmp_path)
    for given in (str(f), "a.txt"):
        with pytest.raises(ToolError, match="disabled"):
            await server.upload_attachment("100", given)
    assert len(w2_router.calls) == 0


# --- work item without project area / ETag -------------------------------------------------------
async def test_work_item_without_any_project_area_is_refused_before_the_upload(alm, updir):
    del alm.item["rtc_cm:projectArea"], alm.item["process:projectArea"]
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert alm.posts == []


async def test_work_item_with_only_process_project_area_uploads_with_that_project_id(alm, updir):
    del alm.item["rtc_cm:projectArea"]
    await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert f"projectId={PA_UUID}" in str(alm.posts[0].url)


async def test_work_item_without_etag_is_refused_before_the_upload(alm, updir):
    alm.get_queue.append(httpx.Response(200, json=alm.item))
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert alm.posts == []


# --- network failure while linking ---------------------------------------------------------------
@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.ConnectError("down")], ids=["timeout", "connect"])
async def test_network_failure_while_linking_names_the_orphan_and_says_not_linked(alm, updir, error):
    alm.put_response = error
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert NEW_URI in str(exc.value)
    assert "not linked" in str(exc.value)
    assert len(alm.posts) == 1


# --- upload response parser ----------------------------------------------------------------------
def _textarea(raw_json: str) -> httpx.Response:
    return httpx.Response(
        200, text=f"<html><body><textarea>{raw_json}</textarea></body></html>", headers={"Content-Type": "text/html"}
    )


def _linked(alm: Upload) -> list[str]:
    body = json.loads(alm.puts[-1].content)
    return [ref["rdf:resource"] for ref in body[LINK]]


async def test_raw_json_with_escaped_quote_and_closing_textarea_in_the_file_name_is_parsed(alm, updir):
    entry = {"name": 'a"b</textarea>c.txt', "id": 1, "size": 3, "type": "text/plain", "url": NEW_URI}
    alm.upload_response = _textarea(json.dumps({"files": [entry]}))
    await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert _linked(alm) == [NEW_URI]


async def test_raw_json_is_read_before_html_entities_are_undone(alm, updir):
    url = NEW_URI + "?x=a&amp;b"
    entry = {"name": "a&amp;b.txt", "id": 1, "size": 3, "type": "text/plain", "url": url}
    alm.upload_response = _textarea(json.dumps({"files": [entry]}))
    await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert _linked(alm) == [url]


async def test_json_with_html_entities_is_still_accepted(alm, updir):
    entry = {"name": "a.txt", "id": 1, "size": 3, "type": "text/plain", "url": NEW_URI}
    alm.upload_response = _textarea(json.dumps({"files": [entry]}).replace('"', "&quot;"))
    await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert _linked(alm) == [NEW_URI]


async def test_unreadable_answer_after_the_upload_mentions_orphan_and_the_sent_name(alm, updir):
    alm.upload_response = _textarea("{not json")
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(write(updir, "relatorio.txt")), "enviado.txt")
    assert "orphan" in str(exc.value)
    assert "enviado.txt" in str(exc.value)
    assert alm.puts == []


# --- path resolution failures never leak the absolute path -----------------------------------------
@POSIX_ONLY
async def test_circular_symlink_inside_the_upload_dir_shows_only_the_base_name(alm, updir):
    loop = updir / "loop.txt"
    loop.symlink_to(loop)
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(loop))
    assert str(updir) not in str(exc.value)
    assert "loop.txt" in str(exc.value)
    assert alm.network_calls() == []


async def test_oserror_while_resolving_the_path_shows_only_the_base_name(alm, updir, monkeypatch):
    f = write(updir, "f.txt")
    real_resolve, real_realpath = Path.resolve, os.path.realpath

    def boom(p):
        raise OSError(5, "Input/output error", os.fspath(p))

    def resolve(self, *a, **k):
        return boom(self) if self.name == "f.txt" else real_resolve(self, *a, **k)

    def realpath(p, *a, **k):
        return boom(p) if os.path.basename(os.fspath(p)) == "f.txt" else real_realpath(p, *a, **k)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(os.path, "realpath", realpath)
    with pytest.raises(ToolError) as exc:
        await server.upload_attachment("100", str(f))
    assert str(updir) not in str(exc.value)
    assert "f.txt" in str(exc.value)
    assert alm.network_calls() == []


# --- name: Cf characters and dot-only names -------------------------------------------------------
async def test_bidi_override_and_zero_width_characters_are_removed_from_the_name(alm, updir):
    assert await _sent_name(alm, updir, "orig.txt", name="a\u202eb\u200bc.txt") == "abc.txt"


@pytest.mark.parametrize("bad", ["...", ".", ".."])
async def test_name_made_only_of_dots_is_refused_without_network(alm, updir, bad):
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(write(updir, "orig.txt")), bad)
    assert alm.network_calls() == []


# ======================================================================
# 11. Defesa em profundidade do upload_attachment (G5): cada camada sozinha
# ======================================================================
HAS_PROC_FD = os.path.isdir("/proc/self/fd")


def _no_proc_check(monkeypatch) -> None:
    """Turn off the ``/proc/self/fd`` real-path check (islink says False for it); other paths unchanged."""
    real = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: False if str(p).startswith("/proc/self/fd") else real(p))


@POSIX_ONLY
@pytest.mark.skipif(not HAS_PROC_FD, reason="needs /proc/self/fd")
async def test_intermediate_directory_swapped_for_a_symlink_is_refused_as_outside_the_upload_dir(
    alm, updir, tmp_path, monkeypatch
):
    out = tmp_path / "out"
    out.mkdir()
    write(out, "f.txt", SECRET)
    sub = updir / "sub"
    sub.mkdir()
    target = write(sub, "f.txt", b"inside")

    def swap():
        sub.rename(updir / "sub.orig")
        sub.symlink_to(out, target_is_directory=True)

    _swap_after_validation(monkeypatch, swap)
    with pytest.raises(ToolError, match="outside ELM_UPLOAD_DIR"):
        await server.upload_attachment("100", str(target))
    assert all(SECRET not in post.content for post in alm.posts)


@POSIX_ONLY
async def test_o_nofollow_alone_refuses_a_file_swapped_for_a_symlink(alm, updir, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    secret = write(out, "secret.txt", SECRET)
    target = write(updir, "swap.txt", b"x")

    def swap():
        target.unlink()
        target.symlink_to(secret)

    _no_proc_check(monkeypatch)
    _swap_after_validation(monkeypatch, swap)
    with pytest.raises(ToolError):
        await server.upload_attachment("100", str(target))
    assert alm.posts == []


@POSIX_ONLY
async def test_fifo_swapped_in_after_validation_is_refused_without_hanging(alm, updir, monkeypatch):
    target = write(updir, "pipe.txt", b"x")

    def swap():
        target.unlink()
        os.mkfifo(target)

    _swap_after_validation(monkeypatch, swap)
    try:
        with pytest.raises(ToolError, match="not a regular file"):
            await asyncio.wait_for(server.upload_attachment("100", str(target)), timeout=10)
    except asyncio.TimeoutError:
        pytest.fail("upload_attachment hung on a FIFO")
    assert alm.posts == []


def test_read_upload_never_asks_for_more_than_chunk_nor_reads_past_limit_plus_one(updir, monkeypatch):
    from types import SimpleNamespace

    from elm_mcp import attachments

    monkeypatch.setenv("ELM_MAX_UPLOAD_MB", "1")
    limit = attachments.max_upload_bytes()
    target = write(updir, "big.bin", b"z" * (limit + 3 * attachments._CHUNK))
    real_fstat, real_read = os.fstat, os.read
    asked: list[int] = []
    got: list[int] = []

    def fake_fstat(fd):  # the file "grew" after the size check: fstat reports it as empty
        return SimpleNamespace(st_mode=real_fstat(fd).st_mode, st_size=0)

    def spy_read(fd, n):
        asked.append(n)
        data = real_read(fd, n)
        got.append(len(data))
        return data

    monkeypatch.setattr(os, "fstat", fake_fstat)
    monkeypatch.setattr(os, "read", spy_read)
    with pytest.raises(ValueError, match="above the limit"):
        attachments._read_upload(target)
    assert asked and max(asked) <= attachments._CHUNK
    assert sum(got) <= limit + 1


async def test_a_link_to_another_host_is_never_fetched_and_the_upload_still_happens(alm, updir):
    alm.item.setdefault(LINK, []).append({"rdf:resource": "https://evil.example.org/a", "dcterms:title": "x"})
    r = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert alm.foreign.call_count == 0
    assert r["same_name_exists"] is None
    assert len(alm.posts) == 1


@pytest.mark.parametrize("bad", [{"dcterms:title": "x"}, "junk", 5, None, {"rdf:resource": 7}, {"rdf:resource": ""}])
async def test_malformed_attachment_links_make_the_name_check_unknown_but_never_block_the_upload(alm, updir, bad):
    alm.item[LINK] = [bad]
    r = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert r["same_name_exists"] is None
    assert len(alm.posts) == 1


@pytest.mark.parametrize("t", [5, ["a"], {"x": 1}, None])
async def test_non_text_attachment_metadata_title_never_breaks_the_upload(alm, updir, t):
    alm.add_attachment("_A", "a.txt", 1001)
    alm.meta["_A"] = httpx.Response(200, json={"dcterms:identifier": 1001, "dcterms:title": t})
    r = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert r["same_name_exists"] in (None, False)
    assert len(alm.posts) == 1


async def test_a_failing_metadata_read_does_not_leak_the_local_path_in_the_result(alm, updir):
    alm.add_attachment("_A", "a.txt", 1001)
    alm.meta["_A"] = httpx.Response(500, text="boom")
    r = await server.upload_attachment("100", str(write(updir, "a.txt")))
    assert str(updir) not in str(r)
