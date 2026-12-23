"""Command line interface for people and scripts.

Exit codes: 0 clean, 1 findings (see ``--fail-on``) or an invalid barcode, 2 usage or input error.
"""

import io
import json
import os
import sys
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import BaseModel
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text
from typer import rich_utils
from typer.core import TyperCommand, TyperGroup, TyperOption

from erp_audit import __version__
from erp_audit.core.errors import ErpAuditError
from erp_audit.core.models import (
    RULES,
    AuditReport,
    AuditSummary,
    BarcodeCheck,
    DuplicateGroup,
    DuplicateKind,
    Issue,
    RuleInfo,
    Severity,
    StockAlert,
    StockStatus,
    safe_text,
)
from erp_audit.core.reporting import format_quantity, to_json, to_markdown
from erp_audit.core.service import AuditService
from erp_audit.core.validators import check_barcode

MAX_TABLE_ROWS = 50
MAX_LISTED_RECORDS = 10

_SEVERITIES = {Severity.ERROR: ("HATA", "bold red"), Severity.WARNING: ("UYARI", "yellow")}
_STOCK_STATUSES = {
    StockStatus.OUT_OF_STOCK: ("TÜKENDİ", "bold red"),
    StockStatus.BELOW_CRITICAL: ("KRİTİK", "yellow"),
}
_DUPLICATE_KINDS = {
    DuplicateKind.RECORD: "Kayıt",
    DuplicateKind.BARCODE: "Barkod",
    DuplicateKind.SERIAL: "Seri no",
}

# Typer offers no setting for the fixed texts of its help and error screens.
rich_utils.ARGUMENTS_PANEL_TITLE = "Argümanlar"
rich_utils.OPTIONS_PANEL_TITLE = "Seçenekler"
rich_utils.COMMANDS_PANEL_TITLE = "Komutlar"
rich_utils.ERRORS_PANEL_TITLE = "Hata"
rich_utils.DEFAULT_STRING = "[varsayılan: {}]"
rich_utils.REQUIRED_LONG_STRING = "[zorunlu]"
rich_utils.RICH_HELP = "Yardım için: [blue]{command_path} {help_option}[/]"


class OutputFormat(StrEnum):
    TABLE = "table"
    JSON = "json"
    MARKDOWN = "markdown"


