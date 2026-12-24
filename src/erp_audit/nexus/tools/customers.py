"""Customers and suppliers (cari)."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from erp_audit.nexus.client import NexusError
from erp_audit.nexus.toolkit import (
    DEFAULT_LIMIT,
    Limit,
    LocalTime,
    PagedRecords,
    PageNumber,
    Record,
    Search,
    Text,
    Toolkit,
    has_more,
)

LATEST = 5
TYPES = "musteri = customer, tedarikci = supplier."

# --- Arguments ---------------------------------------------------------------------------------

CustomerType = Literal["musteri", "tedarikci"]
ClearableField = Literal["tax_number", "email", "phone", "city"]

# Spaces around a code are removed: a code saved with them could not be found again.
CodeText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
NameText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ContactText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

CustomerCode = Annotated[
    CodeText, Field(description="Complete customer code, for example MUS-0001. Not the name.")
]
TaxNumber = Annotated[
    ContactText | None, Field(description="VKN or TCKN, as text so that leading zeros are kept.")
]
Email = Annotated[ContactText | None, Field(description="E-mail address.")]
Phone = Annotated[ContactText | None, Field(description="Phone number.")]
City = Annotated[ContactText | None, Field(description="City, for example İzmir.")]

# --- Results -----------------------------------------------------------------------------------


class CustomerSummary(Record):
    code: Text
    name: Text
    type: Text = Field(description=TYPES)
    city: Text | None
    balance: float = Field(description="Unpaid invoices including VAT: what the customer owes")
    total_revenue: float = Field(
        description="All invoices except cancelled ones, paid or not, excluding VAT"
    )
    order_count: int = Field(description="All orders, including cancelled ones")


class CustomerPage(PagedRecords):
    customers: tuple[CustomerSummary, ...]


class Customer(CustomerSummary):
    tax_number: Text | None
    email: Text | None
    phone: Text | None
    created_at: LocalTime


class CustomerOrder(Record):
    order_no: Text
    order_date: date
    status: Text
    total: float = Field(description="Including VAT")


class CustomerInvoice(Record):
    invoice_no: Text
    invoice_date: date
    due_date: date
    status: Text
    overdue: bool = Field(description="Unpaid and past the due date")
    total: float = Field(description="Including VAT")


class CustomerDetail(Customer):
    invoice_count: int = Field(description="All invoices, including cancelled ones")
    latest_orders: tuple[CustomerOrder, ...] = Field(description=f"Newest first, at most {LATEST}")
    latest_invoices: tuple[CustomerInvoice, ...] = Field(
        description=f"Newest first, at most {LATEST}"
    )


# --- Tools -------------------------------------------------------------------------------------


def register(kit: Toolkit) -> None:
    """Add the tools of this area to the server."""
    _register_queries(kit)
    _register_changes(kit)


def _register_queries(kit: Toolkit) -> None:
    @kit.read("List customers and suppliers")
    def list_customers(
        search: Search = None,
        type: Annotated[
            CustomerType | None, Field(description=f"{TYPES} Omit to get both.")
        ] = None,
        sort: Annotated[
            Literal["name", "balance", "revenue"],
            Field(description="balance and revenue put the highest amount first."),
        ] = "name",
        page: PageNumber = 1,
        limit: Limit = DEFAULT_LIMIT,
    ) -> CustomerPage:
        """List customers and suppliers, or find the code that belongs to a name.

        `search` looks for a part of the name, code or city. Use sort="balance" for "who owes us
        the most?" and sort="revenue" for the biggest customers of all time. For contact data
        and the latest orders and invoices of one customer use get_customer.
        """
        answer = kit.nexus.get(
            "/customers", {"q": search, "type": type, "sort": sort, "page": page, "size": limit}
        )
        return CustomerPage(
            total=answer["total"],
            page=answer["page"],
            has_more=has_more(answer),
            customers=answer["items"],
        )

    @kit.read("Get a customer")
    def get_customer(code: CustomerCode) -> CustomerDetail:
        """Return one customer or supplier: contact data, balance, latest orders and invoices.

        Needs the whole code. If only the name is known, use list_customers first. `balance`
        covers all unpaid invoices, not only the ones listed here.
        """
        customer = kit.nexus.find("/customers", "code", code)
        latest = {"customer_id": customer["id"], "size": LATEST}
        orders = kit.nexus.get("/orders", latest)
        invoices = kit.nexus.get("/invoices", latest)
        return CustomerDetail(
            **customer,
            invoice_count=invoices["total"],
            latest_orders=orders["items"],
            latest_invoices=invoices["items"],
        )


def _register_changes(kit: Toolkit) -> None:
    @kit.add("Create a customer")
    def create_customer(
        code: Annotated[CodeText, Field(description="New code that no other customer uses.")],
        name: Annotated[NameText, Field(description="Name of the company or person.")],
        type: Annotated[CustomerType, Field(description=TYPES)] = "musteri",
        tax_number: TaxNumber = None,
        email: Email = None,
        phone: Phone = None,
        city: City = None,
    ) -> Customer:
        """Add a customer or supplier.

        Nexus does not generate codes. If the user gives none, look at the existing codes with
        list_customers (search for the prefix, for example "MUS-") and propose the next free one
        in the same pattern. Nexus refuses a code that is already used and saves nothing.

        Contact data is optional. Leave out what the user did not give; never invent it.
        """
        fields = {
            "code": code,
            "name": name,
            "type": type,
            "tax_number": tax_number,
            "email": email,
            "phone": phone,
            "city": city,
        }
        given = {field: value for field, value in fields.items() if value is not None}
        return Customer.model_validate(kit.nexus.post("/customers", given))

    @kit.change("Update a customer")
    def update_customer(
        code: CustomerCode,
        new_code: Annotated[
            CodeText | None, Field(description="Replaces the code. Only if the user asks for it.")
        ] = None,
        name: Annotated[
            NameText | None, Field(description="Name of the company or person.")
        ] = None,
        type: Annotated[CustomerType | None, Field(description=TYPES)] = None,
        tax_number: TaxNumber = None,
        email: Email = None,
        phone: Phone = None,
        city: City = None,
        clear_fields: Annotated[
            list[ClearableField] | None, Field(description="Fields to empty.")
        ] = None,
    ) -> Customer:
        """Change the code, name, type or contact data of a customer or supplier.

        Give only the fields that change; all others stay as they are. To remove a value, name
        its field in `clear_fields`. After a change of the code only the new one works; orders
        and invoices stay with the customer. Nexus refuses a code that another customer uses.
        The balance cannot be set: it follows from the invoices.
        """
        fields = {
            "code": new_code,
            "name": name,
            "type": type,
            "tax_number": tax_number,
            "email": email,
            "phone": phone,
            "city": city,
        }
        changes: dict[str, str | None] = {
            field: value for field, value in fields.items() if value is not None
        }
        for field in clear_fields or ():
            if fields[field] is not None:
                raise NexusError(f"Aynı alan hem değiştirilip hem boşaltılamaz: {field}")
            changes[field] = None
        if not changes:
            raise NexusError("Değiştirilecek bir alan verilmedi.")
        customer = kit.nexus.find("/customers", "code", code)
        return Customer.model_validate(kit.nexus.patch(f"/customers/{customer['id']}", changes))

    @kit.change("Delete a customer")
    def delete_customer(code: CustomerCode) -> Customer:
        """Delete a customer or supplier for good. This cannot be undone.

        Only for customers created by mistake: Nexus refuses to delete one that has an order or
        invoice, even a cancelled one. Returns the customer as it was before it was deleted.
        """
        customer = kit.nexus.find("/customers", "code", code)
        kit.nexus.delete(f"/customers/{customer['id']}")
        return Customer.model_validate(customer)
