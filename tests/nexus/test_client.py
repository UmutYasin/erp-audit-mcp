"""The HTTP client: exact lookup by code, and what each kind of failure tells the user."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx2
import pytest

from erp_audit.nexus.client import (
    LOOKUP_PAGE_SIZE,
    NexusClient,
    NexusError,
    NexusOutcomeUnknownError,
    NexusRejectedError,
    NexusUnavailableError,
    RecordNotFoundError,
)


def client_for(handler) -> NexusClient:
    return NexusClient("http://nexus.test", transport=httpx2.MockTransport(handler))


def answering(status: int, **content) -> NexusClient:
    return client_for(lambda request: httpx2.Response(status, **content))


def failing(error: type[Exception]) -> NexusClient:
    def handler(request):
        raise error("secret internal text")

    return client_for(handler)


# --- Lookup by code -----------------------------------------------------------------------------


def test_find_needs_the_whole_code(fake):
    fake.page("/products", {"id": 1, "sku": "STK-10"}, {"id": 2, "sku": "STK-1"})
    assert fake.client().find("/products", "sku", " STK-1 ")["id"] == 2


def test_find_accepts_other_letter_case(fake):
    fake.page("/products", {"id": 1, "sku": "Stk-1"})
    assert fake.client().find("/products", "sku", "STK-1")["id"] == 1


def test_exact_code_wins_over_other_letter_case(fake):
    fake.page("/products", {"id": 1, "sku": "stk-1"}, {"id": 2, "sku": "STK-1"})
    assert fake.client().find("/products", "sku", "STK-1")["id"] == 2


def test_find_refuses_to_choose_between_similar_codes(fake):
    fake.page("/products", {"id": 1, "sku": "stk-1"}, {"id": 2, "sku": "Stk-1"})
    with pytest.raises(RecordNotFoundError, match="birden çok"):
        fake.client().find("/products", "sku", "STK-1")


def test_find_never_settles_for_a_partial_code(fake):
    fake.page("/products", {"id": 1, "sku": "STK-10"})
    with pytest.raises(RecordNotFoundError, match="STK-10"):
        fake.client().find("/products", "sku", "STK-1")


def test_find_reads_every_page():
    def handler(request):
        page = int(request.url.params["page"])
        sku = "WANTED" if page == 2 else "OTHER"
        items = [{"id": page, "sku": sku}]
        return httpx2.Response(200, json={"items": items, "total": LOOKUP_PAGE_SIZE + 1})

    assert client_for(handler).find("/products", "sku", "WANTED")["id"] == 2


# --- Failures -----------------------------------------------------------------------------------


def test_business_rule_text_reaches_the_user():
    with pytest.raises(NexusRejectedError, match="Yetersiz stok") as error:
        answering(400, json={"detail": "Yetersiz stok"}).post("/orders", {})
    assert error.value.status == 400


def test_invalid_fields_are_named():
    detail = [
        {"loc": ["body", "order_date"], "msg": "Tarih: geçersiz"},
        {"loc": ["body", "items", 1, "quantity"], "msg": "Miktar: 0 değerinden büyük olmalı"},
    ]
    with pytest.raises(NexusRejectedError) as error:
        answering(422, json={"detail": detail}).post("/orders", {})
    assert str(error.value) == "Tarih: geçersiz; 2. satır, Miktar: 0 değerinden büyük olmalı"


def test_missing_route_is_not_reported_as_a_missing_record():
    with pytest.raises(NexusRejectedError, match="Bu Nexus sürümünde bu işlem yok"):
        answering(404, json={"detail": "Not Found"}).get("/nothing")


def test_closed_application_changed_nothing():
    with pytest.raises(NexusUnavailableError, match="hiçbir şey değişmedi"):
        failing(httpx2.ConnectError).post("/orders", {})


@pytest.mark.parametrize("error", [httpx2.ReadTimeout, httpx2.RemoteProtocolError])
def test_lost_answer_to_a_write_warns_about_a_retry(error):
    with pytest.raises(NexusOutcomeUnknownError, match="Tekrar denemeden önce") as raised:
        failing(error).post("/orders", {})
    assert "secret" not in str(raised.value)


def test_lost_answer_to_a_read_is_harmless():
    with pytest.raises(NexusUnavailableError):
        failing(httpx2.ReadTimeout).get("/orders")


def test_server_error_during_a_write_has_an_unknown_outcome():
    with pytest.raises(NexusOutcomeUnknownError, match="500"):
        answering(500, text="Traceback: secret").patch("/customers/1", {"name": "x"})


def test_unreadable_answer():
    with pytest.raises(NexusError, match="okunamadı"):
        answering(200, text="<html>").get("/products")


def test_delete_without_a_body():
    assert answering(204).delete("/products/1") is None


@pytest.mark.parametrize("url", ["ftp://nexus", "nexus:8000", "http://", "C:/nexus"])
def test_wrong_address_is_refused(url):
    with pytest.raises(NexusError, match="Geçersiz Nexus adresi"):
        NexusClient(url)


def test_parallel_writes_reach_nexus_one_at_a_time():
    busy = threading.Lock()

    def handler(request):
        assert busy.acquire(blocking=False), "two writes at the same time"
        time.sleep(0.01)
        busy.release()
        return httpx2.Response(200, json={})

    client = client_for(handler)
    with ThreadPoolExecutor(5) as pool:
        assert list(pool.map(lambda _: client.post("/orders", {}), range(10))) == [{}] * 10
