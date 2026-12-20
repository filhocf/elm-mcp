"""Work item attachments, read only (SPEC-ccm-interno, W5): list the metadata and download the content.

Both go through OSLC. The attachment URI answers metadata to ``Accept: application/json`` and the bytes to
``Accept: */*`` only (any other Accept is a 406). The download writes a LOCAL file, never the ALM. The file
name comes from the server, so only its base name is used and the write never leaves ``dest``. Because it
writes a local file with content the ALM controls, ``ELM_DOWNLOAD_DIR`` (optional) confines every destination
to one root, symlinks and ``..`` resolved.
"""

import asyncio
import contextlib
import html
import json
import math
import mimetypes
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import unquote

import httpx

from . import oslc
from .auth import session_state

ATTACHMENT_LINK = "rtc_cm:com.ibm.team.workitem.linktype.attachment.attachment"
DEFAULT_MAX_DOWNLOAD_MB = 50.0
DEFAULT_MAX_UPLOAD_MB = 10.0
DEFAULT_DOWNLOAD_TIMEOUT = 300.0
MAX_NAME_BYTES = 255
_CHUNK = 64 * 1024
# Bounded runs (RFC 5987: charset and language are short): an unbounded ``[^';]*`` re-read the rest of the header from
# every ``filename*=`` that has no quote after it (quadratic, #88).
_FILENAME_STAR = re.compile(r"filename\*\s{0,64}=\s{0,64}([^';]{0,64})'[^';]{0,64}'([^;]*)", re.IGNORECASE)
_FILENAME_PLAIN = re.compile(r'filename\s*=\s*(?:"([^"]*)"|([^;\s]*))', re.IGNORECASE)


async def _metadata(client: httpx.AsyncClient, ref) -> dict:
    uri = oslc._resource_uri(ref)
    if not uri:
        raise ValueError("an attachment link has no URI")
    data = (await oslc.fetch(client, "GET", uri, "list_attachments", headers=oslc._JSON_HEADERS)).json()
    if not isinstance(data, dict):
        raise ValueError(f"the attachment '{uri}' did not answer metadata")  # noqa: TRY004 - ValueError becomes a ToolError
    identifier = data.get("dcterms:identifier")
    listed = ref.get("dcterms:title") if isinstance(ref, dict) else None
    title = data.get("dcterms:title") or listed or ""
    prefix = f"{identifier}: "
    name = title[len(prefix) :] if identifier is not None and title.startswith(prefix) else title
    entry = {
        "uri": uri,
        "name": name,
        "identifier": identifier,
        "format": data.get("dcterms:format"),
        "creator": oslc._resource_uri(data.get("dcterms:creator")),
        "created": data.get("dcterms:created"),
    }
    if data.get("dcterms:extent") is not None:
        entry["size"] = data["dcterms:extent"]
    return entry


async def list_attachments(id: str) -> list[dict]:
    """Metadata of each attachment of the work item, in the item's order."""
    client = await oslc.get_client()
    item, _ = await oslc._read_item(client, oslc.workitem_uri(id), "list_attachments")
    return [await _metadata(client, ref) for ref in oslc._as_list(item.get(ATTACHMENT_LINK))]


def _limit_bytes(variable: str, default_mb: float) -> int:
    """Size ceiling in bytes (1 MB = 1024 * 1024) from an environment variable; invalid or non-positive means the default."""
    try:
        mb = float(os.environ.get(variable, ""))
    except ValueError:
        mb = default_mb
    if not mb > 0 or mb == float("inf"):
        mb = default_mb
    return int(mb * 1024 * 1024)


def max_download_bytes() -> int:
    """Download ceiling from ELM_MAX_DOWNLOAD_MB (default 50); an invalid or non-positive value means the default."""
    return _limit_bytes("ELM_MAX_DOWNLOAD_MB", DEFAULT_MAX_DOWNLOAD_MB)


def max_upload_bytes() -> int:
    """Upload ceiling from ELM_MAX_UPLOAD_MB (default 10); an invalid or non-positive value means the default."""
    return _limit_bytes("ELM_MAX_UPLOAD_MB", DEFAULT_MAX_UPLOAD_MB)


