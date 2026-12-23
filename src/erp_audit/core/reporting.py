"""JSON, Markdown and CSV rendering of an audit report."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Iterator
from decimal import Decimal

from erp_audit.core.models import RULES, AuditReport, Issue, Severity, safe_text

_SEVERITY_LABELS = {Severity.ERROR: "Hata", Severity.WARNING: "Uyarı"}
_MARKDOWN_ESCAPES = str.maketrans(
    {"&": "&amp;", "<": "&lt;", ">": "&gt;"} | {char: f"\\{char}" for char in "\\`*_[]|~"}
)
# GitHub turns bare "https://" and "www." text into links.
_AUTOLINK = re.compile(r"(?=://)|(?<=www)(?=\.)", re.IGNORECASE)


def format_quantity(value: Decimal) -> str:
    """Format without an exponent or trailing zeros."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def to_json(report: AuditReport) -> str:
    return report.model_dump_json(indent=2)


def to_markdown(report: AuditReport, *, max_issues: int | None = None) -> str:
    """Render the report; `max_issues` limits only the issue table, not the counts."""
    sections = (_header(report), _rule_counts(report), _issue_table(report, max_issues))
    return "\n\n".join("\n".join(section) for section in sections if section) + "\n"


def to_csv(report: AuditReport) -> str:
    """List the findings for a spreadsheet, with the separator Turkish Excel expects."""
    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    writer.writerow(("Kayıt", "Satır", "Önem", "Kural", "SKU", "Açıklama"))
    for issue in report.issues:
        writer.writerow(
            (
                "" if issue.row is None else issue.row,
                "" if issue.line is None else issue.line,
                _SEVERITY_LABELS[issue.severity],
                RULES[issue.code].title,
                _plain_cell(issue.sku or ""),
                _plain_cell(issue.message),
            )
        )
    return stream.getvalue()


def _plain_cell(text: str) -> str:
    """Stop a spreadsheet from running text of an audited file as a formula."""
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


def _header(report: AuditReport) -> list[str]:
    summary = report.summary
    result = "Geçti, hata yok" if summary.passed else f"Kaldı, {summary.errors} hata var"
    return [
        "# Veri denetim raporu",
        "",
        f"- **Kaynak:** {_escape(report.source)} ({report.format.value})",
        f"- **Sonuç:** {result}",
        "",
        "## Özet",
        "",
        *_table(
            ("Ölçüt", "Adet"),
            (
                ("Toplam kayıt", str(summary.total_rows)),
                ("Okunan kayıt", str(summary.parsed_rows)),
                ("Reddedilen kayıt", str(summary.rejected_rows)),
                ("Hata", str(summary.errors)),
                ("Uyarı", str(summary.warnings)),
            ),
        ),
    ]


def _rule_counts(report: AuditReport) -> list[str]:
    if not report.summary.by_code:
        return []
    return [
        "## Kurallara göre bulgular",
        "",
        *_table(
            ("Kural", "Kod", "Önem", "Adet"),
            (
                (
                    RULES[code].title,
                    f"`{code.value}`",
                    _SEVERITY_LABELS[RULES[code].severity],
                    str(count),
                )
                for code, count in report.summary.by_code.items()
            ),
        ),
    ]


def _issue_table(report: AuditReport, max_issues: int | None) -> list[str]:
    total = len(report.issues)
    if not total:
        return ["## Bulgular", "", "Bulgu yok."]
    shown = report.issues[:max_issues]
    note = [f"Toplam {total} bulgunun ilk {len(shown)} tanesi gösteriliyor.", ""]
    return [
        "## Bulgular",
        "",
        *(note if len(shown) < total else []),
        *_table(
            ("Kayıt", "Önem", "Kod", "SKU", "Alan", "Değer", "Açıklama", "İlgili kayıtlar"),
            map(_issue_cells, shown),
        ),
    ]


def _issue_cells(issue: Issue) -> tuple[str, ...]:
    return (
        "" if issue.row is None else str(issue.row),
        _SEVERITY_LABELS[issue.severity],
        f"`{issue.code.value}`",
        _escape(issue.sku or ""),
        _escape(issue.field or ""),
        _escape(issue.value or ""),
        _escape(issue.message),
        ", ".join(map(str, issue.related_rows)),
    )


def _table(header: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> Iterator[str]:
    yield f"| {' | '.join(header)} |"
    yield f"|{' --- |' * len(header)}"
    for cells in rows:
        yield f"| {' | '.join(cells)} |"


def _escape(text: str) -> str:
    """Neutralise Markdown, HTML and links in text that may come from an audited file."""
    return _AUTOLINK.sub(r"\\", safe_text(text).translate(_MARKDOWN_ESCAPES))
