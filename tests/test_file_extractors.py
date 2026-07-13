"""
test_file_extractors.py
-----------------------
Checks the file extraction logic for CSV, XLSX, and PDF, plus error handling.
No real files or AWS are used; bytes are built in-memory.
"""

import io

import pytest

from src import file_extractors


def test_detect_file_type():
    # The extractor should recognise each supported extension.
    assert file_extractors.detect_file_type("a.csv") == "csv"
    assert file_extractors.detect_file_type("a.XLSX") == "xlsx"
    assert file_extractors.detect_file_type("a.pdf") == "pdf"
    assert file_extractors.detect_file_type("a.txt") == "unknown"


def test_guess_source_system_from_key():
    # The source system is guessed from the S3 key/path.
    assert file_extractors.guess_source_system("raw/bny/report.csv") == "BNY"
    assert file_extractors.guess_source_system("raw/unknownvendor/x.csv") == "unknown"


def test_csv_extraction_works():
    # CSV: the first data row becomes key/value pairs.
    csv_bytes = b"deal_name,currency,report_date\nExample Deal,USD,2026-07-09\n"
    result = file_extractors.extract_file("example.csv", "raw/bny/example.csv", csv_bytes)

    assert result["file_type"] == "csv"
    assert result["source_system"] == "BNY"
    assert result["extracted_values"]["deal_name"] == "Example Deal"
    assert result["extracted_values"]["currency"] == "USD"


def test_xlsx_extraction_works():
    # XLSX: build a real workbook in memory, then extract its first row.
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["deal_name", "currency"])       # header row
    ws.append(["Example Deal", "USD"])         # first data row
    buffer = io.BytesIO()
    wb.save(buffer)

    result = file_extractors.extract_file("example.xlsx", "raw/bny/example.xlsx", buffer.getvalue())

    assert result["file_type"] == "xlsx"
    assert result["extracted_values"]["deal_name"] == "Example Deal"
    assert result["extracted_values"]["currency"] == "USD"


class _FakePdfPage:
    """A fake pdfplumber page with configurable text and tables."""

    def __init__(self, text="", tables=None):
        self._text = text
        self._tables = tables or []

    def extract_text(self):
        return self._text

    def extract_tables(self):
        return self._tables


class _FakePdf:
    """A fake pdfplumber document (context manager) with ordered pages."""

    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_pdf(monkeypatch, pages):
    monkeypatch.setattr("pdfplumber.open", lambda _stream: _FakePdf(pages))


def test_pdf_extraction_simple_text(monkeypatch):
    # PDF with only text: "Label: value" lines still become key/value pairs.
    _patch_pdf(monkeypatch, [_FakePdfPage(text="Deal Name: Example Deal\nCurrency: USD")])

    result = file_extractors.extract_file("report.pdf", "raw/bny/report.pdf", b"%PDF-fake")

    assert result["file_type"] == "pdf"
    assert result["extracted_values"]["Deal Name"] == "Example Deal"
    assert result["extracted_values"]["Currency"] == "USD"


def test_pdf_extraction_tables_are_preserved(monkeypatch):
    # PDF with only a table: each row -> "Header: value | ..." (not a flat blob).
    table = [
        ["Loan", "Balance", "Status"],
        ["L001", "1000", "Active"],
        ["L002", "2500", "Closed"],
    ]
    _patch_pdf(monkeypatch, [_FakePdfPage(tables=[table])])

    values = file_extractors.extract_file("t.pdf", "raw/bny/t.pdf", b"%PDF-fake")["extracted_values"]
    lines = list(values.values())

    assert "Loan: L001 | Balance: 1000 | Status: Active" in lines
    assert "Loan: L002 | Balance: 2500 | Status: Closed" in lines


def test_pdf_extraction_text_and_tables_combined(monkeypatch):
    # A page with BOTH text and a table -> both kinds of output are present.
    table = [["Loan", "Balance"], ["L001", "1000"]]
    _patch_pdf(monkeypatch, [_FakePdfPage(text="Deal Name: Example Deal", tables=[table])])

    values = file_extractors.extract_file("m.pdf", "raw/bny/m.pdf", b"%PDF-fake")["extracted_values"]

    assert values["Deal Name"] == "Example Deal"
    assert "Loan: L001 | Balance: 1000" in values.values()


