"""RM (DOORS Next) requirement attachments (SPEC-rm-attachment).

A file is stored in the RM as a *wrapper resource*: an artifact that wraps the bytes. The upload is a raw
``POST {rm}/wrappedResources`` (the requirement factory only takes RDF/XML), the artifact title is set afterwards
and the artifact is linked to the requirement with an ``rdm/types/Embedding`` link. The local-file safeguards are
the ones of ``upload_attachment`` (see ``attachments``): opt-in ``ELM_UPLOAD_DIR``, ``ELM_MAX_UPLOAD_MB``, the file
is opened once without following symlinks, and a failure after the bytes left names the orphan artifact.
"""

import asyncio
import html
import os
import re
from urllib.parse import urljoin

import httpx

from . import attachments, oslc, xmlscan

EMBEDDING_NS = "http://www.ibm.com/xmlns/rdm/types/"
WRAPPER_RESOURCE_TYPE = "http://jazz.net/ns/rm#WrapperResource"
MAX_LISTED = 100
MAX_CONCURRENT_READS = 8
_RDF_HEADERS = {"Accept": "application/rdf+xml, application/xml", "OSLC-Core-Version": "2.0"}
_PROJECT_AREAS = "/process/project-areas/"


def _requirement_uri(uri: str) -> str:
    """``uri`` stripped, if it is a plain http(s) URI without markup on the configured server; else ValueError."""
    value = uri.strip() if isinstance(uri, str) else ""
    if ">" in value or not value.lower().startswith(("http://", "https://")):
        raise ValueError(f"requirement_uri must be the http(s) URI of an RM requirement (got {uri!r}).")
    return oslc.assert_same_origin(value)


def _description(xml: str, uri: str) -> xmlscan.Element:
    found = xmlscan.find_element(xml, "Description", about=uri) or xmlscan.find_element(xml, "Description")
    if found is None:
        raise ValueError(f"Could not find the rdf:Description of '{uri}' in the server answer.")
    return found


async def _read_requirement(client: httpx.AsyncClient, uri: str, operation: str) -> tuple[str, str, xmlscan.Element]:
    resp = await oslc.fetch(client, "GET", uri, operation, headers=_RDF_HEADERS)
    return resp.headers.get("ETag", ""), resp.text, _description(resp.text, uri)


def _attachment_type(requirement: xmlscan.Element) -> str:
    """artifactType: ELM_RM_ATTACHMENT_TYPE (a shape URI) when set, else the requirement's own shape."""
    configured = os.environ.get("ELM_RM_ATTACHMENT_TYPE", "").strip()
    if configured:
        if not configured.lower().startswith(("http://", "https://")):
            raise ValueError("ELM_RM_ATTACHMENT_TYPE must be the URI of a requirement type (shape).")
        return configured
    shape = xmlscan.first_attr(requirement.body, "instanceShape")
    if not shape:
        raise ValueError(
            "The requirement does not say its type (oslc:instanceShape); set ELM_RM_ATTACHMENT_TYPE to a shape URI. "
            "Nothing was uploaded."
        )
    return html.unescape(shape)


def _orphan(what: str, uri: str, sent: str, step: Exception | str) -> ValueError:
    return ValueError(
        f"The file '{sent}' was uploaded but not linked to the requirement: the artifact {uri} is orphaned "
        f"(not linked) and was not resent. {what}: {step}"
    )


def _link_edit(xml: str, description: xmlscan.Element, artifact: str) -> str:
    """``xml`` with an Embedding link to ``artifact`` added as the last property of the requirement's Description."""
    link = f'<rdm_t:Embedding xmlns:rdm_t="{EMBEDDING_NS}" rdf:resource="{html.escape(artifact, quote=True)}"/>'
    at = description.end - len(description.close_tag)
    return xml[:at] + link + xml[at:]


