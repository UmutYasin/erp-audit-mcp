"""Invoices: from an order or direct, their due date, payment and cancellation."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from erp_audit.nexus.client import Json, NexusClient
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
from erp_audit.nexus.tools.orders import CustomerCode, OrderNo, load_order

InvoiceStatus = Literal["odenmedi", "odendi", "iptal"]

InvoiceNo = Annotated[
    str, Field(min_length=1, max_length=40, description="Invoice number, e.g. FTR-2026-000001.")
]
DueDays = Annotated[
    int, Field(ge=0, le=365, description="Days from the invoice date until payment is due.")
]


class Invoice(Record):
    invoice_no: Text
    customer_code: Text
    customer_name: Text
    invoice_date: date
    due_date: date
    status: Text
    overdue: bool = Field(description="Unpaid and past the due date")
    paid_at: date | None
    total: float = Field(description="Includes VAT")


class InvoicePage(PagedRecords):
    invoices: tuple[Invoice, ...]


class InvoiceDetail(Invoice):
    order_no: Text | None = Field(description="Null for a direct invoice")
    subtotal: float = Field(description="Excludes VAT")
    vat_total: float
    items: tuple[Line, ...]


class InvoiceSummary(Record):
    """Totals in TL, including VAT."""

    unpaid: float = Field(description="All unpaid invoices, overdue ones included")
    overdue: float = Field(description="Unpaid invoices past their due date")
    paid_this_month: float = Field(description="Paid since the first day of this month")
    issued_this_month: float = Field(
        description="Dated this month or later, without cancelled invoices"
    )


def _load_invoice(nexus: NexusClient, invoice_no: str) -> dict[str, Json]:
    """The complete invoice. Called before a write for the same reason as `load_order`."""
    found = nexus.find("/invoices", "invoice_no", invoice_no)
    invoice = nexus.get(f"/invoices/{found['id']}")
    order_no = None
    if invoice["order_id"] is not None:
        order_no = nexus.get(f"/orders/{invoice['order_id']}")["order_no"]
    return {**invoice, "order_no": order_no}


def _register_queries(kit: Toolkit) -> None:
    @kit.read("List invoices")
    def list_invoices(
        search: Search = None,
        status: Annotated[
            InvoiceStatus | None,
            Field(description="odenmedi = unpaid, odendi = paid, iptal = cancelled."),
        ] = None,
        overdue_only: Annotated[
            bool, Field(description="Only unpaid invoices past their due date.")
        ] = False,
        customer_code: Annotated[
            str | None, Field(min_length=1, description="Only invoices of this customer.")
        ] = None,
        date_from: Annotated[
            date | None, Field(description="First invoice date to include.")
        ] = None,
        date_to: Annotated[date | None, Field(description="Last invoice date to include.")] = None,
        sort: Annotated[
            Literal["date", "total", "due_date"],
            Field(
                description="date puts the newest first, total the highest amount first, "
                "due_date the earliest due date first."
            ),
        ] = "date",
        page: PageNumber = 1,
        limit: Limit = DEFAULT_LIMIT,
    ) -> InvoicePage:
        """List invoices, newest first by default, and find the number of an invoice.

        `search` matches the invoice number and the customer name. Use sort="total" for "the 5
        biggest invoices" and sort="due_date" with `overdue_only` for "which are overdue the
        longest?". Cancelled invoices are included unless `status` or `overdue_only` is given.
        For the total amount of unpaid or overdue invoices use get_invoice_summary instead of
        adding up pages. The lines are in get_invoice.
        """
        customer_id = None
        if customer_code is not None:
            customer_id = kit.nexus.find("/customers", "code", customer_code)["id"]
        answer = kit.nexus.get(
            "/invoices",
            {
                "q": search,
                "status": status,
                "overdue": True if overdue_only else None,
                "customer_id": customer_id,
                "date_from": date_from.isoformat() if date_from else None,
                "date_to": date_to.isoformat() if date_to else None,
                "sort": sort,
                "page": page,
                "size": limit,
            },
        )
        return InvoicePage(
            total=answer["total"],
            page=answer["page"],
            has_more=has_more(answer),
            invoices=tuple(Invoice.model_validate(invoice) for invoice in answer["items"]),
        )

    @kit.read("Show an invoice")
    def get_invoice(invoice_no: InvoiceNo) -> InvoiceDetail:
        """Show one invoice with its lines, totals and order number."""
        return InvoiceDetail.model_validate(_load_invoice(kit.nexus, invoice_no))

    @kit.read("Summarize invoices")
    def get_invoice_summary() -> InvoiceSummary:
        """Total amounts of all customers: unpaid, overdue, paid and issued this month."""
        return InvoiceSummary.model_validate(kit.nexus.get("/invoices/summary"))


def _register_new_invoices(kit: Toolkit) -> None:
    @kit.add("Invoice an order")
    def create_invoice_from_order(order_no: OrderNo, due_days: DueDays = 30) -> InvoiceDetail:
        """Create the invoice of an existing order, dated today, with the order's lines and prices.

        Use this whenever the goods belong to an order; create_invoice would take them out of
        stock a second time. The invoice adds its total to the customer's balance and never
        touches stock. An order can have only one invoice that is not cancelled.
        """
        order = load_order(kit.nexus, order_no)
        invoice = kit.nexus.post(f"/orders/{order['id']}/invoice", params={"due_days": due_days})
        # The answer has no lines, but Nexus copies them from the order.
        return InvoiceDetail.model_validate(
            {**invoice, "order_no": order["order_no"], "items": order["items"]}
        )

    @kit.add("Create a direct invoice")
    def create_invoice(
        customer_code: CustomerCode,
        items: Lines,
        invoice_date: Annotated[date | None, Field(description="Omit for today.")] = None,
        due_days: DueDays = 30,
    ) -> InvoiceDetail:
        """Create an invoice without an order, for goods that are handed over right away.

        This takes the items out of stock at once and adds the total to the customer's balance.
        If one item is short, nothing is saved. If there is an order for these goods, use
        create_invoice_from_order. Lines and amounts cannot be changed later: a wrong invoice
        is cancelled and created again.
        """
        customer = kit.nexus.find("/customers", "code", customer_code)
        body: dict[str, Json] = {
            "customer_id": customer["id"],
            "items": resolve_lines(kit.nexus, items),
            "due_days": due_days,
        }
        if invoice_date is not None:
            body["invoice_date"] = invoice_date.isoformat()
        invoice = kit.nexus.post("/invoices", body)
        return InvoiceDetail.model_validate({**invoice, "order_no": None})


def _register_changes(kit: Toolkit) -> None:
    @kit.change("Change the due date of an invoice")
    def change_invoice_due_date(
        invoice_no: InvoiceNo,
        due_date: Annotated[date, Field(description="New due date, not before the invoice date.")],
    ) -> InvoiceDetail:
        """Move the due date of an unpaid invoice. Nothing else on an invoice can be changed."""
        invoice = _load_invoice(kit.nexus, invoice_no)
        changed = kit.nexus.patch(f"/invoices/{invoice['id']}", {"due_date": due_date.isoformat()})
        return InvoiceDetail.model_validate({**invoice, **changed})

    @kit.change("Record the payment of an invoice")
    def record_invoice_payment(invoice_no: InvoiceNo) -> InvoiceDetail:
        """Mark an unpaid invoice as paid in full, dated today.

        The total leaves the customer's balance. Nexus has no partial payments and no other
        payment dates: if the user names another amount or date, say so instead of calling this.
        undo_invoice_payment takes a payment back.
        """
        invoice = _load_invoice(kit.nexus, invoice_no)
        paid = kit.nexus.post(f"/invoices/{invoice['id']}/pay")
        return InvoiceDetail.model_validate({**invoice, **paid})

    @kit.change("Undo the payment of an invoice")
    def undo_invoice_payment(invoice_no: InvoiceNo) -> InvoiceDetail:
        """Make a paid invoice unpaid again, for a payment that was recorded by mistake.

        The payment date is removed and the total returns to the customer's balance.
        """
        invoice = _load_invoice(kit.nexus, invoice_no)
        unpaid = kit.nexus.post(f"/invoices/{invoice['id']}/unpay")
        return InvoiceDetail.model_validate({**invoice, **unpaid})

    @kit.change("Cancel an invoice")
    def cancel_invoice(invoice_no: InvoiceNo) -> InvoiceDetail:
        """Cancel an unpaid invoice. This cannot be undone.

        A paid invoice cannot be cancelled before its payment is taken back with
        undo_invoice_payment, which needs the user's agreement as a step of its own.

        The total leaves the customer's balance. For a direct invoice the items return to stock.
        For an invoice made from an order the stock stays as it is, and the order can be
        invoiced again or, if it is not shipped yet, cancelled with change_order_status.
        """
        invoice = _load_invoice(kit.nexus, invoice_no)
        cancelled = kit.nexus.post(f"/invoices/{invoice['id']}/cancel")
        return InvoiceDetail.model_validate({**invoice, **cancelled})


def register(kit: Toolkit) -> None:
    """Add the tools of this area to the server."""
    _register_queries(kit)
    _register_new_invoices(kit)
    _register_changes(kit)
