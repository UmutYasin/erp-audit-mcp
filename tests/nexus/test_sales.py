"""Orders and invoices on canned answers: what is sent to Nexus and what comes back."""

from __future__ import annotations

import pytest

CUSTOMER = {"id": 7, "code": "MUS-0007", "name": "Şimşek Ltd."}
OTHER_CUSTOMER = {"id": 8, "code": "MUS-0008", "name": "Güneş A.Ş."}
CABLE = {"id": 31, "sku": "STK-0031", "name": "Kablo"}
MOUSE = {"id": 32, "sku": "STK-0032", "name": "Mouse"}
LINE = {
    "id": 900,
    "product_id": 31,
    "product_name": "Kablo",
    "sku": "STK-0031",
    "quantity": 2.0,
    "unit_price": 50.0,
    "vat_rate": 20.0,
    "line_total": 120.0,
}
SHOWN_LINE = {key: value for key, value in LINE.items() if key not in {"id", "product_id"}}
TOTALS = {"subtotal": 100.0, "vat_total": 20.0, "total": 120.0}
ORDER = {
    "id": 11,
    "order_no": "SIP-2026-000011",
    "customer_id": 7,
    "customer_code": "MUS-0007",
    "customer_name": "Şimşek Ltd.",
    "order_date": "2026-12-01",
    "status": "beklemede",
    "note": None,
    "invoice_id": None,
    **TOTALS,
}
INVOICE = {
    "id": 21,
    "invoice_no": "FTR-2026-000021",
    "customer_id": 7,
    "customer_code": "MUS-0007",
    "customer_name": "Şimşek Ltd.",
    "order_id": 11,
    "invoice_date": "2026-12-01",
    "due_date": "2026-12-31",
    "status": "odenmedi",
    "paid_at": None,
    "overdue": False,
    **TOTALS,
}
ORDER_NO = {"order_no": "SIP-2026-000011"}
INVOICE_NO = {"invoice_no": "FTR-2026-000021"}


@pytest.fixture
def sales(fake):
    """Two customers, two products, one order and the invoice of that order."""
    fake.page("/customers", CUSTOMER, OTHER_CUSTOMER)
    fake.page("/products", CABLE, MOUSE)
    fake.page("/orders", ORDER)
    fake.answer("GET", "/orders/11", {**ORDER, "items": [LINE]})
    fake.page("/invoices", INVOICE)
    fake.answer("GET", "/invoices/21", {**INVOICE, "items": [LINE]})
    return fake


# --- Queries ------------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["list_orders", "list_invoices"])
def test_omitted_filters_are_not_sent(sales, assistant, tool):
    assistant.ok(tool)
    assert dict(sales.requests[-1].url.params) == {"sort": "date", "page": "1", "size": "20"}


@pytest.mark.parametrize(
    ("tool", "arguments", "sent"),
    [
        (
            "list_orders",
            {"status": "onaylandi", "sort": "total"},
            {"status": "onaylandi", "sort": "total"},
        ),
        (
            "list_invoices",
            {"status": "odenmedi", "overdue_only": True, "sort": "due_date"},
            {"status": "odenmedi", "overdue": "true", "sort": "due_date"},
        ),
    ],
)
def test_filters_are_sent_with_the_id_of_the_customer(sales, assistant, tool, arguments, sent):
    dates = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
    assistant.ok(
        tool, search="şim", customer_code="MUS-0007", page=3, limit=5, **dates, **arguments
    )
    assert dict(sales.requests[-1].url.params) == {
        "q": "şim",
        "customer_id": "7",
        "page": "3",
        "size": "5",
        **dates,
        **sent,
    }


def test_order_list_is_short_and_tells_what_is_invoiced(fake, assistant):
    fake.page("/orders", {**ORDER, "invoice_id": 21}, ORDER, total=300)
    page = assistant.ok("list_orders")
    assert (page["total"], page["page"], page["has_more"]) == (300, 1, True)
    assert page["orders"][0] == {
        "order_no": "SIP-2026-000011",
        "customer_code": "MUS-0007",
        "customer_name": "Şimşek Ltd.",
        "order_date": "2026-12-01",
        "status": "beklemede",
        "total": 120.0,
        "has_invoice": True,
    }
    assert page["orders"][1]["has_invoice"] is False