def download_timeout() -> float:
    """Whole-download deadline in seconds from ELM_DOWNLOAD_TIMEOUT (default 300); an invalid value means the default."""
    try:
        seconds = float(os.environ.get("ELM_DOWNLOAD_TIMEOUT", ""))
    except ValueError:
        return DEFAULT_DOWNLOAD_TIMEOUT
    return seconds if seconds > 0 and math.isfinite(seconds) else DEFAULT_DOWNLOAD_TIMEOUT


def _cut_name(name: str) -> str:
    """At most MAX_NAME_BYTES bytes (UTF-8), cutting the stem and keeping a normal extension."""
    if len(name.encode()) <= MAX_NAME_BYTES:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext.encode()) > 32:
        stem, ext = name, ""
    else:
        ext = "." + ext
    room = MAX_NAME_BYTES - len(ext.encode())
    return stem.encode()[:room].decode("utf-8", errors="ignore") + ext


def safe_base_name(raw: str | None) -> str | None:
    """Last path component of a server-supplied file name, without control characters and at most 255 bytes.

    None when nothing safe is left.
    """
    if not raw or "\x00" in raw:
        return None
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if ord(c) >= 32 and ord(c) != 127).strip()
    return None if name in ("", ".", "..") else _cut_name(name)


def _within_download_dir(path: Path) -> None:
    """Refuse ``path`` outside ELM_DOWNLOAD_DIR (when set); symlinks and ``..`` are resolved first."""
    raw = os.environ.get("ELM_DOWNLOAD_DIR", "").strip()
    if not raw:
        return
    root = Path(raw).expanduser().resolve()
    real = path.resolve()
    if real != root and root not in real.parents:
        raise ValueError(f"Refusing to write '{path}': it is outside ELM_DOWNLOAD_DIR ({root}).")


def filename_from_disposition(header: str | None) -> str | None:
    """Base name from a Content-Disposition (RFC 5987 ``filename*`` first, then plain ``filename``)."""
    if not header:
        return None
    m = _FILENAME_STAR.search(header)
    if m:
        charset = m.group(1).strip() or "utf-8"
        try:
            decoded = unquote(m.group(2).strip(), encoding=charset, errors="strict")
        except (LookupError, UnicodeDecodeError):
            decoded = unquote(m.group(2).strip(), encoding="utf-8", errors="replace")
        name = safe_base_name(decoded)
        if name:
            return name
    m = _FILENAME_PLAIN.search(header)
    return safe_base_name(m.group(1) if m and m.group(1) is not None else (m.group(2) if m else None))


def _select(attachments: list[dict], selector: str) -> dict:
    wanted = str(selector).strip()
    for a in attachments:
        if wanted in (str(a["identifier"]), a["name"], a["uri"]):
            return a
    known = ", ".join(f"{a['identifier']} ({a['name']})" for a in attachments) or "none"
    raise ValueError(f"Attachment '{selector}' not found on this work item. Available: {known}.")


def _target(dest: Path, header_name: str | None, fallback_name: str, overwrite: bool) -> Path:
    """Where the bytes go; refuses an existing file without overwrite and any path outside ``dest``."""
    if dest.is_dir():
        name = header_name or safe_base_name(fallback_name)
        if not name:
            raise ValueError("The server gave no usable file name for this attachment; pass a file path as dest.")
        target = dest / name
        if target.parent.resolve() != dest.resolve():
            raise ValueError(f"Refusing to write '{name}' outside the destination directory.")
    else:
        if not dest.parent.is_dir():
            raise ValueError(f"Destination directory '{dest.parent}' does not exist.")
        target = dest
    _within_download_dir(target.parent)
    if os.path.lexists(target) and not overwrite:
        raise ValueError(f"'{target}' already exists. Pass overwrite=True to replace it.")
    return target


