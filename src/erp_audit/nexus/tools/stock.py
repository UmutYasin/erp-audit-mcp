"""Products and stock movements."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints

from erp_audit.nexus.client import Json, NexusClient, NexusError
from erp_audit.nexus.toolkit import (
    DEFAULT_LIMIT,
    Limit,
    LocalTime,
    Money,
    NonNegativeQuantity,
    PagedRecords,
    PageNumber,
    Percent,
    PositiveQuantity,
    Record,
    Search,
    Text,
    Toolkit,
    has_more,
)

LATEST_MOVEMENTS = 10
DEFAULT_MOVEMENTS = 50
MAX_MOVEMENTS = 200
# Adding and subtracting floats leaves values like 0.30000000000000004. Nobody counts that finely.
QUANTITY_DECIMALS = 6
COUNT_NOTE = "Sayım düzeltmesi"

# --- Arguments ---------------------------------------------------------------------------------

Sku = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=40),
    Field(description="Stock code of the product, for example STK-0001."),
]
ProductName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MovementType = Annotated[
    Literal["giris", "cikis"], Field(description="giris adds to the stock, cikis takes out.")
]

# --- Results -----------------------------------------------------------------------------------


def _without_float_noise(value: float) -> float:
    return round(value, QUANTITY_DECIMALS)


Quantity = Annotated[float, AfterValidator(_without_float_noise)]


class Product(Record):
    sku: Text
    name: Text
    category: Text
    unit: Text
    purchase_price: float = Field(description="Per unit, without VAT")
    sale_price: float = Field(description="Per unit, without VAT")
    vat_rate: float = Field(description="Percent")
    stock_qty: Quantity = Field(description="Stock on hand")
    min_stock: Quantity = Field(description="Stock at or below this is low")


class ProductList(PagedRecords):
    products: tuple[Product, ...]


class CategoryList(Record):
    categories: tuple[Text, ...]


class StockMovement(Record):
    movement_no: int = Field(description="Identifies the movement for reverse_stock_movement")
    type: Text = Field(description="giris (in) or cikis (out)")
    quantity: Quantity
    note: Text | None
    created_at: LocalTime


class ProductDetail(Product):
    latest_movements: tuple[StockMovement, ...] = Field(
        description=f"Newest first, at most {LATEST_MOVEMENTS}"
    )


class MovementList(Record):
    sku: Text
    name: Text
    unit: Text
    has_more: bool = Field(description="True when there are older movements than these")
    movements: tuple[StockMovement, ...] = Field(description="Newest first")


class StockChange(Record):
    sku: Text
    name: Text
    unit: Text
    movement: StockMovement
    stock_qty: Quantity | None = Field(
        description="Stock after the movement. Null: the movement is saved, but the stock could "
        "not be read; use get_product"
    )


class StockCount(Record):
    sku: Text
    name: Text
    unit: Text
    previous_quantity: Quantity
    counted_quantity: Quantity
    new_quantity: Quantity | None = Field(
        description="Stock that Nexus has now. Null: the movement is saved, but the stock could "
        "not be read; use get_product"
    )
    movement: StockMovement | None = Field(
        description="The correction. Null: the stock was already right and nothing was recorded"
    )


# --- Tools -------------------------------------------------------------------------------------


def register(kit: Toolkit) -> None:
    """Add the tools of this area to the server."""
    _register_queries(kit)
    _register_product_changes(kit)
    _register_stock_changes(kit)


def _register_queries(kit: Toolkit) -> None:
    @kit.read("List products")
    def list_products(
        search: Search = None,
        category: Annotated[
            Category | None, Field(description="Exact name from list_product_categories.")
        ] = None,
        low_stock: Annotated[
            bool, Field(description="Only products at or below their minimum stock.")
        ] = False,
        sort: Annotated[
            Literal["name", "stock", "sale_price"],
            Field(
                description="name sorts alphabetically, stock puts the lowest stock first, "
                "sale_price the highest price first."
            ),
        ] = "name",
        page: PageNumber = 1,
        limit: Limit = DEFAULT_LIMIT,
    ) -> ProductList:
        """List products with prices and stock, sorted by name by default.

        Use it to find the SKU for a product name, to browse a category, or with `low_stock` to
        see what has to be reordered. `search` looks for a part of the name or SKU. Use
        sort="stock" for "what do we have the least of?" and sort="sale_price" for the most
        expensive products. All filters that are given must match. For the count alone, read
        `total`.
        """
        answer = kit.nexus.get(
            "/products",
            {
                "q": search,
                "category": _known_category(kit.nexus, category) if category else None,
                "low_stock": low_stock or None,
                "sort": sort,
                "page": page,
                "size": limit,
            },
        )
        return ProductList(
            total=answer["total"],
            page=answer["page"],
            has_more=has_more(answer),
            products=answer["items"],
        )

    @kit.read("List product categories")
    def list_product_categories() -> CategoryList:
        """List the names of all categories in use.

        Call it before filtering by category or giving a product a category.
        """
        return CategoryList(categories=kit.nexus.get("/products/categories"))

    @kit.read("Get a product")
    def get_product(sku: Sku) -> ProductDetail:
        """Return one product with prices, stock and its latest stock movements.

        Needs the whole SKU. If only the name is known, use list_products first. For a longer
        history use list_stock_movements.
        """
        product = kit.nexus.find("/products", "sku", sku)
        movements = kit.nexus.get(
            f"/products/{product['id']}/movements", {"limit": LATEST_MOVEMENTS}
        )
        latest = [_movement(movement) for movement in movements]
        return ProductDetail.model_validate({**product, "latest_movements": latest})

    @kit.read("List stock movements")
    def list_stock_movements(
        sku: Sku,
        limit: Annotated[
            int,
            Field(
                ge=1, le=MAX_MOVEMENTS, description=f"Movements to return, 1 to {MAX_MOVEMENTS}."
            ),
        ] = DEFAULT_MOVEMENTS,
    ) -> MovementList:
        """Show why the stock of one product changed: every movement in and out, newest first.

        Includes deliveries, shipped orders, manual movements and stock counts. Use it to find
        the `movement_no` of a wrong movement. There are no pages: to see older movements, raise
        `limit`.
        """
        product = kit.nexus.find("/products", "sku", sku)
        # One more than asked for, to know whether there are older ones.
        movements = kit.nexus.get(f"/products/{product['id']}/movements", {"limit": limit + 1})
        return MovementList(
            sku=product["sku"],
            name=product["name"],
            unit=product["unit"],
            has_more=len(movements) > limit,
            movements=tuple(_movement(movement) for movement in movements[:limit]),
        )


def _register_product_changes(kit: Toolkit) -> None:
    @kit.add("Create a product")
    def create_product(
        sku: Annotated[Sku, Field(description="New, unique stock code.")],
        name: Annotated[ProductName, Field(description="Name of the product.")],
        category: Annotated[
            Category, Field(description="Exact name from list_product_categories, or a new one.")
        ],
        purchase_price: Annotated[Money, Field(description="Per unit, without VAT.")],
        sale_price: Annotated[Money, Field(description="Per unit, without VAT.")],
        unit: Annotated[Unit, Field(description="For example adet, kg, metre.")] = "adet",
        vat_rate: Annotated[Percent, Field(description="VAT in percent.")] = 20,
        min_stock: Annotated[
            NonNegativeQuantity, Field(description="At or below this the stock counts as low.")
        ] = 0,
        opening_stock: Annotated[
            NonNegativeQuantity, Field(description="Stock on hand right now.")
        ] = 0,
    ) -> Product:
        """Add a new product.

        Ask the user for a missing SKU or price; never invent one. Reuse a category from
        list_product_categories, and create a new one only if the user wants it. Opening stock
        is recorded as a stock movement. Nexus refuses a SKU that is already used.
        """
        return Product.model_validate(
            kit.nexus.post(
                "/products",
                {
                    "sku": sku,
                    "name": name,
                    "category": category,
                    "unit": unit,
                    "purchase_price": purchase_price,
                    "sale_price": sale_price,
                    "vat_rate": vat_rate,
                    "min_stock": min_stock,
                    "stock_qty": opening_stock,
                },
            )
        )

    @kit.change("Update a product")
    def update_product(
        sku: Sku,
        new_sku: Annotated[Sku | None, Field(description="New stock code, replaces sku.")] = None,
        name: Annotated[ProductName | None, Field(description="New name.")] = None,
        category: Annotated[
            Category | None,
            Field(description="Exact name from list_product_categories, or a new one."),
        ] = None,
        unit: Annotated[Unit | None, Field(description="For example adet, kg, metre.")] = None,
        purchase_price: Annotated[Money | None, Field(description="Per unit, without VAT.")] = None,
        sale_price: Annotated[Money | None, Field(description="Per unit, without VAT.")] = None,
        vat_rate: Annotated[Percent | None, Field(description="VAT in percent.")] = None,
        min_stock: Annotated[
            NonNegativeQuantity | None,
            Field(description="At or below this the stock counts as low."),
        ] = None,
    ) -> Product:
        """Change the SKU, name, category, unit, prices, VAT rate or minimum stock of a product.

        Give only the fields that change; all others stay as they are. New prices and VAT rates
        apply to new orders and invoices, not to existing ones. A new SKU or name also shows on
        existing ones. The stock itself is not changed here: use set_stock_quantity for a counted
        total and add_stock_movement for goods that came in or went out.
        """
        fields = {
            "sku": new_sku,
            "name": name,
            "category": category,
            "unit": unit,
            "purchase_price": purchase_price,
            "sale_price": sale_price,
            "vat_rate": vat_rate,
            "min_stock": min_stock,
        }
        changes = {field: value for field, value in fields.items() if value is not None}
        if not changes:
            raise NexusError("Değiştirilecek bir alan verilmedi.")
        product = kit.nexus.find("/products", "sku", sku)
        return Product.model_validate(kit.nexus.patch(f"/products/{product['id']}", changes))

    @kit.change("Delete a product")
    def delete_product(sku: Sku) -> Product:
        """Delete a product and its whole stock history for good. This cannot be undone.

        Only for products created by mistake: Nexus refuses products that are used in an order
        or invoice. Returns the product as it was before it was deleted.
        """
        product = kit.nexus.find("/products", "sku", sku)
        kit.nexus.delete(f"/products/{product['id']}")
        return Product.model_validate(product)


def _register_stock_changes(kit: Toolkit) -> None:
    @kit.add("Add a stock movement")
    def add_stock_movement(
        sku: Sku,
        type: MovementType,
        quantity: Annotated[PositiveQuantity, Field(description="How much came in or went out.")],
        note: Annotated[
            Note | None, Field(description="Reason, shown in the stock history.")
        ] = None,
    ) -> StockChange:
        """Record goods that came in or went out, for example a delivery, a return or waste.

        `quantity` is the difference, not the new total: for "make the stock 50" or a stock
        count use set_stock_quantity. Do not record sales here: shipping an order and creating
        an invoice without an order already take the items out of stock. Nexus refuses to take
        out more than there is. A wrong movement is corrected with reverse_stock_movement.
        """
        product = kit.nexus.find("/products", "sku", sku)
        return _stock_change(kit, product, _post_movement(kit, product, type, quantity, note))

    @kit.change("Reverse a stock movement")
    def reverse_stock_movement(
        sku: Sku,
        movement_no: Annotated[
            int, Field(ge=1, description="From list_stock_movements or get_product.")
        ],
    ) -> StockChange:
        """Correct a wrong stock movement by recording the opposite one. Both stay in the history.

        Use it when one movement was entered by mistake; if only the total is wrong, use
        set_stock_quantity. Each movement can be reversed once, and a reversal itself cannot be
        reversed. Nexus refuses movements that came from an order or invoice, and a reversal
        that would make the stock negative. Returns the new movement.
        """
        product = kit.nexus.find("/products", "sku", sku)
        path = f"/products/{product['id']}/movements/{movement_no}/reverse"
        return _stock_change(kit, product, _movement(kit.nexus.post(path)))

    @kit.change("Set the stock quantity")
    def set_stock_quantity(
        sku: Sku,
        counted_quantity: Annotated[
            NonNegativeQuantity, Field(description="The total that is really there.")
        ],
        note: Annotated[
            Note, Field(description="Reason, shown in the stock history.")
        ] = COUNT_NOTE,
    ) -> StockCount:
        """Bring the stock to a given total: "make the stock 50", or the result of a stock count.

        Reads the current stock and records one movement for the difference. If the stock is
        already right, nothing is recorded and `movement` is null. If `new_quantity` differs
        from `counted_quantity`, the stock also changed between reading and writing, for example
        through a shipment: tell the user, and do not simply repeat the call.
        """
        product = kit.nexus.find("/products", "sku", sku)
        previous = product["stock_qty"]
        difference = round(counted_quantity - previous, QUANTITY_DECIMALS)
        movement: StockMovement | None = None
        stock: float | None = previous
        if difference != 0:
            # Rounding must not ask for more than there is, like 0.1 of 0.09999999999999998.
            quantity = difference if difference > 0 else min(-difference, previous)
            movement_type = "giris" if difference > 0 else "cikis"
            movement = _post_movement(kit, product, movement_type, quantity, note)
            stock = _read_stock(kit, product)
        return StockCount(
            sku=product["sku"],
            name=product["name"],
            unit=product["unit"],
            previous_quantity=previous,
            counted_quantity=counted_quantity,
            new_quantity=stock,
            movement=movement,
        )


def _known_category(nexus: NexusClient, category: str) -> str:
    """The existing spelling of a category that differs only in letter case.

    The category filter of Nexus wants the exact name, so "elektronik" would find nothing. Only
    the filter needs this: when a product is saved, Nexus itself takes over the known spelling.
    """

    def lower(text: str) -> str:
        return text.replace("İ", "i").replace("I", "ı").lower()  # Turkish letter pairs

    for known in nexus.get("/products/categories"):
        if lower(known) == lower(category):
            return str(known)
    return category


def _movement(answer: dict[str, Json]) -> StockMovement:
    """A movement has no code of its own, so its id is shown as its number."""
    return StockMovement(movement_no=answer["id"], **answer)


def _post_movement(
    kit: Toolkit, product: dict[str, Json], movement_type: str, quantity: float, note: str | None
) -> StockMovement:
    body: dict[str, Json] = {"type": movement_type, "quantity": quantity}
    if note is not None:
        body["note"] = note
    return _movement(kit.nexus.post(f"/products/{product['id']}/movements", body))


def _read_stock(kit: Toolkit, product: dict[str, Json]) -> float | None:
    """The stock after a movement was saved.

    None instead of an error if it cannot be read: an error would look as if the movement had
    failed, and the assistant would record it a second time.
    """
    try:
        return float(kit.nexus.get(f"/products/{product['id']}")["stock_qty"])
    except NexusError:
        return None


def _stock_change(kit: Toolkit, product: dict[str, Json], movement: StockMovement) -> StockChange:
    return StockChange(
        sku=product["sku"],
        name=product["name"],
        unit=product["unit"],
        movement=movement,
        stock_qty=_read_stock(kit, product),
    )