def test_order_shows_lines_and_invoice_number(sales, assistant):
    sales.answer("GET", "/orders/11", {**ORDER, "invoice_id": 21, "items": [LINE]})
    assert assistant.ok("get_order", **ORDER_NO) == {
        "order_no": "SIP-2026-000011",
        "customer_code": "MUS-0007",
        "customer_name": "Şimşek Ltd.",
        "order_date": "2026-12-01",
        "status": "beklemede",
        "note": None,
        "invoice_no": "FTR-2026-000021",
        "items": [SHOWN_LINE],
        **TOTALS,
    }


def test_invoice_shows_lines_and_order_number(sales, assistant):
    assert assistant.ok("get_invoice", **INVOICE_NO) == {
        "invoice_no": "FTR-2026-000021",
        "customer_code": "MUS-0007",
        "customer_name": "Şimşek Ltd.",
        "order_no": "SIP-2026-000011",
        "invoice_date": "2026-12-01",
        "due_date": "2026-12-31",
        "status": "odenmedi",
        "overdue": False,
        "paid_at": None,
        "items": [SHOWN_LINE],
        **TOTALS,
    }


# --- New records --------------------------------------------------------------------------------


def test_new_order_sends_only_what_was_given(sales, assistant):
    sales.answer("POST", "/orders", {**ORDER, "items": [LINE]}, status=201)
    order = assistant.ok(
        "create_order", customer_code="MUS-0007", items=[{"sku": "STK-0031", "quantity": 2}]
    )
    body = {"customer_id": 7, "items": [{"product_id": 31, "quantity": 2}]}
    assert sales.sent("POST") == [("/api/orders", body)]
    assert (order["order_no"], order["customer_code"]) == ("SIP-2026-000011", "MUS-0007")
    assert (order["total"], order["items"]) == (120.0, [SHOWN_LINE])


def test_new_order_with_all_arguments(sales, assistant):
    sales.answer("POST", "/orders", {**ORDER, "items": [LINE]}, status=201)
    assistant.ok(
        "create_order",
        customer_code="MUS-0007",
        items=[
            {"sku": "STK-0031", "quantity": 2.5, "unit_price": 45.9},
            {"sku": "STK-0032", "quantity": 1, "unit_price": 0},  # Free of charge, not omitted.
        ],
        order_date="2026-11-30",
        note="Acil",
    )
    [(_, body)] = sales.sent("POST")
    assert body == {
        "customer_id": 7,
        "order_date": "2026-11-30",
        "note": "Acil",
        "items": [
            {"product_id": 31, "quantity": 2.5, "unit_price": 45.9},
            {"product_id": 32, "quantity": 1, "unit_price": 0},
        ],
    }


def test_new_direct_invoice(sales, assistant):
    answer = {**INVOICE, "order_id": None, "items": [LINE]}
    sales.answer("POST", "/invoices", answer, status=201)
    invoice = assistant.ok(
        "create_invoice",
        customer_code="MUS-0007",
        items=[{"sku": "STK-0031", "quantity": 2}],
        invoice_date="2026-12-01",
        due_days=15,
    )
    [(path, body)] = sales.sent("POST")
    assert path == "/api/invoices"
    assert body == {
        "customer_id": 7,
        "invoice_date": "2026-12-01",
        "due_days": 15,
        "items": [{"product_id": 31, "quantity": 2}],
    }
    assert (invoice["customer_code"], invoice["order_no"]) == ("MUS-0007", None)


def test_invoice_from_an_order(sales, assistant):
    sales.answer("POST", "/orders/11/invoice", INVOICE, status=201)
    invoice = assistant.ok("create_invoice_from_order", **ORDER_NO, due_days=45)
    assert sales.sent("POST") == [("/api/orders/11/invoice", None)]
    assert dict(sales.requests[-1].url.params) == {"due_days": "45"}
    assert (invoice["invoice_no"], invoice["order_no"]) == ("FTR-2026-000021", "SIP-2026-000011")
    assert (invoice["customer_code"], invoice["items"]) == ("MUS-0007", [SHOWN_LINE])


# --- Changes ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "body"),
    [
        ({"customer_code": "MUS-0008"}, {"customer_id": 8}),
        ({"order_date": "2026-11-30"}, {"order_date": "2026-11-30"}),
        ({"note": "Acil"}, {"note": "Acil"}),
        ({"clear_note": True}, {"note": None}),
        (
            {"items": [{"sku": "STK-0032", "quantity": 3, "unit_price": 9.5}]},
            {"items": [{"product_id": 32, "quantity": 3, "unit_price": 9.5}]},
        ),
    ],
)
def test_order_update_sends_only_the_changed_fields(sales, assistant, arguments, body):
    sales.answer("PATCH", "/orders/11", {**ORDER, "items": [LINE]})
    assistant.ok("update_order", **ORDER_NO, **arguments)
    assert sales.sent("PATCH") == [("/api/orders/11", body)]


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({}, "Değiştirilecek bir bilgi verilmedi"),
        ({"note": "Acil", "clear_note": True}, "Birini seçin"),
    ],
)
def test_order_update_without_a_clear_change_is_refused(fake, assistant, arguments, reason):
    assert reason in assistant.error("update_order", **ORDER_NO, **arguments)
    assert fake.requests == []


