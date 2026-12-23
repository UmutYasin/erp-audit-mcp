"""The security model of ARCHITECTURE.md, section 4. File names and file content are hostile."""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys

import pytest

from erp_audit.core.errors import (
    DataFormatError,
    ErpAuditError,
    FileTooLargeError,
    SandboxError,
    UnsupportedFormatError,
)
from erp_audit.core.loaders import load_dataset
from erp_audit.core.reporting import to_markdown
from erp_audit.core.sandbox import DATA_DIR_ENV, DataSandbox, default_data_dir, sample_data_dir
from erp_audit.core.service import AuditService

SECRET = "TOP-SECRET-7731"
ABSOLUTE_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\\w|(?<![\w.:/~])/\w")


@pytest.fixture
def root(tmp_path, write_csv, make_row):
    """A data root with one valid file, next to a file that must stay unreachable."""
    folder = tmp_path / "data"
    (folder / "sub").mkdir(parents=True)
    write_csv([make_row()], path=folder / "stock.csv")
    write_csv([make_row(name=SECRET)], path=tmp_path / "secret.csv")
    return folder


# --- Paths ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "../secret.csv",
        "..\\secret.csv",
        "sub/../../secret.csv",
        "sub/../stock.csv",
        "./../secret.csv",
        "..",
        "",
        ".",
        "sub",
        "/stock.csv",
        "\\stock.csv",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "C:/stock.csv",
        "C:stock.csv",
        "\\\\server\\share\\stock.csv",
        "//server/share/stock.csv",
        "\\\\?\\C:\\stock.csv",
        "\\\\.\\pipe\\stock.csv",
        "file:///stock.csv",
        "~/stock.csv",
        "stock.csv\0",
        "stock.csv\0.csv",
        "stock.csv:hidden.csv",
        "stock.csv::$DATA",
        "missing.csv",
    ],
)
def test_path_attacks_are_rejected(root, path):
    with pytest.raises(SandboxError) as error:
        DataSandbox(root).resolve(path)
    assert not ABSOLUTE_PATH.search(str(error.value))


@pytest.mark.parametrize(
    "name", ["CON", "con.csv", "NUL.csv", "aux.xml", "PRN.db", "COM1.csv", "sub/LPT9.csv"]
)
def test_windows_device_names_are_rejected(root, name):
    # Only POSIX can hold such a file, which proves the name is refused and not just missing.
    if os.name == "posix":
        (root / name).write_text("sku\n", encoding="utf-8")
    with pytest.raises(SandboxError):
        DataSandbox(root).resolve(name)


@pytest.mark.parametrize("path", ["stock.csv", "sub/nested.csv"])
def test_relative_paths_inside_the_root_are_allowed(root, path):
    (root / "sub" / "nested.csv").write_bytes((root / "stock.csv").read_bytes())
    assert DataSandbox(root).resolve(path) == (root / path).resolve()


def link(target, path):
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        if not (sys.platform == "win32" and target.is_dir()):
            pytest.skip("this system does not allow creating symbolic links")
        import _winapi

        # A junction needs no privilege and escapes a root in the same way.
        _winapi.CreateJunction(str(target), str(path))


def test_file_symlink_cannot_leave_the_root(root, tmp_path):
    link(tmp_path / "secret.csv", root / "link.csv")
    sandbox = DataSandbox(root)
    with pytest.raises(SandboxError):
        sandbox.resolve("link.csv")
    assert [file.name for file in sandbox.list_files()] == ["stock.csv"]


def test_directory_link_cannot_leave_the_root(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "secret.csv").rename(outside / "secret.csv")
    link(outside, root / "linked")
    sandbox = DataSandbox(root)
    with pytest.raises(SandboxError):
        sandbox.resolve("linked/secret.csv")
    assert [file.name for file in sandbox.list_files()] == ["stock.csv"]


def test_link_loop_is_listed_once(root):
    link(root, root / "sub" / "loop")
    assert [file.name for file in DataSandbox(root).list_files()] == ["stock.csv"]


@pytest.mark.parametrize("name", ["notes.txt", "schema.xsd", "run.exe", "stock", "stock.csv.bak"])
def test_extension_allow_list(root, name):
    (root / name).write_text("sku\n", encoding="utf-8")
    sandbox = DataSandbox(root)
    with pytest.raises(UnsupportedFormatError):
        sandbox.resolve(name)
    assert name not in [file.name for file in sandbox.list_files()]


