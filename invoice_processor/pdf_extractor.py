"""PDF extraction helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Tuple

try:
    import fitz
except ImportError:  # pragma: no cover
    fitz = None

from .config import AppConfig, DEFAULT_CONFIG
from .data_models import InvoiceProcessingError


class PDFExtractor:
    """Read text and render images from PDF files."""

    def __init__(self, config: AppConfig = DEFAULT_CONFIG) -> None:
        self.config = config

    def extract_text(self, pdf_path: Path) -> Tuple[str, int]:
        """Extract native text from every page of a PDF."""

        page_texts = self.extract_page_texts(pdf_path)
        return "\n".join(page_texts), len(page_texts)

    def extract_page_texts(self, pdf_path: Path) -> List[str]:
        """Extract native text for each page of a PDF."""

        if fitz is None:
            raise InvoiceProcessingError("缺少 PyMuPDF(fitz) 依赖，无法读取 PDF。")
        texts: List[str] = []
        try:
            with fitz.open(pdf_path) as document:
                for page_index, page in enumerate(document, start=1):
                    try:
                        texts.append(page.get_text("text"))
                    except Exception as exc:  # pragma: no cover
                        raise InvoiceProcessingError(
                            f"第 {page_index} 页文本提取失败: {exc}"
                        ) from exc
                return texts
        except InvoiceProcessingError:
            raise
        except Exception as exc:
            raise InvoiceProcessingError(f"打开 PDF 失败: {pdf_path} - {exc}") from exc

    def render_page_images(
        self,
        pdf_path: Path,
        page_numbers: Iterable[int] | None = None,
        dpi: int | None = None,
    ) -> Tuple[List[fitz.Pixmap], int]:
        """Render every page as a pixmap for OCR."""

        if fitz is None:
            raise InvoiceProcessingError("缺少 PyMuPDF(fitz) 依赖，无法渲染 PDF 页面。")
        images: List[fitz.Pixmap] = []
        try:
            with fitz.open(pdf_path) as document:
                target_pages = list(page_numbers) if page_numbers is not None else list(range(document.page_count))
                render_dpi = dpi or self.config.ocr.dpi
                for page_number in target_pages:
                    if page_number < 0 or page_number >= document.page_count:
                        continue
                    page = document.load_page(page_number)
                    images.append(page.get_pixmap(dpi=render_dpi, alpha=False))
                return images, document.page_count
        except Exception as exc:
            raise InvoiceProcessingError(f"渲染 PDF 页面失败: {pdf_path} - {exc}") from exc


if __name__ == "__main__":
    extractor = PDFExtractor()
    print(f"Extractor ready with dpi={extractor.config.ocr.dpi}")
