import pytest

from lib.script.source_loader.errors import CorruptFileError
from lib.script.source_loader.pdf import PdfOxideExtractor

_EXPECTED_SNIPPET_PAGE_1 = "新股研究"
_EXPECTED_SNIPPET_PAGE_2 = "打新基金"


def test_pdf_extracts_text(pdf_factory):
    src = pdf_factory()
    result = PdfOxideExtractor().extract(src)
    assert _EXPECTED_SNIPPET_PAGE_1 in result.text
    assert _EXPECTED_SNIPPET_PAGE_2 in result.text
    assert "\n\n" in result.text
    assert result.chapter_count == 0


def test_pdf_scanned_raises(pdf_factory):
    src = pdf_factory.scanned()
    with pytest.raises(CorruptFileError) as exc_info:
        PdfOxideExtractor().extract(src)
    assert "扫描" in exc_info.value.reason or "OCR" in exc_info.value.reason


class _StubPdfDoc:
    def __init__(self, texts: list[str], char_pages: list[list[object] | Exception]) -> None:
        self._texts = texts
        self._char_pages = char_pages
        self.extract_chars_calls: list[int] = []

    def __enter__(self) -> _StubPdfDoc:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def page_count(self) -> int:
        return len(self._texts)

    def extract_text(self, idx: int) -> str:
        return self._texts[idx]

    def extract_chars(self, idx: int) -> list[object]:
        self.extract_chars_calls.append(idx)
        item = self._char_pages[idx]
        if isinstance(item, Exception):
            raise item
        return item


def test_pdf_short_circuits_extract_chars_after_first_nonempty_page(monkeypatch, tmp_path):
    from lib.script.source_loader import pdf as pdf_mod

    pages = ["", "A" * 120, "B" * 120, "C" * 120]
    doc = _StubPdfDoc(pages, [[], ["A"], ["B"], ["C"]])
    monkeypatch.setattr(pdf_mod, "PdfDocument", lambda _path: doc)

    result = PdfOxideExtractor().extract(tmp_path / "book.pdf")
    assert result.text == "\n\n".join(pages).strip()
    assert doc.extract_chars_calls == [0, 1]


def test_pdf_scans_all_pages_and_raises_when_all_pages_have_zero_chars(monkeypatch, tmp_path):
    from lib.script.source_loader import pdf as pdf_mod

    pages = ["X" * 120, "Y" * 120, "Z" * 120]
    doc = _StubPdfDoc(pages, [RuntimeError("no chars"), [], []])
    monkeypatch.setattr(pdf_mod, "PdfDocument", lambda _path: doc)

    with pytest.raises(CorruptFileError) as exc_info:
        PdfOxideExtractor().extract(tmp_path / "scanned.pdf")
    assert "扫描" in exc_info.value.reason
    assert doc.extract_chars_calls == [0, 1, 2]
