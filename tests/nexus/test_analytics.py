"""Analytics tools on canned answers: what is asked, what is left out, what missing data gives."""

from __future__ import annotations

import httpx2
import pytest

from erp_audit.nexus.client import NexusClient

PRODUCT = {"id": 7, "sku": "STK-1", "name": "Çelik Vida"}
KPIS = {
    "revenue_mtd": 1000.0,
    "revenue_change": -58.08,
    "profit_mtd": 400.0,
    "profit_change": -10.0,
    "margin_mtd": 40.0,
    "orders_mtd": 3,
    "orders_change": 50.0,
    "open_orders": 4,
    "receivable": 1200.0,
    "overdue": 200.0,
    "low_stock": 5,
    "stock_value": 6000.0,
}
NEW_COMPANY = {
    **dict.fromkeys(KPIS, 0),
    "revenue_change": None,
    "profit_change": None,
    "orders_change": None,
}


def params(fake, path):
    """Query of the only request for this path."""
    [request] = [request for request in fake.requests if request.url.path == f"/api{path}"]
    return dict(request.url.params)


# --- Overview -----------------------------------------------------------------------------------


def test_dashboard_names_the_figures(fake, assistant):
    month = {"month": "Kas 26", "revenue": 900.0, "profit": 300.0}
    answer = {
        "kpis": KPIS,
        "monthly": [month],
        "top_products": [{"name": "Çelik Vida", "revenue": 800.0}],
        "order_status": [{"status": "iptal", "count": 2}],
        "recent_orders": [{"id": 1, "order_no": "SIP-1"}],
    }
    fake.answer("GET", "/analytics/dashboard", answer)
    assert assistant.ok("get_dashboard") == {
        "revenue_this_month": 1000.0,
        "revenue_change": -58.08,
        "profit_this_month": 400.0,
        "profit_change": -10.0,
        "margin_this_month": 40.0,
        "invoices_this_month": 3,
        "invoices_change": 50.0,
        "open_orders": 4,
        "receivable": 1200.0,
        "overdue": 200.0,
        "low_stock_products": 5,
        "stock_value": 6000.0,
        "orders_by_status": [{"status": "iptal", "count": 2}],
        "top_products": [{"name": "Çelik Vida", "revenue": 800.0}],
        "past_months": [month],
    }


def test_insights(fake, assistant):
    insight = {"type": "up", "title": "Yıllık büyüme", "text": "Ciro %5,9 büyüdü."}
    fake.answer("GET", "/analytics/insights", [insight])
    assert assistant.ok("get_insights") == {"insights": [insight]}


# --- Forecasts ----------------------------------------------------------------------------------


def test_revenue_forecast_returns_history_only_on_request(fake, assistant):
    now = {
        "month": "Ara 26",
        "forecast": 90.0,
        "lower": 70.0,
        "upper": 110.0,
        "actual_to_date": 20.0,
    }
    later = {**now, "month": "Oca 27", "actual_to_date": None}
    answer = {
        "history": [{"month": "Kas 26", "actual": 80.0, "fitted": 81.0}],
        "forecast": [now, later],
        "metrics": {"mape": 6.7, "r2": 0.5, "monthly_trend": -3.5, "horizon_total": 180.0},
    }
    fake.answer("GET", "/analytics/forecast/revenue", answer)
    expected = {
        "months": [now, later],
        "total": 180.0,
        "monthly_trend": -3.5,
        "mape": 6.7,
        "months_of_history": 1,
        "history": [],
    }
    assert assistant.ok("forecast_revenue", months=2) == expected
    assert params(fake, "/analytics/forecast/revenue") == {"horizon": "2"}
    past = [{"month": "Kas 26", "actual": 80.0}]
    assert assistant.ok("forecast_revenue", include_history=True) == {**expected, "history": past}


def test_demand_forecast_has_real_dates(fake, assistant):
    figures = {"avg_weekly_demand": 2.5, "forecast_total": 6.0, "mape": None}
    week = {"forecast": 6.0, "lower": 0.0, "upper": 12.0}
    product = {**PRODUCT, "stock_qty": 3.0, "min_stock": 1.0, "unit": "kg"}
    answer = {
        "product": product,
        "history": [{"week": "14.12.26", "actual": 2.0, "fitted": 2.2}],
        "forecast": [{"week": "21.12.26", **week}],
        "metrics": {**figures, "days_to_stockout": 4, "stockout_date": "2026-12-28"},
    }
    fake.page("/products", PRODUCT)
    fake.answer("GET", "/analytics/forecast/product/7", answer)
    result = assistant.ok("forecast_product_demand", sku="STK-1", weeks=1)
    assert result == {
        "sku": "STK-1",
        "name": "Çelik Vida",
        "unit": "kg",
        "stock_qty": 3.0,
        "min_stock": 1.0,
        **figures,
        "days_to_stockout": 4,
        "stockout_date": "2026-12-28",
        "weeks": [{"week": "2026-12-21", **week}],
        "history": [],
    }
    assert params(fake, "/analytics/forecast/product/7") == {"weeks": "1"}
    result = assistant.ok("forecast_product_demand", sku="STK-1", include_history=True)
    assert result["history"] == [{"week": "2026-12-14", "actual": 2.0}]


