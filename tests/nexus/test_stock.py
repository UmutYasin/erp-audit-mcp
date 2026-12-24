"""Stock tools on canned answers: what is sent to Nexus and what the assistant gets back."""

from __future__ import annotations

import pytest

READERS = {"list_products", "list_product_categories", "get_product", "list_stock_movements"}
WRITERS = {
    "create_product",
    "update_product",
    "delete_product",
    "add_stock_movement",
    "reverse_stock_movement",
    "set_stock_quantity",
}
# The same product as the API sends it and as a tool returns it.
SHOWN = {
    "sku": "STK-1",
    "name": "Çelik Vida",
    "category": "Hırdavat",
    "unit": "kg",
    "purchase_price": 10.0,
    "sale_price": 15.5,
    "vat_rate": 20.0,
    "stock_qty": 8.0,
    "min_stock": 5.0,
}
PRODUCT = {**SHOWN, "id": 7, "created_at": "2026-01-02T03:04:05"}


CATEGORIES = ["Gıda", "Hırdavat", "İçecek"]


def movement(type_="giris", quantity=1.0, note=None, at="2026-01-02T03:04:05"):
    return {
        "id": 99,
        "product_id": 7,
        "type": type_,
        "quantity": quantity,
        "note": note,
        "created_at": at,
    }


def shown(sent):
    """The movement as a tool returns it."""
    names = {"id": "movement_no"}
    result = {names.get(key, key): value for key, value in sent.items() if key != "product_id"}
    return {**result, "created_at": "2026-01-02 03:04"}


def prepare_movement(fake, before, after, saved):
    fake.page("/products", {**PRODUCT, "stock_qty": before})
    fake.answer("POST", "/products/7/movements", saved, status=201)
    fake.answer("GET", "/products/7", {**PRODUCT, "stock_qty": after})


def test_tools_that_write_need_permission(fake, assistant):
    read_only = type(assistant)(fake.client(), allow_write=False)
    assert assistant.tools().keys() >= READERS | WRITERS
    assert read_only.tools().keys() >= READERS
    assert not read_only.tools().keys() & WRITERS


# --- Queries ------------------------------------------------------------------------------------


def test_list_products(fake, assistant):
    fake.answer("GET", "/products", {"items": [PRODUCT], "total": 41, "page": 2, "size": 20})
    assert assistant.ok("list_products", page=2) == {
        "total": 41,
        "page": 2,
        "has_more": True,
        "products": [SHOWN],
    }
    assert dict(fake.requests[0].url.params) == {"sort": "name", "page": "2", "size": "20"}


def test_list_products_with_every_filter(fake, assistant):
    fake.answer("GET", "/products/categories", CATEGORIES)
    fake.page("/products")
    filters = {"search": "vida", "category": "hırdavat", "low_stock": True}
    assistant.ok("list_products", **filters, sort="stock", limit=5)
    assert dict(fake.requests[-1].url.params) == {
        "q": "vida",
        "category": "Hırdavat",
        "low_stock": "true",
        "sort": "stock",
        "page": "1",
        "size": "5",
    }


@pytest.mark.parametrize(
    ("typed", "sent"),
    [("içecek", "İçecek"), ("HIRDAVAT", "Hırdavat"), ("Hırdavatçı", "Hırdavatçı")],
)
def test_category_filter_ignores_letter_case(fake, assistant, typed, sent):
    fake.answer("GET", "/products/categories", CATEGORIES)
    fake.page("/products")
    assistant.ok("list_products", category=typed)
    assert fake.requests[-1].url.params["category"] == sent


def test_list_product_categories(fake, assistant):
    fake.answer("GET", "/products/categories", CATEGORIES)
    assert assistant.ok("list_product_categories")["categories"] == CATEGORIES


def test_get_product_includes_the_latest_movements(fake, assistant):
    latest = movement("cikis", 2.5, "Sevk SIP-2026-000001")
    fake.page("/products", PRODUCT)
    fake.answer("GET", "/products/7/movements", [latest])
    assert assistant.ok("get_product", sku="STK-1") == {
        **SHOWN,
        "latest_movements": [shown(latest)],
    }
    assert fake.requests[-1].url.params["limit"] == "10"


@pytest.mark.parametrize(("limit", "expected", "more"), [(2, 2, True), (3, 3, False)])
def test_movement_list_says_whether_older_ones_exist(fake, assistant, limit, expected, more):
    fake.page("/products", PRODUCT)
    fake.answer("GET", "/products/7/movements", [movement(quantity=q) for q in (3.0, 2.0, 1.0)])
    result = assistant.ok("list_stock_movements", sku="STK-1", limit=limit)
    assert [entry["quantity"] for entry in result["movements"]] == [3.0, 2.0, 1.0][:expected]
    assert result["has_more"] is more
    assert fake.requests[-1].url.params["limit"] == str(limit + 1)


