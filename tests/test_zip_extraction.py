"""
test_zip_extraction.py
----------------------
Focused tests for safe, in-memory ZIP expansion in file_extractors.iter_zip_entries
plus detect_file_type/is_supported_extract for ZIPs. No disk writes, no AWS.
"""

import io
import zipfile

import pytest

from src import file_extractors


def _zip_bytes(files: dict, compression=zipfile.ZIP_STORED) -> bytes:
    """Build an in-memory ZIP from {name: str/bytes}."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def _xlsx_bytes(headers, rows):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---- detection ------------------------------------------------------------

def test_zip_detected_and_supported_flags():
    assert file_extractors.detect_file_type("x.ZIP") == "zip"
    assert file_extractors.is_supported_extract("a.csv") is True
    assert file_extractors.is_supported_extract("a.xlsx") is True
    assert file_extractors.is_supported_extract("a.xls") is True
    assert file_extractors.is_supported_extract("a.pdf") is True
    assert file_extractors.is_supported_extract("a.zip") is False   # no nested ZIPs
    assert file_extractors.is_supported_extract("a.txt") is False


# ---- happy paths ----------------------------------------------------------

def test_zip_with_multiple_csv_files():
    data = _zip_bytes({
        "SDF A.csv": "deal_name,currency\nA1,USD\n",
        "SDF B.csv": "deal_name,currency\nB1,EUR\n",
    })
    names = [n for n, _ in file_extractors.iter_zip_entries(data)]
    assert names == ["SDF A.csv", "SDF B.csv"]   # archive order (sequential)


def test_zip_with_csv_and_xlsx():
    data = _zip_bytes({
        "one.csv": "deal_name\nX\n",
        "two.xlsx": _xlsx_bytes(["deal_name"], [["Y"]]),
    })
    entries = list(file_extractors.iter_zip_entries(data))
    names = sorted(n for n, _ in entries)
    assert names == ["one.csv", "two.xlsx"]


def test_zip_ignores_folders_and_os_metadata():
    data = _zip_bytes({
        "data/": "",                       # directory entry
        "__MACOSX/foo.csv": "junk",        # mac resource fork
        ".DS_Store": "junk",               # OS metadata
        "._hidden.csv": "junk",            # AppleDouble
        "real.csv": "deal_name\nX\n",
    })
    names = [n for n, _ in file_extractors.iter_zip_entries(data)]
    assert names == ["real.csv"]


def test_empty_zip_yields_nothing():
    data = _zip_bytes({})
    assert list(file_extractors.iter_zip_entries(data)) == []


# ---- security / robustness ------------------------------------------------

def test_corrupted_zip_raises_value_error():
    with pytest.raises(ValueError):
        list(file_extractors.iter_zip_entries(b"this is not a zip file"))


def test_path_traversal_entries_are_skipped():
    data = _zip_bytes({
        "../../evil.csv": "deal_name\nBAD\n",   # ZIP Slip attempt
        "good.csv": "deal_name\nOK\n",
    })
    names = [n for n, _ in file_extractors.iter_zip_entries(data)]
    assert names == ["good.csv"]                # traversal entry skipped, rest kept


def test_absolute_path_entry_is_skipped():
    data = _zip_bytes({
        "/etc/passwd": "root:x:0:0",
        "good.csv": "deal_name\nOK\n",
    })
    names = [n for n, _ in file_extractors.iter_zip_entries(data)]
    assert names == ["good.csv"]


def test_encrypted_entry_is_rejected(monkeypatch):
    # stdlib zipfile cannot WRITE encrypted entries, so we simulate a ZIP whose
    # entry has the encryption flag bit set and confirm it is rejected before read.
    class _Info:
        def __init__(self, filename):
            self.filename = filename
            self.flag_bits = 0x1          # general-purpose bit 0 = encrypted
            self.file_size = 10
            self.compress_size = 10

    class _FakeZip:
        def __init__(self, *a, **k):
            pass

        def infolist(self):
            return [_Info("secret.csv")]

        def open(self, info):             # pragma: no cover - must not be reached
            raise AssertionError("encrypted entry should not be opened")

    monkeypatch.setattr(file_extractors.zipfile, "ZipFile", lambda *a, **k: _FakeZip())
    with pytest.raises(ValueError, match="encrypted"):
        list(file_extractors.iter_zip_entries(b"pretend-zip"))


def test_too_many_files_rejected(monkeypatch):
    monkeypatch.setattr(file_extractors, "ZIP_MAX_FILES", 2)
    data = _zip_bytes({f"f{i}.csv": "deal_name\nX\n" for i in range(3)})
    with pytest.raises(ValueError, match="too many files"):
        list(file_extractors.iter_zip_entries(data))


def test_suspicious_compression_ratio_rejected():
    # A highly compressible entry (zip-bomb signature) trips the ratio guard.
    data = _zip_bytes({"bomb.csv": "A" * 1_000_000}, compression=zipfile.ZIP_DEFLATED)
    with pytest.raises(ValueError, match="compression ratio"):
        list(file_extractors.iter_zip_entries(data))