# --- Rankings -----------------------------------------------------------------------------------


def test_reorder_totals_cover_what_the_limit_cuts_off(fake, assistant):
    suggestion = {
        "sku": "STK-1",
        "name": "Çelik Vida",
        "category": "Hırdavat",
        "urgency": "kritik",
        "stock_qty": 1.0,
        "avg_daily_demand": 2.0,
        "days_of_cover": 0.5,
        "reorder_point": 30.0,
        "suggested_qty": 90.0,
        "estimated_cost": 10.1,
    }
    second = {**suggestion, "product_id": 8, "sku": "STK-2", "estimated_cost": 20.2}
    fake.answer("GET", "/analytics/reorder", [{**suggestion, "product_id": 7}, second])
    assert assistant.ok("suggest_reorders", lead_time_days=7, limit=1) == {
        "total": 2,
        "total_estimated_cost": 30.3,
        "suggestions": [suggestion],
    }
    assert params(fake, "/analytics/reorder") == {"lead_time": "7"}


def abc_item(product_id, class_):
    figures = {"revenue": 50.0, "profit": 20.0, "quantity": 5.0, "share": 33.3, "cum_share": 80.0}
    return {
        "product_id": product_id,
        "product": f"Ürün {product_id}",
        "category": "Gıda",
        "class": class_,
        **figures,
    }


def test_abc_filters_by_class_and_shows_the_sku(fake, assistant):
    summary = [
        {"class": "A", "count": 2, "revenue": 100.0, "share": 66.7},
        {"class": "B", "count": 1, "revenue": 50.0, "share": 33.3},
    ]
    items = [abc_item(7, "A"), abc_item(8, "A"), abc_item(9, "B")]
    fake.answer("GET", "/analytics/abc", {"items": items, "summary": summary})
    fake.page("/products", *({"id": number, "sku": f"STK-{number}"} for number in (7, 8, 9)))

    result = assistant.ok("analyze_abc", days=30, product_class="A", limit=1)
    assert params(fake, "/analytics/abc") == {"days": "30"}
    assert result["total"] == 2
    assert result["products"] == [
        {
            "sku": "STK-7",
            "name": "Ürün 7",
            "category": "Gıda",
            "product_class": "A",
            "revenue": 50.0,
            "profit": 20.0,
            "quantity": 5.0,
            "share": 33.3,
        }
    ]
    sizes = [(row["product_class"], row["product_count"]) for row in result["summary"]]
    assert sizes == [("A", 2), ("B", 1)]
    everything = assistant.ok("analyze_abc")
    assert [product["sku"] for product in everything["products"]] == ["STK-7", "STK-8", "STK-9"]


def test_abc_finds_the_sku_on_a_later_page(assistant):
    def handler(request):
        if request.url.path == "/api/analytics/abc":
            return httpx2.Response(200, json={"items": [abc_item(2, "A")], "summary": []})
        page = int(request.url.params["page"])
        answer = {"items": [{"id": page, "sku": f"STK-{page}"}], "total": 201, "size": 200}
        return httpx2.Response(200, json={**answer, "page": page})

    nexus = NexusClient("http://nexus.test", transport=httpx2.MockTransport(handler))
    [product] = type(assistant)(nexus).ok("analyze_abc")["products"]
    assert product["sku"] == "STK-2"