def test_float_noise_is_not_shown(fake, assistant):
    fake.page("/products", {**PRODUCT, "stock_qty": 0.1 + 0.2})
    assert assistant.ok("list_products")["products"][0]["stock_qty"] == 0.3


# --- Products -----------------------------------------------------------------------------------

NEW = {
    "sku": "STK-1",
    "name": "Çelik Vida",
    "category": "Hırdavat",
    "purchase_price": 10,
    "sale_price": 15.5,
}


def test_create_product_with_defaults(fake, assistant):
    fake.answer("POST", "/products", PRODUCT, status=201)
    assert assistant.ok("create_product", **NEW) == SHOWN
    defaults = {"unit": "adet", "vat_rate": 20, "min_stock": 0, "stock_qty": 0}
    assert fake.sent("POST") == [("/api/products", {**NEW, **defaults})]


def test_create_product_with_every_field(fake, assistant):
    fake.answer("POST", "/products", PRODUCT, status=201)
    options = {"unit": "kg", "vat_rate": 1, "min_stock": 2.5}
    assistant.ok("create_product", **NEW, **options, opening_stock=7.25)
    assert fake.sent("POST") == [("/api/products", {**NEW, **options, "stock_qty": 7.25})]


def test_spaces_around_a_new_code_are_removed(fake, assistant):
    """Nexus would keep them, and the product could not be found by its code any more."""
    fake.answer("POST", "/products", PRODUCT, status=201)
    assistant.ok("create_product", **{**NEW, "sku": " STK-1 "})
    assert fake.sent("POST")[0][1]["sku"] == "STK-1"


@pytest.mark.parametrize(
    "wrong",
    [
        {"sku": " "},
        {"sku": "x" * 41},
        {"name": "x" * 201},
        {"category": "x" * 81},
        {"purchase_price": None},
        {"sale_price": -1},
        {"vat_rate": 101},
        {"opening_stock": -1},
    ],
)
def test_invalid_new_product_never_reaches_nexus(fake, assistant, wrong):
    assistant.error("create_product", **{**NEW, **wrong})
    assert fake.requests == []


def test_update_sends_only_the_given_fields(fake, assistant):
    fake.page("/products", PRODUCT)
    fake.answer("PATCH", "/products/7", {**PRODUCT, "vat_rate": 0, "sale_price": 20})
    result = assistant.ok("update_product", sku="STK-1", vat_rate=0, sale_price=20)
    assert result == {**SHOWN, "vat_rate": 0, "sale_price": 20}
    assert fake.sent("PATCH") == [("/api/products/7", {"vat_rate": 0, "sale_price": 20})]


def test_update_can_change_every_field(fake, assistant):
    fake.page("/products", PRODUCT)
    fake.answer("PATCH", "/products/7", PRODUCT)
    changes = {
        "sku": "VIDA-1",
        "name": "Vida",
        "category": "Demir",
        "unit": "adet",
        "purchase_price": 1,
        "sale_price": 2,
        "vat_rate": 10,
        "min_stock": 3,
    }
    renamed = {"new_sku" if field == "sku" else field: value for field, value in changes.items()}
    assistant.ok("update_product", sku="STK-1", **renamed)
    assert fake.sent("PATCH") == [("/api/products/7", changes)]


def test_update_without_a_change_is_refused(fake, assistant):
    assert "Değiştirilecek" in assistant.error("update_product", sku="STK-1", name=None)
    assert fake.requests == []


@pytest.mark.parametrize(
    "wrong", [{"name": " "}, {"name": "x" * 201}, {"category": ""}, {"new_sku": ""}]
)
def test_update_refuses_text_that_nexus_could_not_read_back(fake, assistant, wrong):
    """Nexus saves these without a check and then answers 500 whenever the product is listed."""
    assistant.error("update_product", sku="STK-1", **wrong)
    assert fake.requests == []


def test_delete_returns_the_product_as_it_was(fake, assistant):
    fake.page("/products", {**PRODUCT, "id": 8, "sku": "STK-10"}, PRODUCT)
    fake.answer("DELETE", "/products/7", status=204)
    assert assistant.ok("delete_product", sku="STK-1") == SHOWN
    assert fake.sent("DELETE") == [("/api/products/7", None)]


# --- Stock --------------------------------------------------------------------------------------


def test_add_stock_movement(fake, assistant):
    saved = movement("cikis", 2.5, "Fire")
    prepare_movement(fake, before=8, after=5.5, saved=saved)
    result = assistant.ok(
        "add_stock_movement", sku="STK-1", type="cikis", quantity=2.5, note="Fire"
    )
    assert result == {
        "sku": "STK-1",
        "name": "Çelik Vida",
        "unit": "kg",
        "movement": shown(saved),
        "stock_qty": 5.5,
    }
    body = {"type": "cikis", "quantity": 2.5, "note": "Fire"}
    assert fake.sent("POST") == [("/api/products/7/movements", body)]


