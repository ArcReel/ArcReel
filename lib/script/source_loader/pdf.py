"""PDF 抽取：pdf_oxide 主线，扫描件检测后明确报错。"""

import logging
from pathlib import Path

from pdf_oxide import PdfDocument

from .base import ExtractedText
from .errors import CorruptFileError

logger = logging.getLogger(__name__)

_SCANNED_CHARS_PER_PAGE = 50


class PdfOxideExtractor:
    def extract(self, path: Path) -> ExtractedText:
        try:
            doc_ctx = PdfDocument(str(path))
        except Exception as exc:
            raise CorruptFileError(filename=path.name, reason=f"PDF 打开失败: {exc}") from exc

        pages_text: list[str] = []
        total_chars_via_chars_api = 0
        chars_api_ok_pages = 0
        page_count = 0
        with doc_ctx as doc:
            try:
                page_count = doc.page_count()
            except Exception as exc:
                raise CorruptFileError(filename=path.name, reason=f"PDF 解析失败: {exc}") from exc

            for idx in range(page_count):
                try:
                    page_text = doc.extract_text(idx) or ""
                except Exception as exc:
                    raise CorruptFileError(filename=path.name, reason=f"PDF 解析失败: {exc}") from exc
                pages_text.append(page_text)
                if total_chars_via_chars_api == 0:
                    try:
                        chars = doc.extract_chars(idx) or []
                        total_chars_via_chars_api += len(chars)
                        chars_api_ok_pages += 1
                    except Exception as exc:
                        logger.debug("PDF extract_chars unavailable file=%s page=%d: %s", path.name, idx, exc)

        full = "\n\n".join(pages_text).strip()
        page_count = max(page_count, 1)

        chars_indicates_scanned = chars_api_ok_pages > 0 and total_chars_via_chars_api == 0
        if chars_indicates_scanned or len(full) / page_count < _SCANNED_CHARS_PER_PAGE:
            raise CorruptFileError(
                filename=path.name,
                reason="疑似扫描版 PDF，需 OCR，本次不支持",
            )

        return ExtractedText(text=full, used_encoding=None, chapter_count=0)
