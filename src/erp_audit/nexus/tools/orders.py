"""Orders: create and correct them, and move them through approval, shipping and delivery."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from erp_audit.nexus.client import Json, NexusClient, NexusError
from erp_audit.nexus.toolkit import (
    DEFAULT_LIMIT,
    Limit,
    PagedRecords,
    PageNumber,
    Record,
    Search,
    Text,
    Toolkit,
    has_more,
)
from erp_audit.nexus.tools.lines import Line, Lines, resolve_lines

OrderStatus = Literal["beklemede", "onaylandi", "sevk_edildi", "teslim_edildi", "iptal"]

OrderNo = Annotated[
    str, Field(min_length=1, max_length=40, description="Order number, e.g. SIP-2026-000001.")
]
CustomerCode = Annotated[
    str, Field(min_length=1, max_length=40, description="Customer code, e.g. MUS-0001.")
]


class Order(Record):
    order_no: Text
    customer_code: Text
    customer_name: Text
    order_date: date
    status: Text
    total: float = Field(description="Includes VAT")


class OrderListItem(Order):
    has_invoice: bool


class OrderPage(PagedRecords):
    orders: tuple[OrderListItem, ...]


class OrderDetail(Order):
    note: Text | None
    subtotal: float = Field(description="Excludes VAT")
    vat_total: float
    invoice_no: Text | None = Field(description="Null when the order has no invoice")
    items: tuple[Line, ...]


def load_order(nexus: NexusClient, order_no: str) -> dict[str, Json]:
    """The complete order, including the number of its invoice.

    A tool that writes calls this before the write. Then nothing is left to look up afterwards,
    and a failed lookup cannot make a saved change look like a failed one.
    """
    found = nexus.find("/orders", "order_no", order_no)
    order = nexus.get(f"/orders/{found['id']}")
    invoice_no = None
    if order["invoice_id"] is not None:
        invoice_no = nexus.get(f"/invoices/{order['invoice_id']}")["invoice_no"]
    return {**order, "invoice_no": invoice_no}


def _register_queries(kit: Toolkit) -> None:
    @kit.read("List orders")
    def list_orders(
        search: Search = None,
        status: Annotated[
            OrderStatus | None, Field(description="Only orders with this status.")
        ] = None,
        customer_code: Annotated[
            str | None, Field(min_length=1, description="Only orders of this customer.")
        ] = None,
        date_from: Annotated[date | None, Field(description="First order date to include.")] = None,
        date_to: Annotated[date | None, Field(description="Last order date to include.")] = None,
        sort: Annotated[
            Literal["date", "total"],
            Field(description="date puts the newest first, total the highest amount first."),
        ] = "date",
        page: PageNumber = 1,
        limit: Limit = DEFAULT_LIMIT,
    ) -> OrderPage:
        """List orders, newest first by default, and find the number of an order.

        `search` matches the order number and the customer name. Use sort="total" for "the 5
        biggest orders". Cancelled orders are included unless `status` is given. `total` counts
        all matches, so questions like "how many orders wait for approval" need only one call.
        The lines are in get_order.
        """
        customer_id = None
        if customer_code is not None:
            customer_id = kit.nexus.find("/customers", "code", customer_code)["id"]
        answer = kit.nexus.get(
            "/orders",
            {
                "q": search,
                "status": status,
                "customer_id": customer_id,
                "date_from": date_from.isoformat() if date_from else None,
                "date_to": date_to.isoformat() if date_to else None,
                "sort": sort,
                "page": page,
                "size": limit,
            },
        )
        return OrderPage(
            total=answer["total"],
            page=answer["page"],
            has_more=has_more(answer),
            orders=tuple(
                OrderListItem.model_validate(
                    {**order, "has_invoice": order["invoice_id"] is not None}
                )
                for order in answer["items"]
            ),
        )

    @kit.read("Show an order")
    def get_order(order_no: OrderNo) -> OrderDetail:
        """Show one order with its lines, totals, note and invoice number."""
        return OrderDetail.model_validate(load_order(kit.nexus, order_no))


def _register_new_orders(kit: Toolkit) -> None:
    @kit.add("Create an order")
    def create_order(
        customer_code: CustomerCode,
        items: Lines,
        order_date: Annotated[date | None, Field(description="Omit for today.")] = None,
        note: Annotated[str | None, Field(description="Free text for the order.")] = None,
    ) -> OrderDetail:
        """Create an order with status beklemede (waiting) and return it with its totals.

        Creating an order does not touch stock or the customer's balance, and Nexus does not
        check here whether there is enough stock: the items leave the stock when the order is
        shipped with change_order_status. While it is waiting, update_order can correct it.
        """
        customer = kit.nexus.find("/customers", "code", customer_code)
        body: dict[str, Json] = {
            "customer_id": customer["id"],
            "items": resolve_lines(kit.nexus, items),
        }
        if order_date is not None:
            body["order_date"] = order_date.isoformat()
        if note is not None:
            body["note"] = note
        order = kit.nexus.post("/orders", body)
        return OrderDetail.model_validate({**order, "invoice_no": None})


def _register_changes(kit: Toolkit) -> None:
    @kit.change("Update an order")
    def update_order(
        order_no: OrderNo,
        customer_code: Annotated[
            str | None, Field(min_length=1, description="Move the order to this customer.")
        ] = None,
        order_date: Annotated[date | None, Field(description="New order date.")] = None,
        note: Annotated[str | None, Field(description="New note, replaces the old one.")] = None,
        clear_note: Annotated[bool, Field(description="True removes the note.")] = False,
        items: Annotated[
            Lines | None, Field(description="The complete new list of lines. Omit to keep all.")
        ] = None,
    ) -> OrderDetail:
        """Correct an order that is still beklemede (waiting) and not invoiced.

        Only the arguments you give are changed. But `items` replaces EVERY line: to change, add
        or remove one line, call get_order first and send all lines that should remain, the
        unchanged ones with their unit_price. A line without unit_price gets the current sale
        price, which may differ from the price agreed in the order.

        For an approved order, first take the approval back with change_order_status.
        """
        if note is not None and clear_note:
            raise NexusError("Not hem değiştirilip hem silinemez. Birini seçin.")
        if not clear_note and all(
            value is None for value in (customer_code, order_date, note, items)
        ):
            raise NexusError("Değiştirilecek bir bilgi verilmedi.")
        order = load_order(kit.nexus, order_no)
        body: dict[str, Json] = {}
        if customer_code is not None:
            body["customer_id"] = kit.nexus.find("/customers", "code", customer_code)["id"]
        if order_date is not None:
            body["order_date"] = order_date.isoformat()
        if note is not None or clear_note:
            body["note"] = note
        if items is not None:
            body["items"] = resolve_lines(kit.nexus, items)
        updated = kit.nexus.patch(f"/orders/{order['id']}", body)
        return OrderDetail.model_validate({**order, **updated})

    @kit.change("Change the status of an order")
    def change_order_status(
        order_no: OrderNo,
        status: Annotated[OrderStatus, Field(description="The new status.")],
    ) -> OrderDetail:
        """Approve, ship, deliver or cancel an order, or take an approval or a shipment back.

        The flow is beklemede (waiting) -> onaylandi (approved) -> sevk_edildi (shipped) ->
        teslim_edildi (delivered). Each call moves one step, so shipping a waiting order takes
        two calls: onaylandi, then sevk_edildi. Asking for the current status changes nothing.

        Shipping takes all items out of stock; if one item is short, nothing is shipped.
        One step back is possible from sevk_edildi to onaylandi, which returns the items to
        stock, and from onaylandi to beklemede. iptal (cancelled) is possible only before
        shipping. teslim_edildi and iptal are final.

        While an order has a valid (not cancelled) invoice, it can be neither cancelled nor set
        back to beklemede: use cancel_invoice first.
        """
        order = load_order(kit.nexus, order_no)
        changed = kit.nexus.post(f"/orders/{order['id']}/status", {"status": status})
        return OrderDetail.model_validate({**order, **changed})


def register(kit: Toolkit) -> None:
    """Add the tools of this area to the server."""
    _register_queries(kit)
    _register_new_orders(kit)
    _register_changes(kit)
