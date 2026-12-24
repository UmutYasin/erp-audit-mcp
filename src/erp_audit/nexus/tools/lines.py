"""Lines of an order or an invoice: what the assistant sends and what it gets back."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from erp_audit.nexus.client import Json, NexusClient, NexusError
from erp_audit.nexus.toolkit import Money, PositiveQuantity, Record, Text


class LineInput(BaseModel):
    # An unknown field is refused: a misspelled price would otherwise fall back to the sale price.
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=40, description="Complete SKU of the product.")
    quantity: PositiveQuantity = Field(description="In the unit of the product.")
    unit_price: Money | None = Field(
        default=None,
        description="Price per unit in TL, excluding VAT. Omit for the current sale price.",
    )


Lines = Annotated[
    list[LineInput], Field(min_length=1, description="One line per product, each SKU only once.")
]


class Line(Record):
    sku: Text
    product_name: Text
    quantity: float
    unit_price: float = Field(description="Excludes VAT")
    vat_rate: float = Field(description="Percent")
    line_total: float = Field(description="Includes VAT")


def resolve_lines(nexus: NexusClient, lines: Sequence[LineInput]) -> list[dict[str, Json]]:
    """Turn SKUs into the lines the API expects.

    Looks up every product before anything is written, so a wrong SKU leaves nothing behind.
    """
    resolved: list[dict[str, Json]] = []
    used_ids = set()
    for line in lines:
        product = nexus.find("/products", "sku", line.sku)
        if product["id"] in used_ids:
            raise NexusError(
                f"'{product['sku']}' birden çok satırda yazılmış, hiçbir şey kaydedilmedi. "
                "Her ürünü tek satırda, toplam miktarıyla yazın."
            )
        used_ids.add(product["id"])
        body = {"product_id": product["id"], "quantity": line.quantity}
        if line.unit_price is not None:
            body["unit_price"] = line.unit_price
        resolved.append(body)
    return resolved