async def _save(resp: httpx.Response, uri: str, dest: Path, fallback_name: str, overwrite: bool) -> dict:
    if not resp.is_success:
        await resp.aread()
    oslc.check_response(resp, "download_attachment", uri)
    limit = max_download_bytes()
    too_big = (
        f"The attachment is larger than ELM_MAX_DOWNLOAD_MB ({limit // (1024 * 1024)} MB for the current setting). "
        "Raise ELM_MAX_DOWNLOAD_MB to download it."
    )
    declared = resp.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise ValueError(too_big)
    try:
        target = _target(
            dest, filename_from_disposition(resp.headers.get("content-disposition")), fallback_name, overwrite
        )
    except OSError as exc:
        raise ValueError(f"Could not use the destination '{dest}': {exc.strerror or exc}") from exc
    tmp: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".elm-download-")
        tmp = Path(tmp_name)
        size = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in resp.aiter_bytes(_CHUNK):
                size += len(chunk)
                if size > limit:
                    raise ValueError(too_big)
                out.write(chunk)
        _apply_umask(tmp)
        exists = f"'{target}' already exists. Pass overwrite=True to replace it."
        if overwrite:
            os.replace(tmp, target)
        else:
            try:
                os.link(tmp, target)  # fails when the file appeared meanwhile: never clobber
            except FileExistsError:
                raise ValueError(exists) from None
            except OSError:  # no hardlink on this filesystem: exclusive create + copy, still never clobbers
                try:
                    _copy_exclusive(tmp, target)
                except FileExistsError:
                    raise ValueError(exists) from None
                except BaseException:
                    with contextlib.suppress(OSError):
                        target.unlink()  # created by us just above (mode "x"), a partial copy is removed
                    raise
                _apply_umask(target)
    except OSError as exc:
        raise ValueError(f"Could not write '{target}': {exc.strerror or exc}") from exc
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
    return {"path": str(target), "size": size}


def _copy_exclusive(src: Path, dst: Path) -> None:
    """Copy ``src`` to a NEW ``dst`` (mode "x": FileExistsError instead of overwriting)."""
    with dst.open("xb") as out, src.open("rb") as inp:
        shutil.copyfileobj(inp, out, _CHUNK)


def _apply_umask(path: Path) -> None:
    """mkstemp creates 0600; the final file gets 0666 & ~umask like any file the user creates."""
    umask = os.umask(0)
    os.umask(umask)
    os.chmod(path, 0o666 & ~umask)


async def download_attachment(id: str, attachment: str, dest: str, overwrite: bool = False) -> dict:
    """Save one attachment of the work item to a LOCAL path: {"path", "size"}.

    The whole operation has a deadline (ELM_DOWNLOAD_TIMEOUT, default 300 s); on expiry the temporary file is removed.
    """
    seconds = download_timeout()
    try:
        return await asyncio.wait_for(_download(id, attachment, dest, overwrite), seconds)
    except asyncio.TimeoutError:
        raise ValueError(
            f"The download took longer than {seconds:g} s and was cancelled; nothing was saved. "
            "Raise ELM_DOWNLOAD_TIMEOUT to allow more time."
        ) from None


async def _download(id: str, attachment: str, dest: str, overwrite: bool) -> dict:
    client = await oslc.get_client()
    target = Path(dest).expanduser().absolute()
    _within_download_dir(target)  # fail before any request when the destination is out of bounds
    item, _ = await oslc._read_item(client, oslc.workitem_uri(id), "download_attachment")
    refs = oslc._as_list(item.get(ATTACHMENT_LINK))
    wanted = str(attachment).strip()
    # An attachment is found by identifier, name or URI; the metadata of each one is read (JSON) to match.
    chosen = _select([await _metadata(client, ref) for ref in refs], wanted)
    uri = oslc.assert_same_origin(chosen["uri"])
    headers = {"Accept": "*/*"}  # any other Accept is a 406 on this resource
    for attempt in (1, 2):
        generation = session_state(client).generation
        async with client.stream("GET", uri, headers=headers) as resp:
            if attempt == 1 and oslc._needs_reauth(resp):
                await resp.aread()
            else:
                return await _save(resp, uri, target, chosen["name"], overwrite)
        await oslc._reauthenticate(client, generation)
    raise RuntimeError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------------------------------------
# Upload (SPEC-attachment-upload, #97): the only way a local file leaves the machine, so it is opt-in.
# ---------------------------------------------------------------------------------------------
_UPLOAD_SERVICE = "/ccm/service/com.ibm.team.workitem.service.internal.rest.IAttachmentRestService/"


