"""Customer tools on canned answers: what is sent to Nexus and what the assistant gets back."""

from __future__ import annotations

import pytest

WRITERS = {"create_customer", "update_customer", "delete_customer"}
# The same customer as the API sends it and as a tool returns it.
SHOWN = {
    "code": "MUS-1",
    "name": "Işık Gıda Ltd. Şti.",
    "type": "musteri",
    "city": "Iğdır",
    "balance": 120.0,
    "total_revenue": 360.0,
    "order_count": 2,
    "tax_number": "0123456789",
    "email": None,
    "phone": None,
    "created_at": "2026-01-02 03:04",
}
CUSTOMER = {**SHOWN, "id": 7, "created_at": "2026-01-02T03:04:05.678"}
CONTACT = {"tax_number", "email", "phone", "created_at"}


def test_tools_that_write_need_permission(fake, assistant):
    read_only = type(assistant)(fake.client(), allow_write=False)
    assert assistant.tools().keys() >= WRITERS
    assert not read_only.tools().keys() & WRITERS


# --- Queries ------------------------------------------------------------------------------------


def test_list_sends_only_what_was_asked_for(fake, assistant):
    fake.page("/customers", CUSTOMER)
    result = assistant.ok("list_customers")
    row = {field: value for field, value in SHOWN.items() if field not in CONTACT}
    assert result == {"total": 1, "page": 1, "has_more": False, "customers": [row]}
    assert dict(fake.requests[-1].url.params) == {"sort": "name", "page": "1", "size": "20"}


def test_list_passes_every_filter_on(fake, assistant):
    fake.page("/customers")
    assistant.ok("list_customers", search="ışık", type="tedarikci", sort="balance", page=3, limit=5)
    assert dict(fake.requests[-1].url.params) == {
        "q": "ışık",
        "type": "tedarikci",
        "sort": "balance",
        "page": "3",
        "size": "5",
    }


def test_customer_comes_with_the_latest_orders_and_invoices(fake, assistant):
    order = {"order_no": "SIP-1", "order_date": "2026-03-01", "status": "iptal", "total": 12.0}
    invoice = {
        "invoice_no": "FTR-1",
        "invoice_date": "2026-03-01",
        "due_date": "2026-03-31",
        "status": "odenmedi",
        "overdue": True,
        "total": 120.0,
    }
    fake.page("/customers", CUSTOMER)
    fake.page("/orders", {**order, "id": 1, "customer_id": 7})
    fake.page("/invoices", {**invoice, "id": 1, "customer_id": 7}, total=9)
    assert assistant.ok("get_customer", code="MUS-1") == {
        **SHOWN,
        "invoice_count": 9,
        "latest_orders": [order],
        "latest_invoices": [invoice],
    }
    for request in fake.requests[-2:]:
        assert dict(request.url.params) == {"customer_id": "7", "size": "5"}


# --- Create -------------------------------------------------------------------------------------


def test_create_sends_no_missing_contact_data(fake, assistant):
    fake.answer("POST", "/customers", CUSTOMER, status=201)
    assert assistant.ok("create_customer", code=" MUS-1 ", name=" Işık Gıda ") == SHOWN
    body = {"code": "MUS-1", "name": "Işık Gıda", "type": "musteri"}
    assert fake.sent("POST") == [("/api/customers", body)]


def test_create_sends_every_field(fake, assistant):
    body = {
        "code": "TED-1",
        "name": "Çınar",
        "type": "tedarikci",
        "tax_number": "0123456789",
        "email": "bilgi@cinar.example",
        "phone": "0212 000 00 00",
        "city": "İzmir",
    }
    fake.answer("POST", "/customers", CUSTOMER, status=201)
    assistant.ok("create_customer", **body)
    assert fake.sent("POST") == [("/api/customers", body)]


@pytest.mark.parametrize("wrong", [{"code": " "}, {"name": ""}, {"type": "bayi"}, {"email": ""}])
def test_create_refuses_unusable_values(fake, assistant, wrong):
    assistant.error("create_customer", **{"code": "MUS-1", "name": "Işık", **wrong})
    assert not fake.requests


# --- Update -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "body"),
    [
        ({"city": "Muş"}, {"city": "Muş"}),
        ({"new_code": "MUS-2"}, {"code": "MUS-2"}),
        ({"clear_fields": ["email", "phone"]}, {"email": None, "phone": None}),
        (
            {"name": "Yeni", "type": "tedarikci", "clear_fields": ["city"]},
            {"name": "Yeni", "type": "tedarikci", "city": None},
        ),
    ],
)
def test_update_sends_only_the_changes(fake, assistant, arguments, body):
    fake.page("/customers", CUSTOMER)
    fake.answer("PATCH", "/customers/7", CUSTOMER)
    assert assistant.ok("update_customer", code="MUS-1", **arguments) == SHOWN
    assert fake.sent("PATCH") == [("/api/customers/7", body)]


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({}, "Değiştirilecek bir alan verilmedi"),
        ({"clear_fields": []}, "Değiştirilecek bir alan verilmedi"),
        ({"city": "Van", "clear_fields": ["city"]}, "hem boşaltılamaz: city"),
        ({"clear_fields": ["name"]}, "clear_fields"),
    ],
)
def test_update_is_refused_before_any_request(fake, assistant, arguments, reason):
    assert reason in assistant.error("update_customer", code="MUS-1", **arguments)
    assert not fake.requests


# --- Delete and refusals ------------------------------------------------------------------------


def test_delete_returns_the_customer_as_it_was(fake, assistant):
    fake.page("/customers", CUSTOMER)
    fake.answer("DELETE", "/customers/7", status=204)
    assert assistant.ok("delete_customer", code="MUS-1") == SHOWN
    assert fake.sent("DELETE") == [("/api/customers/7", None)]


@pytest.mark.parametrize(
    ("tool", "arguments"), [("delete_customer", {}), ("update_customer", {"city": "Van"})]
)
def test_similar_code_is_never_changed(fake, assistant, tool, arguments):
    fake.page("/customers", {**CUSTOMER, "code": "MUS-10"})
    message = assistant.error(tool, code="MUS-1", **arguments)
    assert "bulunamadı" in message and "MUS-10" in message
    assert [request.method for request in fake.requests] == ["GET"]


def test_reason_of_a_refusal_reaches_the_user(fake, assistant):
    fake.page("/customers", CUSTOMER)
    refusal = {"detail": "Bu cari kodu zaten kullanılıyor"}
    fake.answer("PATCH", "/customers/7", refusal, status=409)
    message = assistant.error("update_customer", code="MUS-1", new_code="MUS-2")
    assert refusal["detail"] in message
    assert len(fake.sent("PATCH")) == 1