class FailOn(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    NEVER = "never"


class OutputError(ErpAuditError):
    """The document requested with ``--output`` cannot be written."""


def _translate_help(option: TyperOption | None) -> TyperOption | None:
    if option is not None:
        option.help = "Bu yardımı gösterir ve çıkar."
    return option


class _Command(TyperCommand):
    def get_help_option(self, ctx: Any) -> TyperOption | None:
        return _translate_help(super().get_help_option(ctx))


class _Group(TyperGroup):
    """Root command. Every invocation passes through ``main``, including help and errors."""

    def get_help_option(self, ctx: Any) -> TyperOption | None:
        return _translate_help(super().get_help_option(ctx))

    def main(self, *args: Any, **kwargs: Any) -> Any:
        _use_utf8_when_redirected()
        try:
            return super().main(*args, **kwargs)
        except ErpAuditError as error:
            message = str(error)
        except OSError as error:
            _discard_stdout()
            message = f"Okuma veya yazma başarısız: {error}"
        _print_status(f"Hata: {message}", style="bold red")
        raise SystemExit(2)


app = typer.Typer(
    cls=_Group,
    help="ERP stok, barkod ve veri göçü dosyalarını (XML, CSV, SQLite) salt-okunur denetler.",
    no_args_is_help=True,
    add_completion=False,
)

FileArgument = Annotated[
    Path,
    typer.Argument(
        metavar="DOSYA", help="Denetlenecek dosya (.xml, .csv, .db, .sqlite, .sqlite3)."
    ),
]
JsonOption = Annotated[bool, typer.Option("--json", help="Tablo yerine JSON dizisi yazar.")]


def _show_version(requested: bool) -> None:
    if requested:
        typer.echo(f"erp-audit {__version__}")
        raise typer.Exit


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Sürümü gösterir ve çıkar.",
            callback=_show_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Hold the options that belong to the program itself."""


@app.command(cls=_Command, help="Dosyanın tamamını denetler, bulguları listeler.")
def audit(
    file: FileArgument,
    output_format: Annotated[
        OutputFormat, typer.Option("--format", help="Çıktı biçimi.")
    ] = OutputFormat.TABLE,
    output: Annotated[
        Path | None,
        typer.Option(
            metavar="YOL",
            help="json veya markdown çıktısını yeni bir dosyaya yazar. "
            "Var olan dosyanın üzerine yazmaz.",
        ),
    ] = None,
    fail_on: Annotated[
        FailOn,
        typer.Option(
            help="Bu önemde veya üstünde bulgu varsa çıkış kodu 1 olur. never: her zaman 0.",
        ),
    ] = FailOn.ERROR,
) -> None:
    """Run every check on one file."""
    if output is not None and output_format is OutputFormat.TABLE:
        raise OutputError("--output için --format json veya --format markdown seçin.")
    service, name = AuditService.for_file(file)
    report = service.audit(name)
    failed = _reaches_threshold(report.summary, fail_on)

    if output_format is OutputFormat.TABLE:
        _print_report(report, passed=report.summary.passed and not failed)
    else:
        document = to_json(report) if output_format is OutputFormat.JSON else to_markdown(report)
        _emit_document(document, output)
    if failed:
        raise typer.Exit(1)


@app.command(cls=_Command, help="Mükerrer kayıt, paylaşılan barkod ve seri numaralarını listeler.")
def duplicates(file: FileArgument, as_json: JsonOption = False) -> None:
    """List duplicate groups."""
    service, name = AuditService.for_file(file)
    groups = service.duplicates(name)
    if as_json:
        _print_json(groups)
    elif groups:
        _print_duplicates(groups)
    else:
        _console().print("Mükerrer bulunamadı.")


@app.command(cls=_Command, help="Kritik seviyenin altındaki stokları listeler.")
def stock(
    file: FileArgument,
    warehouse: Annotated[
        str | None, typer.Option(metavar="DEPO", help="Yalnız bu depoyu gösterir.")
    ] = None,
    as_json: JsonOption = False,
) -> None:
    """List stock below its critical level."""
    service, name = AuditService.for_file(file)
    alerts = service.stock_alerts(name, warehouse)
    if as_json:
        _print_json(alerts)
    elif alerts:
        _print_stock_alerts(alerts)
    else:
        _console().print("Kritik seviyenin altında stok yok.")


@app.command(cls=_Command, help="Barkodların GTIN biçimini ve kontrol hanesini doğrular.")
def barcode(
    codes: Annotated[
        list[str], typer.Argument(metavar="KOD", help="Doğrulanacak bir veya daha fazla barkod.")
    ],
    as_json: JsonOption = False,
) -> None:
    """Validate barcodes given on the command line."""
    checks = [check_barcode(code) for code in codes]
    if as_json:
        _print_json(checks)
    else:
        _print_barcode_checks(checks)
    if not all(check.valid for check in checks):
        raise typer.Exit(1)


@app.command(cls=_Command, help="Denetim kurallarını ve önem derecelerini listeler.")
def rules(as_json: JsonOption = False) -> None:
    """Show the rule catalogue."""
    catalogue = list(RULES.values())
    if as_json:
        _print_json(catalogue)
    else:
        _print_rules(catalogue)


def _reaches_threshold(summary: AuditSummary, fail_on: FailOn) -> bool:
    match fail_on:
        case FailOn.ERROR:
            return summary.errors > 0
        case FailOn.WARNING:
            return summary.errors + summary.warnings > 0
        case FailOn.NEVER:
            return False


def _use_utf8_when_redirected() -> None:
    """Replace the ANSI code page Windows uses for pipes and files; a terminal keeps its own."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            encoding = stream.encoding if stream.isatty() else "utf-8"
            stream.reconfigure(encoding=encoding, errors="backslashreplace")


def _discard_stdout() -> None:
    """Drop unwritten output; otherwise Python retries it at exit and reports the error again."""
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def _emit_document(document: str, output: Path | None) -> None:
    text = document.rstrip("\n") + "\n"
    if output is None:
        typer.echo(text, nl=False)
        return
    _write_new_file(output, text)
    _print_status(f"Rapor yazıldı: {output}")


def _write_new_file(path: Path, text: str) -> None:
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except FileExistsError:
        raise OutputError(f"Dosya zaten var, üzerine yazılmadı: {path}") from None
    except FileNotFoundError:
        raise OutputError(f"Hedef klasör yok: {path.parent}") from None
    except PermissionError:
        raise OutputError(f"Yazma izni yok veya hedef bir klasör: {path}") from None


def _print_json(models: Sequence[BaseModel]) -> None:
    items = [model.model_dump(mode="json") for model in models]
    typer.echo(json.dumps(items, ensure_ascii=False, indent=2))


def _console(*, stderr: bool = False) -> Console:
    """Create a console that prints strings literally, so file content cannot act as markup."""
    return Console(stderr=stderr, markup=False, emoji=False, highlight=False)


def _print_status(message: str, *, style: str = "") -> None:
    _console(stderr=True).print(safe_text(message), style=style, soft_wrap=True)


def _table() -> Table:
    return Table(box=box.ASCII, show_edge=False, pad_edge=False, header_style="bold")


def _print_table(console: Console, table: Table, *, total: int, full_output: str) -> None:
    console.print(table)
    if total > table.row_count:
        hidden = total - table.row_count
        console.print(f"{hidden} bulgu daha var. Tamamını görmek için {full_output} kullanın.")


def _record_list(rows: Sequence[int]) -> str:
    listed = ", ".join(str(row) for row in rows[:MAX_LISTED_RECORDS])
    hidden = len(rows) - MAX_LISTED_RECORDS
    return f"{listed} ve {hidden} kayıt daha" if hidden > 0 else listed


def _print_report(report: AuditReport, *, passed: bool) -> None:
    console = _console()
    console.print(_report_header(report, passed=passed))
    if not report.issues:
        return
    console.print()
    console.print(_rule_counts(report.summary))
    console.print()
    _print_table(
        console,
        _issue_table(report.issues[:MAX_TABLE_ROWS]),
        total=len(report.issues),
        full_output="--format json veya --format markdown",
    )


def _report_header(report: AuditReport, *, passed: bool) -> Table:
    summary = report.summary
    verdict = ("BAŞARILI", "bold green") if passed else ("BAŞARISIZ", "bold red")
    counts = f" ({summary.errors} hata, {summary.warnings} uyarı)"
    header = Table.grid(padding=(0, 2))
    header.add_row("Dosya", safe_text(report.source))
    header.add_row("Biçim", report.format.value)
    header.add_row(
        "Kayıt",
        f"{summary.total_rows} ({summary.parsed_rows} okundu, {summary.rejected_rows} reddedildi)",
    )
    header.add_row("Sonuç", Text.assemble(verdict, counts))
    return header


def _rule_counts(summary: AuditSummary) -> Table:
    table = _table()
    table.add_column("Adet", justify="right", no_wrap=True)
    table.add_column("Önem", no_wrap=True)
    table.add_column("Kod", no_wrap=True)
    table.add_column("Kural", overflow="fold")
    for code, count in summary.by_code.items():
        rule = RULES[code]
        table.add_row(str(count), Text(*_SEVERITIES[rule.severity]), code.value, rule.title)
    return table


def _issue_table(issues: Sequence[Issue]) -> Table:
    table = _table()
    table.add_column("Kayıt", justify="right", no_wrap=True)
    table.add_column("Satır", justify="right", no_wrap=True)
    table.add_column("Önem", no_wrap=True)
    table.add_column("Kural", overflow="fold")
    table.add_column("SKU", overflow="fold")
    table.add_column("Mesaj", overflow="fold")
    for issue in issues:
        table.add_row(
            "-" if issue.row is None else str(issue.row),
            "-" if issue.line is None else str(issue.line),
            Text(*_SEVERITIES[issue.severity]),
            RULES[issue.code].title,
            issue.sku or "-",
            issue.message,
        )
    return table


def _print_duplicates(groups: Sequence[DuplicateGroup]) -> None:
    table = _table()
    table.add_column("Tür", no_wrap=True)
    table.add_column("Ortak değer", overflow="fold")
    table.add_column("Kayıtlar", overflow="fold")
    table.add_column("SKU", overflow="fold")
    for group in groups[:MAX_TABLE_ROWS]:
        table.add_row(
            _DUPLICATE_KINDS[group.kind],
            group.key,
            _record_list(group.rows),
            ", ".join(group.skus),
        )
    _print_table(_console(), table, total=len(groups), full_output="--json")


def _print_stock_alerts(alerts: Sequence[StockAlert]) -> None:
    table = _table()
    table.add_column("Durum", no_wrap=True)
    table.add_column("SKU", overflow="fold")
    table.add_column("Ürün", overflow="fold")
    table.add_column("Depo", overflow="fold")
    table.add_column("Miktar", justify="right", overflow="fold")
    table.add_column("Kritik", justify="right", overflow="fold")
    table.add_column("Eksik", justify="right", overflow="fold")
    for alert in alerts[:MAX_TABLE_ROWS]:
        table.add_row(
            Text(*_STOCK_STATUSES[alert.status]),
            alert.sku,
            alert.name,
            alert.warehouse,
            f"{format_quantity(alert.quantity)} {alert.unit}",
            format_quantity(alert.critical_level),
            format_quantity(alert.shortage),
        )
    _print_table(_console(), table, total=len(alerts), full_output="--json")


def _print_barcode_checks(checks: Sequence[BarcodeCheck]) -> None:
    table = _table()
    table.add_column("Barkod", overflow="fold")
    table.add_column("Sonuç", no_wrap=True)
    table.add_column("Tür", no_wrap=True)
    table.add_column("Açıklama", overflow="fold")
    for check in checks:
        verdict = Text("GEÇERLİ", "green") if check.valid else Text("GEÇERSİZ", "bold red")
        table.add_row(check.barcode or "-", verdict, check.gtin_type or "-", check.message)
    _console().print(table)


def _print_rules(catalogue: Sequence[RuleInfo]) -> None:
    table = _table()
    table.add_column("Kod", no_wrap=True)
    table.add_column("Önem", no_wrap=True)
    table.add_column("Kural", overflow="fold")
    table.add_column("Açıklama", overflow="fold")
    for rule in catalogue:
        table.add_row(
            rule.code.value, Text(*_SEVERITIES[rule.severity]), rule.title, rule.description
        )
    _console().print(table)
