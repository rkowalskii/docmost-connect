from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Any, Literal

import uvicorn
from mcp.server import MCPServer
from pydantic import StrictBool

from . import __version__, batch
from .config import McpHttpSettings, get_mcp_http_settings, get_mcp_settings
from .gateway_client import GatewayClient
from .markdown_selection import select_markdown
from .prosemirror import MAX_DOCUMENT_BYTES, SUPPORTED_CONTRACTS

logger = logging.getLogger("docmost_connect.mcp")
_MCP_INSTRUCTIONS = (
    "Search and read the Docmost knowledge base available to the service user. "
    "Never claim that a draft is approved or published. "
    "Only change pages, labels, comments or attachments on explicit user request. "
    "Page deletion requires confirm=true and moves the subtree to trash."
)


def _client() -> GatewayClient:
    return GatewayClient(get_mcp_settings())


async def docmost_get_current_user() -> Any:
    """Show the service user and workspace identity used to access Docmost."""
    client = _client()
    try:
        return await client.get_current_user()
    finally:
        await client.close()


async def docmost_list_spaces(limit: int = 100, cursor: str | None = None) -> Any:
    """List readable Docmost spaces. Use upstream_meta.nextCursor for the next page."""
    client = _client()
    try:
        return await client.list_spaces(max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_get_space(space_id: str) -> Any:
    """Read details and membership information for an accessible Docmost space."""
    client = _client()
    try:
        return await client.get_space(space_id)
    finally:
        await client.close()


async def docmost_list_pages(
    space_id: str,
    parent_page_id: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
) -> Any:
    """List root or direct child pages. Use upstream_meta.nextCursor to continue."""
    client = _client()
    try:
        return await client.list_pages(space_id, parent_page_id, max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_list_recent_pages(
    space_id: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> Any:
    """List recently viewed readable pages, optionally limited to one space."""
    client = _client()
    try:
        return await client.list_recent_pages(space_id, max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_search_pages(
    query: str,
    space_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> Any:
    """Search readable Docmost pages. Increase offset to request the next result page."""
    client = _client()
    try:
        return await client.search_pages(query, space_id, max(1, min(limit, 100)), max(0, offset))
    finally:
        await client.close()


async def docmost_get_page(page_id: str) -> Any:
    """Read an accessible Docmost page as structured ProseMirror JSON."""
    client = _client()
    try:
        return await client.get_page(page_id, markdown=False)
    finally:
        await client.close()


async def docmost_get_page_markdown(
    page_id: str,
    heading: str | None = None,
    start_char: int = 0,
    max_chars: int | None = 12_000,
    include_metadata: bool = False,
) -> Any:
    """Read Markdown compactly, by heading or character window.

    The default response omits verbose Docmost metadata and limits content to 12000
    characters. Use next_start_char to continue, heading for one exact Markdown section,
    max_chars=null for all selected content, or include_metadata=true for the full page
    metadata. Heading matching is case-insensitive and ignores Markdown escapes.
    """
    client = _client()
    try:
        page = await client.get_page(page_id, markdown=True)
    finally:
        await client.close()

    if not isinstance(page, dict) or not isinstance(page.get("content"), str):
        raise TypeError("Gateway returned an invalid Markdown page")
    selection = select_markdown(
        page["content"],
        heading=heading,
        start_char=start_char,
        max_chars=max_chars,
    )
    selection_data = {
        "heading": selection.heading,
        "start_char": selection.start_char,
        "total_chars": selection.total_chars,
        "truncated": selection.truncated,
        "next_start_char": selection.next_start_char,
    }
    if include_metadata:
        return {**page, "content": selection.content, "selection": selection_data}
    return {
        "page_id": page.get("id", page_id),
        "title": page.get("title"),
        "space_id": page.get("spaceId"),
        "updated_at": page.get("updatedAt"),
        "content": selection.content,
        **selection_data,
    }


async def docmost_get_page_breadcrumbs(page_id: str) -> Any:
    """Return the ancestor trail used to navigate to an accessible Docmost page."""
    client = _client()
    try:
        return await client.get_page_breadcrumbs(page_id)
    finally:
        await client.close()


async def docmost_list_page_comments(
    page_id: str, limit: int = 20, cursor: str | None = None
) -> Any:
    """List comments on a readable page. Use upstream_meta.nextCursor for the next page."""
    client = _client()
    try:
        return await client.list_comments(page_id, max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_create_page_comment(
    page_id: str, text: str, parent_comment_id: str | None = None
) -> Any:
    """Add a plain-text page comment or one reply, only on an explicit user request."""
    client = _client()
    try:
        return await client.create_comment(page_id, text, parent_comment_id)
    finally:
        await client.close()


async def docmost_update_page_comment(comment_id: str, text: str) -> Any:
    """Replace the text of the service user's own comment on explicit user request."""
    client = _client()
    try:
        return await client.update_comment(comment_id, text)
    finally:
        await client.close()


async def docmost_delete_page_comment(comment_id: str, confirm: Literal[True]) -> Any:
    """Delete one comment only on an explicit user request with confirm=true."""
    if confirm is not True:
        raise ValueError("confirm=true is required to delete a comment")
    client = _client()
    try:
        return await client.delete_comment(comment_id)
    finally:
        await client.close()


async def docmost_create_draft(
    title: str,
    markdown: str,
    space_id: str,
    parent_page_id: str | None = None,
) -> Any:
    """Create a draft in any editable space, optionally below a parent page."""
    client = _client()
    try:
        return await client.create_draft(title, markdown, space_id, parent_page_id)
    finally:
        await client.close()


async def docmost_list_workspace_members(limit: int = 100, cursor: str | None = None) -> Any:
    """List workspace members for read-only account registration checks."""
    client = _client()
    try:
        return await client.list_workspace_members(max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_list_groups(limit: int = 100, cursor: str | None = None) -> Any:
    """List Docmost workspace groups used to grant space access."""
    client = _client()
    try:
        return await client.list_groups(max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_list_space_members(
    space_id: str, limit: int = 100, cursor: str | None = None
) -> Any:
    """List direct users and groups with roles in one Docmost space."""
    client = _client()
    try:
        return await client.list_space_members(space_id, max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_validate_page_json(content: dict[str, Any]) -> Any:
    """Validate a ProseMirror JSON document before writing it to Docmost.

    Use this only for native formatting unsupported by Markdown. It does not change a
    page and returns the canonical content hash required by the JSON update workflow.
    """
    client = _client()
    try:
        return await client.validate_page_json(content)
    finally:
        await client.close()


async def docmost_create_draft_json(
    title: str,
    content: dict[str, Any],
    space_id: str,
    parent_page_id: str | None = None,
) -> Any:
    """Create a draft from validated ProseMirror JSON for native rich formatting."""
    client = _client()
    try:
        return await client.create_draft_json(title, content, space_id, parent_page_id)
    finally:
        await client.close()


async def docmost_upload_image(
    page_id: str,
    file_name: str,
    mime_type: str,
    content_base64: str,
    alt_text: str = "",
) -> Any:
    """Upload a PNG, JPEG, or WebP image for a page and return canonical Markdown.

    This changes Docmost by attaching a file to page_id. Use only when the user explicitly
    asks to add the image. content_base64 must be standard Base64 without a data-URI prefix.
    """
    client = _client()
    try:
        return await client.upload_image(page_id, file_name, mime_type, content_base64, alt_text)
    finally:
        await client.close()


async def docmost_upload_file(
    page_id: str,
    file_name: str,
    mime_type: str,
    content_base64: str,
) -> Any:
    """Attach PDF, DOCX, XLSX, PPTX, PNG, JPEG or WebP to a page on explicit request.

    Use standard Base64, not a local path or data URI. Returns attachment metadata and
    a download link. Insert that link in the page with a separately authorized edit;
    an upload alone does not insert a visible attachment block. Does not replace files.
    """
    client = _client()
    try:
        return await client.upload_file(page_id, file_name, mime_type, content_base64)
    finally:
        await client.close()


async def docmost_list_page_attachments(
    page_id: str,
    limit: int = 100,
    cursor: str | None = None,
) -> Any:
    """List attachments of a readable page; follow upstream_meta.nextCursor if present."""
    client = _client()
    try:
        return await client.list_page_attachments(page_id, max(1, min(limit, 100)), cursor)
    finally:
        await client.close()


async def docmost_get_attachment_info(attachment_id: str) -> Any:
    """Read attachment metadata and its authenticated download URL; does not download bytes."""
    client = _client()
    try:
        return await client.get_attachment_info(attachment_id)
    finally:
        await client.close()


async def docmost_attach_file(
    page_id: str,
    file_name: str,
    mime_type: str,
    content_base64: str,
    expected_content_sha256: str,
) -> Any:
    """On explicit request, upload a file, append its native attachment block and read back.

    Read page JSON first and supply its content_sha256. Supports the same formats as
    upload_file. Never blindly retry after FILE_ATTACH_PARTIAL: the file already exists;
    inspect the returned attachment_id and page to recover without duplicate uploads.
    attached confirms presence; verified also confirms the full saved document hash.
    """
    client = _client()
    try:
        return await client.attach_file(
            page_id, file_name, mime_type, content_base64, expected_content_sha256
        )
    finally:
        await client.close()


async def docmost_download_attachment(attachment_id: str) -> Any:
    """Download a readable page attachment as bounded Base64, with metadata and SHA256.

    Default max 10 MiB. Decode the bytes locally to read Word, PDF or spreadsheets with
    appropriate file tools. Does not execute file contents or accept arbitrary URLs.
    """
    client = _client()
    try:
        return await client.download_attachment(attachment_id)
    finally:
        await client.close()


async def docmost_patch_page(
    page_id: str,
    expected_content_sha256: str,
    edits: list[dict[str, Any]],
) -> Any:
    """Apply targeted edits to page JSON on explicit request; preserve unrelated content.

    Read get_page first. For one top-level edit use path=[index] and insert_block
    (block), delete_block (confirm=true), or move_block (destination final index).
    Other edits use operation replace_text or replace_node and path of
    content-array indices (e.g. [0] first block, [1,0,0] a table cell).
    replace_text targets a text leaf and needs expected_text/new_text, preserving marks.
    replace_node targets paragraph/tableCell/tableHeader and needs replacement of same
    type; omitted attrs are preserved. Supply current content_sha256; conflicts stop
    before write. Docmost has no atomic CAS; verified reports saved-document read-back.
    """
    client = _client()
    try:
        return await client.patch_page(page_id, expected_content_sha256, edits)
    finally:
        await client.close()


async def docmost_duplicate_page(page_id: str) -> Any:
    """Duplicate a page and all descendants within its current space."""
    client = _client()
    try:
        return await client.duplicate_page(page_id)
    finally:
        await client.close()


async def docmost_copy_page_to_space(page_id: str, space_id: str) -> Any:
    """Copy a page and all descendants to another editable space."""
    client = _client()
    try:
        return await client.copy_page_to_space(page_id, space_id)
    finally:
        await client.close()


async def docmost_move_page(
    page_id: str,
    position: str,
    parent_page_id: str | None = None,
    move_to_root: bool = False,
) -> Any:
    """Move a page within its space only on explicit user request.

    position is a 5-12 character Docmost fractional index. Omit parent_page_id to keep
    the current parent, provide it to reparent, or set move_to_root to move to root.
    """
    if parent_page_id is not None and move_to_root:
        raise ValueError("parent_page_id and move_to_root cannot be used together")
    client = _client()
    try:
        return await client.move_page(page_id, position, parent_page_id, move_to_root)
    finally:
        await client.close()


async def docmost_move_page_to_space(page_id: str, space_id: str) -> Any:
    """Move a page and all descendants to another space on explicit user request."""
    client = _client()
    try:
        return await client.move_page_to_space(page_id, space_id)
    finally:
        await client.close()


async def docmost_delete_page(page_id: str, confirm: Literal[True]) -> Any:
    """Move a page to trash only on explicit user request with confirm=true."""
    if confirm is not True:
        raise ValueError("confirm=true is required to move a page to trash")
    client = _client()
    try:
        return await client.delete_page(page_id)
    finally:
        await client.close()


async def docmost_update_page(
    page_id: str,
    title: str | None = None,
    markdown: str | None = None,
    operation: Literal["replace", "append", "prepend"] = "replace",
) -> Any:
    """Update a page title and/or Markdown only on explicit user request.

    operation applies to Markdown and must be replace, append, or prepend.
    """
    if title is None and markdown is None:
        raise ValueError("title or markdown is required")
    if operation not in {"replace", "append", "prepend"}:
        raise ValueError("operation must be replace, append, or prepend")
    client = _client()
    try:
        return await client.update_page(page_id, title, markdown, operation)
    finally:
        await client.close()


async def docmost_update_page_json(
    page_id: str,
    content: dict[str, Any],
    expected_content_sha256: str,
) -> Any:
    """Conflict-guarded full replacement with ProseMirror JSON.

    First read the page JSON and use its content_sha256 here. The gateway rejects a
    stale hash rather than overwriting concurrent changes. This is not atomic because
    Docmost does not provide compare-and-swap; the gateway then reads back the saved
    page and reports whether it preserved the canonical document exactly.
    """
    client = _client()
    try:
        return await client.update_page_json(page_id, content, expected_content_sha256)
    finally:
        await client.close()


async def _extension(name: str, payload: dict[str, Any]) -> Any:
    client = _client()
    try:
        return await client.extension(name, payload)
    finally:
        await client.close()


async def docmost_list_page_history(
    page_id: str, limit: int = 25, cursor: str | None = None
) -> Any:
    """List saved page revisions."""
    return await _extension(
        "list_page_history", {"page_id": page_id, "limit": limit, "cursor": cursor}
    )


async def docmost_get_page_version(history_id: str) -> Any:
    """Read a saved revision."""
    return await _extension("get_page_version", {"history_id": history_id})


async def docmost_list_backlinks(
    page_id: str,
    direction: Literal["incoming", "outgoing"] = "incoming",
    limit: int = 25,
    cursor: str | None = None,
) -> Any:
    """List incoming or outgoing page links."""
    return await _extension(
        "list_backlinks",
        {"page_id": page_id, "direction": direction, "limit": limit, "cursor": cursor},
    )


async def docmost_list_page_labels(page_id: str, limit: int = 25, cursor: str | None = None) -> Any:
    """List labels on a page."""
    return await _extension(
        "list_page_labels", {"page_id": page_id, "limit": limit, "cursor": cursor}
    )


async def docmost_list_labels(limit: int = 25, cursor: str | None = None) -> Any:
    """List workspace page labels."""
    return await _extension("list_labels", {"limit": limit, "cursor": cursor})


async def docmost_list_trash(space_id: str, limit: int = 25, cursor: str | None = None) -> Any:
    """List trashed pages in a space."""
    return await _extension("list_trash", {"space_id": space_id, "limit": limit, "cursor": cursor})


async def docmost_resolve_comment(comment_id: str, resolved: bool) -> Any:
    """Resolve a thread or reopen it with resolved=false. Only on explicit request."""
    return await _extension("resolve_comment", {"comment_id": comment_id, "resolved": resolved})


async def docmost_add_page_labels(page_id: str, names: list[str]) -> Any:
    """Add labels by name. Only on explicit request."""
    return await _extension("add_page_labels", {"page_id": page_id, "names": names})


async def docmost_remove_page_label(page_id: str, label_id: str, confirm: Literal[True]) -> Any:
    """Remove one label from a page. Only on explicit request."""
    return await _extension(
        "remove_page_label", {"page_id": page_id, "label_id": label_id, "confirm": confirm}
    )


async def docmost_restore_page(page_id: str, confirm: Literal[True]) -> Any:
    """Restore a page from trash. Only on explicit request."""
    return await _extension("restore_page", {"page_id": page_id, "confirm": confirm})


async def docmost_check_compatibility() -> Any:
    """Report Docmost Connect and SDK versions, tool count and editor compatibility."""
    result = await _extension("check_compatibility", {})
    return {
        **result,
        "connector_version": __version__,
        "mcp_sdk_version": version("mcp"),
        "tool_count": len(_TOOLS),
    }


async def docmost_get_page_blocks(page_id: str, start: int = 0, limit: int = 20) -> Any:
    """Read top-level blocks by zero-based index and return the full page hash."""
    if start < 0 or not 1 <= limit <= 100:
        raise ValueError("invalid range")
    page = await docmost_get_page(page_id)
    blocks = page["content"]["content"]
    return {
        "start": start,
        "total": len(blocks),
        "blocks": blocks[start : start + limit],
        "content_sha256": page["content_sha256"],
    }


async def docmost_diff_page_versions(before_id: str, after_id: str) -> Any:
    """Compare saved revisions of one page by block index, including formatting."""
    before = await docmost_get_page_version(before_id)
    after = await docmost_get_page_version(after_id)
    if not before.get("pageId") or before["pageId"] != after.get("pageId"):
        raise ValueError("versions must belong to one page")

    def blocks(version):
        content = version.get("content")
        if content is None:
            return []
        if not isinstance(content, dict) or not isinstance(content.get("content"), list):
            raise TypeError("unexpected history content")
        return content["content"]

    left, right = blocks(before), blocks(after)
    return {
        "before_title": before.get("title"),
        "after_title": after.get("title"),
        "changed_indices": [
            i for i in range(max(len(left), len(right))) if left[i : i + 1] != right[i : i + 1]
        ],
    }


@asynccontextmanager
async def _batch_client():
    client = _client()
    try:
        yield client
    finally:
        await client.close()


async def docmost_get_space_tree(space_id: str, limit: int = 500) -> Any:
    """List page IDs and title paths in a space. Check truncated. Maximum 500 pages."""
    async with _batch_client() as client:
        return await batch.tree(client, space_id, limit)


async def docmost_audit_space(space_id: str, limit: int = 100, public_origin: str | None = None) -> Any:
    """Inspect up to 100 pages for repeated titles, quotes and subpages without writing.
    Pass public_origin (e.g. https://wiki.example.org) to also count absolute page URLs.
    Without it only relative /s/.../p/... links count. No URL is fetched."""
    if not 1 <= limit <= 100:
        raise ValueError("Expected limit 1..100")
    async with _batch_client() as client:
        return await batch.audit(client, space_id, limit, public_origin)


async def docmost_get_pages_batch(
    page_ids: list[batch.PageId], include_markdown: bool = False, include_breadcrumbs: bool = False
) -> Any:
    """Read 1..25 JSON pages with hashes and optional Markdown and breadcrumbs (10 MiB total)."""
    async with _batch_client() as client:

        async def read(item):
            key = item.page_id
            page = await client.get_page(key, markdown=False)
            result = {
                k: page[k]
                for k in (
                    "id",
                    "title",
                    "spaceId",
                    "parentPageId",
                    "content",
                    "content_sha256",
                    "document_contract_version",
                )
            }
            if include_markdown:
                md = await client.get_page(key, markdown=True)
                if md["id"] != page["id"] or md.get("updatedAt") != page.get("updatedAt"):
                    return {"status": "error", "code": "PAGE_CONTENT_CONFLICT"}
                result["markdown"] = md["content"]
            if include_breadcrumbs:
                result["breadcrumbs"] = await client.get_page_breadcrumbs(key)
            return result

        return await batch.run([batch.Target(page_id=k) for k in page_ids], read)


async def docmost_validate_pages_batch(items: list[batch.Document]) -> Any:
    """Structurally validate 1..25 proposed JSON documents by page_id without writing."""
    async with _batch_client() as client:
        return await batch.run(items, lambda item: client.validate_page_json(item.content))


async def docmost_patch_pages_batch(items: list[batch.Change], dry_run: StrictBool = True) -> Any:
    """Preview 1..25 edits or full JSON replacements with original hashes. Explicit request
    required for dry_run=false. Independent writes. Inspect each status; never retry blindly."""
    async with _batch_client() as client:
        return await batch.run(items, lambda item: batch.change(client, item, dry_run))


async def docmost_set_labels_batch(items: list[batch.Labels], dry_run: StrictBool = True) -> Any:
    """Preview missing labels for 1..100 pages. Explicit dry_run=false adds and verifies
    missing labels only. Never removes existing labels. Inspect each status before retry."""
    async with _batch_client() as client:
        return await batch.run(items, lambda item: batch.label(client, item, dry_run), limit=100)


_TOOLS = (
    docmost_get_space_tree,
    docmost_audit_space,
    docmost_get_pages_batch,
    docmost_validate_pages_batch,
    docmost_patch_pages_batch,
    docmost_set_labels_batch,
    docmost_list_page_history,
    docmost_get_page_version,
    docmost_list_backlinks,
    docmost_list_page_labels,
    docmost_list_labels,
    docmost_list_trash,
    docmost_resolve_comment,
    docmost_add_page_labels,
    docmost_remove_page_label,
    docmost_restore_page,
    docmost_check_compatibility,
    docmost_diff_page_versions,
    docmost_get_page_blocks,
    docmost_get_current_user,
    docmost_list_workspace_members,
    docmost_list_groups,
    docmost_list_space_members,
    docmost_list_spaces,
    docmost_get_space,
    docmost_list_pages,
    docmost_list_recent_pages,
    docmost_search_pages,
    docmost_get_page,
    docmost_get_page_markdown,
    docmost_get_page_breadcrumbs,
    docmost_list_page_comments,
    docmost_create_page_comment,
    docmost_update_page_comment,
    docmost_delete_page_comment,
    docmost_create_draft,
    docmost_validate_page_json,
    docmost_create_draft_json,
    docmost_upload_image,
    docmost_upload_file,
    docmost_list_page_attachments,
    docmost_get_attachment_info,
    docmost_attach_file,
    docmost_download_attachment,
    docmost_patch_page,
    docmost_update_page,
    docmost_update_page_json,
    docmost_duplicate_page,
    docmost_copy_page_to_space,
    docmost_move_page,
    docmost_move_page_to_space,
    docmost_delete_page,
)


def create_mcp(**kwargs: Any) -> MCPServer:
    description = (
        f"Docmost Connect {__version__} for Docmost Community {' or '.join(SUPPORTED_CONTRACTS)}. "
        f"{len(_TOOLS)} tools for search, page editing, history, comments, labels and attachments."
    )
    server = MCPServer(
        "Docmost Community",
        title="Docmost Connect",
        version=__version__,
        description=description,
        website_url="https://github.com/rkowalskii/docmost-connect",
        instructions=f"{description} {_MCP_INSTRUCTIONS}",
        **kwargs,
    )
    for tool in _TOOLS:
        server.tool()(tool)
    return server


mcp = create_mcp()


class BearerAuthMiddleware:
    """Protect every HTTP request without exposing credential details."""

    def __init__(self, app: Any, *, token_hashes: dict[str, str], max_header_bytes: int) -> None:
        self.app = app
        self._token_hashes = {
            client_id: token_hash.encode("ascii") for client_id, token_hash in token_hashes.items()
        }
        self._max_header_bytes = max_header_bytes

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[..., Awaitable[Any]],
        send: Callable[..., Awaitable[Any]],
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("method") == "GET" and scope.get("path") == "/health/live":
            body = b'{"status":"live"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        raw_values = [
            value for name, value in scope.get("headers", []) if name.lower() == b"authorization"
        ]
        matched_client: str | None = None
        if len(raw_values) == 1 and len(raw_values[0]) <= self._max_header_bytes:
            scheme, separator, supplied = raw_values[0].partition(b" ")
            if separator and scheme.lower() == b"bearer" and supplied:
                supplied_hash = hashlib.sha256(supplied).hexdigest().encode("ascii")
                for client_id, expected_hash in self._token_hashes.items():
                    if hmac.compare_digest(supplied_hash, expected_hash):
                        matched_client = client_id

        if matched_client is not None:
            scope.setdefault("state", {})["mcp_client_id"] = matched_client
            logger.info(
                "mcp_request client_id=%s method=%s path=%s",
                matched_client,
                scope.get("method"),
                scope.get("path"),
            )
            await self.app(scope, receive, send)
            return

        body = json.dumps({"error": "Unauthorized"}, separators=(",", ":")).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def create_http_app(settings: McpHttpSettings | None = None) -> BearerAuthMiddleware:
    resolved = settings or get_mcp_http_settings()
    server = create_mcp(log_level=resolved.LOG_LEVEL.upper())
    # Allow base64 files and page JSON plus the JSON-RPC envelope.
    encoded_size = 4 * ((resolved.DOCMOST_MAX_UPLOAD_BYTES + 2) // 3)
    return BearerAuthMiddleware(
        server.streamable_http_app(
            host=resolved.MCP_HTTP_HOST,
            streamable_http_path=resolved.MCP_HTTP_PATH,
            stateless_http=True,
            json_response=True,
            max_request_body_size=max(encoded_size, MAX_DOCUMENT_BYTES) + 128 * 1024,
        ),
        token_hashes=resolved.MCP_CLIENT_TOKEN_HASHES,
        max_header_bytes=resolved.MCP_MAX_AUTHORIZATION_HEADER_BYTES,
    )


def run_http() -> None:
    settings = get_mcp_http_settings()
    logging.basicConfig(level=settings.LOG_LEVEL.upper())
    uvicorn.run(
        create_http_app(settings),
        host=settings.MCP_HTTP_HOST,
        port=settings.MCP_HTTP_PORT,
        log_level=settings.LOG_LEVEL.lower(),
        proxy_headers=False,
    )
