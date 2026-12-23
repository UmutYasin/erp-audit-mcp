"""Use cases shared by the CLI, the web page and the MCP server."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from erp_audit.core.errors import InvalidArgumentError
from erp_audit.core.inventory import (
    duplicate_issues,
    find_duplicates,
    find_stock_alerts,
    stock_issues,
)
from erp_audit.core.loaders import load_dataset
from erp_audit.core.models import (
    AuditReport,
    AuditSummary,
    DuplicateGroup,
    InventoryRecord,
    Issue,
    IssueCode,
    ItemLookup,
    LoadedDataset,
    Severity,
    SourceFile,
    StockAlert,
    safe_text,
)
from erp_audit.core.sandbox import DataSandbox, default_data_dir
from erp_audit.core.validators import validate_records

_MAX_LISTED_WAREHOUSES = 20
_CODE_ORDER = {code: position for position, code in enumerate(IssueCode)}
# Casefolding keeps "ı" apart from "I", yet Turkish users type "CIVATA" as "cıvata" or "civata".
_TURKISH_I = str.maketrans("İı", "ii")


class AuditService:
    """Read-only operations on the files of one sandbox."""

    def __init__(self, sandbox: DataSandbox) -> None:
        self._sandbox = sandbox

    @classmethod
    def for_data_dir(cls, data_dir: Path | None = None) -> AuditService:
        return cls(DataSandbox(default_data_dir() if data_dir is None else data_dir))

    @classmethod
    def for_file(cls, path: Path) -> tuple[AuditService, str]:
        """Use the file's own directory as the root; returns the service and the file name."""
        return cls(DataSandbox(path.parent)), path.name

    def list_files(self) -> list[SourceFile]:
        return self._sandbox.list_files()

    def audit(self, file: str) -> AuditReport:
        return self.inspect(file)[0]

    def inspect(self, file: str) -> tuple[AuditReport, tuple[InventoryRecord, ...]]:
        """Audit a file and also return the records it was based on."""
        dataset = self._load(file)
        issues = _all_issues(dataset)
        report = AuditReport(
            source=dataset.source,
            format=dataset.format,
            summary=_summarize(dataset, issues),
            issues=tuple(issues),
        )
        return report, dataset.records

    def duplicates(self, file: str) -> list[DuplicateGroup]:
        return find_duplicates(self._load(file).records)

    def stock_alerts(self, file: str, warehouse: str | None = None) -> list[StockAlert]:
        records = self._load(file).records
        if warehouse is None:
            return find_stock_alerts(records)
        known = {record.warehouse for record in records}
        if warehouse not in known:
            raise _unknown_warehouse(warehouse, sorted(known))
        return find_stock_alerts([record for record in records if record.warehouse == warehouse])

    def lookup(self, file: str, query: str) -> ItemLookup:
        """Find records by SKU or barcode, plus rejected rows whose SKU matches."""
        wanted = _fold(query)
        if not wanted:
            raise InvalidArgumentError("Aranacak SKU veya barkod boş olamaz.")
        dataset = self._load(file)
        records = tuple(
            record
            for record in dataset.records
            if wanted in (_fold(record.sku), _fold(record.barcode or ""))
        )
        rows = {record.row for record in records}
        return ItemLookup(
            query=query,
            records=records,
            issues=tuple(
                issue
                for issue in _all_issues(dataset)
                if issue.row in rows or _fold(issue.sku or "") == wanted
            ),
        )

    def _load(self, file: str) -> LoadedDataset:
        return load_dataset(self._sandbox.resolve(file))


def _all_issues(dataset: LoadedDataset) -> list[Issue]:
    issues = [
        *dataset.issues,
        *validate_records(dataset.records),
        *duplicate_issues(dataset.records),
        *stock_issues(dataset.records),
    ]
    return sorted(issues, key=lambda issue: (issue.row or 0, _CODE_ORDER[issue.code]))


def _summarize(dataset: LoadedDataset, issues: list[Issue]) -> AuditSummary:
    counts = Counter(issue.code for issue in issues)
    errors = sum(issue.severity is Severity.ERROR for issue in issues)
    parsed = len(dataset.records)
    return AuditSummary(
        total_rows=dataset.total_rows,
        parsed_rows=parsed,
        rejected_rows=dataset.total_rows - parsed,
        errors=errors,
        warnings=len(issues) - errors,
        by_code={code: counts[code] for code in IssueCode if counts[code]},
        passed=errors == 0,
    )


def _unknown_warehouse(warehouse: str, known: list[str]) -> InvalidArgumentError:
    listed = ", ".join(known[:_MAX_LISTED_WAREHOUSES]) or "yok"
    hidden = len(known) - _MAX_LISTED_WAREHOUSES
    more = f" ve {hidden} depo daha" if hidden > 0 else ""
    return InvalidArgumentError(
        f"'{safe_text(warehouse, max_length=80)}' adlı depo dosyada yok. "
        f"Dosyadaki depolar: {listed}{more}. Büyük/küçük harf aynı olmalı."
    )


def _fold(text: str) -> str:
    return text.strip().translate(_TURKISH_I).casefold()