def test_omitted_note_is_not_sent(fake, assistant):
    prepare_movement(fake, before=8, after=9, saved=movement())
    assistant.ok("add_stock_movement", sku="STK-1", type="giris", quantity=1)
    assert fake.sent("POST")[0][1] == {"type": "giris", "quantity": 1}


@pytest.mark.parametrize("wrong", [{"quantity": 0}, {"quantity": -1}, {"type": "in"}])
def test_invalid_movement_never_reaches_nexus(fake, assistant, wrong):
    assistant.error(
        "add_stock_movement", **{"sku": "STK-1", "type": "giris", "quantity": 1, **wrong}
    )
    assert fake.requests == []


def test_reverse_stock_movement(fake, assistant):
    correction = movement("cikis", 2.0, "Düzeltme")
    fake.page("/products", PRODUCT)
    fake.answer("POST", "/products/7/movements/98/reverse", correction, status=201)
    fake.answer("GET", "/products/7", {**PRODUCT, "stock_qty": 6})
    result = assistant.ok("reverse_stock_movement", sku="STK-1", movement_no=98)
    assert (result["movement"], result["stock_qty"]) == (shown(correction), 6)
    assert fake.sent("POST") == [("/api/products/7/movements/98/reverse", None)]


def test_refused_movement_is_explained_and_not_repeated(fake, assistant):
    fake.page("/products", PRODUCT)
    fake.answer("POST", "/products/7/movements", {"detail": "Yetersiz stok: Vida"}, status=400)
    error = assistant.error("add_stock_movement", sku="STK-1", type="cikis", quantity=9)
    assert "Yetersiz stok: Vida" in error
    assert len(fake.sent("POST")) == 1


@pytest.mark.parametrize(
    ("tool", "arguments", "stock_field"),
    [
        ("add_stock_movement", {"type": "giris", "quantity": 2}, "stock_qty"),
        ("reverse_stock_movement", {"movement_no": 98}, "stock_qty"),
        ("set_stock_quantity", {"counted_quantity": 10}, "new_quantity"),
    ],
)
def test_saved_movement_is_no_error_when_the_stock_cannot_be_read(
    fake, assistant, tool, arguments, stock_field
):
    """An error here would make the assistant record the same movement again."""
    saved = movement(quantity=2.0)
    fake.page("/products", PRODUCT)
    fake.answer("POST", "/products/7/movements", saved, status=201)
    fake.answer("POST", "/products/7/movements/98/reverse", saved, status=201)
    fake.answer("GET", "/products/7", {"detail": "secret"}, status=500)
    result = assistant.ok(tool, sku="STK-1", **arguments)
    assert result["movement"]["quantity"] == 2.0
    assert result[stock_field] is None


@pytest.mark.parametrize(
    ("previous", "counted", "type_", "quantity"),
    [
        (8, 50, "giris", 42),
        (50, 8, "cikis", 42),
        (0.3, 0.1, "cikis", 0.2),  # 0.3 - 0.1 is 0.19999999999999998
        (0.1, 0.3, "giris", 0.2),
        (0.09999999999999998, 0, "cikis", 0.09999999999999998),  # 0.1 would be too much
    ],
)
def test_set_stock_records_the_difference(fake, assistant, previous, counted, type_, quantity):
    saved = movement(type_, quantity, "Sayım düzeltmesi")
    prepare_movement(fake, before=previous, after=counted, saved=saved)
    result = assistant.ok("set_stock_quantity", sku="STK-1", counted_quantity=counted)
    body = {"type": type_, "quantity": quantity, "note": "Sayım düzeltmesi"}
    assert fake.sent("POST") == [("/api/products/7/movements", body)]
    assert result["previous_quantity"] == pytest.approx(previous)
    assert result["new_quantity"] == counted


@pytest.mark.parametrize("previous", [0.3, 0.1 + 0.2])
def test_set_stock_does_nothing_when_the_stock_is_right(fake, assistant, previous):
    fake.page("/products", {**PRODUCT, "stock_qty": previous})
    assert assistant.ok("set_stock_quantity", sku="STK-1", counted_quantity=0.3) == {
        "sku": "STK-1",
        "name": "Çelik Vida",
        "unit": "kg",
        "previous_quantity": 0.3,
        "counted_quantity": 0.3,
        "new_quantity": 0.3,
        "movement": None,
    }
    assert fake.sent("POST") == []


def test_set_stock_shows_a_change_by_somebody_else(fake, assistant):
    """Three pieces were shipped between reading the stock and recording the movement."""
    prepare_movement(fake, before=8, after=47, saved=movement(quantity=42.0, note="Sayım"))
    result = assistant.ok("set_stock_quantity", sku="STK-1", counted_quantity=50, note="Sayım")
    assert (result["counted_quantity"], result["new_quantity"]) == (50, 47)
    assert fake.sent("POST")[0][1]["note"] == "Sayım"