def _upload_source(path: str) -> tuple[Path, int]:
    """Resolve ``path`` inside ELM_UPLOAD_DIR and check it is a regular file within the size limit (by stat, no open).

    This is only the first filter: the bytes come from ``_read_upload``, which opens the file ONCE (no symlink
    follow, non-blocking), re-checks type and size on the open descriptor and reads at most limit + 1 bytes from it.
    Notes: a hardlink to a sensitive file inside the folder is accepted (whoever controls the folder decides); an
    empty file is accepted; a relative path is resolved against the current directory; ``ELM_UPLOAD_DIR=/`` allows
    everything; the POST timeout is the client's (60 s).
    """
    root = _upload_root()
    label = Path(path).name or "the file"
    try:
        real = Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        raise ValueError(f"Cannot upload '{label}': the path cannot be resolved.") from None
    label = real.name or label
    if real != root and root not in real.parents:
        raise ValueError(f"Refusing to upload '{label}': it is outside ELM_UPLOAD_DIR.")
    try:
        info = real.stat()
    except OSError:
        raise ValueError(f"Cannot upload '{label}': it does not exist or cannot be read.") from None
    if not stat.S_ISREG(info.st_mode):  # before any open: opening a FIFO would block
        raise ValueError(f"Cannot upload '{label}': it is not a regular file.")
    if info.st_size > max_upload_bytes():
        raise ValueError(f"Cannot upload '{label}': {info.st_size} bytes is above the limit (ELM_MAX_UPLOAD_MB).")
    return real, info.st_size


def _upload_root() -> Path:
    """ELM_UPLOAD_DIR resolved; ValueError ("disabled") when unset, before any other path is resolved."""
    raw = os.environ.get("ELM_UPLOAD_DIR", "").strip()
    if not raw:
        raise ValueError(
            "upload_attachment is disabled: set ELM_UPLOAD_DIR to the folder files may be uploaded from "
            "(reading a local file to send it to the server is refused by default)."
        )
    try:
        return Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        raise ValueError("upload_attachment is disabled: ELM_UPLOAD_DIR cannot be resolved.") from None


def _upload_name(name: str | None, source: Path) -> str:
    """Name to send: ``name`` (blank counts as not given) or the source base name; base name only, no control or format characters."""
    raw = source.name if name is None or not name.strip() else name
    cleaned = "".join(c for c in raw if ord(c) >= 32 and ord(c) != 127 and unicodedata.category(c) != "Cf")
    result = safe_base_name(cleaned)
    if result is None or not result.strip("."):
        raise ValueError("The attachment name is empty after removing path and control characters.")
    return result


