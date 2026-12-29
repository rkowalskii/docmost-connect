from __future__ import annotations

import asyncio
import hmac
import html
import logging
import uuid
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Annotated, Any
from urllib.parse import quote
from weakref import WeakValueDictionary

import uvicorn
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import extensions as ext
from .attachment_download import download_attachment
from .config import Settings, get_settings
from .docmost_client import DocmostClient
from .errors import DocmostConnectError
from .file_attach import FileAttach, attach_file_to_page
from .file_upload import FileUpload
from .models import (
    CommentCreate,
    CommentDelete,
    CommentUpdate,
    DraftCreate,
    DraftCreateJson,
    ImageUpload,
    PageCopyToSpace,
    PageDelete,
    PageDuplicate,
    PageJsonUpdate,
    PageJsonValidate,
    PageMove,
    PageMoveToSpace,
    PageUpdate,
)
from .page_patch import PagePatch, build_page_patch
from .prosemirror import (
    DOCUMENT_CONTRACT_VERSION,
    MAX_DOCUMENT_BYTES,
    ProseMirrorValidationError,
    content_sha256,
    validate_document,
)

logger = logging.getLogger("docmost_connect.gateway")

_JSON_DOCUMENT_PATHS = frozenset(
    {"/v1/pages/validate-json", "/v1/drafts/json", "/v1/pages/update-json", "/v1/pages/patch"}
)
_JSON_DOCUMENT_ENVELOPE_BYTES = 64 * 1024


