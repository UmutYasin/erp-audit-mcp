"""The MCP surface, driven by a real client: in process, and once over stdio."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sysconfig

import anyio
import pytest
from mcp import Client, MCPError, StdioServerParameters

from erp_audit.core.models import RULES
from erp_audit.core.sandbox import DATA_DIR_ENV
from erp_audit.core.service import AuditService
from erp_audit.core.validators import schema_text
from erp_audit.mcp_server.server import create_server

XML = "sample_migration.xml"
TOOLS = {
    "list_data_files",
    "audit_file",
    "find_duplicates",
    "check_critical_stock",
    "lookup_item",
    "check_barcode",
    "build_markdown_report",
}


def with_client(target, action):
    async def main():
        async with Client(target) as client:
            return await action(client)

    return anyio.run(main)


@pytest.fixture
def call(data_dir):
    def run(tool, *, root=data_dir, **arguments):
        return with_client(create_server(root), lambda client: client.call_tool(tool, arguments))

    return run


@pytest.fixture
def structured(call):
    def run(tool, **arguments):
        result = call(tool, **arguments)
        assert not result.is_error, result.content
        return result.structured_content

    return run


def read_error(data_dir, uri):
    """The text a client sees. Caught inside the session, which would wrap it in a group."""

    async def action(client):
        with pytest.raises(MCPError) as error:
            await client.read_resource(uri)
        return str(error.value)

    return with_client(create_server(data_dir), action)


def rows(page):
    return [issue["row"] for issue in page["issues"]]


# --- Surface ----------------------------------------------------------------------------------


def test_exact_tool_set_is_read_only(data_dir):
    tools = with_client(create_server(data_dir), lambda client: client.list_tools()).tools
    assert {tool.name for tool in tools} == TOOLS
    for tool in tools:
        hints = tool.annotations
        assert (
            hints.read_only_hint,
            hints.destructive_hint,
            hints.idempotent_hint,
            hints.open_world_hint,
        ) == (True, False, True, False), tool.name
        assert tool.description, tool.name


def test_instructions_call_file_content_data(data_dir):
    async def instructions(client):
        return client.instructions

    text = with_client(create_server(data_dir), instructions).lower()
    assert "instruction" in text or "talimat" in text


def test_resource_lists(data_dir):
    server = create_server(data_dir)
    listed = with_client(server, lambda client: client.list_resources()).resources
    templates = with_client(server, lambda client: client.list_resource_templates())
    assert {str(resource.uri) for resource in listed} == {
        "erp://files",
        "erp://rules",
        "erp://schema/inventory.xsd",
    }
    assert [template.uri_template for template in templates.resource_templates] == [
        "erp://report/{file}"
    ]


# --- Tools ------------------------------------------------------------------------------------


def test_list_data_files(structured):
    files = {file["name"]: file["format"] for file in structured("list_data_files")["files"]}
    assert files == {
        "sample_inventory.csv": "csv",
        "sample_inventory.db": "sqlite",
        "sample_migration.xml": "xml",
    }


@pytest.mark.parametrize("limit", [1, 3, 7, 13, 14, 50])
def test_paging_has_no_gaps_or_overlaps(structured, limit):
    seen, offset = [], 0
    while offset is not None:
        page = structured("audit_file", file=XML, limit=limit, offset=offset)
        assert 0 < len(page["issues"]) <= limit
        assert page["total_matches"] == 14
        seen += rows(page)
        offset = page["next_offset"]
    assert seen == [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 16]


def test_offset_after_the_last_finding(structured):
    page = structured("audit_file", file=XML, offset=14)
    assert (page["issues"], page["next_offset"], page["total_matches"]) == ([], None, 14)


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"severity": "warning"}, [5, 8, 9, 11, 14]),
        ({"severity": "error"}, [2, 3, 4, 6, 7, 10, 12, 13, 16]),
        ({"codes": ["xml_schema", "missing_barcode"]}, [2, 4, 12]),
        ({"codes": ["xml_schema", "below_critical"], "severity": "warning"}, [5, 8]),
        ({"codes": ["invalid_value"]}, []),
        ({"severity": "error", "limit": 2, "offset": 7}, [13, 16]),
    ],
)
def test_filters_keep_the_full_summary(structured, filters, expected):
    page = structured("audit_file", file=XML, **filters)
    assert rows(page) == expected
    assert (page["summary"]["errors"], page["summary"]["warnings"]) == (9, 5)


@pytest.mark.parametrize(
    "arguments",
    [{"limit": -1}, {"offset": -1}, {"severity": "fatal"}, {"codes": ["no_such_code"]}],
)
def test_invalid_arguments(call, arguments):
    assert call("audit_file", file=XML, **arguments).is_error


def test_find_duplicates(structured):
    result = structured("find_duplicates", file=XML)
    assert {group["kind"]: group["rows"] for group in result["groups"]} == {
        "record": [5, 6],
        "barcode": [1, 7],
        "serial": [15, 16],
    }
    assert (result["total_matches"], result["truncated"]) == (3, False)
    short = structured("find_duplicates", file=XML, limit=2)
    assert (len(short["groups"]), short["total_matches"], short["truncated"]) == (2, 3, True)


def test_critical_stock_starts_with_the_largest_shortage(structured):
    result = structured("check_critical_stock", file=XML)
    shortages = [float(alert["shortage"]) for alert in result["alerts"]]
    assert len(shortages) == 3
    assert shortages == sorted(shortages, reverse=True)
    assert {alert["status"] for alert in result["alerts"]} == {"below_critical", "out_of_stock"}

    warehouse = result["alerts"][0]["warehouse"]
    filtered = structured("check_critical_stock", file=XML, warehouse=warehouse)["alerts"]
    assert filtered == [alert for alert in result["alerts"] if alert["warehouse"] == warehouse]


def test_lookup_item(structured):
    issue = structured("audit_file", file=XML, codes=["negative_stock"])["issues"][0]
    found = structured("lookup_item", file=XML, query=issue["sku"].lower())
    assert [record["row"] for record in found["records"]] == [10]
    assert [entry["code"] for entry in found["issues"]] == ["negative_stock"]


def test_check_barcode(structured):
    assert structured("check_barcode", barcode="4006381333931")["valid"] is True
    wrong = structured("check_barcode", barcode="4006381333932")
    assert (wrong["valid"], wrong["issue_code"], wrong["expected_check_digit"]) == (
        False,
        "barcode_check_digit",
        1,
    )


def test_markdown_report(call):
    full = call("build_markdown_report", file=XML)
    short = call("build_markdown_report", file=XML, max_issues=1)
    assert not full.is_error
    assert full.content[0].text.lstrip().startswith("#")
    assert len(short.content[0].text) < len(full.content[0].text)


def test_files_in_subfolders(call, tmp_path, write_csv, make_row):
    (tmp_path / "2026").mkdir()
    write_csv([make_row()], path=tmp_path / "2026" / "ocak ş.csv")
    listed = call("list_data_files", root=tmp_path).structured_content["files"]
    assert [file["name"] for file in listed] == ["2026/ocak ş.csv"]
    assert not call("audit_file", root=tmp_path, file=listed[0]["name"]).is_error


# --- Errors -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "file", ["../pyproject.toml", "missing.csv", "inventory_schema.xsd", "C:\\x.csv", "/etc/x.csv"]
)
@pytest.mark.parametrize("tool", ["audit_file", "find_duplicates", "check_critical_stock"])
def test_bad_file_is_an_error_result(call, data_dir, tool, file):
    result = call(tool, file=file)
    assert result.is_error
    text = result.content[0].text
    assert str(data_dir) not in text
    assert "Traceback" not in text


def test_unexpected_exception_text_stays_on_the_server(call, data_dir, monkeypatch):
    def explode(self, *args):
        raise RuntimeError("secret detail in C:\\internal\\path")

    monkeypatch.setattr(AuditService, "audit", explode)
    result = call("audit_file", file=XML)
    assert result.is_error
    assert "secret detail" not in result.model_dump_json()

    assert "secret detail" not in read_error(data_dir, f"erp://report/{XML}")


# --- Resources --------------------------------------------------------------------------------


def read(data_dir, uri):
    result = with_client(create_server(data_dir), lambda client: client.read_resource(uri))
    return result.contents[0].text


def test_json_resources(data_dir):
    files = json.loads(read(data_dir, "erp://files"))
    assert [file["name"] for file in files] == [
        "sample_inventory.csv",
        "sample_inventory.db",
        "sample_migration.xml",
    ]
    rules = json.loads(read(data_dir, "erp://rules"))
    assert [rule["code"] for rule in rules] == [code.value for code in RULES]


def test_text_resources(data_dir):
    assert read(data_dir, "erp://schema/inventory.xsd") == schema_text()
    report = read(data_dir, f"erp://report/{XML}")
    assert report.lstrip().startswith("#")
    assert XML in report.replace("\\", "")


@pytest.mark.parametrize("file", ["missing.csv", "..%2Fpyproject.toml", "%2Fetc%2Fpasswd"])
def test_bad_report_resource(data_dir, file):
    assert str(data_dir.parent) not in read_error(data_dir, f"erp://report/{file}")


# --- stdio ------------------------------------------------------------------------------------


@pytest.fixture
def command():
    path = shutil.which("erp-audit-mcp", path=sysconfig.get_path("scripts"))
    assert path, "the erp-audit-mcp entry point is not installed"
    return path


def test_missing_data_dir_stops_the_server(command, tmp_path):
    environment = {**os.environ, DATA_DIR_ENV: str(tmp_path / "missing")}
    result = subprocess.run(
        [command], stdin=subprocess.DEVNULL, capture_output=True, env=environment, timeout=60
    )
    assert result.returncode != 0
    assert result.stdout == b""
    assert DATA_DIR_ENV.encode() in result.stderr
    assert b"Traceback" not in result.stderr


def test_stdio_round_trip(command, data_dir):
    server = StdioServerParameters(command=command, env={DATA_DIR_ENV: str(data_dir)})

    async def session(client):
        tools = await client.list_tools()
        return tools.tools, await client.call_tool("audit_file", {"file": XML, "limit": 1})

    tools, result = with_client(server, session)
    assert {tool.name for tool in tools} == TOOLS
    assert result.structured_content["summary"]["errors"] == 9
    assert rows(result.structured_content) == [2]
