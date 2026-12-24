"""HTTP client for the Nexus ERP API.

The only module that talks to the network. It turns every anticipated failure into a
`NexusError` whose Turkish message is safe to show to a user or a language model.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from contextlib import nullcontext
from types import TracebackType
from typing import Any, NoReturn, Self
from urllib.parse import urlsplit

import httpx2

URL_ENV = "NEXUS_API_URL"
# 127.0.0.1 rather than localhost: on Windows localhost is tried over IPv6 first, which is slow.
DEFAULT_URL = "http://127.0.0.1:8000"
TIMEOUT_SECONDS = 30.0
LOOKUP_PAGE_SIZE = 200
MAX_SUGGESTIONS = 5

Json = Any
Params = Mapping[str, str | int | float | bool | None]

_UNKNOWN_OUTCOME = (
    "İşlemin kaydedilip kaydedilmediği bilinmiyor. Tekrar denemeden önce kaydı sorgulayın."
)


class NexusError(Exception):
    """Base class for all anticipated failures."""


class NexusUnavailableError(NexusError):
    """No answer from Nexus. Nothing was changed."""


class NexusOutcomeUnknownError(NexusError):
    """A write was sent, but it is not known whether Nexus saved it."""


class NexusRejectedError(NexusError):
    """Nexus answered and refused the request, for example because of a business rule."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class RecordNotFoundError(NexusError):
    """No record, or more than one, has the given code."""


def api_url_from_env() -> str:
    return os.environ.get(URL_ENV, "").strip() or DEFAULT_URL


def _check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise NexusError(f"Geçersiz Nexus adresi. Örnek: {DEFAULT_URL}")
    return url.rstrip("/")


def _detail_text(response: httpx2.Response) -> str:
    """The reason Nexus gives: a text for business rules, a list of problems for invalid input.

    Each problem already names its field. Only the line of an order or invoice is missing.
    """
    try:
        detail = response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        return ""
    if isinstance(detail, str):
        return detail
    if not isinstance(detail, list):
        return ""
    problems = []
    for problem in detail:
        line = next((part for part in problem["loc"] if isinstance(part, int)), None)
        prefix = "" if line is None else f"{line + 1}. satır, "
        problems.append(f"{prefix}{problem['msg']}")
    return "; ".join(problems)


class NexusClient:
    """Thin, thread-safe wrapper around the API. Paths are relative to `/api`."""

    def __init__(
        self, base_url: str | None = None, *, transport: httpx2.BaseTransport | None = None
    ) -> None:
        self._http = httpx2.Client(
            base_url=f"{_check_url(base_url or api_url_from_env())}/api",
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            trust_env=False,  # A system proxy must not see or reroute local ERP traffic.
        )
        # Assistants call tools in parallel. Nexus computes stock and document numbers from what
        # it has just read, so two writes at the same time could overwrite each other.
        self._write_lock = threading.Lock()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def get(self, path: str, params: Params | None = None) -> Json:
        return self._request("GET", path, params=params)

    def post(
        self, path: str, body: Mapping[str, Json] | None = None, params: Params | None = None
    ) -> Json:
        return self._request("POST", path, body=body, params=params)

    def patch(self, path: str, body: Mapping[str, Json]) -> Json:
        return self._request("PATCH", path, body=body)

    def delete(self, path: str) -> None:
        self._request("DELETE", path)

    def find(self, path: str, field: str, code: str) -> dict[str, Json]:
        """Return the one record of a list endpoint whose `field` equals `code`.

        Upper and lower case may differ if that still leaves a single record. The search text
        of the API only narrows the list down; the decision is always an exact comparison, so
        a partial code never selects a record.

        Raises:
            RecordNotFoundError: If no record or more than one matches.
        """
        wanted = code.strip()
        similar: list[dict[str, Json]] = []
        suggestions: list[str] = []
        page = 1
        while True:
            answer = self.get(path, {"q": wanted, "page": page, "size": LOOKUP_PAGE_SIZE})
            for record in answer["items"]:
                value = str(record[field])
                if value == wanted:
                    return dict(record)
                if value.casefold() == wanted.casefold():
                    similar.append(record)
                elif len(suggestions) < MAX_SUGGESTIONS:
                    suggestions.append(value)
            if page * LOOKUP_PAGE_SIZE >= answer["total"]:
                break
            page += 1
        if len(similar) == 1:
            return dict(similar[0])
        if similar:
            codes = ", ".join(str(record[field]) for record in similar)
            raise RecordNotFoundError(f"'{wanted}' birden çok kayda uyuyor: {codes}")
        hint = f" Benzer kayıtlar: {', '.join(suggestions)}." if suggestions else ""
        raise RecordNotFoundError(f"'{wanted}' koduyla kayıt bulunamadı.{hint}")

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Json] | None = None,
        params: Params | None = None,
    ) -> Json:
        query = {key: value for key, value in (params or {}).items() if value is not None}
        is_write = method != "GET"
        try:
            with self._write_lock if is_write else nullcontext():
                response = self._http.request(method, path, json=body, params=query)
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as error:
            raise NexusUnavailableError(
                "Nexus ERP'ye ulaşılamadı, hiçbir şey değişmedi. Nexus ERP uygulaması açık mı?"
            ) from error
        except httpx2.HTTPError as error:
            if is_write:
                raise NexusOutcomeUnknownError(
                    f"Nexus ERP'den yanıt gelmedi. {_UNKNOWN_OUTCOME}"
                ) from error
            raise NexusUnavailableError("Nexus ERP'den yanıt gelmedi.") from error
        if not response.is_success:
            self._raise_for(response, path, is_write)
        if response.status_code == httpx2.codes.NO_CONTENT:
            return None
        try:
            return response.json()
        except ValueError as error:
            if is_write:
                raise NexusOutcomeUnknownError(
                    f"Nexus ERP'nin yanıtı okunamadı. {_UNKNOWN_OUTCOME}"
                ) from error
            raise NexusError("Nexus ERP'nin yanıtı okunamadı. Adres doğru mu?") from error

    @staticmethod
    def _raise_for(response: httpx2.Response, path: str, is_write: bool) -> NoReturn:
        status = response.status_code
        if status >= httpx2.codes.INTERNAL_SERVER_ERROR:
            message = f"Nexus ERP'de sunucu hatası oluştu ({status})."
            if is_write:
                raise NexusOutcomeUnknownError(f"{message} {_UNKNOWN_OUTCOME}")
            raise NexusError(message)
        detail = _detail_text(response)
        # FastAPI's own text for an unknown route; Nexus names the missing record instead.
        if detail in {"Not Found", "Method Not Allowed"}:
            raise NexusRejectedError(f"Bu Nexus sürümünde bu işlem yok: {path}", status)
        raise NexusRejectedError(detail or f"Nexus ERP isteği reddetti ({status}).", status)
