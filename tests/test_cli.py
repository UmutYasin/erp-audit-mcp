"""CLI behaviour and exit codes: 0 clean, 1 findings, 2 usage or input error."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sysconfig

import pytest
from typer.testing import CliRunner

from erp_audit.cli.main import app
from erp_audit.core.models import RULES, AuditReport


@pytest.fixture
def run():
    def invoke(*arguments):
        return CliRunner().invoke(app, [str(argument) for argument in arguments])

    return invoke


@pytest.fixture
def sample(data_dir):
    return data_dir / "sample_migration.xml"


@pytest.fixture
def warnings_only(write_csv, make_row):
    return write_csv([make_row(barcode="DAHILI-1")])


# --- Exit codes -------------------------------------------------------------------------------


def test_clean_file(run, write_csv, make_row):
    assert run("audit", write_csv([make_row()]), "--fail-on", "warning").exit_code == 0


@pytest.mark.parametrize(("fail_on", "code"), [("error", 1), ("warning", 1), ("never", 0)])
def test_fail_on_with_errors(run, sample, fail_on, code):
    assert run("audit", sample, "--fail-on", fail_on).exit_code == code


@pytest.mark.parametrize(("fail_on", "code"), [("error", 0), ("warning", 1), ("never", 0)])
def test_fail_on_with_warnings(run, warnings_only, fail_on, code):
    assert run("audit", warnings_only, "--fail-on", fail_on).exit_code == code


@pytest.mark.parametrize("output_format", ["table", "json", "markdown"])
def test_format_does_not_change_the_exit_code(run, sample, output_format):
    assert run("audit", sample, "--format", output_format).exit_code == 1


@pytest.mark.parametrize("command", ["duplicates", "stock"])
def test_information_commands_return_zero(run, sample, command):
    assert run(command, sample).exit_code == 0
    assert json.loads(run(command, sample, "--json").stdout)


@pytest.mark.parametrize("command", ["audit", "duplicates", "stock"])
@pytest.mark.parametrize(
    ("name", "content"),
    [("missing.csv", None), ("notes.txt", b"x"), ("broken.xml", b"<a>"), ("bad.csv", b"a,b\n1,2")],
)
def test_input_errors(run, tmp_path, command, name, content):
    if content is not None:
        (tmp_path / name).write_bytes(content)
    result = run(command, tmp_path / name)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [["audit"], ["nope"], ["barcode"], ["audit", "x.csv", "--format", "pdf"]],
)
def test_usage_errors(run, arguments):
    assert run(*arguments).exit_code == 2


@pytest.mark.parametrize(
    ("barcodes", "code"),
    [
        (["4006381333931"], 0),
        (["4006381333931", "96385074"], 0),
        (["4006381333931", "4006381333932"], 1),
        (["DAHILI-1"], 1),
    ],
)
def test_barcode(run, barcodes, code):
    result = run("barcode", *barcodes, "--json")
    assert result.exit_code == code
    assert [check["barcode"] for check in json.loads(result.stdout)] == barcodes
    assert run("barcode", *barcodes).exit_code == code


# --- Output -----------------------------------------------------------------------------------


def test_json_output_is_the_report(run, sample):
    report = AuditReport.model_validate_json(run("audit", sample, "--format", "json").stdout)
    assert (report.source, report.summary.errors) == ("sample_migration.xml", 9)


def test_rules(run):
    result = run("rules", "--json")
    assert result.exit_code == 0
    assert [rule["code"] for rule in json.loads(result.stdout)] == [code.value for code in RULES]
    table = run("rules")
    assert table.exit_code == 0
    assert all(code.value in table.stdout for code in RULES)


def test_stock_warehouse_filter(run, write_csv, make_row):
    stock = {"quantity": "1", "critical_level": "5"}
    path = write_csv([make_row(1, **stock), make_row(2, warehouse="SUBE", **stock)])
    alerts = json.loads(run("stock", path, "--warehouse", "SUBE", "--json").stdout)
    assert [alert["sku"] for alert in alerts] == ["SKU-2"]


def test_table_shows_rich_markup_literally(run, write_csv, make_row):
    rows = [make_row(1, sku="[red]A[/red]", barcode="X"), make_row(2, sku="[/bold]", barcode="Y")]
    path = write_csv(rows)
    result = run("audit", path)
    assert result.exit_code == 0
    assert "[red]A[/red]" in result.stdout
    assert "[/bold]" in result.stdout


def test_error_shows_a_hostile_file_name_literally(run):
    result = run("audit", "[red]x[bold].csv")
    assert result.exit_code == 2
    assert "[red]x[bold].csv" in result.stderr


@pytest.mark.parametrize("output_format", ["table", "json", "markdown"])
def test_terminal_control_sequences_are_removed(run, write_csv, make_row, output_format):
    path = write_csv([make_row(sku="\x1b]0;baslik\x07SKU", quantity="\x1b[2J1")])
    result = run("audit", path, "--format", output_format)
    assert result.exit_code == 1
    assert not {"\x1b", "\x07"} & set(result.stdout)


@pytest.mark.parametrize(("output_format", "start"), [("json", "{"), ("markdown", "#")])
def test_output_file(run, sample, tmp_path, output_format, start):
    target = tmp_path / "rapor.out"
    result = run("audit", sample, "--format", output_format, "--output", target)
    assert result.exit_code == 1
    assert target.read_text(encoding="utf-8").startswith(start)


def test_output_never_overwrites(run, warnings_only, tmp_path):
    before = warnings_only.read_bytes()
    result = run("audit", warnings_only, "--format", "json", "--output", warnings_only)
    assert result.exit_code == 2
    assert warnings_only.read_bytes() == before
    missing = run(
        "audit", warnings_only, "--format", "json", "--output", tmp_path / "missing" / "a.json"
    )
    assert missing.exit_code == 2


# --- Real process -----------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [[], ["--format", "json"], ["--format", "markdown"]])
def test_redirected_output_is_utf8(write_csv, make_row, extra):
    """Without help from the environment: Windows would pick the ANSI code page for a pipe."""
    command = shutil.which("erp-audit", path=sysconfig.get_path("scripts"))
    assert command, "the erp-audit entry point is not installed"
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONIOENCODING", "PYTHONUTF8"}
    }
    path = write_csv([make_row(sku="ŞİŞE-ığ", barcode="")])
    result = subprocess.run(
        [command, "audit", str(path), *extra], capture_output=True, env=environment, timeout=60
    )
    assert result.returncode == 1, result.stderr
    assert "ŞİŞE-ığ" in result.stdout.decode("utf-8", errors="strict")