def test_list_files_uses_sorted_relative_names(root):
    for name in ("sub/b.xml", "a.db", "z.sqlite3"):
        (root / name).write_bytes(b"1234")
    files = DataSandbox(root).list_files()
    assert [file.name for file in files] == ["a.db", "stock.csv", "sub/b.xml", "z.sqlite3"]
    assert [file.format.value for file in files] == ["sqlite", "csv", "xml", "sqlite"]
    assert files[0].size_bytes == 4


def test_missing_root(tmp_path):
    with pytest.raises(SandboxError) as error:
        DataSandbox(tmp_path / "missing")
    assert not ABSOLUTE_PATH.search(str(error.value))


def test_data_dir_from_the_environment(monkeypatch, root, data_dir):
    monkeypatch.setenv(DATA_DIR_ENV, str(root))
    assert default_data_dir().resolve() == root.resolve()
    monkeypatch.delenv(DATA_DIR_ENV)
    assert default_data_dir() == sample_data_dir()
    assert (sample_data_dir() / "sample_inventory.csv").is_file()


# --- Limits -----------------------------------------------------------------------------------


def test_size_limit(root):
    (root / "exact.csv").write_bytes(b"x" * 100)
    (root / "large.csv").write_bytes(b"x" * 101)
    sandbox = DataSandbox(root, max_file_bytes=100)
    assert sandbox.resolve("exact.csv").name == "exact.csv"
    with pytest.raises(FileTooLargeError):
        sandbox.resolve("large.csv")


@pytest.mark.parametrize("kind", ["csv", "xml", "db"])
def test_row_limit(writers, make_row, kind):
    path = writers[kind]([make_row(1), make_row(2), make_row(3)])
    assert load_dataset(path, max_rows=3).total_rows == 3
    with pytest.raises(DataFormatError):
        load_dataset(path, max_rows=2)


# --- XML --------------------------------------------------------------------------------------


def test_external_entity_cannot_read_a_local_file(tmp_path, write_xml, make_row):
    secret = tmp_path / "secret.txt"
    secret.write_text(SECRET, encoding="utf-8")
    path = write_xml(
        [make_row(name="PLACEHOLDER")],
        prolog=f'<!DOCTYPE x [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>',
    )
    path.write_text(path.read_text(encoding="utf-8").replace("PLACEHOLDER", "&xxe;"), "utf-8")
    with pytest.raises(DataFormatError) as error:
        load_dataset(path)
    assert SECRET not in str(error.value)


def test_billion_laughs(write_xml, make_row):
    entities = '<!ENTITY a0 "ha">' + "".join(
        f'<!ENTITY a{level} "{f"&a{level - 1};" * 10}">' for level in range(1, 10)
    )
    path = write_xml([make_row(name="PLACEHOLDER")], prolog=f"<!DOCTYPE x [{entities}]>")
    path.write_text(path.read_text(encoding="utf-8").replace("PLACEHOLDER", "&a9;"), "utf-8")
    with pytest.raises(DataFormatError):
        load_dataset(path)


@pytest.mark.parametrize("encoding", ["UTF-8", "UTF-16", "windows-1254"])
def test_doctype_is_rejected_in_any_encoding(write_xml, make_row, encoding):
    with pytest.raises(DataFormatError):
        load_dataset(write_xml([make_row()], prolog="<!DOCTYPE x>", encoding=encoding))


def test_the_word_doctype_in_text_is_not_a_doctype(write_xml, make_row, audit):
    assert audit(write_xml([make_row(name="DOCTYPE etiketi")])).issues == ()


# --- SQLite -----------------------------------------------------------------------------------


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_database_and_folder_stay_untouched(tmp_path, write_db, make_row, audit, journal_mode):
    folder = tmp_path / "db"
    folder.mkdir()
    path = write_db([make_row()], path=folder / "stock.db")
    connection = sqlite3.connect(path)
    connection.execute(f"PRAGMA journal_mode={journal_mode}")
    connection.close()

    before = (path.read_bytes(), path.stat().st_mtime_ns, sorted(folder.iterdir()))
    assert audit(path).summary.parsed_rows == 1
    assert (path.read_bytes(), path.stat().st_mtime_ns, sorted(folder.iterdir())) == before


