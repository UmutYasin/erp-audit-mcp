"""Local web server behind the browser interface.

It listens on the loopback address only. An uploaded file lives in a temporary directory for the
duration of one request.
"""

from __future__ import annotations

import argparse
import socket
import sys
import tempfile
import webbrowser
from collections.abc import Sequence
from pathlib import Path, PurePath
from urllib.parse import unquote

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from erp_audit import __version__
from erp_audit.core.errors import ErpAuditError, FileTooLargeError, InvalidArgumentError
from erp_audit.core.inventory import find_stock_alerts
from erp_audit.core.models import (
    RULES,
    AuditReport,
    FrozenModel,
    InventoryRecord,
    RuleInfo,
    StockAlert,
    safe_text,
)
from erp_audit.core.reporting import to_csv
from erp_audit.core.sandbox import DEFAULT_MAX_FILE_BYTES, detect_format, sample_data_dir
from erp_audit.core.service import AuditService

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
# A custom header makes browsers block requests that other web sites send to this server.
FILE_NAME_HEADER = "X-File-Name"
SAMPLE_FILE = "sample_migration.xml"
STATIC_DIR = Path(__file__).with_name("static")

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class RowInfo(FrozenModel):
    """What the page shows next to a finding."""

    name: str
    warehouse: str


class AuditView(FrozenModel):
    """Everything the page needs about one file."""

    report: AuditReport
    rules: tuple[RuleInfo, ...]
    rows: dict[int, RowInfo]
    stock_alerts: tuple[StockAlert, ...]


class _SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(_SECURITY_HEADERS)
            await send(message)

        await self._app(scope, receive, send_with_headers)


def create_app(*, max_file_bytes: int = DEFAULT_MAX_FILE_BYTES) -> Starlette:
    async def audit(request: Request) -> Response:
        name, content = await _read_upload(request, max_file_bytes)
        report, records = await run_in_threadpool(_inspect, name, content)
        view = await run_in_threadpool(_build_view, report, records)
        return Response(view, media_type="application/json")

    async def export(request: Request) -> Response:
        name, content = await _read_upload(request, max_file_bytes)
        report, _ = await run_in_threadpool(_inspect, name, content)
        return Response(to_csv(report).encode("utf-8-sig"), media_type="text/csv")

    return Starlette(
        routes=[
            Route("/", _index),
            Route("/api/audit", audit, methods=["POST"]),
            Route("/api/report.csv", export, methods=["POST"]),
            Route(f"/{SAMPLE_FILE}", _sample),
            Mount("/static", StaticFiles(directory=STATIC_DIR)),
        ],
        middleware=[
            Middleware(_SecurityHeaders),
            # Rejects foreign host names, which stops DNS rebinding.
            Middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"]),
        ],
        exception_handlers={ErpAuditError: _expected_error},
    )


async def _index(_: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html")


async def _sample(_: Request) -> Response:
    return FileResponse(sample_data_dir() / SAMPLE_FILE)


async def _expected_error(_: Request, error: Exception) -> Response:
    status = 413 if isinstance(error, FileTooLargeError) else 422
    return JSONResponse({"error": str(error)}, status_code=status)


async def _read_upload(request: Request, max_file_bytes: int) -> tuple[str, bytes]:
    name = safe_text(unquote(request.headers.get(FILE_NAME_HEADER, "")), max_length=200)
    if not name:
        raise InvalidArgumentError("Dosya adı gönderilmedi.")
    detect_format(PurePath(name))
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > max_file_bytes:
            raise FileTooLargeError(
                f"Dosya çok büyük, sınır {max_file_bytes // 1024**2} MB. Dosyayı parçalara bölün."
            )
    return name, bytes(content)


def _inspect(name: str, content: bytes) -> tuple[AuditReport, tuple[InventoryRecord, ...]]:
    """Audit the bytes under a neutral file name, so the given name never becomes a path."""
    with tempfile.TemporaryDirectory(prefix="erp-audit-") as directory:
        path = Path(directory) / f"upload{PurePath(name).suffix.lower()}"
        path.write_bytes(content)
        service, file = AuditService.for_file(path)
        report, records = service.inspect(file)
    return report.model_copy(update={"source": name}), records


def _build_view(report: AuditReport, records: Sequence[InventoryRecord]) -> str:
    mentioned = {issue.row for issue in report.issues}
    return AuditView(
        report=report,
        rules=tuple(RULES[code] for code in report.summary.by_code),
        rows={
            record.row: RowInfo(name=record.name, warehouse=record.warehouse)
            for record in records
            if record.row in mentioned
        },
        stock_alerts=tuple(find_stock_alerts(records)),
    ).model_dump_json()


def _listen(port: int) -> socket.socket:
    """Bind the port, or any free one when it is taken."""
    for candidate in (port, 0):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            # Without this, Windows lets two programs share one port.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, candidate))
        except OSError:
            listener.close()
            continue
        listener.listen()
        return listener
    raise SystemExit("Hata: Yerel bağlantı noktası açılamadı.")


def main(arguments: Sequence[str] | None = None) -> None:
    """Start the server and open the page in the default browser."""
    parser = argparse.ArgumentParser(
        prog="erp-audit-web", description="Denetim ekranını tarayıcıda açar."
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="bağlantı noktası")
    parser.add_argument("--no-browser", action="store_true", help="tarayıcıyı kendiliğinden açmaz")
    parser.add_argument("--version", action="version", version=f"erp-audit-web {__version__}")
    options = parser.parse_args(arguments)
    if not 0 <= options.port <= 65535:
        parser.error("--port 0 ile 65535 arasında olmalı")

    listener = _listen(options.port)
    address = f"http://{HOST}:{listener.getsockname()[1]}"
    print(f"Denetim ekranı: {address}\nKapatmak için bu pencereyi kapatın veya Ctrl+C'ye basın.")
    sys.stdout.flush()
    if not options.no_browser:
        webbrowser.open(address)
    uvicorn.Server(uvicorn.Config(create_app(), log_level="warning")).run(sockets=[listener])


if __name__ == "__main__":
    main()
