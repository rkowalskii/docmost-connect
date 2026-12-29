from __future__ import annotations

import asyncio
import json
from typing import Any, Self

import httpx

from .config import Settings
from .errors import DocmostConnectError, upstream_error


class DocmostClient:
    """Async Docmost client with an in-memory cookie jar and single-flight re-login."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self._login_lock = asyncio.Lock()
        self._session_generation = 0
        timeout = httpx.Timeout(settings.DOCMOST_REQUEST_TIMEOUT_SECONDS)
        self._client = httpx.AsyncClient(
            base_url=settings.docmost_base_url,
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def login(self) -> None:
        async with self._login_lock:
            await self._login_unlocked()

    async def _login_unlocked(self) -> None:
        try:
            response = await self._client.post(
                "/api/auth/login",
                json={
                    "email": self.settings.DOCMOST_SERVICE_EMAIL,
                    "password": self.settings.DOCMOST_SERVICE_PASSWORD.get_secret_value(),
                },
            )
        except httpx.TimeoutException as exc:
            raise DocmostConnectError(
                "DOCMOST_UNAVAILABLE",
                "Docmost login timed out",
                status_code=503,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise DocmostConnectError(
                "DOCMOST_UNAVAILABLE",
                "Docmost login failed due to a network error",
                status_code=503,
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            raise upstream_error(response.status_code)
        if "authToken" not in self._client.cookies:
            raise DocmostConnectError(
                "DOCMOST_AUTH_FAILED",
                "Docmost did not issue an auth session",
                status_code=502,
            )
        self._session_generation += 1

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        safe_to_retry_auth: bool = True,
        authenticated: bool = True,
    ) -> Any:
        if authenticated and "authToken" not in self._client.cookies:
            await self.login()

        generation = self._session_generation
        response = await self._send(method, path, json=json, data=data, files=files)

        if response.status_code == 401 and authenticated and safe_to_retry_auth:
            async with self._login_lock:
                if generation == self._session_generation:
                    await self._login_unlocked()
            response = await self._send(method, path, json=json, data=data, files=files)

        if response.status_code >= 400:
            raise upstream_error(response.status_code)

        if not response.content:
            return None
        payload = response.json()
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            return await self._client.request(
                method, path, json=json, data=data, files=files
            )
        except httpx.TimeoutException as exc:
            raise DocmostConnectError(
                "DOCMOST_UNAVAILABLE",
                "Docmost request timed out",
                status_code=503,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise DocmostConnectError(
                "DOCMOST_UNAVAILABLE",
                "Docmost network request failed",
                status_code=503,
                retryable=True,
            ) from exc

    async def health(self) -> Any:
        return await self.request("GET", "/api/health", authenticated=False)

    async def version(self) -> Any:
        return await self.request("POST", "/api/version", json={})

    async def current_user(self) -> dict[str, Any]:
        return await self.request("POST", "/api/users/me", json={})

    async def list_workspace_members(
        self, *, limit: int = 100, cursor: str | None = None
    ) -> Any:
        body: dict[str, Any] = {"limit": limit}
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/workspace/members", json=body)

    async def list_groups(
        self, *, limit: int = 100, cursor: str | None = None
    ) -> Any:
        body: dict[str, Any] = {"limit": limit}
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/groups", json=body)

    async def list_space_members(
        self, space_id: str, *, limit: int = 100, cursor: str | None = None
    ) -> Any:
        body: dict[str, Any] = {"spaceId": space_id, "limit": limit}
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/spaces/members", json=body)

    async def list_spaces(self, *, limit: int = 100, cursor: str | None = None) -> Any:
        body: dict[str, Any] = {"limit": limit}
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/spaces", json=body)

    async def get_space(self, space_id: str) -> Any:
        return await self.request("POST", "/api/spaces/info", json={"spaceId": space_id})

    async def list_pages(
        self,
        space_id: str,
        *,
        parent_page_id: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {"spaceId": space_id, "limit": limit}
        if parent_page_id:
            body["pageId"] = parent_page_id
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/pages/sidebar-pages", json=body)

    async def recent_pages(
        self,
        *,
        space_id: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {"limit": limit}
        if space_id:
            body["spaceId"] = space_id
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/pages/recent", json=body)

    async def get_page_breadcrumbs(self, page_id: str) -> Any:
        return await self.request(
            "POST", "/api/pages/breadcrumbs", json={"pageId": page_id}
        )

    async def get_page(
        self, page_id: str, *, format: str = "json", include_content: bool = True
    ) -> Any:
        return await self.request(
            "POST",
            "/api/pages/info",
            json={
                "pageId": page_id,
                "includeSpace": True,
                "includeContent": include_content,
                "format": format,
            },
        )

    async def search(
        self,
        query: str,
        *,
        space_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Any:
        body: dict[str, Any] = {
            "query": query,
            "limit": limit,
            "offset": offset,
        }
        if space_id:
            body["spaceId"] = space_id
        return await self.request(
            "POST",
            "/api/search",
            json=body,
        )

    async def list_comments(
        self, page_id: str, *, limit: int = 20, cursor: str | None = None
    ) -> Any:
        body: dict[str, Any] = {"pageId": page_id, "limit": limit}
        if cursor:
            body["cursor"] = cursor
        return await self.request("POST", "/api/comments", json=body)

    async def create_comment(
        self,
        *,
        page_id: str,
        content: dict[str, Any],
        parent_comment_id: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {
            "pageId": page_id,
            "content": json.dumps(content),
            "type": "page",
        }
        if parent_comment_id:
            body["parentCommentId"] = parent_comment_id
        return await self.request(
            "POST", "/api/comments/create", json=body, safe_to_retry_auth=False
        )

    async def update_comment(self, comment_id: str, *, content: dict[str, Any]) -> Any:
        return await self.request(
            "POST",
            "/api/comments/update",
            json={"commentId": comment_id, "content": json.dumps(content)},
            safe_to_retry_auth=False,
        )

    async def delete_comment(self, comment_id: str) -> None:
        await self.request(
            "POST",
            "/api/comments/delete",
            json={"commentId": comment_id},
            safe_to_retry_auth=False,
        )

    async def create_page(
        self,
        *,
        space_id: str,
        parent_page_id: str | None,
        title: str,
        markdown: str,
    ) -> Any:
        body: dict[str, Any] = {
            "spaceId": space_id,
            "title": title,
            "content": markdown,
            "format": "markdown",
        }
        if parent_page_id:
            body["parentPageId"] = parent_page_id
        return await self.request(
            "POST",
            "/api/pages/create",
            json=body,
            safe_to_retry_auth=False,
        )

    async def create_page_json(
        self,
        *,
        space_id: str,
        parent_page_id: str | None,
        title: str,
        content: dict[str, Any],
    ) -> Any:
        """Create a page with a ProseMirror document without serializing it."""
        body: dict[str, Any] = {
            "spaceId": space_id,
            "title": title,
            "content": content,
            "format": "json",
        }
        if parent_page_id:
            body["parentPageId"] = parent_page_id
        return await self.request(
            "POST", "/api/pages/create", json=body, safe_to_retry_auth=False
        )

    async def update_page(
        self,
        page_id: str,
        *,
        title: str | None = None,
        markdown: str | None = None,
        operation: str = "replace",
    ) -> Any:
        body: dict[str, Any] = {"pageId": page_id}
        if title is not None:
            body["title"] = title
        if markdown is not None:
            body.update(
                {
                    "content": markdown,
                    "format": "markdown",
                    "operation": operation,
                }
            )
        return await self.request(
            "POST",
            "/api/pages/update",
            json=body,
            safe_to_retry_auth=False,
        )

    async def update_page_json(self, page_id: str, *, content: dict[str, Any]) -> Any:
        """Replace page content with a ProseMirror document."""
        return await self.request(
            "POST",
            "/api/pages/update",
            json={
                "pageId": page_id,
                "content": content,
                "format": "json",
                "operation": "replace",
            },
            safe_to_retry_auth=False,
        )

    async def duplicate_page(
        self, page_id: str, *, space_id: str | None = None
    ) -> Any:
        body = {"pageId": page_id}
        if space_id is not None:
            body["spaceId"] = space_id
        return await self.request(
            "POST",
            "/api/pages/duplicate",
            json=body,
            safe_to_retry_auth=False,
        )

    async def move_page(
        self,
        page_id: str,
        *,
        position: str,
        parent_page_id: str | None = None,
        move_to_root: bool = False,
    ) -> Any:
        body: dict[str, Any] = {"pageId": page_id, "position": position}
        if parent_page_id is not None:
            body["parentPageId"] = parent_page_id
        elif move_to_root:
            body["parentPageId"] = None
        return await self.request(
            "POST",
            "/api/pages/move",
            json=body,
            safe_to_retry_auth=False,
        )

    async def move_page_to_space(self, page_id: str, *, space_id: str) -> Any:
        return await self.request(
            "POST",
            "/api/pages/move-to-space",
            json={"pageId": page_id, "spaceId": space_id},
            safe_to_retry_auth=False,
        )

    async def delete_page(self, page_id: str) -> Any:
        return await self.request(
            "POST",
            "/api/pages/delete",
            json={"pageId": page_id, "permanentlyDelete": False},
            safe_to_retry_auth=False,
        )

    async def upload_image(
        self,
        *,
        page_id: str,
        file_name: str,
        mime_type: str,
        content: bytes,
    ) -> dict[str, Any]:
        return await self.upload_file(
            page_id=page_id, file_name=file_name, mime_type=mime_type, content=content
        )

    async def list_page_attachments(
        self, page_id: str, limit: int, cursor: str | None
    ) -> Any:
        payload: dict[str, Any] = {"pageId": page_id, "limit": limit}
        if cursor:
            payload["cursor"] = cursor
        return await self.request("POST", "/api/pages/attachments", json=payload)

    async def get_attachment_info(self, attachment_id: str) -> Any:
        return await self.request(
            "POST", "/api/files/info", json={"attachmentId": attachment_id}
        )

    async def upload_file(
        self,
        *,
        page_id: str,
        file_name: str,
        mime_type: str,
        content: bytes,
    ) -> dict[str, Any]:
        result = await self.request(
            "POST",
            "/api/files/upload",
            data={"pageId": page_id},
            files={"file": (file_name, content, mime_type)},
            safe_to_retry_auth=False,
        )
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost upload response does not contain attachment metadata",
                status_code=502,
            )
        return result