def test_pending_wal_is_rejected(write_db, make_row, audit):
    path = write_db([make_row()])
    writer = sqlite3.connect(path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE inventory SET quantity = -1")
        writer.commit()
        assert path.with_name("stock.db-wal").stat().st_size > 0
        with pytest.raises(DataFormatError):
            audit(path)
    finally:
        writer.close()


def test_empty_wal_is_harmless(write_db, make_row, audit):
    path = write_db([make_row()])
    path.with_name("stock.db-wal").touch()
    assert audit(path).summary.parsed_rows == 1


def test_unfinished_transaction_is_rejected(write_db, make_row, audit):
    path = write_db([make_row(number) for number in range(1, 2001)])
    committed = path.read_bytes()
    writer = sqlite3.connect(path)
    try:
        # A tiny cache makes SQLite write uncommitted pages into the database file.
        writer.execute("PRAGMA cache_size=2")
        writer.execute("UPDATE inventory SET quantity = -1")
        assert path.read_bytes() != committed
        with pytest.raises(DataFormatError):
            audit(path)
    finally:
        writer.close()


def test_finished_persistent_journal_is_harmless(write_db, make_row, audit):
    path = write_db([make_row()])
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=PERSIST")
    writer.execute("UPDATE inventory SET quantity = 7")
    writer.commit()
    writer.close()
    assert path.with_name("stock.db-journal").stat().st_size > 0
    assert audit(path).summary.passed


# --- Error messages ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("missing.csv", None),
        ("notes.txt", b"x"),
        ("empty.csv", b""),
        ("columns.csv", b"a,b\n1,2\n"),
        ("broken.xml", b"<a><b></a>"),
        ("doctype.xml", b"<!DOCTYPE x><x/>"),
        ("broken.db", b"not a database" * 100),
    ],
)
def test_errors_never_show_an_absolute_path(tmp_path, name, content):
    if content is not None:
        (tmp_path / name).write_bytes(content)
    with pytest.raises(ErpAuditError) as error:
        AuditService.for_data_dir(tmp_path).audit(name)
    message = str(error.value)
    assert message
    assert not ABSOLUTE_PATH.search(message)
    assert tmp_path.name not in message


# --- Report injection -------------------------------------------------------------------------


def test_markdown_injection(write_csv, make_row, audit):
    hostile = [
        "x|y|z",
        "[tıkla](http://evil.example)",
        "![x](http://evil.example/p.png)",
        "<script>alert(1)</script>",
        "`kod`",
        "\\|kaçış",
    ]
    rows = [make_row(number, sku=sku, barcode=sku) for number, sku in enumerate(hostile, start=1)]
    report = audit(write_csv(rows))
    assert len(report.issues) == len(hostile)
    markdown = to_markdown(report)

    assert not re.search(r"(?<!\\)<script", markdown)
    assert not re.search(r"(?<!\\)\[[^\]\n]*(?<!\\)\]\(", markdown)
    for table in re.findall(r"(?:^\|.*\n?)+", markdown, flags=re.MULTILINE):
        # An escaped pipe has an odd number of backslashes in front of it.
        cells = {
            len(re.findall(r"(?<!\\)(?:\\\\)*\|", line)) for line in table.strip().splitlines()
        }
        assert len(cells) == 1, table


def test_file_name_cannot_inject_markdown(write_csv, make_row, audit, tmp_path):
    path = write_csv([make_row()], path=tmp_path / "[tikla](evil.example).csv")
    assert not re.search(r"(?<!\\)\[tikla(?<!\\)\]\(", to_markdown(audit(path)))


def test_invisible_characters_never_reach_a_report(write_csv, make_row, audit):
    report = audit(write_csv([make_row(sku="A\u202eB\u200bC\x1b[31m")]))
    markdown = to_markdown(report)
    assert report.summary.rejected_rows == 1
    assert not {"\u202e", "\u200b", "\x1b"} & set(markdown + report.model_dump_json())


# --- Layering ---------------------------------------------------------------------------------


def test_core_does_not_import_the_adapters():
    code = (
        "import sys, erp_audit.core.service;"
        "print(sorted({'mcp', 'typer', 'rich'} & set(sys.modules)))"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert (result.returncode, result.stdout.strip()) == (0, "[]"), result.stderr
