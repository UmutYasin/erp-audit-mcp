"""Stock tools against a real Nexus: what they change, read back from its API."""

from __future__ import annotations

import pytest

from erp_audit.nexus.client import NexusRejectedError


def create(live, sku, **fields):
    product = {"name": f"Ürün {sku}", "category": "Test", "purchase_price": 1, "sale_price": 2}
    return live.ok("create_product", sku=sku, **{**product, **fields})


def stored(live, sku):
    return live.nexus.find("/products", "sku", sku)


def skus(result):
    return [product["sku"] for product in result["products"]]


def sell(live, sku, document):
    """Create an order or invoice for one piece, directly through the API."""
    customer = live.nexus.post("/customers", {"code": f"C-{sku}", "name": "Alıcı"})
    items = [{"product_id": stored(live, sku)["id"], "quantity": 1}]
    return live.nexus.post(f"/{document}", {"customer_id": customer["id"], "items": items})


def test_life_of_a_product(live):
    fields = {
        "name": "Çığ Şemsiyesi İğdır",
        "category": "Yağmurluk & Şemsiye",
        "unit": "düzine",
        "purchase_price": 99.9,
        "sale_price": 149.95,
        "vat_rate": 10.0,
        "min_stock": 1.5,
    }
    created = create(live, "ÖMÜR-1", **fields, opening_stock=2.5)
    assert created == {"sku": "ÖMÜR-1", **fields, "stock_qty": 2.5}
    assert stored(live, "ÖMÜR-1").items() >= created.items()
    assert fields["category"] in live.ok("list_product_categories")["categories"]
    assert live.ok("list_products", search="Şemsiyesi İ")["products"] == [created]
    opening = live.ok("get_product", sku="ÖMÜR-1")["latest_movements"]
    assert [(m["type"], m["quantity"], m["note"]) for m in opening] == [
        ("giris", 2.5, "Açılış stoğu")
    ]

    updated = live.ok("update_product", sku="ÖMÜR-1", name="Büyük Şemsiye", vat_rate=0)
    assert updated == {**created, "name": "Büyük Şemsiye", "vat_rate": 0}
    assert stored(live, "ÖMÜR-1").items() >= updated.items()

    changed = live.ok("add_stock_movement", sku="ÖMÜR-1", type="cikis", quantity=0.75, note="Fire")
    assert changed["stock_qty"] == stored(live, "ÖMÜR-1")["stock_qty"] == 1.75

    product_id = stored(live, "ÖMÜR-1")["id"]
    assert live.ok("delete_product", sku="ÖMÜR-1") == {**updated, "stock_qty": 1.75}
    assert "bulunamadı" in live.error("get_product", sku="ÖMÜR-1")
    with pytest.raises(NexusRejectedError, match="bulunamadı"):
        live.nexus.get(f"/products/{product_id}/movements")


def test_update_can_change_every_field_live(live):
    create(live, "FIELDS-1", opening_stock=4)
    changes = {
        "name": "Yeni ad",
        "category": "Yeni kategori",
        "unit": "kg",
        "purchase_price": 3.25,
        "sale_price": 0.0,
        "vat_rate": 1.0,
        "min_stock": 0.5,
    }
    live.ok("update_product", sku="FIELDS-1", **changes)
    assert stored(live, "FIELDS-1").items() >= {**changes, "stock_qty": 4}.items()


def test_longest_texts_are_accepted_and_readable(live):
    sku, name, category = "Ş" * 40, "ğ" * 200, "ı" * 80
    create(live, sku)
    live.ok("update_product", sku=sku, name=name, category=category)
    assert live.ok("list_products", category=category)["products"][0]["name"] == name


def test_filters_and_pages(live):
    for number, stock in enumerate((4, 5, 6)):
        create(live, f"LOW-{number}", category="Eşik", min_stock=5, opening_stock=stock)
    create(live, "LOW-3", category="Eşik altı", min_stock=5)
    assert skus(live.ok("list_products", category="Eşik", low_stock=True)) == ["LOW-0", "LOW-1"]
    first = live.ok("list_products", category="Eşik", limit=2)
    assert (skus(first), first["total"], first["has_more"]) == (["LOW-0", "LOW-1"], 3, True)
    last = live.ok("list_products", category="Eşik", limit=2, page=2)
    assert (skus(last), last["has_more"]) == (["LOW-2"], False)


