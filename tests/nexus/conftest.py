"""Two ways to test the Nexus tools: against canned answers, and against a real Nexus ERP.

The canned answers always run. The `live` tests start the real backend with an empty temporary
database and run only when NEXUS_ERP_BACKEND names the `backend` folder of nexus-erp:

    NEXUS_ERP_BACKEND   folder that contains the `app` package
    NEXUS_ERP_PYTHON    its Python, by default the .venv inside that folder
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from mcp import Client

from erp_audit.nexus.client import NexusClient, NexusError
from erp_audit.nexus.server import create_server

START_TIMEOUT_SECONDS = 60


class FakeNexus:
    """Answers requests from a table and remembers them. An unexpected request fails the test."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self._answers: dict[tuple[str, str], tuple[int, Any]] = {}

    def answer(self, method: str, path: str, body: Any = None, status: int = 200) -> None:
        self._answers[method, f"/api{path}"] = (status, body)

    def page(self, path: str, *items: dict[str, Any], total: int | None = None) -> None:
        """Answer a list endpoint with these items on its first page."""
        count = len(items) if total is None else total
        self.answer("GET", path, {"items": list(items), "total": count, "page": 1, "size": 200})

    def client(self) -> NexusClient:
        return NexusClient("http://nexus.test", transport=httpx2.MockTransport(self._handle))

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        assert key in self._answers, f"unexpected request: {key}"
        status, body = self._answers[key]
        return httpx2.Response(status) if body is None else httpx2.Response(status, json=body)

    def sent(self, method: str) -> list[tuple[str, Any]]:
        """Path and JSON body of every request with this method."""
        return [
            (request.url.path, json.loads(request.content) if request.content else None)
            for request in self.requests
            if request.method == method
        ]


class Assistant:
    """Calls tools the way an assistant does: through a real MCP client."""

    def __init__(self, nexus: NexusClient, *, allow_write: bool = True) -> None:
        self.nexus = nexus
        self._server = create_server(nexus, allow_write=allow_write)

    def call(self, tool: str, **arguments: Any) -> Any:
        async def main() -> Any:
            async with Client(self._server) as client:
                return await client.call_tool(tool, arguments)

        return anyio.run(main)

    def ok(self, tool: str, **arguments: Any) -> Any:
        result = self.call(tool, **arguments)
        assert not result.is_error, result.content
        return result.structured_content

    def error(self, tool: str, **arguments: Any) -> str:
        result = self.call(tool, **arguments)
        assert result.is_error, result.structured_content
        return str(result.content[0].text)

    def tools(self) -> dict[str, Any]:
        async def main() -> Any:
            async with Client(self._server) as client:
                return (await client.list_tools()).tools

        return {tool.name: tool for tool in anyio.run(main)}


@pytest.fixture
def fake() -> FakeNexus:
    return FakeNexus()


@pytest.fixture
def assistant(fake: FakeNexus) -> Assistant:
    """Works on the canned answers of `fake`."""
    return Assistant(fake.client())


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(scope="session")
def live_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = os.environ.get("NEXUS_ERP_BACKEND")
    if not folder:
        pytest.skip("NEXUS_ERP_BACKEND is not set")
    backend = Path(folder)
    scripts = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    python = os.environ.get("NEXUS_ERP_PYTHON") or str(backend / ".venv" / scripts)
    work = tmp_path_factory.mktemp("nexus")
    port = _free_port()
    environment = {
        **os.environ,
        # Never the real database: the tests add, change and delete records.
        "DATABASE_URL": f"sqlite:///{(work / 'erp.db').as_posix()}",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    command = [python, "-m", "uvicorn", "app.main:app", "--port", str(port)]
    log_file = work / "backend.log"
    with log_file.open("wb") as log:
        process = subprocess.Popen(
            command, cwd=backend, env=environment, stdout=log, stderr=subprocess.STDOUT
        )
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_until_ready(url, process, log_file)
        yield url
    finally:
        process.terminate()
        process.wait(timeout=20)


def _wait_until_ready(url: str, process: subprocess.Popen[bytes], log_file: Path) -> None:
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    with NexusClient(url) as nexus:
        while True:
            try:
                nexus.get("/health")
                return
            except NexusError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"Nexus did not start:\n{log_file.read_text(errors='replace')}")
                time.sleep(0.2)


@pytest.fixture
def live(live_url: str) -> Iterator[Assistant]:
    """Works on a real Nexus. Tests share its database, so each one uses codes of its own."""
    with NexusClient(live_url) as nexus:
        yield Assistant(nexus)