def test_segments_filter_and_show_the_customer_code(fake, assistant):
    def customer(number, segment):
        figures = {"recency": 16, "frequency": 3, "monetary": 900.0}
        return {
            "customer_id": number,
            "name": f"Cari {number}",
            "city": None,
            "segment": segment,
            **figures,
        }

    figures = {"avg_recency": 16.0, "avg_frequency": 3.0, "avg_monetary": 900.0}
    segment = {"name": "Risk Altında", "description": "Uzun süredir yok", "count": 1, **figures}
    customers = [customer(1, "Şampiyonlar"), customer(2, "Risk Altında")]
    answer = {"segments": [{**segment, "total_monetary": 900.0}], "customers": customers}
    fake.answer("GET", "/analytics/rfm", answer)
    fake.page("/customers", {"id": 1, "code": "MUS-1"}, {"id": 2, "code": "MUS-2"})
    assert assistant.ok("segment_customers", segment="Risk Altında") == {
        "summary": [
            {
                "segment": "Risk Altında",
                "description": "Uzun süredir yok",
                "customer_count": 1,
                "avg_days_since_purchase": 16.0,
                "avg_invoice_count": 3.0,
                "avg_revenue": 900.0,
                "total_revenue": 900.0,
            }
        ],
        "total": 1,
        "customers": [
            {
                "code": "MUS-2",
                "name": "Cari 2",
                "city": None,
                "segment": "Risk Altında",
                "days_since_purchase": 16,
                "invoice_count": 3,
                "revenue": 900.0,
            }
        ],
    }
    everybody = assistant.ok("segment_customers", limit=1)
    assert (everybody["total"], len(everybody["customers"])) == (2, 1)


def test_categories_return_the_months_only_on_request(fake, assistant):
    total = {"category": "Gıda & İçecek", "revenue": 90.0, "profit": 30.0, "margin": 33.33}
    answer = {
        "categories": ["Gıda & İçecek"],
        "totals": [total],
        "monthly": [{"month": "Ara 26", "Gıda & İçecek": 90.0}],
    }
    fake.answer("GET", "/analytics/categories", answer)
    result = assistant.ok("analyze_categories", months=1)
    assert result == {"categories": [total], "monthly": []}
    assert params(fake, "/analytics/categories") == {"months": "1"}
    result = assistant.ok("analyze_categories", include_monthly=True)
    assert result["monthly"] == [{"month": "Ara 26", "revenue": {"Gıda & İçecek": 90.0}}]


# --- Daily patterns -----------------------------------------------------------------------------


def test_anomalies_leave_out_the_daily_series(fake, assistant):
    day = {"date": "29.06.2026", "revenue": 0.0, "deviation": -100.0, "kind": "düşük"}
    series = [{"date": "29.06", "revenue": 0.0, "anomaly": True}]
    fake.answer("GET", "/analytics/anomalies", {"series": series, "anomalies": [day]})
    assert assistant.ok("find_sales_anomalies", days=30) == {
        "unusual_days": [{"day": "2026-06-29", "revenue": 0.0, "deviation": -100.0}]
    }
    assert params(fake, "/analytics/anomalies") == {"days": "30"}


# --- Missing data and failures ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "path", "answer", "expected"),
    [
        (
            "get_dashboard",
            "/dashboard",
            {"kpis": NEW_COMPANY, "monthly": [], "top_products": [], "order_status": []},
            {"revenue_this_month": 0, "revenue_change": None, "past_months": []},
        ),
        ("get_insights", "/insights", [], {"insights": []}),
        (
            "forecast_revenue",
            "/forecast/revenue",
            {"history": [], "forecast": [], "metrics": {}},
            {"months": [], "total": None, "mape": None, "months_of_history": 0},
        ),
        ("suggest_reorders", "/reorder", [], {"total": 0, "total_estimated_cost": 0}),
        ("analyze_abc", "/abc", {"items": [], "summary": []}, {"total": 0, "products": []}),
        ("segment_customers", "/rfm", {"segments": [], "customers": []}, {"total": 0}),
        (
            "analyze_categories",
            "/categories",
            {"totals": [], "monthly": [], "categories": []},
            {"categories": [], "monthly": []},
        ),
        ("get_weekday_pattern", "/weekday", [], {"weekdays": []}),
        (
            "find_sales_anomalies",
            "/anomalies",
            {"series": [], "anomalies": []},
            {"unusual_days": []},
        ),
    ],
)
def test_company_without_sales_gets_an_empty_result(fake, assistant, tool, path, answer, expected):
    fake.answer("GET", f"/analytics{path}", answer)
    fake.page("/products")
    fake.page("/customers")
    assert assistant.ok(tool).items() >= expected.items()


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("forecast_revenue", {"months": 25}),
        ("forecast_product_demand", {"sku": "STK-1", "weeks": 0}),
        ("suggest_reorders", {"limit": 101}),
        ("analyze_abc", {"days": 29}),
        ("segment_customers", {"segment": "VIP"}),
    ],
)
def test_impossible_arguments_are_refused_before_any_request(fake, assistant, tool, arguments):
    assistant.error(tool, **arguments)
    assert not fake.requests