def _read_upload(source: Path) -> bytes:
    """Open ``source`` once and read from that descriptor: never follows a symlink swapped in after the validation.

    Reads at most limit + 1 bytes (more than the limit is refused). Where ``/proc/self/fd`` exists the real path of
    the descriptor must still be inside ELM_UPLOAD_DIR. Without it (Windows) a swap of an intermediate DIRECTORY
    between validation and open remains possible; that residual window is accepted and documented.
    """
    label = source.name or "the file"
    root = _upload_root()
    limit = max_upload_bytes()
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(source, flags)
    except OSError:
        raise ValueError(f"Cannot upload '{label}': the file cannot be opened (or is a symbolic link).") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Cannot upload '{label}': it is not a regular file.")
        if info.st_size > limit:
            raise ValueError(f"Cannot upload '{label}': {info.st_size} bytes is above the limit (ELM_MAX_UPLOAD_MB).")
        proc = f"/proc/self/fd/{fd}"
        if os.path.islink(proc):
            real = Path(os.readlink(proc))
            if real != root and root not in real.parents:
                raise ValueError(f"Refusing to upload '{label}': it is outside ELM_UPLOAD_DIR.")
        chunks: list[bytes] = []
        total = 0
        while total <= limit:
            chunk = os.read(fd, min(_CHUNK, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > limit:
            raise ValueError(f"Cannot upload '{label}': it is above the limit (ELM_MAX_UPLOAD_MB).")
        return b"".join(chunks)
    except OSError:
        raise ValueError(f"Cannot upload '{label}': the file cannot be read.") from None
    finally:
        os.close(fd)


def _project_area_id(item: dict) -> str:
    for key in ("rtc_cm:projectArea", "process:projectArea"):
        uri = oslc._resource_uri(item.get(key))
        if uri and uri.rstrip("/").rsplit("/", 1)[-1]:
            return uri.rstrip("/").rsplit("/", 1)[-1]
    raise ValueError("The work item does not say which project area it belongs to; nothing was uploaded.")


def _uploaded_file(resp: httpx.Response, sent: str = "") -> dict:
    """First file of the JSON the upload answers inside ``<textarea>`` (the body is HTML); ValueError if unreadable.

    The raw text is parsed first and the HTML entities are undone only if that fails; the LAST ``</textarea>`` closes it.
    """
    text = resp.text
    start = text.find("<textarea")
    begin = text.find(">", start) + 1 if start >= 0 else 0
    end = text.rfind("</textarea>") if begin else -1
    body = text[begin:end] if end >= begin > 0 else ""
    bad = (
        f"The upload answer has no readable attachment URL; the attachment was not linked, and an orphan "
        f"attachment may have been created (sent name: '{sent}')."
    )
    try:
        try:
            data = json.loads(body)
        except ValueError:
            data = json.loads(html.unescape(body))
        entry = data["files"][0]
        url = entry["url"]
    except (ValueError, AttributeError, LookupError, TypeError):
        raise ValueError(bad) from None
    if not isinstance(url, str) or not url or not isinstance(entry, dict):
        raise ValueError(bad)
    return entry


MAX_CONCURRENT_METADATA = 8
MAX_NAME_CHECK = 100


async def _same_name_exists(client: httpx.AsyncClient, existing: list, sent: str) -> bool | None:
    """True/False if a linked attachment already has the name ``sent``; None if it could not be checked.

    None: more than MAX_NAME_CHECK attachments, or any metadata read failed. Never raises.
    """
    if not existing:
        return False
    if len(existing) > MAX_NAME_CHECK:
        return None
    gate = asyncio.Semaphore(MAX_CONCURRENT_METADATA)

    async def read(ref) -> dict:
        async with gate:
            return await _metadata(client, ref)

    results = await asyncio.gather(*(read(ref) for ref in existing), return_exceptions=True)
    if any(isinstance(r, BaseException) for r in results):
        return None
    return any(r["name"] == sent for r in results)


_CONTENT_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".xml": "application/xml",
    ".zip": "application/zip",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".html": "text/html",
}


def _content_type(filename: str) -> str:
    """Built-in table first (case-insensitive extension), then the system ``mimetypes``, then octet-stream."""
    ext = os.path.splitext(filename)[1].lower()
    return _CONTENT_TYPES.get(ext) or mimetypes.guess_type(filename)[0] or "application/octet-stream"


async def upload_attachment(id: str, path: str, name: str | None = None) -> dict:
    """Upload a LOCAL file (inside ELM_UPLOAD_DIR) and link it to work item ``id``.

    The file is opened once without following symlinks and read from that descriptor (see ``_read_upload``).
    Accepted by design: hardlinks inside the folder, empty files; a relative path is resolved against the current
    directory; ``ELM_UPLOAD_DIR=/`` allows everything; the POST timeout is the client's (60 s). Without
    ``/proc/self/fd`` (Windows) a swap of an intermediate directory right after the validation is a residual window.
    The content type comes from a built-in table before the system registry, so it does not depend on the OS.
    """
    source, _ = _upload_source(path)
    sent = _upload_name(name, source)
    data = _read_upload(source)
    mime = _content_type(sent)
    client = await oslc.get_client()
    uri = oslc.workitem_uri(id)
    item, etag = await oslc._read_item(client, uri, "upload_attachment")
    if not etag:
        raise ValueError(f"Server did not return an ETag for work item '{uri}'. Nothing was uploaded.")
    project = _project_area_id(item)
    existing = oslc._as_list(item.get(ATTACHMENT_LINK))
    same_name = await _same_name_exists(client, existing, sent)
    service = f"{oslc.settings.elm_url}{_UPLOAD_SERVICE}"
    resp = await oslc.fetch(
        client,
        "POST",
        service,
        "upload_attachment",
        params={"projectId": project, "multiple": "true"},
        files={"file": (sent, data, mime)},
    )
    entry = _uploaded_file(resp, sent)
    url = oslc.assert_same_origin(entry["url"])
    try:
        await oslc._put_partial(
            client, uri, etag, item, {ATTACHMENT_LINK: [*existing, {"rdf:resource": url}]}, "upload_attachment"
        )
    except Exception as exc:
        raise ValueError(
            f"The file was uploaded but not linked to work item {id}: the attachment {url} is orphaned "
            f"(not linked) and was not resent. Link step: {exc}"
        ) from exc
    result = {
        "id": entry.get("id"),
        "name": sent,
        "uri": url,
        "size": entry.get("size", len(data)),
        "type": entry.get("type") or mime,
        "linked": True,
        "same_name_exists": same_name,
    }
    return result
