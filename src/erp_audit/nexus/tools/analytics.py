"""Dashboard, forecasts and sales analysis. All read-only.

Nexus calculates everything. The tools leave out what was not asked for, show codes instead of
internal ids, and give the figures names that explain themselves.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field

from erp_audit.nexus.client import LOOKUP_PAGE_SIZE, NexusClient
from erp_audit.nexus.toolkit import DEFAULT_LIMIT, MAX_LIMIT, Record, Text, Toolkit, has_more

# --- Arguments ---------------------------------------------------------------------------------

Limit = Annotated[
    int, Field(ge=1, le=MAX_LIMIT, description=f"Maximum number of entries, 1 to {MAX_LIMIT}.")
]
ProductClass = Literal["A", "B", "C"]
Segment = Literal["Şampiyonlar", "Sadık Müşteriler", "Potansiyel", "Risk Altında"]

# --- Results -----------------------------------------------------------------------------------


def _parse_day(value: str) -> date:
    """Nexus writes the days of an analysis as 29.06.2026 or 29.06.26."""
    return datetime.strptime(value, "%d.%m.%Y" if len(value) == 10 else "%d.%m.%y").date()


Day = Annotated[date, BeforeValidator(_parse_day)]
Month = Annotated[Text, Field(description="Turkish short form: 'Ara 26' is December 2026")]
Mape = Annotated[
    float | None,
    Field(
        description="Average error of the forecast in percent, measured on recent periods that "
        "are already known: under 10 is good, over 50 is a rough guess. Null: not enough data"
    ),
]


class MonthResult(Record):
    month: Month
    revenue: float
    profit: float


class ProductRevenue(Record):
    name: Text
    revenue: float


class StatusCount(Record):
    status: Text
    count: int


class Dashboard(Record):
    """Revenue and profit are in TL and exclude VAT; receivable and overdue include it."""

    revenue_this_month: float = Field(description="From the first of the month until now")
    revenue_change: float | None = Field(
        description="Percent against the same days of last month. Null: nothing sold then"
    )
    profit_this_month: float
    profit_change: float | None = Field(description="Percent, like revenue_change")
    margin_this_month: float = Field(description="Profit as percent of revenue")
    invoices_this_month: int
    invoices_change: float | None = Field(description="Percent, like revenue_change")
    open_orders: int = Field(description="Orders that are neither delivered nor cancelled")
    receivable: float = Field(description="All unpaid invoices, overdue ones included")
    overdue: float = Field(description="Unpaid invoices past their due date")
    low_stock_products: int = Field(description="Products at or below their minimum stock")
    stock_value: float = Field(description="Stock on hand at purchase prices")
    orders_by_status: tuple[StatusCount, ...] = Field(description="All orders ever")
    top_products: tuple[ProductRevenue, ...] = Field(description="Top 5 of the last 30 days")
    past_months: tuple[MonthResult, ...] = Field(
        description="At most 12 complete months, oldest first"
    )


class Insight(Record):
    type: Text = Field(description="up, down, forecast, info or warning")
    title: Text
    text: Text


class InsightList(Record):
    insights: tuple[Insight, ...]


class RevenueForecastMonth(Record):
    month: Month
    forecast: float
    lower: float
    upper: float
    actual_to_date: float | None = Field(
        description="Really invoiced so far. Only for the current month"
    )


class PastRevenue(Record):
    month: Month
    actual: float


class RevenueForecast(Record):
    months: tuple[RevenueForecastMonth, ...] = Field(
        description="Starts with the current month. Empty: no complete month of sales yet"
    )
    total: float | None = Field(description="Sum of the forecasts")
    monthly_trend: float | None = Field(
        description="TL by which revenue grows or shrinks per month, apart from the seasons"
    )
    mape: Mape
    months_of_history: int = Field(description="Complete months the forecast is based on")
    history: tuple[PastRevenue, ...] = Field(description="Empty unless include_history is set")


class DemandForecastWeek(Record):
    week: Day = Field(description="Monday of the week")
    forecast: float
    lower: float
    upper: float


class PastDemand(Record):
    week: Day = Field(description="Monday of the week")
    actual: float


class DemandForecast(Record):
    sku: Text
    name: Text
    unit: Text = Field(description="Unit of all quantities")
    stock_qty: float
    min_stock: float
    avg_weekly_demand: float = Field(description="Average of the last 12 complete weeks")
    forecast_total: float = Field(description="Sum of the forecasts")
    days_to_stockout: int | None = Field(
        description="Days until the stock runs out. Null: it lasts longer than the forecast"
    )
    stockout_date: date | None
    mape: Mape
    weeks: tuple[DemandForecastWeek, ...] = Field(description="Starts with the current week")
    history: tuple[PastDemand, ...] = Field(description="Empty unless include_history is set")


class ReorderSuggestion(Record):
    sku: Text
    name: Text
    category: Text
    urgency: Text = Field(
        description="kritik: stock lasts less than half the delivery time, yüksek: less than the "
        "delivery time, orta: longer"
    )
    stock_qty: float
    avg_daily_demand: float = Field(description="Average of the last 90 days")
    days_of_cover: float = Field(description="Days the stock lasts at that demand")
    reorder_point: float = Field(description="Stock level at which a new order is due")
    suggested_qty: float
    estimated_cost: float = Field(description="At the purchase price, excluding VAT")


class ReorderList(Record):
    total: int = Field(description="Products to reorder, including those not returned")
    total_estimated_cost: float = Field(description="Cost of all of them, excluding VAT")
    suggestions: tuple[ReorderSuggestion, ...] = Field(description="Shortest cover first")


class ClassSummary(Record):
    product_class: Text
    product_count: int
    revenue: float
    share: float = Field(description="Percent of the total revenue")


class ClassifiedProduct(Record):
    sku: Text
    name: Text
    category: Text
    product_class: Text
    revenue: float
    profit: float
    quantity: float
    share: float = Field(description="Percent of the total revenue")


class AbcAnalysis(Record):
    summary: tuple[ClassSummary, ...] = Field(description="Every class, whatever the filter")
    total: int = Field(description="Products that match, including those not returned")
    products: tuple[ClassifiedProduct, ...] = Field(description="Highest revenue first")


class SegmentSummary(Record):
    segment: Text
    description: Text
    customer_count: int
    avg_days_since_purchase: float
    avg_invoice_count: float
    avg_revenue: float
    total_revenue: float


class SegmentedCustomer(Record):
    code: Text
    name: Text
    city: Text | None
    segment: Text
    days_since_purchase: int = Field(description="Days since the latest invoice")
    invoice_count: int
    revenue: float


class CustomerSegments(Record):
    summary: tuple[SegmentSummary, ...] = Field(description="Every segment, whatever the filter")
    total: int = Field(description="Customers that match, including those not returned")
    customers: tuple[SegmentedCustomer, ...] = Field(description="Highest revenue first")


class CategoryResult(Record):
    category: Text
    revenue: float
    profit: float
    margin: float = Field(description="Profit as percent of revenue")


class CategoryMonth(Record):
    month: Month
    revenue: dict[Text, float] = Field(description="Revenue per category")


class CategoryAnalysis(Record):
    categories: tuple[CategoryResult, ...] = Field(description="Highest revenue first")
    monthly: tuple[CategoryMonth, ...] = Field(description="Empty unless include_monthly is set")


class WeekdayRevenue(Record):
    day: Text = Field(description="Pzt, Sal, Çar, Per, Cum, Cmt, Paz: Monday to Sunday")
    avg_revenue: float


class WeekdayPattern(Record):
    weekdays: tuple[WeekdayRevenue, ...] = Field(description="Empty: no sales in that year")


class UnusualDay(Record):
    day: Day
    revenue: float
    deviation: float = Field(description="Percent above (+) or below (-) the average day")


class UnusualDays(Record):
    unusual_days: tuple[UnusualDay, ...] = Field(description="Oldest first")


# --- Requests ----------------------------------------------------------------------------------


def _codes_by_id(nexus: NexusClient, path: str, field: str) -> dict[int, str]:
    """Some analyses name a record only by its internal id. This finds the code for it."""
    codes: dict[int, str] = {}
    page = 1
    while True:
        answer = nexus.get(path, {"page": page, "size": LOOKUP_PAGE_SIZE})
        for record in answer["items"]:
            codes[record["id"]] = record[field]
        if not has_more(answer):
            return codes
        page += 1


# --- Tools -------------------------------------------------------------------------------------


def register(kit: Toolkit) -> None:
    """Add the tools of this area to the server."""
    _register_overview(kit)
    _register_forecasts(kit)
    _register_product_analyses(kit)
    _register_customer_segments(kit)
    _register_daily_patterns(kit)


def _register_overview(kit: Toolkit) -> None:
    @kit.read("Get the dashboard")
    def get_dashboard() -> Dashboard:
        """Return the key figures of the business: sales this month, receivables, orders, stock.

        Use it for "how is business?". Revenue comes from invoices that are not cancelled, paid
        or not, and excludes VAT; orders without an invoice do not count. Profit is revenue
        minus the current purchase price of the items sold, before all other costs.
        `receivable` and `overdue` include VAT.
        """
        answer = kit.nexus.get("/analytics/dashboard")
        figures = answer["kpis"]
        return Dashboard(
            revenue_this_month=figures["revenue_mtd"],
            revenue_change=figures["revenue_change"],
            profit_this_month=figures["profit_mtd"],
            profit_change=figures["profit_change"],
            margin_this_month=figures["margin_mtd"],
            # Nexus calls these orders, but it counts invoices.
            invoices_this_month=figures["orders_mtd"],
            invoices_change=figures["orders_change"],
            open_orders=figures["open_orders"],
            receivable=figures["receivable"],
            overdue=figures["overdue"],
            low_stock_products=figures["low_stock"],
            stock_value=figures["stock_value"],
            orders_by_status=answer["order_status"],
            top_products=answer["top_products"],
            past_months=answer["monthly"],
        )

    @kit.read("Get insights")
    def get_insights() -> InsightList:
        """Return the findings that Nexus itself writes about the business, in Turkish.

        Short sentences about growth, this month's forecast, the best category, stock and
        customers at risk. A good start for "what should I look at?"; the other analysis tools
        give the details. Revenue excludes VAT and cancelled invoices. An empty list means that
        there is nothing to report yet.
        """
        return InsightList(insights=kit.nexus.get("/analytics/insights"))


def _register_forecasts(kit: Toolkit) -> None:
    @kit.read("Forecast revenue")
    def forecast_revenue(
        months: Annotated[
            int, Field(ge=1, le=24, description="Months to forecast, including the current one.")
        ] = 6,
        include_history: Annotated[
            bool, Field(description="Also return the revenue of every past month.")
        ] = False,
    ) -> RevenueForecast:
        """Forecast the revenue of the coming months from the trend and the seasons so far.

        `forecast` is the expected revenue of the whole month in TL. The real figure should fall
        between `lower` and `upper` about 95 times out of 100. Revenue excludes VAT and cancelled
        invoices. With less than 12 months of history the seasons are unknown, so call the
        result a rough guess. For the demand for one product use forecast_product_demand.
        """
        answer = kit.nexus.get("/analytics/forecast/revenue", {"horizon": months})
        # Without a forecast Nexus sends zeros, which would read like "you will sell nothing".
        metrics = answer["metrics"] if answer["forecast"] else {}
        return RevenueForecast(
            months=answer["forecast"],
            total=metrics.get("horizon_total"),
            monthly_trend=metrics.get("monthly_trend"),
            mape=metrics.get("mape"),
            months_of_history=len(answer["history"]),
            history=answer["history"] if include_history else (),
        )

    @kit.read("Forecast product demand")
    def forecast_product_demand(
        sku: Annotated[
            str,
            Field(min_length=1, max_length=40, description="Complete SKU, for example STK-0001."),
        ],
        weeks: Annotated[
            int, Field(ge=1, le=52, description="Weeks to forecast, including the current one.")
        ] = 12,
        include_history: Annotated[
            bool, Field(description="Also return the quantity sold in each of the last 52 weeks.")
        ] = False,
    ) -> DemandForecast:
        """Forecast how much of one product will be sold per week and when its stock runs out.

        All figures are quantities, not money, and come from invoices that are not cancelled.
        The real quantity should fall between `lower` and `upper` about 95 times out of 100. A
        product that is rarely sold cannot be forecast well: check `mape`. To see which products
        have to be ordered now, use suggest_reorders.
        """
        product = kit.nexus.find("/products", "sku", sku)
        answer = kit.nexus.get(f"/analytics/forecast/product/{product['id']}", {"weeks": weeks})
        return DemandForecast(
            **answer["product"],
            **answer["metrics"],
            weeks=answer["forecast"],
            history=answer["history"] if include_history else (),
        )


def _register_product_analyses(kit: Toolkit) -> None:
    @kit.read("Suggest reorders")
    def suggest_reorders(
        lead_time_days: Annotated[
            int, Field(ge=1, le=120, description="Days from ordering until the goods arrive.")
        ] = 14,
        limit: Limit = DEFAULT_LIMIT,
    ) -> ReorderList:
        """List the products to buy now and how many, based on the sales of the last 90 days.

        A product is listed when its stock is at or below the reorder point (the demand during
        the delivery time plus a safety reserve) or its minimum stock. `suggested_qty` covers the
        delivery time, 30 more days and the reserve. Nexus does not know goods that are already
        on their way. Products without sales in 90 days are never listed, even with no stock.
        """
        found = kit.nexus.get("/analytics/reorder", {"lead_time": lead_time_days})
        return ReorderList(
            total=len(found),
            total_estimated_cost=round(sum(item["estimated_cost"] for item in found), 2),
            suggestions=found[:limit],
        )

    @kit.read("Analyze products (ABC)")
    def analyze_abc(
        days: Annotated[
            int, Field(ge=30, le=1095, description="Days to look back, 30 to 1095.")
        ] = 365,
        product_class: Annotated[
            ProductClass | None, Field(description="Return only products of this class.")
        ] = None,
        limit: Limit = DEFAULT_LIMIT,
    ) -> AbcAnalysis:
        """Rank the products by revenue and show which few of them bring in most of the money.

        Class A are the best sellers that together make up the first 80 percent of the revenue, B
        the next 15 percent, C the rest. Only products sold in the period are included. Revenue
        excludes VAT and cancelled invoices; profit is revenue minus the current purchase price.
        """
        answer = kit.nexus.get("/analytics/abc", {"days": days})
        skus = _codes_by_id(kit.nexus, "/products", "sku")
        matches = [item for item in answer["items"] if product_class in (None, item["class"])]
        return AbcAnalysis(
            summary=tuple(
                ClassSummary(
                    product_class=row["class"],
                    product_count=row["count"],
                    revenue=row["revenue"],
                    share=row["share"],
                )
                for row in answer["summary"]
            ),
            total=len(matches),
            products=tuple(
                ClassifiedProduct(
                    sku=skus[item["product_id"]],
                    name=item["product"],
                    category=item["category"],
                    product_class=item["class"],
                    revenue=item["revenue"],
                    profit=item["profit"],
                    quantity=item["quantity"],
                    share=item["share"],
                )
                for item in matches[:limit]
            ),
        )

    @kit.read("Analyze categories")
    def analyze_categories(
        months: Annotated[
            int, Field(ge=1, le=36, description="Months to look back, including the current one.")
        ] = 12,
        include_monthly: Annotated[
            bool, Field(description="Also return the revenue of every category in every month.")
        ] = False,
    ) -> CategoryAnalysis:
        """Compare the product categories by revenue, profit and margin.

        Revenue excludes VAT and cancelled invoices. Profit is revenue minus the current purchase
        price of the items sold. The current month is included although it is not over yet.
        """
        answer = kit.nexus.get("/analytics/categories", {"months": months})
        names = answer["categories"]
        return CategoryAnalysis(
            categories=answer["totals"],
            monthly=tuple(
                CategoryMonth(month=row["month"], revenue={name: row[name] for name in names})
                for row in (answer["monthly"] if include_monthly else ())
            ),
        )


def _register_customer_segments(kit: Toolkit) -> None:
    @kit.read("Segment customers")
    def segment_customers(
        segment: Annotated[
            Segment | None, Field(description="Return only customers of this segment.")
        ] = None,
        limit: Limit = DEFAULT_LIMIT,
    ) -> CustomerSegments:
        """Group the customers by how recently, how often and for how much they bought.

        Şampiyonlar = best customers, Sadık Müşteriler = loyal, Potansiyel = could grow, Risk
        Altında = have not bought for long and may be lost. The groups only compare the customers
        with each other, so the last one is rarely empty: check `days_since_purchase` before
        calling a customer lost. Covers all sales ever; revenue excludes VAT and cancelled
        invoices. Suppliers and customers without an invoice are left out.
        """
        answer = kit.nexus.get("/analytics/rfm")
        codes = _codes_by_id(kit.nexus, "/customers", "code")
        matches = [item for item in answer["customers"] if segment in (None, item["segment"])]
        return CustomerSegments(
            summary=tuple(
                SegmentSummary(
                    segment=row["name"],
                    description=row["description"],
                    customer_count=row["count"],
                    avg_days_since_purchase=row["avg_recency"],
                    avg_invoice_count=row["avg_frequency"],
                    avg_revenue=row["avg_monetary"],
                    total_revenue=row["total_monetary"],
                )
                for row in answer["segments"]
            ),
            total=len(matches),
            customers=tuple(
                SegmentedCustomer(
                    code=codes[item["customer_id"]],
                    name=item["name"],
                    city=item["city"],
                    segment=item["segment"],
                    days_since_purchase=item["recency"],
                    invoice_count=item["frequency"],
                    revenue=item["monetary"],
                )
                for item in matches[:limit]
            ),
        )


def _register_daily_patterns(kit: Toolkit) -> None:
    @kit.read("Get the weekday pattern")
    def get_weekday_pattern() -> WeekdayPattern:
        """Show the average revenue per weekday over the last 365 days.

        Days without sales count as zero, starting with the day of the first sale. Revenue
        excludes VAT and cancelled invoices.
        """
        return WeekdayPattern(weekdays=kit.nexus.get("/analytics/weekday"))

    @kit.read("Find sales anomalies")
    def find_sales_anomalies(
        days: Annotated[
            int, Field(ge=30, le=730, description="Days to look back from yesterday, 30 to 730.")
        ] = 180,
    ) -> UnusualDays:
        """Find days whose revenue was unusually high or low for the period.

        The method marks up to about 4 percent of the days in any period, so a marked day is a
        reason to look at its invoices, not proof of a mistake. Days without sales count as zero.
        Revenue excludes VAT and cancelled invoices.
        """
        answer = kit.nexus.get("/analytics/anomalies", {"days": days})
        return UnusualDays(
            unusual_days=tuple(
                UnusualDay(day=row["date"], revenue=row["revenue"], deviation=row["deviation"])
                for row in answer["anomalies"]
            )
        )
