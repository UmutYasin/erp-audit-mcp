"""What every tool module shares: registration, argument types and the base of the results."""

from __future__ import annotations

import inspect
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any, TypeVar

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from erp_audit.nexus.client import NexusClient, NexusError

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_NUMBER = 1_000_000_000  # Far above any real price or quantity, so only typing errors hit it.

ToolFunction = TypeVar("ToolFunction", bound=Callable[..., object])

READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
ADD = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
CHANGE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)

# --- Arguments ---------------------------------------------------------------------------------

Search = Annotated[
    str | None,
    Field(
        min_length=1,
        max_length=100,
        description="Text to search for. Omit to list all. Letter case and Turkish letters do "
        "not matter: 'sener' finds 'Şener'. If nothing is found, try a shorter part.",
    ),
]
PageNumber = Annotated[int, Field(ge=1, description="Page to return, starting at 1.")]
Limit = Annotated[
    int, Field(ge=1, le=MAX_LIMIT, description=f"Records per page, 1 to {MAX_LIMIT}.")
]
Money = Annotated[float, Field(ge=0, le=MAX_NUMBER, allow_inf_nan=False)]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
PositiveQuantity = Annotated[float, Field(gt=0, le=MAX_NUMBER, allow_inf_nan=False)]
NonNegativeQuantity = Annotated[float, Field(ge=0, le=MAX_NUMBER, allow_inf_nan=False)]


# --- Results -----------------------------------------------------------------------------------


def _visible(value: Any) -> Any:
    """Drop invisible characters, which could hide text from the user but not from the model."""
    if not isinstance(value, str):
        return value
    return "".join(
        " " if char.isspace() else char
        for char in value
        if char.isspace() or unicodedata.category(char) not in {"Cc", "Cf"}
    )


Text = Annotated[str, BeforeValidator(_visible)]
"""Text that somebody typed into the ERP. Use it for every name, note and code in a result."""


def _to_minute(value: str) -> str:
    return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M")


# Not a datetime: Nexus sends no time zone, and clients such as Claude Code refuse a "date-time"
# without one. A change that was saved would then look like a failed one.
LocalTime = Annotated[
    str, BeforeValidator(_to_minute), Field(description="Local time of the Nexus computer")
]


class Record(BaseModel):
    """Base of every result. Fields that Nexus sends but a result does not name are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")


class PagedRecords(Record):
    total: int = Field(description="Matching records on all pages")
    page: int
    has_more: bool = Field(description="True when there is a next page")


def has_more(answer: dict[str, Any]) -> bool:
    """Whether a list answer of the API has a page after this one."""
    return bool(answer["page"] * answer["size"] < answer["total"])


# --- Registration ------------------------------------------------------------------------------


@contextmanager
def _translate_errors() -> Iterator[None]:
    """Let anticipated failures reach the model with their message.

    Any other exception passes through, and the SDK replaces its text with a generic message.
    """
    try:
        yield
    except NexusError as error:
        raise ToolError(str(error)) from error
    except (ValidationError, KeyError, TypeError) as error:
        raise ToolError(
            "Nexus ERP beklenmeyen bir yanıt verdi. Bir kayıt değiştirdiyseniz, tekrar "
            "denemeden önce kaydı sorgulayın."
        ) from error


class StrictServer(MCPServer):
    """Refuses arguments that a tool does not have.

    The SDK drops them silently. "Record a payment of 100" would then become a payment of the
    whole invoice, because the tool has no argument for the amount.
    """

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        for tool in await self.list_tools():
            if tool.name == name:
                known = tool.input_schema.get("properties", {})
                if unknown := sorted(arguments.keys() - known.keys()):
                    raise ToolError(
                        f"Bilinmeyen parametre: {', '.join(unknown)}. Hiçbir şey yapılmadı. "
                        f"Geçerli olanlar: {', '.join(known) or 'yok'}."
                    )
        return await super().call_tool(name, arguments, context)


class Toolkit:
    """Registers tools with the right annotations. Without `allow_write` only the readers."""

    def __init__(self, server: MCPServer, nexus: NexusClient, *, allow_write: bool) -> None:
        self.nexus = nexus
        self._server = server
        self._allow_write = allow_write

    def read(self, title: str) -> Callable[[ToolFunction], ToolFunction]:
        """A tool that changes nothing."""
        return self._register(title, READ)

    def add(self, title: str) -> Callable[[ToolFunction], ToolFunction]:
        """A tool that only adds a record."""
        return self._register(title, ADD)

    def change(self, title: str) -> Callable[[ToolFunction], ToolFunction]:
        """A tool that changes, cancels or deletes an existing record."""
        return self._register(title, CHANGE)

    def _register(
        self, title: str, annotations: ToolAnnotations
    ) -> Callable[[ToolFunction], ToolFunction]:
        def register(function: ToolFunction) -> ToolFunction:
            if annotations.read_only_hint or self._allow_write:
                self._server.add_tool(
                    _translate_errors()(function),
                    title=title,
                    description=inspect.getdoc(function),
                    annotations=annotations,
                    structured_output=True,
                )
            return function

        return register
