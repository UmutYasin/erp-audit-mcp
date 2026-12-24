"""Rules that hold for every Nexus tool, whichever module it comes from."""

from __future__ import annotations

import json
import os
import socket
import sys

import anyio
import pytest
from mcp import Client, StdioServerParameters

from erp_audit.nexus.client import URL_ENV
from erp_audit.nexus.server import WRITE_ENV, create_server, writes_allowed_by_env

READERS = {
    "list_products",
    "list_product_categories",
    "get_product",
    "list_stock_movements",
    "list_customers",
    "get_customer",
    "list_orders",
    "get_order",
    "list_invoices",
    "get_invoice",
    "get_invoice_summary",
    "get_dashboard",
    "get_insights",
    "forecast_revenue",
    "forecast_product_demand",
    "suggest_reorders",
    "analyze_abc",
    "segment_customers",
    "analyze_categories",
    "get_weekday_pattern",
    "find_sales_anomalies",
}
ADDERS = {
    "create_product",
    "add_stock_movement",
    "create_customer",
    "create_order",
    "create_invoice_from_order",
    "create_invoice",
}
CHANGERS = {
    "update_product",
    "set_stock_quantity",
    "reverse_stock_movement",
    "delete_product",
    "update_customer",
    "delete_customer",
    "update_order",
    "change_order_status",
    "change_invoice_due_date",
    "record_invoice_payment",
    "undo_invoice_payment",
    "cancel_invoice",
}


def surface(fake, *, allow_write):
    """Instructions and tools, as a client sees them."""

    async def main():
        async with Client(create_server(fake.client(), allow_write=allow_write)) as client:
            return client.instructions, (await client.list_tools()).tools

    return anyio.run(main)


def test_read_only_by_default(fake):
    instructions, tools = surface(fake, allow_write=False)
    assert {tool.name for tool in tools} == READERS
    assert all(tool.annotations.read_only_hint for tool in tools)
    assert "read-only" in instructions


def test_write_access_adds_the_changing_tools(fake):
    instructions, tools = surface(fake, allow_write=True)
    hints = {tool.name: tool.annotations for tool in tools}
    assert set(hints) == READERS | ADDERS | CHANGERS
    assert {name for name, hint in hints.items() if hint.read_only_hint} == READERS
    assert {name for name, hint in hints.items() if hint.destructive_hint} == CHANGERS
    assert "act immediately" in instructions


def test_every_tool_and_argument_is_explained(fake):
    _, tools = surface(fake, allow_write=True)
    for tool in tools:
        assert tool.title and tool.description, tool.name
        for name, argument in tool.input_schema.get("properties", {}).items():
            assert argument.get("description"), f"{tool.name}.{name}"


def test_no_result_shows_an_internal_id(fake):
    _, tools = surface(fake, allow_write=True)
    for tool in tools:
        schemas = [tool.output_schema, *tool.output_schema.get("$defs", {}).values()]
        fields = {field for schema in schemas for field in schema.get("properties", {})}
        assert not {field for field in fields if field == "id" or field.endswith("_id")}, tool.name


def test_no_result_promises_a_time_zone(fake):
    """Clients refuse a "date-time" without a zone, and Nexus has none. Found in Claude Code."""
    _, tools = surface(fake, allow_write=True)
    assert not [tool.name for tool in tools if "date-time" in json.dumps(tool.output_schema)]


def test_unknown_argument_is_refused_before_anything_happens(fake, assistant):
    message = assistant.error("record_invoice_payment", invoice_no="FTR-1", amount=100)
    assert "Bilinmeyen parametre: amount" in message
    assert "invoice_no" in message
    assert not fake.requests


@pytest.mark.parametrize(
    ("value", "allowed"),
    [("1", True), ("true", True), (" YES ", True), ("0", False), ("", False), ("evet?", False)],
)
def test_write_access_has_to_be_switched_on(monkeypatch, value, allowed):
    monkeypatch.setenv(WRITE_ENV, value)
    assert writes_allowed_by_env() is allowed


def test_starts_over_stdio_while_nexus_is_closed():
    with socket.socket() as reserved:  # Bound but not listening, so every connection is refused.
        reserved.bind(("127.0.0.1", 0))
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "erp_audit.nexus.server"],
            env={**os.environ, URL_ENV: f"http://127.0.0.1:{reserved.getsockname()[1]}"},
        )

        async def main():
            async with Client(server) as client:
                return await client.call_tool("list_products", {})

        result = anyio.run(main)
    assert result.is_error
    assert "Nexus ERP uygulaması açık mı?" in result.content[0].text
