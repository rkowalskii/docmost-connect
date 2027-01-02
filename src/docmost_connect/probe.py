from __future__ import annotations

import asyncio
import json
from typing import Any

from .config import get_settings
from .docmost_client import DocmostClient
from .prosemirror import SUPPORTED_CONTRACTS


async def probe() -> dict[str, Any]:
    settings = get_settings()
    result: dict[str, Any] = {
        "ok": False,
        "docmost_version": None,
        "auth": "failed",
        "spaces": "failed",
        "page_tree": "skipped",
        "markdown": "skipped",
        "search": "skipped",
        "secrets_exposed": False,
    }
    async with DocmostClient(settings) as client:
        await client.health()
        version = await client.version()
        if isinstance(version, dict):
            result["docmost_version"] = version.get("currentVersion") or version.get("version")
        if (
            settings.DOCMOST_CONTRACT_VERSION not in SUPPORTED_CONTRACTS
            or result["docmost_version"] != settings.DOCMOST_CONTRACT_VERSION
        ):
            raise RuntimeError("Docmost version does not match the verified contract")
        await client.current_user()
        result["auth"] = "ok"

        spaces_data = await client.list_spaces(limit=100)
        spaces = spaces_data.get("items", []) if isinstance(spaces_data, dict) else spaces_data
        readable = spaces or []
        result["spaces"] = "ok"
        result["readable_space_count"] = len(readable)

        if readable:
            space_id = str(readable[0]["id"])
            pages_data = await client.list_pages(space_id, limit=100)
            pages = pages_data.get("items", []) if isinstance(pages_data, dict) else pages_data
            pages = pages or []
            result["page_tree"] = "ok"
            result["root_page_count"] = len(pages)
            if pages:
                page = await client.get_page(str(pages[0]["id"]), format="markdown")
                content = page.get("content") if isinstance(page, dict) else None
                if not isinstance(content, str):
                    raise RuntimeError("Markdown contract mismatch")
                result["markdown"] = "ok"
            await client.search("docmost-contract-probe-no-match", space_id=space_id, limit=1)
            result["search"] = "ok"

    result["ok"] = all(
        result[key] in {"ok", "skipped"}
        for key in ("auth", "spaces", "page_tree", "markdown", "search")
    )
    return result


def run() -> None:
    try:
        result = asyncio.run(probe())
    except Exception as exc:  # noqa: BLE001 - never print credentials in a CLI traceback
        result = {
            "ok": False,
            "error": type(exc).__name__,
            "secrets_exposed": False,
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    run()
