"""Analytics tools against a real Nexus, on sales whose results can be worked out by hand.

The database is shared with the other live tests. So each check looks at its own products and
customers, or compares with what the invoices of the API add up to.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

import pytest

from erp_audit.nexus.client import NexusClient

TODAY = date.today()
MONDAY = TODAY - timedelta(days=TODAY.weekday())
MONTHS = ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara")
CATEGORY = "Şekerleme & Çerez"


def before_today(days):
    return TODAY - timedelta(days=days)


def month_name(day):
    return f"{MONTHS[day.month - 1]} {day:%y}"


def add_product(nexus, sku, **fields):
    product = {"sku": sku, "name": f"Ürün {sku}", "category": CATEGORY, "vat_rate": 20}
    return nexus.post("/products", {**product, "stock_qty": 1000, **fields})["id"]


def add_customer(nexus, code, **fields):
    return nexus.post("/customers", {"code": code, "name": f"Cari {code}", **fields})["id"]


def sell(nexus, customer_id, product_id, quantity, day=TODAY):
    items = [{"product_id": product_id, "quantity": quantity}]
    body = {"customer_id": customer_id, "invoice_date": day.isoformat(), "items": items}
    return nexus.post("/invoices", body)


def revenue_per_day(nexus):
    """Revenue without VAT of every day, added up from all invoices that are not cancelled."""
    revenue = defaultdict(float)
    page = 1
    while True:
        answer = nexus.get("/invoices", {"page": page, "size": 200})
        for invoice in answer["items"]:
            if invoice["status"] != "iptal":
                revenue[date.fromisoformat(invoice["invoice_date"])] += invoice["subtotal"]
        if page * 200 >= answer["total"]:
            return revenue
        page += 1


def test_empty_database(live):
    """Has to run before the sales below exist, so it stays the first test of this file."""
    if live.nexus.get("/invoices")["total"] or live.nexus.get("/products")["total"]:
        pytest.skip("another test has already filled the database")
    dashboard = live.ok("get_dashboard")
    assert (dashboard["revenue_this_month"], dashboard["revenue_change"]) == (0, None)
    assert live.ok("get_insights") == {"insights": []}
    assert live.ok("forecast_revenue", include_history=True) == {
        "months": [],
        "total": None,
        "monthly_trend": None,
        "mape": None,
        "months_of_history": 0,
        "history": [],
    }
    assert live.ok("suggest_reorders")["total"] == 0
    assert live.ok("analyze_abc") == {"summary": [], "total": 0, "products": []}
    assert live.ok("segment_customers") == {"summary": [], "total": 0, "customers": []}
    assert live.ok("analyze_categories") == {"categories": [], "monthly": []}
    assert live.ok("get_weekday_pattern") == {"weekdays": []}
    assert live.ok("find_sales_anomalies") == {"unusual_days": []}


@pytest.fixture(scope="module")
def sales(live_url):
    """BEST: 92 pieces at 100 TL, bought for 60. SLOW: 10 pieces at 10 TL, 100 days ago."""
    with NexusClient(live_url) as nexus:
        best = add_product(nexus, "AN-BEST", purchase_price=60, sale_price=100)
        slow = add_product(nexus, "AN-SLOW", purchase_price=8, sale_price=10)
        regular = add_customer(nexus, "AN-REGULAR", city="Muğla")
        lost = add_customer(nexus, "AN-LOST")
        supplier = add_customer(nexus, "AN-SUPPLIER", type="tedarikci")
        for days in (10, 40, 70):
            sell(nexus, regular, best, 30, before_today(days))
        sell(nexus, regular, best, 2)
        sell(nexus, lost, slow, 5, before_today(100))
        sell(nexus, supplier, slow, 5, before_today(100))
        cancelled = sell(nexus, lost, best, 50, before_today(5))
        nexus.post(f"/invoices/{cancelled['id']}/cancel")
        # Whether an invoice takes the goods out of stock depends on the Nexus version.
        stock = nexus.get(f"/products/{best}")["stock_qty"]
        nexus.post(f"/products/{best}/movements", {"type": "cikis", "quantity": stock - 5})


def test_dashboard_follows_an_invoice(live):
    product = add_product(live.nexus, "AN-DASH", purchase_price=60, sale_price=100)
    customer = add_customer(live.nexus, "AN-DASH")
    before = live.ok("get_dashboard")
    invoice = sell(live.nexus, customer, product, 2)
    after = live.ok("get_dashboard")
    names = ("revenue_this_month", "profit_this_month", "receivable", "invoices_this_month")
    changes = [round(after[name] - before[name], 2) for name in names]
    assert changes == [200, 80, 240, 1]  # Only the receivable includes VAT.

    live.nexus.post(f"/invoices/{invoice['id']}/cancel")
    cancelled = live.ok("get_dashboard")
    assert [cancelled[name] for name in names] == [before[name] for name in names]


def test_revenue_forecast(live, sales):
    revenue = revenue_per_day(live.nexus)
    result = live.ok("forecast_revenue", months=3, include_history=True)
    assert len(result["months"]) == 3
    this_month, *later = result["months"]
    assert this_month["month"] == month_name(TODAY)
    expected = sum(amount for day, amount in revenue.items() if day >= TODAY.replace(day=1))
    assert this_month["actual_to_date"] == pytest.approx(expected)
    assert all(month["actual_to_date"] is None for month in later)
    assert all(month["lower"] <= month["forecast"] <= month["upper"] for month in result["months"])
    assert result["total"] == pytest.approx(sum(m["forecast"] for m in result["months"]), abs=0.1)

    last_month = month_name(TODAY.replace(day=1) - timedelta(days=1))
    expected = sum(amount for day, amount in revenue.items() if month_name(day) == last_month)
    assert result["history"][-1] == {"month": last_month, "actual": pytest.approx(expected)}
    assert result["months_of_history"] == len(result["history"]) >= 2


def test_demand_forecast(live, sales):
    result = live.ok("forecast_product_demand", sku="AN-BEST", weeks=4, include_history=True)
    assert (result["sku"], result["stock_qty"], result["unit"]) == ("AN-BEST", 5, "adet")
    assert result["avg_weekly_demand"] == 90 / 12  # Not the 2 pieces of the current week.
    weeks = [(MONDAY + timedelta(weeks=number)).isoformat() for number in range(4)]
    assert [week["week"] for week in result["weeks"]] == weeks
    sold = {week["week"]: week["actual"] for week in result["history"]}
    assert len(sold) == 52 and sum(sold.values()) == 90
    monday = before_today(40) - timedelta(days=before_today(40).weekday())
    assert sold[monday.isoformat()] == 30


def test_product_that_was_never_sold(live, sales):
    add_product(live.nexus, "AN-NEW", purchase_price=1, sale_price=2)
    result = live.ok("forecast_product_demand", sku="AN-NEW")
    assert (result["forecast_total"], result["mape"], result["stockout_date"]) == (0, None, None)
    assert result["history"] == [] and len(result["weeks"]) == 12


def test_reorder_suggestions(live, sales):
    def suggestion(lead_time_days):
        result = live.ok("suggest_reorders", lead_time_days=lead_time_days, limit=100)
        found = {row["sku"]: row for row in result["suggestions"]}
        assert "AN-SLOW" not in found  # Not sold in the last 90 days.
        assert result["total"] == len(found)
        return found["AN-BEST"]

    two_weeks = suggestion(14)
    assert (two_weeks["avg_daily_demand"], two_weeks["days_of_cover"]) == (1, 5)
    assert (two_weeks["stock_qty"], two_weeks["urgency"]) == (5, "kritik")
    assert two_weeks["suggested_qty"] >= 14 + 30 - 5
    assert two_weeks["estimated_cost"] == two_weeks["suggested_qty"] * 60
    one_week = suggestion(7)
    assert one_week["urgency"] == "yüksek"
    assert one_week["suggested_qty"] < two_weeks["suggested_qty"]


def test_abc_analysis(live, sales):
    products = {row["sku"]: row for row in live.ok("analyze_abc", limit=100)["products"]}
    best, slow = products["AN-BEST"], products["AN-SLOW"]
    assert (best["quantity"], best["revenue"], best["profit"]) == (92, 9200, 3680)
    assert (slow["quantity"], slow["revenue"], slow["profit"]) == (10, 100, 20)
    recent = live.ok("analyze_abc", days=30, limit=100)["products"]
    assert {row["sku"]: row["quantity"] for row in recent}["AN-BEST"] == 32
    assert "AN-SLOW" not in {row["sku"] for row in recent}
    for part in live.ok("analyze_abc")["summary"]:
        found = live.ok("analyze_abc", product_class=part["product_class"], limit=100)
        assert found["total"] == len(found["products"]) == part["product_count"]


def test_customer_segments(live, sales):
    result = live.ok("segment_customers", limit=100)
    customers = {row["code"]: row for row in result["customers"]}
    regular, lost = customers["AN-REGULAR"], customers["AN-LOST"]
    names = ("city", "days_since_purchase", "invoice_count", "revenue")
    assert [regular[name] for name in names] == ["Muğla", 0, 4, 9200]
    assert [lost[name] for name in names] == [None, 100, 1, 50]
    assert regular["segment"] != lost["segment"]
    assert "AN-SUPPLIER" not in customers
    same = live.ok("segment_customers", segment=regular["segment"], limit=100)
    assert "AN-REGULAR" in {row["code"] for row in same["customers"]}
    assert {row["segment"] for row in same["customers"]} == {regular["segment"]}


def test_categories(live, sales):
    result = live.ok("analyze_categories", include_monthly=True)
    [own] = [row for row in result["categories"] if row["category"] == CATEGORY]
    assert (own["revenue"], own["profit"], own["margin"]) == (9300, 3700, 39.78)
    monthly = {row["month"]: row["revenue"][CATEGORY] for row in result["monthly"]}
    assert sum(monthly.values()) == 9300
    [current] = live.ok("analyze_categories", months=1, include_monthly=True)["monthly"]
    assert current["revenue"][CATEGORY] == monthly[month_name(TODAY)]


def test_weekday_pattern(live, sales):
    revenue = revenue_per_day(live.nexus)
    # Every day from the first sale counts, today only if something was sold.
    days = [min(revenue) + timedelta(days=n) for n in range((TODAY - min(revenue)).days + 1)]
    counted = [day for day in days if day < TODAY or revenue[day]]
    per_weekday = {}
    for number in range(7):
        same = [revenue[day] for day in counted if day.weekday() == number]
        per_weekday[number] = sum(same) / len(same)
    weekdays = live.ok("get_weekday_pattern")["weekdays"]
    assert [row["day"] for row in weekdays] == ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
    for number, row in enumerate(weekdays):
        assert row["avg_revenue"] == pytest.approx(per_weekday[number], abs=0.01)


def test_unusual_days(live, sales):
    unusual = {row["day"]: row for row in live.ok("find_sales_anomalies", days=60)["unusual_days"]}
    peak = unusual[before_today(10).isoformat()]
    assert peak["revenue"] == revenue_per_day(live.nexus)[before_today(10)]
    assert peak["deviation"] > 100


def test_insights(live, sales):
    insights = live.ok("get_insights")["insights"]
    assert {"Bu ay tahmini", "Lider kategori", "Stok uyarısı"} <= {row["title"] for row in insights}
    assert all(row["text"] for row in insights)
