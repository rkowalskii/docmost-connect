"""Exercise an empty ephemeral Docmost instance on the CI runner."""

import asyncio
import secrets

import httpx

from docmost_connect.config import Settings
from docmost_connect.docmost_client import DocmostClient
from docmost_connect.gateway import create_app


async def run():
    url = "http://localhost:3000"
    email = "ci@example.com"
    password = secrets.token_hex(24)
    async with httpx.AsyncClient() as setup:
        response = await setup.post(
            url + "/api/auth/setup",
            json={
                "email": email,
                "password": password,
                "workspaceName": "Test",
                "name": "CI Admin",
            },
            timeout=30,
        )
    response.raise_for_status()
    config = Settings(
        DOCMOST_BASE_URL=url,
        DOCMOST_SERVICE_EMAIL=email,
        DOCMOST_SERVICE_PASSWORD=password,
        GATEWAY_API_TOKEN=secrets.token_hex(32),
    )
    async with DocmostClient(config) as client:
        assert (await client.version())["currentVersion"] == config.DOCMOST_CONTRACT_VERSION
        space = (await client.list_spaces())["items"][0]
        app = create_app(settings=config, docmost_client=client)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://gateway",
            headers={"Authorization": f"Bearer {config.GATEWAY_API_TOKEN.get_secret_value()}"},
        ) as gateway:
            version = config.DOCMOST_CONTRACT_VERSION
            ready = await gateway.get("/health/ready")
            assert ready.json()["data"]["docmost_version"] == version
            check = await gateway.post("/v1/tools/check_compatibility")
            assert check.json()["data"]["compatible"] is True
            document = {
                "type": "doc",
                "content": [
                    {
                        "type": "paragraph",
                        "attrs": {
                            "id": "abcdefghijkl",
                            "dir": "auto",
                            "indent": 1,
                            "textAlign": "center",
                        },
                        "content": [{"type": "text", "text": "First"}],
                    }
                ],
            }
            created = await gateway.post(
                "/v1/drafts/json",
                json={"space_id": space["id"], "title": "Example", "content": document},
            )
            created.raise_for_status()
            page = created.json()["data"]["page"]
            assert page["document_contract_version"] == version
            assert page["content"]["content"][0]["content"][0]["text"] == "First"
            page_id = page["id"]
            page["content"]["content"][0]["content"][0]["text"] = "Second"
            update = {
                "page_id": page_id,
                "expected_content_sha256": page["content_sha256"],
                "content": page["content"],
            }
            saved = await gateway.post("/v1/pages/update-json", json=update)
            saved.raise_for_status()
            result = saved.json()["data"]
            assert result["verified"] is True, (page["content"], result["page"]["content"])
            stale = await gateway.post("/v1/pages/update-json", json=update)
            assert stale.status_code == 409
            markdown = await client.get_page(page_id, format="markdown")
            assert "Second" in markdown["content"]

            # Yjs materializes the default direction. Never hide a hash mismatch.
            update["expected_content_sha256"] = result["content_sha256"]
            paragraph = update["content"]["content"][0]
            del paragraph["attrs"]["dir"]
            paragraph["content"][0]["text"] = "Third"
            normalized = await gateway.post("/v1/pages/update-json", json=update)
            normalized.raise_for_status()
            actual = normalized.json()["data"]
            assert actual["verified"] is False
            paragraph["attrs"]["dir"] = "auto"
            assert actual["page"]["content"] == update["content"]
            reread = await gateway.get(f"/v1/pages/{page_id}")
            assert reread.json()["data"]["content_sha256"] == actual["content_sha256"]


if __name__ == "__main__":
    asyncio.run(run())