def test_sort_by_stock_and_price(live):
    for number, (stock, price) in enumerate(((7, 30), (0.5, 10), (12, 20))):
        fields = {"opening_stock": stock, "sale_price": price}
        create(live, f"SORT-{number}", category="Sıralama", **fields)
    listed = {"category": "Sıralama", "limit": 2}
    assert skus(live.ok("list_products", **listed)) == ["SORT-0", "SORT-1"]
    assert skus(live.ok("list_products", **listed, sort="stock")) == ["SORT-1", "SORT-0"]
    assert skus(live.ok("list_products", **listed, sort="sale_price")) == ["SORT-0", "SORT-2"]
    assert skus(live.ok("list_products", **listed, sort="stock", page=2)) == ["SORT-2"]


def test_search_ignores_turkish_letter_case(live):
    create(live, "CASE-1", name="Ilık Çay")
    for search in ("ılık çay", "ILIK ÇAY", "ilik çay", "ilik cay"):
        assert skus(live.ok("list_products", search=search)) == ["CASE-1"]


def test_category_keeps_one_spelling(live):
    create(live, "SPELL-1", category="Içki & İçecek")
    assert create(live, "SPELL-2", category="ıçki & içecek")["category"] == "Içki & İçecek"
    create(live, "SPELL-3")
    moved = live.ok("update_product", sku="SPELL-3", category="IÇKİ & İÇECEK")
    assert moved["category"] == "Içki & İçecek"
    found = live.ok("list_products", category="ıçki & içecek")
    assert skus(found) == ["SPELL-1", "SPELL-2", "SPELL-3"]


def test_spelling_of_an_own_category_can_be_corrected(live):
    create(live, "SPELL-4", category="yanlış yazım")
    fixed = live.ok("update_product", sku="SPELL-4", category="Yanlış Yazım")
    assert fixed["category"] == stored(live, "SPELL-4")["category"] == "Yanlış Yazım"


def test_codes_that_differ_in_a_turkish_letter(live):
    """The search finds both, but only the exact code selects a product."""
    plain, turkish = create(live, "CC-1", opening_stock=1), create(live, "ÇC-1", opening_stock=2)
    assert live.ok("list_products", search="cc-1")["total"] == 2
    live.ok("set_stock_quantity", sku="ÇC-1", counted_quantity=9)
    assert stored(live, "CC-1")["stock_qty"] == plain["stock_qty"]
    assert stored(live, "ÇC-1")["stock_qty"] == 9 != turkish["stock_qty"]


def test_duplicate_sku_is_refused(live):
    created = create(live, "DUP-1", opening_stock=3)
    error = live.error(
        "create_product",
        sku="DUP-1",
        name="Başka",
        category="Test",
        purchase_price=5,
        sale_price=6,
    )
    assert "zaten kullanılıyor" in error
    assert live.ok("list_products", search="DUP-1")["products"] == [created]


def test_change_a_sku(live):
    create(live, "NAME-1", opening_stock=3)
    create(live, "NAME-2")
    live.error("update_product", sku="NAME-1", new_sku="NAME-2", name="Yarım")
    assert stored(live, "NAME-1")["name"] == "Ürün NAME-1"

    assert live.ok("update_product", sku="NAME-1", new_sku="NAME-3")["sku"] == "NAME-3"
    assert "bulunamadı" in live.error("get_product", sku="NAME-1")
    renamed = live.ok("get_product", sku="NAME-3")
    assert (renamed["stock_qty"], len(renamed["latest_movements"])) == (3, 1)


def test_code_that_starts_another_code(live):
    create(live, "PRE-1", opening_stock=1)
    longer = create(live, "PRE-10", opening_stock=10)
    live.ok("set_stock_quantity", sku="PRE-1", counted_quantity=7)
    live.ok("update_product", sku="PRE-1", name="Kısa")
    live.ok("delete_product", sku="PRE-1")
    assert "PRE-10" in live.error("delete_product", sku="PRE-1")
    assert live.ok("list_products", search="PRE-1")["products"] == [longer]


def test_more_than_the_stock_cannot_go_out(live):
    create(live, "OUT-1", opening_stock=2.5)
    error = live.error("add_stock_movement", sku="OUT-1", type="cikis", quantity=2.6)
    assert "Yetersiz stok" in error
    assert stored(live, "OUT-1")["stock_qty"] == 2.5
    assert len(live.ok("list_stock_movements", sku="OUT-1")["movements"]) == 1


def test_movements_are_listed_newest_first(live):
    create(live, "HIST-1")
    for quantity in (1, 2, 3):
        live.ok("add_stock_movement", sku="HIST-1", type="giris", quantity=quantity)
    history = live.ok("list_stock_movements", sku="HIST-1", limit=2)
    assert [entry["quantity"] for entry in history["movements"]] == [3, 2]
    assert history["has_more"] is True
    assert live.ok("list_stock_movements", sku="HIST-1", limit=3)["has_more"] is False


