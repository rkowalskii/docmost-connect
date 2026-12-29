from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from .config import McpSettings
from .errors import DocmostConnectError


class GatewayClient:
    def __init__(
        self,
        settings: McpSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._client = httpx.AsyncClient(
            base_url=settings.gateway_url,
            timeout=httpx.Timeout(settings.DOCMOST_REQUEST_TIMEOUT_SECONDS),
            transport=transport,
            headers={
                "Authorization": f"Bearer {settings.GATEWAY_API_TOKEN.get_secret_value()}",
                "Accept": "application/json",
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise DocmostConnectError(
                "GATEWAY_UNAVAILABLE",
                "Docmost gateway is unavailable",
                status_code=503,
                retryable=True,
            ) from exc
        payload = response.json()
        if response.status_code >= 400 or not payload.get("ok"):
            error = payload.get("error", {})
            raise DocmostConnectError(
                error.get("code", "GATEWAY_REQUEST_FAILED"),
                error.get("message", "Gateway request failed"),
                status_code=response.status_code,
                retryable=bool(error.get("retryable")),
                details=error.get("details") if isinstance(error.get("details"), dict) else None,
            )
        return payload["data"]

    async def extension(self, name: str, payload: dict[str, Any]) -> Any:
        return await self._request("POST", f"/v1/tools/{name}", json=payload)

    async def get_current_user(self) -> Any:
        return await self._request("GET", "/v1/current-user")

    async def list_workspace_members(self, limit: int, cursor: str | None) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/v1/workspace-members", params=params)

    async def list_groups(self, limit: int, cursor: str | None) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/v1/groups", params=params)

    async def list_space_members(
        self, space_id: str, limit: int, cursor: str | None
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request(
            "GET", f"/v1/spaces/{space_id}/members", params=params
        )

    async def list_spaces(self, limit: int, cursor: str | None) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/v1/spaces", params=params)

    async def get_space(self, space_id: str) -> Any:
        return await self._request("GET", f"/v1/spaces/{space_id}")

    async def list_pages(
        self,
        space_id: str,
        parent_page_id: str | None,
        limit: int,
        cursor: str | None,
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if parent_page_id:
            params["parent_page_id"] = parent_page_id
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", f"/v1/spaces/{space_id}/pages", params=params)

    async def search_pages(self, query: str, space_id: str | None, limit: int, offset: int) -> Any:
        params: dict[str, Any] = {"q": query, "limit": limit, "offset": offset}
        if space_id:
            params["space_id"] = space_id
        return await self._request("GET", "/v1/search", params=params)

    async def list_recent_pages(
        self,
        space_id: str | None,
        limit: int,
        cursor: str | None,
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if space_id:
            params["space_id"] = space_id
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/v1/recent-pages", params=params)

    async def get_page_breadcrumbs(self, page_id: str) -> Any:
        return await self._request("GET", f"/v1/pages/{page_id}/breadcrumbs")

    async def list_comments(self, page_id: str, limit: int, cursor: str | None) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", f"/v1/pages/{page_id}/comments", params=params)

    async def get_page(self, page_id: str, *, markdown: bool) -> Any:
        suffix = "/markdown" if markdown else ""
        return await self._request("GET", f"/v1/pages/{page_id}{suffix}")

    async def create_draft(
        self,
        title: str,
        markdown: str,
        space_id: str,
        parent_page_id: str | None,
    ) -> Any:
        return await self._request(
            "POST",
            "/v1/drafts",
            json={
                "title": title,
                "markdown": markdown,
                "space_id": space_id,
                "parent_page_id": parent_page_id,
            },
        )

    async def upload_image(
        self,
        page_id: str,
        file_name: str,
        mime_type: str,
        content_base64: str,
        alt_text: str,
    ) -> Any:
        return await self._request(
            "POST", "/v1/images/upload",
            json={"page_id": page_id, "file_name": file_name, "mime_type": mime_type,
                  "content_base64": content_base64, "alt_text": alt_text},
        )

    async def list_page_attachments(
        self, page_id: str, limit: int, cursor: str | None
    ) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request(
            "GET", f"/v1/pages/{quote(page_id, safe='')}/attachments", params=params
        )

    async def get_attachment_info(self, attachment_id: str) -> Any:
        return await self._request("GET", f"/v1/attachments/{quote(attachment_id, safe='')}")

    async def upload_file(
        self,
        page_id: str,
        file_name: str,
        mime_type: str,
        content_base64: str,
    ) -> Any:
        return await self._request(
            "POST",
            "/v1/files/upload",
            json={
                "page_id": page_id,
                "file_name": file_name,
                "mime_type": mime_type,
                "content_base64": content_base64,
            },
        )

    async def attach_file(
        self, page_id: str, file_name: str, mime_type: str, content_base64: str,
        expected_content_sha256: str,
    ) -> Any:
        return await self._request("POST", "/v1/files/attach", json={
            "page_id": page_id, "file_name": file_name, "mime_type": mime_type,
            "content_base64": content_base64, "expected_content_sha256": expected_content_sha256,
        })

    async def download_attachment(self, attachment_id: str) -> Any:
        return await self._request(
            "GET", f"/v1/attachments/{quote(attachment_id, safe='')}/download"
        )

    async def patch_page(
        self, page_id: str, expected_content_sha256: str, edits: list[dict[str, Any]]
    ) -> Any:
        return await self._request("POST", "/v1/pages/patch", json={
            "page_id": page_id, "expected_content_sha256": expected_content_sha256, "edits": edits,
        })

    async def create_comment(self, page_id: str, text: str, parent_comment_id: str | None) -> Any:
        return await self._request(
            "POST",
            "/v1/comments",
            json={
                "page_id": page_id,
                "text": text,
                "parent_comment_id": parent_comment_id,
            },
        )

    async def update_comment(self, comment_id: str, text: str) -> Any:
        return await self._request(
            "POST", "/v1/comments/update", json={"comment_id": comment_id, "text": text}
        )

    async def delete_comment(self, comment_id: str) -> Any:
        return await self._request(
            "POST", "/v1/comments/delete", json={"comment_id": comment_id, "confirm": True}
        )

    async def create_draft_json(
        self,
        title: str,
        content: dict[str, Any],
        space_id: str,
        parent_page_id: str | None,
    ) -> Any:
        return await self._request(
            "POST",
            "/v1/drafts/json",
            json={
                "title": title,
                "content": content,
                "space_id": space_id,
                "parent_page_id": parent_page_id,
            },
        )

    async def validate_page_json(self, content: dict[str, Any]) -> Any:
        return await self._request("POST", "/v1/pages/validate-json", json={"content": content})

    async def duplicate_page(self, page_id: str) -> Any:
        return await self._request("POST", "/v1/pages/duplicate", json={"page_id": page_id})

    async def copy_page_to_space(self, page_id: str, space_id: str) -> Any:
        return await self._request(
            "POST",
            "/v1/pages/copy-to-space",
            json={"page_id": page_id, "space_id": space_id},
        )

    async def move_page(
        self,
        page_id: str,
        position: str,
        parent_page_id: str | None,
        move_to_root: bool,
    ) -> Any:
        return await self._request(
            "POST",
            "/v1/pages/move",
            json={
                "page_id": page_id,
                "position": position,
                "parent_page_id": parent_page_id,
                "move_to_root": move_to_root,
            },
        )

    async def move_page_to_space(self, page_id: str, space_id: str) -> Any:
        return await self._request(
            "POST",
            "/v1/pages/move-to-space",
            json={"page_id": page_id, "space_id": space_id},
        )

    async def delete_page(self, page_id: str) -> Any:
        return await self._request(
            "POST",
            "/v1/pages/delete",
            json={"page_id": page_id, "confirm": True},
        )

    async def update_page(
        self,
        page_id: str,
        title: str | None,
        markdown: str | None,
        operation: str,
    ) -> Any:
        return await self._request(
            "POST",
            "/v1/pages/update",
            json={
                "page_id": page_id,
                "title": title,
                "markdown": markdown,
                "operation": operation,
            },
        )

    async def update_page_json(
        self,
        page_id: str,
        content: dict[str, Any],
        expected_content_sha256: str,
    ) -> Any:
        return await self._request(
            "POST",
            "/v1/pages/update-json",
            json={
                "page_id": page_id,
                "content": content,
                "expected_content_sha256": expected_content_sha256,
            },
        )
