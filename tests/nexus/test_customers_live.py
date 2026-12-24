"""Customer tools against a real Nexus: what they change, read back from its API."""

from __future__ import annotations

import pytest


def stored(live, code):
    record = live.nexus.find("/customers", "code", code)
    return {**record, "created_at": record["created_at"][:16].replace("T", " ")}  # as shown


def codes(result):
    return [customer["code"] for customer in result["customers"]]


def sell(live, code, document="invoices", price=100):
    """Create an order or invoice for one piece (VAT 20 percent), directly through the API."""
    product = {"sku": f"P-{code}-{document}", "name": "Ürün", "category": "Test"}
    prices = {"purchase_price": 1, "sale_price": price, "vat_rate": 20, "stock_qty": 1}
    product_id = live.nexus.post("/products", {**product, **prices})["id"]
    items = [{"product_id": product_id, "quantity": 1}]
    return live.nexus.post(
        f"/{document}", {"customer_id": stored(live, code)["id"], "items": items}
    )


def test_life_of_a_customer(live):
    fields = {
        "name": "Öğüt & Çağrı Şemsiye İğdır A.Ş.",
        "type": "tedarikci",
        "tax_number": "0012345678",
        "email": "bilgi@şemsiye.example",
        "phone": "0476 000 00 00",
        "city": "Iğdır",
    }
    created = live.ok("create_customer", code="YAŞAM-1", **fields)
    assert created.items() >= {"code": "YAŞAM-1", **fields, "balance": 0, "order_count": 0}.items()
    assert stored(live, "YAŞAM-1").items() >= created.items()
    for search in ("Çağrı Şem", "YAŞAM-", "Iğd"):
        assert codes(live.ok("list_customers", search=search)) == ["YAŞAM-1"]

    updated = live.ok("update_customer", code="YAŞAM-1", name="Güneş Şemsiye", type="musteri")
    assert updated == {**created, "name": "Güneş Şemsiye", "type": "musteri"}
    cleared = live.ok("update_customer", code="YAŞAM-1", clear_fields=["email", "phone"])
    assert cleared == {**updated, "email": None, "phone": None}
    assert stored(live, "YAŞAM-1").items() >= cleared.items()

    assert live.ok("delete_customer", code="YAŞAM-1") == cleared
    assert "bulunamadı" in live.error("get_customer", code="YAŞAM-1")
    assert live.nexus.get("/customers", {"q": "YAŞAM-1"})["total"] == 0


def test_used_code_is_refused(live):
    first = live.ok("create_customer", code="ÇİFT-1", name="İlk")
    assert "zaten kullanılıyor" in live.error("create_customer", code="ÇİFT-1", name="İkinci")
    assert live.nexus.get("/customers", {"q": "ÇİFT-1"})["total"] == 1
    assert stored(live, "ÇİFT-1").items() >= first.items()


def test_update_without_a_change_leaves_the_customer_alone(live):
    before = live.ok("create_customer", code="SAME-1", name="Aynı", city="Muş")
    assert "Değiştirilecek" in live.error("update_customer", code="SAME-1")
    assert stored(live, "SAME-1").items() >= before.items()


@pytest.mark.parametrize("document", ["orders", "invoices"])
def test_customer_with_records_cannot_be_deleted(live, document):
    code = f"KEEP-{document}"
    live.ok("create_customer", code=code, name="Hareketli")
    record = sell(live, code, document)
    assert "Hareketi olan cari silinemez" in live.error("delete_customer", code=code)
    if document == "invoices":
        live.nexus.post(f"/invoices/{record['id']}/cancel")
        assert "Hareketi olan cari silinemez" in live.error("delete_customer", code=code)
    assert stored(live, code)["name"] == "Hareketli"


def test_balance_follows_the_invoices(live):
    live.ok("create_customer", code="PAY-1", name="Ödeyen")
    order = sell(live, "PAY-1", "orders")
    before = live.ok("get_customer", code="PAY-1")
    assert (before["balance"], before["total_revenue"], before["order_count"]) == (0, 0, 1)
    assert [found["order_no"] for found in before["latest_orders"]] == [order["order_no"]]

    invoice = sell(live, "PAY-1", price=250)
    owing = live.ok("get_customer", code="PAY-1")
    assert (owing["balance"], owing["total_revenue"], owing["invoice_count"]) == (300, 250, 1)
    assert owing["latest_invoices"][0]["invoice_no"] == invoice["invoice_no"]
    assert owing["latest_invoices"][0]["status"] == "odenmedi"

    live.nexus.post(f"/invoices/{invoice['id']}/pay")
    paid = live.ok("get_customer", code="PAY-1")
    assert (paid["balance"], paid["total_revenue"]) == (0, 250)
    assert paid["latest_invoices"][0]["status"] == "odendi"


def test_list_filters_sorts_and_pages(live):
    for code, type_, price in (("L-1", "musteri", 10), ("L-2", "tedarikci", 30), ("L-3", None, 20)):
        given = {"type": type_} if type_ else {}
        live.ok("create_customer", code=code, name=f"Listeli {code}", **given)
        sell(live, code, price=price)
    found = {"search": "Listeli L-"}
    assert codes(live.ok("list_customers", **found)) == ["L-1", "L-2", "L-3"]
    assert codes(live.ok("list_customers", **found, sort="balance")) == ["L-2", "L-3", "L-1"]
    assert codes(live.ok("list_customers", **found, sort="revenue")) == ["L-2", "L-3", "L-1"]
    assert codes(live.ok("list_customers", **found, type="musteri")) == ["L-1", "L-3"]
    first = live.ok("list_customers", **found, limit=2)
    last = live.ok("list_customers", **found, limit=2, page=2)
    assert (first["total"], first["has_more"], codes(first)) == (3, True, ["L-1", "L-2"])
    assert (last["total"], last["has_more"], codes(last)) == (3, False, ["L-3"])


def test_code_can_be_replaced(live):
    created = live.ok("create_customer", code="ESKİ-1", name="Taşınan", city="Muş")
    live.ok("create_customer", code="DOLU-1", name="Başkası")
    order = sell(live, "ESKİ-1", "orders")
    assert "zaten kullanılıyor" in live.error("update_customer", code="ESKİ-1", new_code="DOLU-1")
    assert stored(live, "ESKİ-1")["name"] == "Taşınan"

    renamed = live.ok("update_customer", code="ESKİ-1", new_code="YENİ-1")
    assert renamed == {**created, "code": "YENİ-1", "order_count": 1}
    assert "bulunamadı" in live.error("get_customer", code="ESKİ-1")
    orders = live.ok("get_customer", code="YENİ-1")["latest_orders"]
    assert [found["order_no"] for found in orders] == [order["order_no"]]


@pytest.mark.parametrize("search", ["ışıl", "IŞIL", "işil", "Işıl", "isil cicek"])
def test_search_ignores_turkish_letter_case(live, search):
    if not live.nexus.get("/customers", {"q": "HARF-1"})["total"]:
        live.ok("create_customer", code="HARF-1", name="IŞIL Çiçekçilik")
    assert "HARF-1" in codes(live.ok("list_customers", search=search))
