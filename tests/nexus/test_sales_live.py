"""Orders and invoices against a real Nexus ERP, from the order to the payment."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

SHIPPED = ("onaylandi", "sevk_edildi")
DELIVERED = (*SHIPPED, "teslim_edildi")
TODAY = date.today()


def lines(*items: tuple[str, float]) -> list[dict]:
    return [{"sku": sku, "quantity": quantity} for sku, quantity in items]


class Shop:
    """One customer with products of its own, set up and checked directly through the API."""

    def __init__(self, live, code: str) -> None:
        self.live = live
        self.api = live.nexus
        self.code = code
        self.name = f"Çağrı {code} Ltd."
        self.api.post("/customers", {"code": code, "name": self.name})

    def product(self, suffix: str = "A", **fields) -> str:
        sku = f"{self.code}-{suffix}"
        defaults = {"purchase_price": 1, "sale_price": 100, "vat_rate": 20, "stock_qty": 10}
        body = {"sku": sku, "name": f"Ürün {sku}", "category": "Test", **defaults, **fields}
        self.api.post("/products", body)
        return sku

    def order(self, *items: tuple[str, float], steps: tuple[str, ...] = ()) -> str:
        """Create an order through the tools, move it through `steps` and return its number."""
        order = self.live.ok("create_order", customer_code=self.code, items=lines(*items))
        for status in steps:
            self.move(order["order_no"], status)
        return order["order_no"]

    def move(self, order_no: str, status: str) -> dict:
        return self.live.ok("change_order_status", order_no=order_no, status=status)

    def invoice(self, *items: tuple[str, float], **arguments) -> dict:
        """Create a direct invoice through the tools."""
        return self.live.ok(
            "create_invoice", customer_code=self.code, items=lines(*items), **arguments
        )

    def stock(self, sku: str) -> float:
        return self.api.find("/products", "sku", sku)["stock_qty"]

    def balance(self) -> float:
        return self.api.find("/customers", "code", self.code)["balance"]

    def count(self, path: str) -> int:
        customer = self.api.find("/customers", "code", self.code)
        return self.api.get(path, {"customer_id": customer["id"]})["total"]


# --- Orders -------------------------------------------------------------------------------------


def test_order_from_creation_to_payment(live):
    shop = Shop(live, "AKIS")
    sku = shop.product(stock_qty=10, sale_price=100)
    order_no = shop.order((sku, 4))
    assert shop.stock(sku) == 10

    assert shop.move(order_no, "onaylandi")["status"] == "onaylandi"
    assert shop.stock(sku) == 10
    assert shop.move(order_no, "sevk_edildi")["status"] == "sevk_edildi"
    assert shop.stock(sku) == 6
    assert shop.move(order_no, "teslim_edildi")["status"] == "teslim_edildi"
    assert (shop.stock(sku), shop.balance()) == (6, 0)

    invoice = live.ok("create_invoice_from_order", order_no=order_no, due_days=10)
    assert (invoice["status"], invoice["total"], invoice["order_no"]) == ("odenmedi", 480, order_no)
    assert invoice["due_date"] == str(TODAY + timedelta(days=10))
    assert live.ok("get_invoice", invoice_no=invoice["invoice_no"]) == invoice
    assert live.ok("get_order", order_no=order_no)["invoice_no"] == invoice["invoice_no"]
    assert (shop.stock(sku), shop.balance()) == (6, 480)

    paid = live.ok("record_invoice_payment", invoice_no=invoice["invoice_no"])
    assert paid == {**invoice, "status": "odendi", "paid_at": str(TODAY)}
    assert live.ok("get_invoice", invoice_no=invoice["invoice_no"]) == paid
    assert shop.balance() == 0


def test_new_order_is_stored_as_given(live):
    shop = Shop(live, "YENI")
    listed, special = shop.product("A", sale_price=250), shop.product("B", sale_price=80)
    order = live.ok(
        "create_order",
        customer_code="YENI",
        items=[
            {"sku": listed, "quantity": 1.5},
            {"sku": special, "quantity": 3, "unit_price": 64.5},
        ],
        order_date="2026-03-08",
        note="İğde sokağı, öğleden önce",
    )
    assert (order["status"], order["customer_code"]) == ("beklemede", "YENI")
    assert live.ok("get_order", order_no=order["order_no"]) == order

    stored = shop.api.find("/orders", "order_no", order["order_no"])
    assert (stored["order_date"], stored["note"]) == ("2026-03-08", "İğde sokağı, öğleden önce")
    stored_lines = shop.api.get(f"/orders/{stored['id']}")["items"]
    assert [(line["sku"], line["quantity"], line["unit_price"]) for line in stored_lines] == [
        (listed, 1.5, 250),
        (special, 3, 64.5),
    ]


def test_totals_match_a_calculation_by_hand(live):
    shop = Shop(live, "KDV")
    items = [
        (shop.product("A", sale_price=19.99, vat_rate=20), 3),  # 59.97 + 11.994
        (shop.product("B", sale_price=0.3, vat_rate=10), 7),  # 2.10 + 0.21
        (shop.product("C", sale_price=12.4, vat_rate=1), 2.5),  # 31.00 + 0.31
    ]
    order = live.ok("create_order", customer_code="KDV", items=lines(*items))
    from_order = live.ok("create_invoice_from_order", order_no=order["order_no"])
    for record in (order, from_order, shop.invoice(*items)):
        assert (record["subtotal"], record["vat_total"]) == (93.07, 12.51)
        assert record["total"] == 105.58
        assert [line["line_total"] for line in record["items"]] == [71.96, 2.31, 31.31]
    assert shop.balance() == 211.16


def test_missing_stock_ships_nothing(live):
    shop = Shop(live, "EKSIK")
    enough, short = shop.product("A", stock_qty=10), shop.product("B", stock_qty=2)
    order_no = shop.order((enough, 5), (short, 3), steps=("onaylandi",))
    message = live.error("change_order_status", order_no=order_no, status="sevk_edildi")
    assert "Yetersiz stok" in message
    assert "EKSIK-B" in message
    assert (shop.stock(enough), shop.stock(short)) == (10, 2)
    assert live.ok("get_order", order_no=order_no)["status"] == "onaylandi"


@pytest.mark.parametrize(
    ("code", "steps", "refused"),
    [
        ("ATLA1", (), "sevk_edildi"),
        ("ATLA2", ("onaylandi",), "teslim_edildi"),
        ("ATLA3", SHIPPED, "iptal"),
        ("ATLA4", SHIPPED, "beklemede"),
        ("ATLA5", DELIVERED, "sevk_edildi"),
        ("ATLA6", DELIVERED, "iptal"),
        ("ATLA7", ("iptal",), "beklemede"),
    ],
)
def test_status_cannot_jump(live, code, steps, refused):
    shop = Shop(live, code)
    order_no = shop.order((shop.product(), 1), steps=steps)
    before = live.ok("get_order", order_no=order_no)
    message = live.error("change_order_status", order_no=order_no, status=refused)
    if steps == SHIPPED:  # The assistant needs to hear the way out, not only the refusal.
        assert "Önce sevki geri alın" in message
    assert live.ok("get_order", order_no=order_no) == before


def test_shipping_twice_takes_the_stock_once(live):
    shop = Shop(live, "IKISEVK")
    sku = shop.product(stock_qty=10)
    order_no = shop.order((sku, 4), steps=SHIPPED)
    assert shop.move(order_no, "sevk_edildi")["status"] == "sevk_edildi"
    assert shop.stock(sku) == 6


def test_shipment_and_approval_can_be_taken_back(live):
    shop = Shop(live, "GERI")
    sku = shop.product(stock_qty=10)
    order_no = shop.order((sku, 4), steps=SHIPPED)
    assert shop.stock(sku) == 6
    assert shop.move(order_no, "onaylandi")["status"] == "onaylandi"
    assert shop.stock(sku) == 10
    assert shop.move(order_no, "beklemede")["status"] == "beklemede"

    for status in SHIPPED:
        shop.move(order_no, status)
    assert shop.stock(sku) == 6


@pytest.mark.parametrize(("code", "steps"), [("IPT1", ()), ("IPT2", ("onaylandi",))])
def test_order_can_be_cancelled_before_shipping(live, code, steps):
    shop = Shop(live, code)
    sku = shop.product(stock_qty=10)
    order_no = shop.order((sku, 4), steps=steps)
    assert shop.move(order_no, "iptal")["status"] == "iptal"
    assert shop.stock(sku) == 10
    assert "faturalanamaz" in live.error("create_invoice_from_order", order_no=order_no)
    assert shop.count("/invoices") == 0


def test_waiting_order_can_be_corrected(live):
    shop, other = Shop(live, "DUZELT"), Shop(live, "DUZELT2")
    kept, removed, added = (shop.product(suffix, sale_price=100) for suffix in "ABC")
    order = live.ok(
        "create_order",
        customer_code="DUZELT",
        items=[{"sku": kept, "quantity": 2, "unit_price": 90}, {"sku": removed, "quantity": 1}],
        note="Eski not",
    )
    order_no = order["order_no"]

    changed = live.ok("update_order", order_no=order_no, note="Yeni not", order_date="2026-05-04")
    assert changed == {**order, "note": "Yeni not", "order_date": "2026-05-04"}
    assert live.ok("update_order", order_no=order_no, clear_note=True)["note"] is None

    changed = live.ok(
        "update_order",
        order_no=order_no,
        customer_code="DUZELT2",
        items=[{"sku": kept, "quantity": 2, "unit_price": 90}, {"sku": added, "quantity": 3}],
    )
    assert (changed["customer_code"], changed["customer_name"]) == ("DUZELT2", other.name)
    assert [(line["sku"], line["unit_price"]) for line in changed["items"]] == [
        (kept, 90),
        (added, 100),
    ]
    assert (changed["subtotal"], changed["total"]) == (480, 576)
    assert live.ok("get_order", order_no=order_no) == changed
    assert (shop.count("/orders"), other.count("/orders")) == (0, 1)


def test_line_without_a_price_gets_the_current_sale_price(live):
    shop = Shop(live, "FIYAT")
    sku = shop.product(sale_price=100)
    order_no = shop.order((sku, 1))
    shop.api.patch(f"/products/{shop.api.find('/products', 'sku', sku)['id']}", {"sale_price": 130})
    assert live.ok("get_order", order_no=order_no)["subtotal"] == 100
    changed = live.ok("update_order", order_no=order_no, items=lines((sku, 1)))
    assert changed["subtotal"] == 130


@pytest.mark.parametrize(
    ("code", "steps", "invoiced"),
    [("KAPALI1", ("onaylandi",), False), ("KAPALI2", ("iptal",), False), ("KAPALI3", (), True)],
)
def test_order_can_only_be_corrected_while_waiting_and_not_invoiced(live, code, steps, invoiced):
    shop = Shop(live, code)
    sku = shop.product()
    order_no = shop.order((sku, 1), steps=steps)
    if invoiced:
        live.ok("create_invoice_from_order", order_no=order_no)
    before = live.ok("get_order", order_no=order_no)
    live.error("update_order", order_no=order_no, items=lines((sku, 5)))
    assert live.ok("get_order", order_no=order_no) == before


def test_order_filters_and_pages(live):
    shop = Shop(live, "LISTE")
    sku = shop.product()
    first, second, third = (shop.order((sku, 1)) for _ in range(3))
    shop.move(second, "onaylandi")

    page = live.ok("list_orders", customer_code="LISTE", limit=2)
    assert [order["order_no"] for order in page["orders"]] == [third, second]
    assert (page["total"], page["has_more"]) == (3, True)
    page = live.ok("list_orders", customer_code="LISTE", limit=2, page=2)
    assert [order["order_no"] for order in page["orders"]] == [first]
    assert page["has_more"] is False

    approved = live.ok("list_orders", customer_code="LISTE", status="onaylandi")
    assert [order["order_no"] for order in approved["orders"]] == [second]
    assert live.ok("list_orders", search=shop.name)["total"] == 3
    assert live.ok("list_orders", search=first)["orders"][0]["customer_name"] == shop.name


def test_sort_by_amount_and_due_date(live):
    shop = Shop(live, "SIRALA")
    sku = shop.product(stock_qty=100)
    orders, invoices = [], []
    for quantity, due_days in ((2, 30), (5, 10), (1, 20)):
        orders.append(shop.order((sku, quantity)))
        invoices.append(shop.invoice((sku, quantity), due_days=due_days)["invoice_no"])

    def numbers(tool, sort):
        page = live.ok(tool, customer_code="SIRALA", sort=sort, limit=2)
        assert (page["total"], page["has_more"]) == (3, True)
        return [record.get("order_no") or record["invoice_no"] for record in page[tool[5:]]]

    assert numbers("list_orders", "date") == [orders[2], orders[1]]
    assert numbers("list_orders", "total") == [orders[1], orders[0]]
    assert numbers("list_invoices", "date") == [invoices[2], invoices[1]]
    assert numbers("list_invoices", "total") == [invoices[1], invoices[0]]
    assert numbers("list_invoices", "due_date") == [invoices[1], invoices[2]]


def test_date_range_includes_both_ends(live):
    shop = Shop(live, "TARIH")
    items = lines((shop.product(stock_qty=100), 1))
    for day in ("2026-02-01", "2026-02-02", "2026-02-03", "2026-02-04"):
        live.ok("create_order", customer_code="TARIH", items=items, order_date=day)
        live.ok("create_invoice", customer_code="TARIH", items=items, invoice_date=day)
    dates = {"date_from": "2026-02-02", "date_to": "2026-02-03"}
    orders = live.ok("list_orders", customer_code="TARIH", **dates)["orders"]
    invoices = live.ok("list_invoices", customer_code="TARIH", **dates)["invoices"]
    assert [order["order_date"] for order in orders] == ["2026-02-03", "2026-02-02"]
    assert [invoice["invoice_date"] for invoice in invoices] == ["2026-02-03", "2026-02-02"]
    assert live.ok("list_orders", customer_code="TARIH", date_from="2026-02-04")["total"] == 1


@pytest.mark.parametrize(
    ("code", "tool", "path"),
    [("BOS1", "create_order", "/orders"), ("BOS2", "create_invoice", "/invoices")],
)
def test_unknown_sku_in_the_second_line_leaves_nothing_behind(live, code, tool, path):
    shop = Shop(live, code)
    sku = shop.product(stock_qty=10)
    message = live.error(tool, customer_code=code, items=lines((sku, 1), (f"{code}-YOK", 1)))
    assert f"{code}-YOK" in message
    assert (shop.count(path), shop.stock(sku), shop.balance()) == (0, 10, 0)


# --- Invoices -----------------------------------------------------------------------------------


def test_order_has_only_one_valid_invoice(live):
    shop = Shop(live, "TEKFAT")
    order_no = shop.order((shop.product(), 1))
    live.ok("create_invoice_from_order", order_no=order_no)
    assert "zaten faturalanmış" in live.error("create_invoice_from_order", order_no=order_no)
    assert (shop.count("/invoices"), shop.balance()) == (1, 120)


def test_cancelling_the_invoice_of_a_shipped_order_keeps_the_stock(live):
    shop = Shop(live, "SEVKFAT")
    sku = shop.product(stock_qty=10)
    order_no = shop.order((sku, 4), steps=SHIPPED)
    invoice = live.ok("create_invoice_from_order", order_no=order_no)
    cancelled = live.ok("cancel_invoice", invoice_no=invoice["invoice_no"])
    assert cancelled == {**invoice, "status": "iptal"}
    assert (shop.stock(sku), shop.balance()) == (6, 0)


def test_order_can_be_invoiced_again_after_a_cancelled_invoice(live):
    shop = Shop(live, "TEKRAR")
    order_no = shop.order((shop.product(), 1))
    first = live.ok("create_invoice_from_order", order_no=order_no)["invoice_no"]
    live.ok("cancel_invoice", invoice_no=first)
    assert live.ok("get_order", order_no=order_no)["invoice_no"] is None

    second = live.ok("create_invoice_from_order", order_no=order_no)["invoice_no"]
    assert second != first
    assert live.ok("get_order", order_no=order_no)["invoice_no"] == second
    assert live.ok("get_invoice", invoice_no=first)["status"] == "iptal"
    assert shop.balance() == 120


def test_valid_invoice_keeps_the_order_from_going_back(live):
    shop = Shop(live, "FATVAR")
    order_no = shop.order((shop.product(), 1), steps=("onaylandi",))
    invoice_no = live.ok("create_invoice_from_order", order_no=order_no)["invoice_no"]
    for status in ("beklemede", "iptal"):
        live.error("change_order_status", order_no=order_no, status=status)
        assert live.ok("get_order", order_no=order_no)["status"] == "onaylandi"

    live.ok("cancel_invoice", invoice_no=invoice_no)
    assert shop.move(order_no, "iptal")["status"] == "iptal"


def test_direct_invoice_takes_stock_and_its_cancellation_returns_it(live):
    shop = Shop(live, "DIREKT")
    first, second = shop.product("A", stock_qty=10), shop.product("B", stock_qty=5)
    invoice = shop.invoice((first, 4), (second, 5))
    assert (invoice["order_no"], invoice["total"]) == (None, 1080)
    assert (shop.stock(first), shop.stock(second), shop.balance()) == (6, 0, 1080)

    live.ok("cancel_invoice", invoice_no=invoice["invoice_no"])
    assert (shop.stock(first), shop.stock(second), shop.balance()) == (10, 5, 0)
    live.error("cancel_invoice", invoice_no=invoice["invoice_no"])
    assert shop.stock(first) == 10


def test_direct_invoice_without_enough_stock_saves_nothing(live):
    shop = Shop(live, "DIREKSIK")
    enough, short = shop.product("A", stock_qty=10), shop.product("B", stock_qty=2)
    items = lines((enough, 5), (short, 3))
    assert "Yetersiz stok" in live.error("create_invoice", customer_code="DIREKSIK", items=items)
    assert (shop.stock(enough), shop.stock(short)) == (10, 2)
    assert (shop.count("/invoices"), shop.balance()) == (0, 0)


def test_paid_invoice_is_neither_paid_again_nor_cancelled(live):
    shop = Shop(live, "ODENDI")
    invoice_no = shop.invoice((shop.product(), 1))["invoice_no"]
    paid = live.ok("record_invoice_payment", invoice_no=invoice_no)
    assert "ödenmemiş" in live.error("record_invoice_payment", invoice_no=invoice_no)
    assert "ödenmemiş" in live.error("cancel_invoice", invoice_no=invoice_no)
    assert live.ok("get_invoice", invoice_no=invoice_no) == paid


def test_cancelled_invoice_cannot_be_paid(live):
    shop = Shop(live, "IPTFAT")
    invoice_no = shop.invoice((shop.product(), 1))["invoice_no"]
    live.ok("cancel_invoice", invoice_no=invoice_no)
    assert "ödenmemiş" in live.error("record_invoice_payment", invoice_no=invoice_no)
    assert live.ok("get_invoice", invoice_no=invoice_no)["status"] == "iptal"


def test_payment_can_be_undone(live):
    shop = Shop(live, "GERIAL")
    invoice = shop.invoice((shop.product(), 1))
    number = {"invoice_no": invoice["invoice_no"]}
    live.error("undo_invoice_payment", **number)
    live.ok("record_invoice_payment", **number)
    assert shop.balance() == 0
    assert live.ok("undo_invoice_payment", **number) == invoice
    assert live.ok("get_invoice", **number) == invoice
    assert shop.balance() == 120


def test_due_date_can_be_moved_while_unpaid(live):
    shop = Shop(live, "VADEDEG")
    invoice = shop.invoice((shop.product(), 1), invoice_date="2026-06-10", due_days=0)
    number = {"invoice_no": invoice["invoice_no"]}
    assert invoice["overdue"] is True
    later = str(TODAY + timedelta(days=5))
    moved = live.ok("change_invoice_due_date", **number, due_date=later)
    assert moved == {**invoice, "due_date": later, "overdue": False}

    live.error("change_invoice_due_date", **number, due_date="2026-06-09")
    assert live.ok("get_invoice", **number) == moved
    paid = live.ok("record_invoice_payment", **number)
    live.error("change_invoice_due_date", **number, due_date="2026-12-31")
    assert live.ok("get_invoice", **number) == paid


def test_overdue_invoices_and_the_summary(live):
    shop = Shop(live, "VADE")
    item = (shop.product(), 1)  # 120 including VAT
    before = live.ok("get_invoice_summary")
    late = shop.invoice(item, invoice_date=str(TODAY - timedelta(days=40)), due_days=39)
    assert (late["overdue"], late["due_date"]) == (True, str(TODAY - timedelta(days=1)))
    assert shop.invoice(item, due_days=0)["overdue"] is False

    overdue = live.ok("list_invoices", customer_code="VADE", overdue_only=True)
    assert [invoice["invoice_no"] for invoice in overdue["invoices"]] == [late["invoice_no"]]
    assert live.ok("list_invoices", customer_code="VADE")["total"] == 2

    live.ok("record_invoice_payment", invoice_no=late["invoice_no"])
    assert live.ok("list_invoices", customer_code="VADE", overdue_only=True)["total"] == 0
    paid = live.ok("list_invoices", search=shop.name, status="odendi")
    assert [invoice["invoice_no"] for invoice in paid["invoices"]] == [late["invoice_no"]]

    after = live.ok("get_invoice_summary")
    growth = {name: round(after[name] - before[name], 2) for name in after}
    assert growth == {
        "unpaid": 120,
        "overdue": 0,
        "paid_this_month": 120,
        "issued_this_month": 120,
    }
