"""Bounded MCP fan-out over existing authenticated gateway operations."""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Annotated, Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

from .errors import DocmostConnectError
from .gateway_client import GatewayClient
from .page_patch import PagePatch, build_page_patch
from .prosemirror import MAX_DOCUMENT_BYTES

PageId = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[a-zA-Z0-9_-]+$")]


class Target(BaseModel, extra="forbid"):
    page_id: PageId


class Document(Target):
    content: dict[str, Any]


class Change(Target):
    expected_content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    edits: list[dict[str, Any]] | None = None
    content: dict[str, Any] | None = None

    @model_validator(mode="after")
    def check_operation(self):
        if (self.edits is None) == (self.content is None):
            raise ValueError("Provide either edits or content")
        if self.edits is not None:
            self.patch()
        return self

    def patch(self) -> PagePatch:
        return PagePatch.model_validate(self.model_dump(exclude_none=True))


class Labels(Target):
    names: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        min_length=1, max_length=100
    )

    @model_validator(mode="after")
    def normalize(self):
        self.names = list(dict.fromkeys(n.strip().lower() for n in self.names))
        if "" in self.names:
            raise ValueError("Empty label")
        return self


async def run(items, operation, *, limit=25):
    """Reject ambiguous targets before any side effects. Never retry a write."""
    if not 1 <= len(items) <= limit:
        raise ValueError(f"Expected 1..{limit} pages")
    if len({x.page_id.casefold() for x in items}) != len(items):
        raise ValueError("Duplicate page_id")
    remaining = MAX_DOCUMENT_BYTES
    results = []
    for item in items:
        try:
            result = await operation(item)
            size = len(json.dumps(result, ensure_ascii=False).encode())
            if size > remaining:
                result = {"status": "error", "code": "RESULT_TOO_LARGE"}
            else:
                remaining -= size
        except DocmostConnectError as exc:
            result = {"status": "error", "code": exc.code}
        except (ValueError, KeyError, TypeError, AttributeError):
            result = {"status": "error", "code": "INVALID_RESPONSE"}
        results.append({"page_id": item.page_id, "status": "ok", **result})
    return {
        "items": results,
        "attention": sum(r["status"] in ("error", "unverified") for r in results),
    }


async def change(client: GatewayClient, item: Change, dry_run: bool):
    key, digest = item.page_id, item.expected_content_sha256
    if dry_run:
        page = await client.get_page(key, markdown=False)
        if page["content_sha256"] != digest:
            return {"status": "error", "code": "PAGE_CONTENT_CONFLICT"}
        if item.content is None:
            preview = build_page_patch(page["content"], item.patch()).content_sha256
        else:
            preview = (await client.validate_page_json(item.content))["content_sha256"]
        return {"status": "preview", "preview_content_sha256": preview}
    if item.content is not None:
        saved = await client.update_page_json(key, item.content, digest)
    else:
        saved = await client.patch_page(key, digest, item.edits)
    return {
        "status": "saved" if saved["verified"] is True else "unverified",
        "verified": saved["verified"],
        "content_sha256": saved["content_sha256"],
        "expected_content_sha256": saved["expected_content_sha256"],
        "previous_content_sha256": saved["previous_content_sha256"],
    }


async def label_names(client, key):
    names = set()
    cursor = None
    for _ in range(10):
        data = await client.extension(
            "list_page_labels", {"page_id": key, "limit": 100, "cursor": cursor}
        )
        names.update(row["name"].lower() for row in data["items"])
        meta = data.get("meta") or {}
        cursor = meta.get("nextCursor")
        if not cursor and not meta.get("hasNextPage"):
            return names
        if not cursor:
            break
    raise DocmostConnectError("INCOMPLETE_LABELS", "Cannot read all labels")