class JsonDocumentBodyLimitMiddleware:
    """Reject oversized JSON document requests before FastAPI deserializes them."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.max_body_bytes = MAX_DOCUMENT_BYTES + _JSON_DOCUMENT_ENVELOPE_BYTES
        self.paths = _JSON_DOCUMENT_PATHS
        self.error_code = "JSON_DOCUMENT_TOO_LARGE"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") not in self.paths
        ):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                if int(raw_length) > self.max_body_bytes:
                    await self._reject(scope, receive, send)
                    return
            except ValueError:
                pass

        messages: list[Message] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                messages.append(message)
                continue
            total += len(message.get("body", b""))
            if total > self.max_body_bytes:
                await self._reject(scope, receive, send)
                return
            messages.append(message)
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if messages:
                return messages.pop(0)
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        logger.warning(
            "page_json_body_rejected path=%s max_body_bytes=%s",
            scope.get("path"),
            self.max_body_bytes,
        )
        response = JSONResponse(
            status_code=413,
            content={
                "ok": False,
                "error": {
                    "code": self.error_code,
                    "message": "Request exceeds the configured size limit",
                    "retryable": False,
                    "details": {"max_body_bytes": self.max_body_bytes},
                },
                "meta": {"request_id": None},
            },
        )
        await response(scope, receive, send)


class UploadBodyLimitMiddleware(JsonDocumentBodyLimitMiddleware):
    """Bound Base64 upload requests before JSON parsing, including chunked bodies."""

    def __init__(self, app: ASGIApp, max_upload_bytes: int) -> None:
        super().__init__(app)
        self.max_body_bytes = 4 * ((max_upload_bytes + 2) // 3) + 64 * 1024
        self.paths = frozenset({"/v1/files/upload", "/v1/images/upload", "/v1/files/attach"})
        self.error_code = "FILE_TOO_LARGE"


def _items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        value = data.get("items", [])
        return value if isinstance(value, list) else []
    return data if isinstance(data, list) else []


def _meta(data: Any) -> dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("meta"), dict):
        return data["meta"]
    return {}


def _space_id_from_page(page: dict[str, Any]) -> str | None:
    if page.get("spaceId"):
        return str(page["spaceId"])
    space = page.get("space")
    if isinstance(space, dict) and space.get("id"):
        return str(space["id"])
    return None


def _comment_document(text: str) -> dict[str, Any]:
    """Represent plain text as a minimal, safe ProseMirror comment document."""
    paragraphs = []
    for line in text.splitlines() or [""]:
        paragraph: dict[str, Any] = {"type": "paragraph"}
        if line:
            paragraph["content"] = [{"type": "text", "text": line}]
        paragraphs.append(paragraph)
    return {"type": "doc", "content": paragraphs}


def _success(data: Any, request: Request, **meta: Any) -> dict[str, Any]:
    return {
        "ok": True,
        "data": data,
        "meta": {"request_id": request.state.request_id, **meta},
    }


def _current_user_summary(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise DocmostConnectError(
            "DOCMOST_CONTRACT_CHANGED",
            "Unexpected current user response",
            status_code=502,
        )
    user = data.get("user")
    workspace = data.get("workspace")
    if not isinstance(user, dict) or not isinstance(workspace, dict):
        raise DocmostConnectError(
            "DOCMOST_CONTRACT_CHANGED",
            "Current user response is incomplete",
            status_code=502,
        )
    return {
        "user": {key: user.get(key) for key in ("id", "name", "email", "role", "workspaceId")},
        "workspace": {key: workspace.get(key) for key in ("id", "name", "hostname")},
    }


def _markdown_alt_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("\r", " ")
        .replace("\n", " ")
    )


async def require_gateway_token(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    scheme, _, supplied = (authorization or "").partition(" ")
    expected = settings.GATEWAY_API_TOKEN.get_secret_value()
    if scheme.lower() != "bearer" or not supplied or not hmac.compare_digest(supplied, expected):
        raise DocmostConnectError("UNAUTHORIZED", "Unauthorized", status_code=401)


def create_app(
    *,
    settings: Settings | None = None,
    docmost_client: DocmostClient | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    owns_client = docmost_client is None
    upstream = docmost_client or DocmostClient(resolved_settings)
    page_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def page_lock(page_id: str) -> asyncio.Lock:
        # Serialize gateway writers only. UI/external writers still need read-back.
        try:
            key = str(uuid.UUID(page_id))
        except ValueError:
            key = page_id
        lock = page_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            page_locks[key] = lock
        return lock

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if owns_client:
            await upstream.close()

    app = FastAPI(
        title="Docmost Connect Gateway",
        version=version("docmost-connect"),
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(JsonDocumentBodyLimitMiddleware)
    app.add_middleware(
        UploadBodyLimitMiddleware, max_upload_bytes=resolved_settings.DOCMOST_MAX_UPLOAD_BYTES
    )
    app.state.settings = resolved_settings
    app.state.docmost = upstream
    app.dependency_overrides[get_settings] = lambda: resolved_settings

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(DocmostConnectError)
    async def handle_known_error(request: Request, exc: DocmostConnectError):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "ok": False,
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "retryable": exc.retryable,
                    "details": exc.details,
                },
                "meta": {"request_id": getattr(request.state, "request_id", None)},
            },
        )

    @app.exception_handler(ProseMirrorValidationError)
    async def handle_invalid_page_json(request: Request, exc: ProseMirrorValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "error": {
                    "code": "INVALID_PAGE_JSON",
                    "message": str(exc),
                    "retryable": False,
                    "details": {},
                },
                "meta": {"request_id": getattr(request.state, "request_id", None)},
            },
        )

    @app.get("/health/live")
    async def live(request: Request):
        return _success({"status": "live"}, request)

    protected = [Depends(require_gateway_token)]

    @app.get("/health/ready", dependencies=protected)
    async def ready(request: Request):
        version_data = await upstream.version()
        current = None
        if isinstance(version_data, dict):
            current = version_data.get("currentVersion") or version_data.get("version")
        if (
            current != DOCUMENT_CONTRACT_VERSION
            or current != resolved_settings.DOCMOST_CONTRACT_VERSION
        ):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost version does not match the verified contract",
                status_code=503,
            )
        await upstream.current_user()
        return _success(
            {
                "status": "ready",
                "docmost_version": current,
                "writes_enabled": True,
            },
            request,
        )

    @app.post("/v1/tools/check_compatibility", dependencies=protected)
    async def check_compatibility(request: Request):
        data = await upstream.version()
        actual = (
            (data.get("currentVersion") or data.get("version")) if isinstance(data, dict) else None
        )
        configured = resolved_settings.DOCMOST_CONTRACT_VERSION
        return _success(
            {
                "actual": actual,
                "configured": configured,
                "expected": DOCUMENT_CONTRACT_VERSION,
                "compatible": actual == configured == DOCUMENT_CONTRACT_VERSION,
            },
            request,
        )

    @app.post("/v1/tools/list_page_history", dependencies=protected)
    async def list_page_history(payload: ext.ListPageHistory, request: Request):
        body = {"pageId": payload.page_id, "limit": payload.limit, "cursor": payload.cursor}
        result = await upstream.request(
            "POST", "/api/pages/history", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/get_page_version", dependencies=protected)
    async def get_page_version(payload: ext.GetPageVersion, request: Request):
        body = {"historyId": payload.history_id}
        result = await upstream.request(
            "POST", "/api/pages/history/info", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/list_backlinks", dependencies=protected)
    async def list_backlinks(payload: ext.ListBacklinks, request: Request):
        body = {
            "pageId": payload.page_id,
            "direction": payload.direction,
            "limit": payload.limit,
            "cursor": payload.cursor,
        }
        result = await upstream.request(
            "POST", "/api/pages/backlinks", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/list_page_labels", dependencies=protected)
    async def list_page_labels(payload: ext.ListPageLabels, request: Request):
        body = {"pageId": payload.page_id, "limit": payload.limit, "cursor": payload.cursor}
        result = await upstream.request(
            "POST", "/api/pages/labels", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/list_labels", dependencies=protected)
    async def list_labels(payload: ext.ListLabels, request: Request):
        body = {"limit": payload.limit, "cursor": payload.cursor, "type": "page"}
        result = await upstream.request(
            "POST", "/api/labels", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/list_trash", dependencies=protected)
    async def list_trash(payload: ext.ListTrash, request: Request):
        body = {"spaceId": payload.space_id, "limit": payload.limit, "cursor": payload.cursor}
        result = await upstream.request(
            "POST", "/api/pages/trash", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/resolve_comment", dependencies=protected)
    async def resolve_comment(payload: ext.ResolveComment, request: Request):
        body = {"commentId": payload.comment_id, "resolved": payload.resolved}
        result = await upstream.request(
            "POST", "/api/comments/resolve", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/add_page_labels", dependencies=protected)
    async def add_page_labels(payload: ext.AddPageLabels, request: Request):
        body = {"pageId": payload.page_id, "names": payload.names}
        result = await upstream.request(
            "POST", "/api/pages/labels/add", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/remove_page_label", dependencies=protected)
    async def remove_page_label(payload: ext.RemovePageLabel, request: Request):
        if not payload.confirm:
            raise DocmostConnectError("CONFIRM_REQUIRED", "confirm=true required", status_code=422)
        body = {"pageId": payload.page_id, "labelId": payload.label_id}
        result = await upstream.request(
            "POST",
            "/api/pages/labels/remove",
            json={k: v for k, v in body.items() if v is not None},
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.post("/v1/tools/restore_page", dependencies=protected)
    async def restore_page(payload: ext.RestorePage, request: Request):
        if not payload.confirm:
            raise DocmostConnectError("CONFIRM_REQUIRED", "confirm=true required", status_code=422)
        body = {"pageId": payload.page_id}
        result = await upstream.request(
            "POST", "/api/pages/restore", json={k: v for k, v in body.items() if v is not None}
        )
        return _success(result if result is not None else {"completed": True}, request)

    @app.get("/v1/spaces", dependencies=protected)
    async def list_spaces(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        cursor: str | None = None,
    ):
        data = await upstream.list_spaces(limit=limit, cursor=cursor)
        return _success({"items": _items(data), "upstream_meta": _meta(data)}, request)

    @app.get("/v1/current-user", dependencies=protected)
    async def get_current_user(request: Request):
        return _success(_current_user_summary(await upstream.current_user()), request)

    @app.get("/v1/workspace-members", dependencies=protected)
    async def list_workspace_members(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
        cursor: str | None = None,
    ):
        data = await upstream.list_workspace_members(limit=limit, cursor=cursor)
        return _success({"items": _items(data), "upstream_meta": _meta(data)}, request)

    @app.get("/v1/groups", dependencies=protected)
    async def list_groups(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
        cursor: str | None = None,
    ):
        data = await upstream.list_groups(limit=limit, cursor=cursor)
        return _success({"items": _items(data), "upstream_meta": _meta(data)}, request)

    @app.get("/v1/spaces/{space_id}/members", dependencies=protected)
    async def list_space_members(
        space_id: str,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
        cursor: str | None = None,
    ):
        data = await upstream.list_space_members(space_id, limit=limit, cursor=cursor)
        return _success(
            {"items": _items(data), "upstream_meta": _meta(data)},
            request,
            space_id=space_id,
        )

    @app.get("/v1/spaces/{space_id}", dependencies=protected)
    async def get_space(space_id: str, request: Request):
        return _success(await upstream.get_space(space_id), request)

    @app.get("/v1/spaces/{space_id}/pages", dependencies=protected)
    async def list_pages(
        space_id: str,
        request: Request,
        parent_page_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
        cursor: str | None = None,
    ):
        data = await upstream.list_pages(
            space_id, parent_page_id=parent_page_id, limit=limit, cursor=cursor
        )
        return _success(
            {"items": _items(data), "upstream_meta": _meta(data)},
            request,
            space_id=space_id,
        )

    async def checked_page(page_id: str, *, format: str) -> dict[str, Any]:
        page = await upstream.get_page(page_id, format=format, include_content=True)
        if not isinstance(page, dict):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED", "Unexpected page response", status_code=502
            )
        if not _space_id_from_page(page):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Page response does not identify its space",
                status_code=502,
            )
        return page

    async def checked_json_page(page_id: str) -> dict[str, Any]:
        page = await checked_page(page_id, format="json")
        content = page.get("content")
        if not isinstance(content, dict):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost JSON page content is not an object",
                status_code=502,
            )
        page["content_sha256"] = content_sha256(content)
        page["document_contract_version"] = DOCUMENT_CONTRACT_VERSION
        return page

    async def ensure_document_contract() -> None:
        if resolved_settings.DOCMOST_CONTRACT_VERSION != DOCUMENT_CONTRACT_VERSION:
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Gateway document validator does not match the configured Docmost contract",
                status_code=503,
            )
        version_data = await upstream.version()
        current = None
        if isinstance(version_data, dict):
            current = version_data.get("currentVersion") or version_data.get("version")
        if current != DOCUMENT_CONTRACT_VERSION:
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost version does not match the verified JSON document contract",
                status_code=503,
                details={
                    "expected_version": DOCUMENT_CONTRACT_VERSION,
                    "actual_version": current,
                },
            )

    @app.get("/v1/pages/{page_id}", dependencies=protected)
    async def get_page(page_id: str, request: Request):
        await ensure_document_contract()
        return _success(await checked_json_page(page_id), request)

    @app.get("/v1/pages/{page_id}/markdown", dependencies=protected)
    async def get_page_markdown(page_id: str, request: Request):
        return _success(await checked_page(page_id, format="markdown"), request)

    @app.get("/v1/pages/{page_id}/breadcrumbs", dependencies=protected)
    async def get_page_breadcrumbs(page_id: str, request: Request):
        return _success(await upstream.get_page_breadcrumbs(page_id), request)

    @app.get("/v1/pages/{page_id}/comments", dependencies=protected)
    async def list_comments(
        page_id: str,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        cursor: str | None = None,
    ):
        data = await upstream.list_comments(page_id, limit=limit, cursor=cursor)
        return _success({"items": _items(data), "upstream_meta": _meta(data)}, request)

    @app.get("/v1/recent-pages", dependencies=protected)
    async def list_recent_pages(
        request: Request,
        space_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        cursor: str | None = None,
    ):
        data = await upstream.recent_pages(space_id=space_id, limit=limit, cursor=cursor)
        return _success({"items": _items(data), "upstream_meta": _meta(data)}, request)

    @app.get("/v1/search", dependencies=protected)
    async def search(
        request: Request,
        q: Annotated[str, Query(min_length=1, max_length=500)],
        space_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        data = await upstream.search(q, space_id=space_id, limit=limit, offset=offset)
        return _success({"items": _items(data), "limit": limit, "offset": offset}, request)

    @app.post("/v1/drafts", dependencies=protected)
    async def create_draft(payload: DraftCreate, request: Request):
        result = await upstream.create_page(
            space_id=payload.space_id,
            parent_page_id=payload.parent_page_id,
            title=payload.title,
            markdown=payload.markdown,
        )
        logger.info(
            "draft_created request_id=%s space_id=%s",
            request.state.request_id,
            payload.space_id,
        )
        return _success(result, request)

    @app.post("/v1/pages/validate-json", dependencies=protected)
    async def validate_page_json(payload: PageJsonValidate, request: Request):
        await ensure_document_contract()
        validation = validate_document(payload.content, assign_missing_ids=False)
        logger.info(
            "page_json_validated request_id=%s bytes=%s nodes=%s content_sha256=%s validation_level=structural",
            request.state.request_id,
            validation.byte_size,
            validation.node_count,
            validation.content_sha256,
        )
        return _success(
            {
                "content_sha256": validation.content_sha256,
                "byte_size": validation.byte_size,
                "node_count": validation.node_count,
                "missing_id_paths": list(validation.missing_id_paths),
                "compatible": True,
                "compatibility_scope": f"docmost-{DOCUMENT_CONTRACT_VERSION}-gateway-contract",
                "structurally_valid": True,
                "validation_level": "structural",
                "upstream_schema_validation": "on_write",
                "document_contract_version": DOCUMENT_CONTRACT_VERSION,
            },
            request,
        )

    @app.post("/v1/drafts/json", dependencies=protected)
    async def create_draft_json(payload: DraftCreateJson, request: Request):
        await ensure_document_contract()
        validation = validate_document(payload.content, assign_missing_ids=True)
        result = await upstream.create_page_json(
            space_id=payload.space_id,
            parent_page_id=payload.parent_page_id,
            title=payload.title,
            content=validation.content,
        )
        page_id = result.get("id") if isinstance(result, dict) else None
        if not isinstance(page_id, str):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost create response does not identify the created page",
                status_code=502,
            )
        saved = await checked_json_page(page_id)
        saved_hash = saved["content_sha256"]
        logger.info(
            "page_json_created request_id=%s page_id=%s bytes=%s nodes=%s content_sha256=%s assigned_ids=%s verified=%s",
            request.state.request_id,
            page_id,
            validation.byte_size,
            validation.node_count,
            validation.content_sha256,
            validation.assigned_id_count,
            saved_hash == validation.content_sha256,
        )
        return _success(
            {
                "page": saved,
                "content_sha256": saved_hash,
                "input_content_sha256": validation.content_sha256,
                "saved_content_sha256": saved_hash,
                "expected_content_sha256": validation.content_sha256,
                "verified": saved_hash == validation.content_sha256,
                "assigned_id_count": validation.assigned_id_count,
            },
            request,
        )

    @app.post("/v1/images/upload", dependencies=protected)
    async def upload_image(payload: ImageUpload, request: Request):
        content = payload.decode_and_validate(
            max_upload_bytes=resolved_settings.DOCMOST_MAX_UPLOAD_BYTES
        )
        attachment = await upstream.upload_image(
            page_id=payload.page_id,
            file_name=payload.file_name,
            mime_type=payload.mime_type.lower(),
            content=content,
        )
        attachment_id = attachment.get("id")
        attachment_file_name = attachment.get("fileName")
        if not isinstance(attachment_id, str) or not isinstance(attachment_file_name, str):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost upload response does not contain attachment metadata",
                status_code=502,
            )
        markdown = (
            f"![{_markdown_alt_text(payload.alt_text)}]"
            f"(/api/files/{attachment_id}/{quote(attachment_file_name, safe='')})"
        )
        logger.info(
            "image_uploaded request_id=%s page_id=%s bytes=%s mime_type=%s",
            request.state.request_id,
            payload.page_id,
            len(content),
            payload.mime_type.lower(),
        )
        return _success({"attachment": attachment, "markdown": markdown}, request)

    @app.post("/v1/files/upload", dependencies=protected)
    async def upload_file(payload: FileUpload, request: Request):
        content = payload.decode_and_validate(
            max_upload_bytes=resolved_settings.DOCMOST_MAX_UPLOAD_BYTES
        )
        attachment = await upstream.upload_file(
            page_id=payload.page_id,
            file_name=payload.file_name,
            mime_type=payload.mime_type.lower(),
            content=content,
        )
        attachment_id = attachment.get("id")
        name = attachment.get("fileName")
        if not isinstance(attachment_id, str) or not isinstance(name, str):
            raise DocmostConnectError(
                "DOCMOST_CONTRACT_CHANGED",
                "Docmost upload response lacks file metadata",
                status_code=502,
            )
        label = _markdown_alt_text(html.escape(name, quote=False))
        for char in ("`", "*", "_"):
            label = label.replace(char, "\\" + char)
        markdown = f"[{label}](/api/files/{quote(attachment_id, safe='')}/{quote(name, safe='')})"
        logger.info(
            "file_uploaded request_id=%s page_id=%s bytes=%s mime_type=%s",
            request.state.request_id,
            payload.page_id,
            len(content),
            payload.mime_type.lower(),
        )
        return _success({"attachment": attachment, "markdown": markdown}, request)

    @app.post("/v1/files/attach", dependencies=protected)
    async def attach_file(payload: FileAttach, request: Request):
        async with page_lock(payload.page_id):
            await ensure_document_contract()
            result = await attach_file_to_page(
                upstream, payload, max_upload_bytes=resolved_settings.DOCMOST_MAX_UPLOAD_BYTES
            )
            logger.info(
                "file_attached request_id=%s page_id=%s verified=%s",
                request.state.request_id,
                payload.page_id,
                result["verified"],
            )
            return _success(result, request)

    @app.get("/v1/attachments/{attachment_id}/download", dependencies=protected)
    async def get_attachment_download(attachment_id: uuid.UUID, request: Request):
        result = await download_attachment(
            upstream,
            str(attachment_id),
            max_download_bytes=resolved_settings.DOCMOST_MAX_DOWNLOAD_BYTES,
        )
        return _success(result, request)

    @app.post("/v1/pages/patch", dependencies=protected)
    async def patch_page(payload: PagePatch, request: Request):
        async with page_lock(payload.page_id):
            await ensure_document_contract()
            current = await checked_json_page(payload.page_id)
            validation = build_page_patch(current["content"], payload)
            # Re-read after preparing the edit. Docmost has no atomic CAS endpoint.
            latest = await checked_json_page(payload.page_id)
            if not hmac.compare_digest(latest["content_sha256"], payload.expected_content_sha256):
                raise DocmostConnectError(
                    "PAGE_CONTENT_CONFLICT", "Page changed before write", status_code=409
                )
            await upstream.update_page_json(payload.page_id, content=validation.content)
            saved = await checked_json_page(payload.page_id)
            return _success(
                {
                    "page": saved,
                    "content_sha256": saved["content_sha256"],
                    "previous_content_sha256": payload.expected_content_sha256,
                    "expected_content_sha256": validation.content_sha256,
                    "verified": hmac.compare_digest(
                        saved["content_sha256"], validation.content_sha256
                    ),
                },
                request,
            )

    @app.get("/v1/pages/{page_id}/attachments", dependencies=protected)
    async def list_page_attachments(
        page_id: uuid.UUID,
        request: Request,
        limit: int = Query(default=100, ge=1, le=100),
        cursor: str | None = None,
    ):
        data = await upstream.list_page_attachments(str(page_id), limit, cursor)
        return _success({"items": _items(data), "upstream_meta": _meta(data)}, request)

    @app.get("/v1/attachments/{attachment_id}", dependencies=protected)
    async def get_attachment_info(attachment_id: uuid.UUID, request: Request):
        return _success(await upstream.get_attachment_info(str(attachment_id)), request)

    @app.post("/v1/comments", dependencies=protected)
    async def create_comment(payload: CommentCreate, request: Request):
        result = await upstream.create_comment(
            page_id=payload.page_id,
            content=_comment_document(payload.text),
            parent_comment_id=payload.parent_comment_id,
        )
        logger.info(
            "comment_created request_id=%s page_id=%s reply=%s",
            request.state.request_id,
            payload.page_id,
            payload.parent_comment_id is not None,
        )
        return _success(result, request)

    @app.post("/v1/comments/update", dependencies=protected)
    async def update_comment(payload: CommentUpdate, request: Request):
        result = await upstream.update_comment(
            payload.comment_id, content=_comment_document(payload.text)
        )
        logger.info(
            "comment_updated request_id=%s comment_id=%s",
            request.state.request_id,
            payload.comment_id,
        )
        return _success(result, request)

    @app.post("/v1/comments/delete", dependencies=protected)
    async def delete_comment(payload: CommentDelete, request: Request):
        await upstream.delete_comment(payload.comment_id)
        logger.info(
            "comment_deleted request_id=%s comment_id=%s",
            request.state.request_id,
            payload.comment_id,
        )
        return _success({"comment_id": payload.comment_id, "deleted": True}, request)

    @app.post("/v1/pages/duplicate", dependencies=protected)
    async def duplicate_page(payload: PageDuplicate, request: Request):
        result = await upstream.duplicate_page(payload.page_id)
        logger.info(
            "page_duplicated request_id=%s page_id=%s",
            request.state.request_id,
            payload.page_id,
        )
        return _success(result, request)

    @app.post("/v1/pages/copy-to-space", dependencies=protected)
    async def copy_page_to_space(payload: PageCopyToSpace, request: Request):
        result = await upstream.duplicate_page(payload.page_id, space_id=payload.space_id)
        logger.info(
            "page_copied_to_space request_id=%s page_id=%s space_id=%s",
            request.state.request_id,
            payload.page_id,
            payload.space_id,
        )
        return _success(result, request)

    @app.post("/v1/pages/move", dependencies=protected)
    async def move_page(payload: PageMove, request: Request):
        result = await upstream.move_page(
            payload.page_id,
            position=payload.position,
            parent_page_id=payload.parent_page_id,
            move_to_root=payload.move_to_root,
        )
        logger.info(
            "page_moved request_id=%s page_id=%s parent_changed=%s move_to_root=%s",
            request.state.request_id,
            payload.page_id,
            payload.parent_page_id is not None,
            payload.move_to_root,
        )
        return _success(result, request)

    @app.post("/v1/pages/move-to-space", dependencies=protected)
    async def move_page_to_space(payload: PageMoveToSpace, request: Request):
        result = await upstream.move_page_to_space(payload.page_id, space_id=payload.space_id)
        logger.info(
            "page_moved_to_space request_id=%s page_id=%s space_id=%s",
            request.state.request_id,
            payload.page_id,
            payload.space_id,
        )
        return _success(result, request)

    @app.post("/v1/pages/delete", dependencies=protected)
    async def delete_page(payload: PageDelete, request: Request):
        await upstream.delete_page(payload.page_id)
        logger.info(
            "page_trashed request_id=%s page_id=%s",
            request.state.request_id,
            payload.page_id,
        )
        return _success({"page_id": payload.page_id, "trashed": True}, request)

    @app.post("/v1/pages/update", dependencies=protected)
    async def update_page(payload: PageUpdate, request: Request):
        async with page_lock(payload.page_id):
            result = await upstream.update_page(
                payload.page_id,
                title=payload.title,
                markdown=payload.markdown,
                operation=payload.operation,
            )
            logger.info(
                "page_updated request_id=%s page_id=%s title_changed=%s content_changed=%s operation=%s",
                request.state.request_id,
                payload.page_id,
                payload.title is not None,
                payload.markdown is not None,
                payload.operation,
            )
            return _success(result, request)

    @app.post("/v1/pages/update-json", dependencies=protected)
    async def update_page_json(payload: PageJsonUpdate, request: Request):
        async with page_lock(payload.page_id):
            await ensure_document_contract()
            current = await checked_json_page(payload.page_id)
            previous_hash = current["content_sha256"]
            if not hmac.compare_digest(previous_hash, payload.expected_content_sha256):
                raise DocmostConnectError(
                    "PAGE_CONTENT_CONFLICT",
                    "The page changed since it was read; fetch its current JSON before retrying",
                    status_code=409,
                    details={
                        "actual_content_sha256": previous_hash,
                        "updated_at": current.get("updatedAt"),
                    },
                )
            validation = validate_document(payload.content, assign_missing_ids=True)
            await upstream.update_page_json(payload.page_id, content=validation.content)
            saved = await checked_json_page(payload.page_id)
            saved_hash = saved["content_sha256"]
            verified = hmac.compare_digest(saved_hash, validation.content_sha256)
            logger.info(
                "page_json_updated request_id=%s page_id=%s bytes=%s nodes=%s previous_sha256=%s content_sha256=%s assigned_ids=%s verified=%s",
                request.state.request_id,
                payload.page_id,
                validation.byte_size,
                validation.node_count,
                previous_hash,
                saved_hash,
                validation.assigned_id_count,
                verified,
            )
            return _success(
                {
                    "page": saved,
                    "previous_content_sha256": previous_hash,
                    "content_sha256": saved_hash,
                    "saved_content_sha256": saved_hash,
                    "expected_content_sha256": validation.content_sha256,
                    "verified": verified,
                    "assigned_id_count": validation.assigned_id_count,
                },
                request,
            )

    return app


def run() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.LOG_LEVEL.upper())
    uvicorn.run(
        create_app(settings=settings),
        host=settings.DOCMOST_GATEWAY_HOST,
        port=settings.DOCMOST_GATEWAY_PORT,
        log_level=settings.LOG_LEVEL.lower(),
    )


if __name__ == "__main__":
    run()