def test_pdf_extraction_skips_empty_rows(monkeypatch):
    # Fully-empty table rows (and empty cells) are skipped safely.
    table = [
        ["Loan", "Balance"],
        [None, None],            # empty row -> skipped
        ["L001", ""],            # empty cell -> only non-empty part kept
    ]
    _patch_pdf(monkeypatch, [_FakePdfPage(tables=[table])])

    lines = list(file_extractors.extract_file("e.pdf", "raw/bny/e.pdf", b"%PDF-fake")["extracted_values"].values())
    assert lines == ["Loan: L001"]


def test_pdf_extraction_no_text_or_tables_fails_gracefully(monkeypatch):
    # A PDF yielding nothing (e.g. scanned image) -> ValueError so it is rejected.
    _patch_pdf(monkeypatch, [_FakePdfPage(text="", tables=[])])

    with pytest.raises(ValueError):
        file_extractors.extract_file("scan.pdf", "raw/bny/scan.pdf", b"%PDF-fake")


def test_pdf_malformed_does_not_crash(monkeypatch):
    # If pdfplumber itself blows up, extraction must not crash the pipeline; the
    # file is rejected cleanly with a ValueError (empty result).
    def boom(_stream):
        raise RuntimeError("corrupt PDF")

    monkeypatch.setattr("pdfplumber.open", boom)

    with pytest.raises(ValueError):
        file_extractors.extract_file("bad.pdf", "raw/bny/bad.pdf", b"%PDF-fake")


def test_unsupported_file_type_raises():
    # A file type we do not support should raise ValueError, not silently pass.
    with pytest.raises(ValueError):
        file_extractors.extract_file("data.txt", "raw/data.txt", b"hello")


def test_empty_csv_raises():
    # A CSV with only a header (no data row) yields nothing -> ValueError.
    with pytest.raises(ValueError):
        file_extractors.extract_file("empty.csv", "raw/empty.csv", b"deal_name,currency\n")


def test_truly_empty_csv_raises():
    # A CSV with no header and no rows at all -> ValueError.
    with pytest.raises(ValueError):
        file_extractors.extract_file("blank.csv", "raw/blank.csv", b"")


def test_csv_extraction_returns_all_rows():
    # CSV: EVERY data row must be returned, not just the first.
    csv_bytes = (
        b"deal_name,currency\n"
        b"Deal A,USD\n"
        b"Deal B,EUR\n"
        b"Deal C,GBP\n"
    )
    result = file_extractors.extract_file("multi.csv", "raw/bny/multi.csv", csv_bytes)

    assert len(result["rows"]) == 3
    assert [r["deal_name"] for r in result["rows"]] == ["Deal A", "Deal B", "Deal C"]
    # extracted_values stays as the first row for backward compatibility.
    assert result["extracted_values"]["deal_name"] == "Deal A"


def test_xlsx_extraction_returns_all_rows():
    # XLSX: EVERY data row must be returned, not just the first.
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["deal_name", "currency"])   # header
    ws.append(["Deal A", "USD"])
    ws.append(["Deal B", "EUR"])
    ws.append(["Deal C", "GBP"])
    buffer = io.BytesIO()
    wb.save(buffer)

    result = file_extractors.extract_file("multi.xlsx", "raw/bny/multi.xlsx", buffer.getvalue())

    assert len(result["rows"]) == 3
    assert [r["deal_name"] for r in result["rows"]] == ["Deal A", "Deal B", "Deal C"]
    assert result["extracted_values"]["currency"] == "USD"


def test_header_only_xlsx_raises():
    # An XLSX with only a header row (no data) -> ValueError.
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["deal_name", "currency"])   # header only
    buffer = io.BytesIO()
    wb.save(buffer)

    with pytest.raises(ValueError):
        file_extractors.extract_file("headeronly.xlsx", "raw/bny/headeronly.xlsx", buffer.getvalue())
