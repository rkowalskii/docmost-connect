"""Exercise an empty ephemeral Docmost instance on the CI runner."""

import asyncio
import secrets

import httpx

from docmost_connect.config import Settings
from docmost_connect.docmost_client import DocmostClient
from docmost_connect.prosemirror import DOCUMENT_CONTRACT_VERSION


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
        assert (await client.version())["currentVersion"] == DOCUMENT_CONTRACT_VERSION
        space = (await client.list_spaces())["items"][0]
        page = await client.create_page_json(
            space_id=space["id"],
            parent_page_id=None,
            title="Example",
            content={"type": "doc", "content": [{"type": "paragraph"}]},
        )
        assert (await client.get_page(page["id"]))["content"]["type"] == "doc"


if __name__ == "__main__":
    asyncio.run(run())