def test_set_stock_quantity_live(live):
    create(live, "COUNT-1", opening_stock=0.3)
    down = live.ok("set_stock_quantity", sku="COUNT-1", counted_quantity=0.1)
    assert (down["previous_quantity"], down["new_quantity"]) == (0.3, 0.1)
    up = live.ok("set_stock_quantity", sku="COUNT-1", counted_quantity=50, note="Yıl sonu")
    assert (up["previous_quantity"], up["new_quantity"]) == (0.1, 50)
    same = live.ok("set_stock_quantity", sku="COUNT-1", counted_quantity=50)
    assert (same["movement"], same["new_quantity"]) == (None, 50)

    assert stored(live, "COUNT-1")["stock_qty"] == pytest.approx(50)
    history = live.ok("list_stock_movements", sku="COUNT-1")["movements"]
    assert [(m["type"], m["quantity"], m["note"]) for m in history] == [
        ("giris", 49.9, "Yıl sonu"),
        ("cikis", 0.2, "Sayım düzeltmesi"),
        ("giris", 0.3, "Açılış stoğu"),
    ]


def test_stock_with_float_noise_can_be_set_to_zero(live):
    """Taking 0.1 out of 0.3 twice leaves a little less than 0.1 in Nexus."""
    create(live, "NOISE-1", opening_stock=0.3)
    for _ in range(2):
        live.ok("add_stock_movement", sku="NOISE-1", type="cikis", quantity=0.1)
    result = live.ok("set_stock_quantity", sku="NOISE-1", counted_quantity=0)
    assert (result["previous_quantity"], result["new_quantity"]) == (0.1, 0)
    assert stored(live, "NOISE-1")["stock_qty"] == 0


@pytest.mark.parametrize("document", ["orders", "invoices"])
def test_sold_product_cannot_be_deleted(live, document):
    sku = f"USED-{document}"
    create(live, sku, opening_stock=5)
    sell(live, sku, document)
    live.error("delete_product", sku=sku)
    assert live.ok("get_product", sku=sku)["latest_movements"]


# --- Reversing a movement -----------------------------------------------------------------------


def reversal_is_refused(live, sku, movement_no):
    before = live.ok("get_product", sku=sku)
    error = live.error("reverse_stock_movement", sku=sku, movement_no=movement_no)
    assert "Bu Nexus sürümünde bu işlem yok" not in error
    return live.ok("get_product", sku=sku) == before


@pytest.mark.parametrize(
    ("type_", "opposite", "after"), [("giris", "cikis", 12.5), ("cikis", "giris", 7.5)]
)
def test_reverse_a_movement_once(live, type_, opposite, after):
    sku = f"REV-{type_}"
    create(live, sku, opening_stock=10)
    wrong = live.ok("add_stock_movement", sku=sku, type=type_, quantity=2.5)
    assert wrong["stock_qty"] == after
    wrong_no = wrong["movement"]["movement_no"]

    result = live.ok("reverse_stock_movement", sku=sku, movement_no=wrong_no)
    correction = result["movement"]
    assert (correction["type"], correction["quantity"]) == (opposite, 2.5)
    assert result["stock_qty"] == stored(live, sku)["stock_qty"] == 10
    history = live.ok("list_stock_movements", sku=sku)["movements"]
    assert [entry["movement_no"] for entry in history[:2]] == [correction["movement_no"], wrong_no]

    assert reversal_is_refused(live, sku, wrong_no)
    assert reversal_is_refused(live, sku, correction["movement_no"])


def test_reversal_cannot_make_the_stock_negative(live):
    create(live, "REV-NEG")
    delivery = live.ok("add_stock_movement", sku="REV-NEG", type="giris", quantity=5)
    live.ok("add_stock_movement", sku="REV-NEG", type="cikis", quantity=3)
    assert reversal_is_refused(live, "REV-NEG", delivery["movement"]["movement_no"])


def test_movement_of_another_product_is_not_reversed(live):
    create(live, "REV-MINE", opening_stock=5)
    create(live, "REV-OTHER", opening_stock=5)
    other = live.ok("get_product", sku="REV-OTHER")
    assert reversal_is_refused(live, "REV-MINE", other["latest_movements"][0]["movement_no"])
    assert live.ok("get_product", sku="REV-OTHER") == other


@pytest.mark.parametrize("document", ["orders", "invoices"])
def test_movement_of_a_sale_is_not_reversed(live, document):
    sku = f"REV-{document}"
    create(live, sku, opening_stock=5)
    sale = sell(live, sku, document)
    if document == "orders":
        for status in ("onaylandi", "sevk_edildi"):
            live.nexus.post(f"/orders/{sale['id']}/status", {"status": status})
    product = live.ok("get_product", sku=sku)
    assert product["stock_qty"] == 4
    assert reversal_is_refused(live, sku, product["latest_movements"][0]["movement_no"])