async def label(client, item: Labels, dry_run: bool):
    before = await label_names(client, item.page_id)
    missing = sorted(set(item.names) - before)
    if not missing:
        return {"status": "unchanged", "verified": True}
    if dry_run:
        return {"status": "preview", "add": missing}
    await client.extension("add_page_labels", {"page_id": item.page_id, "names": missing})
    after = await label_names(client, item.page_id)
    verified = before.union(item.names) <= after
    return {
        "status": "saved" if verified else "unverified",
        "verified": verified,
        "missing": sorted(set(item.names) - after),
    }


async def tree(client, space_id, limit):
    if not 1 <= limit <= 500:
        raise ValueError("Expected limit 1..500")
    pending = deque([(None, [])])
    seen = set()
    pages = []
    while pending:
        parent, path = pending.popleft()
        cursor = None
        while True:
            data = await client.list_pages(space_id, parent, 100, cursor)
            for page in data["items"]:
                if len(pages) >= limit:
                    return {"items": pages, "truncated": True}
                key = page["id"]
                if key in seen or page["spaceId"] != space_id or page["parentPageId"] != parent:
                    raise ValueError("Inconsistent page tree")
                seen.add(key)
                titles = [*path, page["title"]]
                pages.append(
                    {
                        "page_id": key,
                        "parent_page_id": parent,
                        "path": titles,
                        "slug_id": page.get("slugId"),
                    }
                )
                if page["hasChildren"]:
                    pending.append((key, titles))
            meta = data.get("upstream_meta") or {}
            cursor = meta.get("nextCursor")
            if not cursor and not meta.get("hasNextPage"):
                break
            if not cursor or not data["items"]:
                raise ValueError("Incomplete tree pagination")
    return {"items": pages, "truncated": False}


def page_destination(href, origin):
    """Only recognize Docmost page routes. Never fetch the URL."""
    try:
        url = urlsplit(href)
    except ValueError:
        return None
    if (url.scheme or url.netloc) and (url.scheme, url.netloc.lower()) != origin:
        return None
    match = re.fullmatch(r"/s/[^/]+/p/([^/]+)/?", url.path)
    return match[1] if match else None


async def audit(client, space_id, limit, public_origin=None):
    origin = None
    if public_origin:
        url = urlsplit(public_origin)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
        ):
            raise ValueError("Expected the public Docmost origin without a path")
        origin = (url.scheme, url.netloc.lower())
    index = await tree(client, space_id, limit)
    pages = {p["page_id"]: p for p in index["items"]}
    children = {}
    for row in pages.values():
        children.setdefault(row["parent_page_id"], []).append(row)

    async def inspect(item):
        page = await client.get_page(item.page_id, markdown=False)
        if (
            page["spaceId"] != space_id
            or page["parentPageId"] != pages[item.page_id]["parent_page_id"]
        ):
            return {"status": "error", "code": "PAGE_MOVED"}
        blocks = page["content"]["content"]
        first = blocks[0] if blocks else {}
        heading = "".join(n.get("text", "") for n in first.get("content", []))
        title = page["title"]
        automatic = False
        links = set()
        stack = list(blocks)
        while stack:
            node = stack.pop()
            if node["type"] == "subpages":
                automatic = True
                break
            stack.extend(node.get("content", []))
            for mark in node.get("marks", []):
                if mark["type"] == "link":
                    destination = page_destination(mark["attrs"]["href"], origin)
                    if destination:
                        links.add(destination)
        return {
            "title": title,
            "content_sha256": page["content_sha256"],
            "duplicate_title": first.get("type") == "heading" and heading.strip() == title,
            "quotes": [i for i, b in enumerate(blocks) if b["type"] == "blockquote"],
            "subpages": automatic,
            "children_without_direct_link": []
            if automatic
            else [
                child["page_id"]
                for child in children.get(item.page_id, [])
                if child["page_id"] not in links and child["slug_id"] not in links
            ],
        }

    index["attention"] = 0
    if pages:
        report = await run([Target(page_id=k) for k in pages], inspect, limit=100)
        for row in report["items"]:
            pages[row["page_id"]].update(row)
        index["attention"] = report["attention"]
    return index