PAID = {**INVOICE, "status": "odendi", "paid_at": "2026-12-24"}


@pytest.mark.parametrize(
    ("tool", "arguments", "request_sent", "before", "after"),
    [
        (
            "update_order",
            {**ORDER_NO, "note": "Acil"},
            ("PATCH", "/orders/11", {"note": "Acil"}),
            ORDER,
            {**ORDER, "note": "Acil", "items": [LINE]},
        ),
        (
            "change_order_status",
            {**ORDER_NO, "status": "beklemede"},
            ("POST", "/orders/11/status", {"status": "beklemede"}),
            {**ORDER, "status": "onaylandi"},
            {**ORDER, "items": [LINE]},
        ),
        (
            "change_invoice_due_date",
            {**INVOICE_NO, "due_date": "2027-01-15"},
            ("PATCH", "/invoices/21", {"due_date": "2027-01-15"}),
            INVOICE,
            {**INVOICE, "due_date": "2027-01-15", "items": [LINE]},
        ),
        (
            "record_invoice_payment",
            INVOICE_NO,
            ("POST", "/invoices/21/pay", None),
            INVOICE,
            PAID,
        ),
        (
            "undo_invoice_payment",
            INVOICE_NO,
            ("POST", "/invoices/21/unpay", None),
            PAID,
            INVOICE,
        ),
        (
            "cancel_invoice",
            INVOICE_NO,
            ("POST", "/invoices/21/cancel", None),
            INVOICE,
            {**INVOICE, "status": "iptal"},
        ),
    ],
)
def test_change_returns_the_complete_new_record(
    sales, assistant, tool, arguments, request_sent, before, after
):
    method, path, body = request_sent
    record_path = "/orders/11" if "order_no" in before else "/invoices/21"
    sales.answer("GET", record_path, {**before, "items": [LINE]})
    sales.answer(method, path, after)
    record = assistant.ok(tool, **arguments)

    assert sales.sent(method) == [(f"/api{path}", body)]
    changed = {name: after[name] for name in after if name in record}
    assert record == {**record, **changed, "items": [SHOWN_LINE]}
    # Nothing is looked up after the write: a lookup that fails would look like a failed write.
    assert sales.requests[-1].method == method


# --- Refusals -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "record"),
    [
        ("create_order", {"customer_code": "MUS-0007"}),
        ("create_invoice", {"customer_code": "MUS-0007"}),
        ("update_order", ORDER_NO),
    ],
)
@pytest.mark.parametrize(
    ("second_sku", "reason"),
    [("STK-0031", "birden çok satırda"), ("stk-0031", "birden çok satırda"), ("YOK-1", "YOK-1")],
)
def test_wrong_second_line_writes_nothing(sales, assistant, tool, record, second_sku, reason):
    items = [{"sku": "STK-0031", "quantity": 1}, {"sku": second_sku, "quantity": 2}]
    assert reason in assistant.error(tool, **record, items=items)
    assert {request.method for request in sales.requests} == {"GET"}


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("create_order", {"customer_code": "MUS-0007", "items": []}),
        ("create_order", {"customer_code": "MUS-0007", "items": [{"sku": "A", "quantity": 0}]}),
        (
            "create_order",
            {"customer_code": "MUS-0007", "items": [{"sku": "A", "quantity": 1, "price": 5}]},
        ),
        ("update_order", {**ORDER_NO, "items": []}),
        ("create_invoice_from_order", {**ORDER_NO, "due_days": -1}),
    ],
)
def test_invalid_arguments_are_refused_before_any_request(fake, assistant, tool, arguments):
    assistant.error(tool, **arguments)
    assert fake.requests == []


def test_reason_of_a_refusal_reaches_the_user(sales, assistant):
    reason = "Yetersiz stok: Kablo (mevcut 1, istenen 2)"
    sales.answer("POST", "/orders/11/status", {"detail": reason}, status=400)
    assert reason in assistant.error("change_order_status", **ORDER_NO, status="sevk_edildi")