async def upload_requirement_attachment(requirement_uri: str, path: str, name: str | None = None) -> dict:
    """Upload a LOCAL file (inside ELM_UPLOAD_DIR) and link it to the RM requirement ``requirement_uri``.

    The file checks run before any request. The requirement is read once (ETag, project area); the bytes go in one
    POST that is never repeated; the artifact title is set and the link is added with If-Match. A failure after the
    POST raises an error that names the orphan artifact (not linked). Returns {"id", "name", "uri", "size", "type",
    "linked": True}.
    """
    source, _ = attachments._upload_source(path)
    sent = attachments._upload_name(name, source)
    data = attachments._read_upload(source)
    mime = attachments._content_type(sent)
    uri = _requirement_uri(requirement_uri)
    client = await oslc.get_client()
    etag, xml, description = await _read_requirement(client, uri, "upload_requirement_attachment")
    if not etag:
        raise ValueError(f"Server did not return an ETag for requirement '{uri}'. Nothing was uploaded.")
    project = xmlscan.first_attr(description.body, "projectArea")
    if not project or _PROJECT_AREAS not in project:
        raise ValueError("The requirement does not say which project area it belongs to; nothing was uploaded.")
    project = html.unescape(project)
    rm = project.split(_PROJECT_AREAS)[0]
    artifact_type = _attachment_type(description)
    provider = xmlscan.first_attr(description.body, "serviceProvider")
    stream = await oslc._find_rm_configuration(html.unescape(provider)) if provider else None
    params = {"projectURL": project, "artifactType": artifact_type}
    if stream:
        params["configuration.context"] = stream
    post = f"{rm}/wrappedResources"
    headers = {"Content-Type": mime, "Accept": "application/rdf+xml", "OSLC-Core-Version": "2.0"}
    unknown = f"an orphan artifact may have been created (sent name: '{sent}')"
    try:
        resp = await oslc.fetch(
            client, "POST", post, "upload_requirement_attachment", params=params, content=data, headers=headers
        )
    except httpx.HTTPError as exc:
        raise ValueError(f"The upload did not complete ({type(exc).__name__}); {unknown}.") from None
    location = resp.headers.get("Location", "")
    try:
        artifact = oslc.assert_same_origin(urljoin(post, location)) if location else ""
    except ValueError as exc:
        raise ValueError(f"The upload answer has an unusable Location; {unknown}. {exc}") from None
    if not artifact:
        raise ValueError(f"The upload answer has no Location, so nothing was linked; {unknown}.")
    try:
        titled = await oslc.update_requirement(artifact, title=sent)
        await _link(client, uri, etag, xml, description, artifact)
    except Exception as exc:
        raise _orphan("Step", artifact, sent, exc) from exc
    return {
        "id": titled.get("identifier"),
        "name": sent,
        "uri": artifact,
        "size": len(data),
        "type": mime,
        "linked": True,
    }


async def _link(
    client: httpx.AsyncClient, uri: str, etag: str, xml: str, description: xmlscan.Element, artifact: str
) -> None:
    resp = await oslc._request(
        client,
        "PUT",
        uri,
        content=_link_edit(xml, description, artifact).encode("utf-8"),
        headers={
            "Content-Type": "application/rdf+xml",
            "Accept": "application/rdf+xml",
            "OSLC-Core-Version": "2.0",
            "If-Match": etag,
        },
    )
    if resp.status_code not in (200, 204):
        if resp.is_success:
            raise RuntimeError(f"Expected 200/204 linking the artifact, got {resp.status_code}")
        oslc._raise_write_error(resp, "upload_requirement_attachment", uri)


def _embedded(xml: str, description: xmlscan.Element) -> list[str]:
    """URIs of the Embedding links of the requirement, in order and without repeats (any namespace prefix)."""
    found: list[str] = []
    for prefix in re.findall(rf'xmlns:([\w.\-]+)="{re.escape(EMBEDDING_NS)}"', xml):
        opener = re.compile(rf"<{re.escape(prefix)}:Embedding(?=\s)")
        found += [html.unescape(v) for v in xmlscan.all_attrs(description.body, opener)]
    return list(dict.fromkeys(found))


def _file_entry(uri: str, xml: str) -> dict | None:
    """The attachment description of ``uri`` if it is a wrapper resource, else None."""
    if WRAPPER_RESOURCE_TYPE not in xmlscan.all_attrs(xml, "type"):
        return None

    def text(name: str) -> str:
        return html.unescape(xmlscan.element_text(xml, name, allow_empty=True) or "")

    return {
        "uri": uri,
        "name": text("title"),
        "identifier": text("identifier") or None,
        "type": text("wrappedResourceContentType") or None,
        "download_uri": html.unescape(xmlscan.first_attr(xml, "wrappedResource") or "") or None,
    }


async def list_requirement_attachments(requirement_uri: str) -> list[dict]:
    """Files linked to the requirement (Embedding links whose target is a wrapper resource), in link order.

    Targets of other types are ignored; a target outside the server's origin is never followed; at most the first
    100 links are read; a target that cannot be read raises an error naming it.
    """
    uri = _requirement_uri(requirement_uri)
    client = await oslc.get_client()
    _, xml, description = await _read_requirement(client, uri, "list_requirement_attachments")
    targets = [t for t in _embedded(xml, description)[:MAX_LISTED] if _same_origin(t)]
    gate = asyncio.Semaphore(MAX_CONCURRENT_READS)

    async def read(target: str) -> dict | None:
        async with gate:
            try:
                resp = await oslc.fetch(client, "GET", target, "list_requirement_attachments", headers=_RDF_HEADERS)
            except (ValueError, RuntimeError, httpx.HTTPError) as exc:
                raise ValueError(f"Could not read the linked artifact {target}: {exc}") from exc
            return _file_entry(target, resp.text)

    return [entry for entry in await asyncio.gather(*(read(t) for t in targets)) if entry is not None]


def _same_origin(url: str) -> bool:
    try:
        oslc.assert_same_origin(url)
    except ValueError:
        return False
    return True
