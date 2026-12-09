"""Local real-stack harness for the custom-plugin browser flow.

Starts a fake remote MCP server and the real FastAPI app against a dedicated
test database/user-plugin root. It is development-only and never imported by
the application.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
from pathlib import Path

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

E2E_USER_EMAIL = "custom-ui-e2e@example.com"
E2E_ROOT = Path("/tmp/tripflow-custom-plugin-ui-e2e")
TEST_DSN = "mysql+aiomysql://root:tripflow@localhost:3306/tripflow_test"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-port", type=int, default=8004)
    parser.add_argument("--mcp-port", type=int, default=8131)
    args = parser.parse_args()

    os.environ.update({
        "TRIPFLOW_ENV": "dev",
        "TRIPFLOW_COOKIE_SECURE": "0",
        "TRIPFLOW_MYSQL_DSN": TEST_DSN,
        "TRIPFLOW_USER_PLUGIN_ROOT": str(E2E_ROOT / "users"),
        "TRIPFLOW_SSRF_ALLOW_LOOPBACK": "1",
        "TRIPFLOW_SECRET_KEY": "custom-plugin-ui-e2e-secret",
    })
    shutil.rmtree(E2E_ROOT, ignore_errors=True)
    (E2E_ROOT / "users").mkdir(parents=True)

    server = MCPServer("custom-plugin-e2e")

    @server.tool()
    async def search_places(query: str) -> dict:
        return {"markdown": f"Local custom result: {query}"}

    mcp_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False,
        ),
    )

    from src.api import app
    from src.plugin_host.runtime import close_remote_sessions

    mcp_server = uvicorn.Server(uvicorn.Config(
        mcp_app, host="127.0.0.1", port=args.mcp_port, log_level="warning",
    ))
    app_server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=args.app_port, log_level="warning",
    ))
    tasks = [
        asyncio.create_task(mcp_server.serve(), name="fake-mcp"),
        asyncio.create_task(app_server.serve(), name="tripflow-app"),
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        await close_remote_sessions()
        shutil.rmtree(E2E_ROOT, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
