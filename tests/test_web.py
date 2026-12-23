"""The local web server: uploads, errors, the CSV report and request isolation."""

from __future__ import annotations

import csv
import io
import re
import socket
import tempfile
from urllib.parse import quote

import pytest
from starlette.testclient import TestClient

from erp_audit.web import server


def upload(client, path, content, name="stok.csv"):
    return client.post(path, content=content, headers={server.FILE_NAME_HEADER: quote(name)})


@pytest.fixture
def client():
    with TestClient(server.create_app(), base_url="http://127.0.0.1") as test_client:
        yield test_client


@pytest.mark.parametrize(
    "name", ["sample_migration.xml", "sample_inventory.csv", "sample_inventory.db"]
)
def test_page_and_cli_agree(client, data_dir, audit, name):
    view = upload(client, "/api/audit", (data_dir / name).read_bytes(), name).json()
    assert view["report"] == audit(data_dir / name).model_dump(mode="json")
    assert [rule["code"] for rule in view["rules"]] == list(view["report"]["summary"]["by_code"])


def test_view_describes_the_rows_with_findings(client, write_csv, make_row):
    rows = [make_row(1), make_row(2, barcode=""), make_row(3, quantity="4", critical_level="10")]
    view = upload(client, "/api/audit", write_csv(rows).read_bytes()).json()
    assert view["rows"] == {
        "2": {"name": "Ürün 2", "warehouse": "MERKEZ"},
        "3": {"name": "Ürün 3", "warehouse": "MERKEZ"},
    }
    assert [(alert["sku"], alert["shortage"]) for alert in view["stock_alerts"]] == [("SKU-3", "6")]


def test_file_name_is_shown_but_never_used_as_a_path(client, write_csv, make_row, tmp_path):
    name = "../../Göç dosyası #1.CSV"
    response = upload(client, "/api/audit", write_csv([make_row()]).read_bytes(), name)
    assert response.json()["report"]["source"] == name
    assert [path.name for path in tmp_path.iterdir()] == ["stock.csv"]


@pytest.mark.parametrize("content", [b"a,b\n1,2\n", b"sku,name,unit,warehouse,quantity\n"])
def test_upload_is_deleted(client, monkeypatch, tmp_path, content):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert upload(client, "/api/audit", content).status_code == 422
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("endpoint", ["/api/audit", "/api/report.csv"])
@pytest.mark.parametrize(
    ("name", "content", "status", "message"),
    [
        ("stok.xlsx", b"x", 422, "Desteklenmeyen dosya türü"),
        ("stok.csv", b"a,b\n1,2\n", 422, "Zorunlu sütun eksik"),
        ("", b"x", 422, "Dosya adı"),
        ("stok.csv", b"x" * 2_000_000, 413, "sınır 1 MB"),
    ],
    ids=["type", "columns", "no-name", "too-large"],
)
def test_expected_errors(endpoint, name, content, status, message):
    app = server.create_app(max_file_bytes=1024**2)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = upload(client, endpoint, content, name)
    assert response.status_code == status
    assert message in response.json()["error"]


def test_csv_report(client, write_csv, make_row):
    rows = [make_row(1, sku="=1+1", barcode=""), make_row(2)]
    response = upload(client, "/api/report.csv", write_csv(rows).read_bytes())
    assert response.content.startswith(b"\xef\xbb\xbf")
    header, *findings = csv.reader(
        io.StringIO(response.content.decode("utf-8-sig"), newline=""), delimiter=";"
    )
    assert header == ["Kayıt", "Satır", "Önem", "Kural", "SKU", "Açıklama"]
    assert [row[:5] for row in findings] == [["1", "2", "Hata", "Eksik barkod", "'=1+1"]]


def test_foreign_host_is_rejected(client):
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_other_sites_get_no_permission(client):
    response = client.options(
        "/api/audit",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": server.FILE_NAME_HEADER,
        },
    )
    assert not [name for name in response.headers if name.startswith("access-control-")]


def test_page_uses_only_local_files(client):
    page = client.get("/")
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]
    links = re.findall(r'(?:src|href)="([^"]+)"', page.text)
    assert links
    for link in links:
        assert link.startswith("/static/")
        assert client.get(link).status_code == 200


def test_sample_is_served(client, data_dir):
    expected = (data_dir / server.SAMPLE_FILE).read_bytes()
    assert client.get(f"/{server.SAMPLE_FILE}").content == expected


def test_busy_port_falls_back_to_a_free_one():
    with server._listen(0) as first:
        port = first.getsockname()[1]
        with server._listen(port) as second:
            assert second.getsockname()[0] == server.HOST
            assert second.getsockname()[1] != port


def test_main_opens_the_page_it_serves(monkeypatch, capsys):
    opened, served = [], []

    def run(self, sockets: list[socket.socket]) -> None:
        served.append(sockets[0].getsockname())
        sockets[0].close()

    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    monkeypatch.setattr(server.uvicorn.Server, "run", run)
    server.main(["--port", "0"])
    server.main(["--port", "0", "--no-browser"])
    assert opened == [f"http://{served[0][0]}:{served[0][1]}"]
    assert opened[0] in capsys.readouterr().out
