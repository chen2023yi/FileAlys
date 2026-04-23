"""Batch processing orchestration."""

from __future__ import annotations

from datetime import date, datetime
import fnmatch
import json
from pathlib import Path
import shutil
from typing import Callable, Dict, Iterable, List, Optional, Sequence

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

try:
    import fitz
except ImportError:  # pragma: no cover
    fitz = None

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

from .config import AppConfig, DEFAULT_CONFIG
from .data_models import (
    BatchProcessResult,
    ExtractError,
    FailedFileRecord,
    InvoiceItem,
    InvoiceProcessingError,
    InvoiceRecord,
    OCRError,
    ParseError,
    ValidationError,
)
from .field_parser import FieldParser
from .ocr_engine import InvoiceLayout, OCREngine, OCRPageResult
from .pdf_extractor import PDFExtractor
from .validator import InvoiceValidator


class BatchProcessor:
    """Process invoice files in bulk with production-style review handling."""

    SUPPORTED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}

    def __init__(self, config: AppConfig = DEFAULT_CONFIG) -> None:
        self.config = config
        self.extractor = PDFExtractor(config)
        self.ocr_engine = OCREngine(config)
        self.parser = FieldParser(config)
        self.validator = InvoiceValidator(config)

    def collect_files(
        self,
        input_dir: Path,
        filename_pattern: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> List[Path]:
        """Recursively collect supported invoice files with optional filters."""

        if not input_dir.exists():
            raise InvoiceProcessingError(f"输入目录不存在: {input_dir}")
        if not input_dir.is_dir():
            raise InvoiceProcessingError(f"输入路径不是文件夹: {input_dir}")

        matched_files: List[Path] = []
        for path in input_dir.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
                continue
            if filename_pattern and not fnmatch.fnmatch(path.name, filename_pattern):
                continue
            modified_date = datetime.fromtimestamp(path.stat().st_mtime).date()
            if date_from and modified_date < date_from:
                continue
            if date_to and modified_date > date_to:
                continue
            matched_files.append(path)

        matched_files.sort()
        if not matched_files:
            raise InvoiceProcessingError(f"目录中未找到符合条件的发票文件: {input_dir}")
        return matched_files

    def print_progress(self, current: int, total: int, file_name: str) -> None:
        """Print a CLI progress bar."""

        bar_length = 30
        filled = int(bar_length * current / max(total, 1))
        bar = "#" * filled + "-" * (bar_length - filled)
        print(f"\r[{bar}] {current}/{total} 正在处理: {file_name}", end="", flush=True)
        if current == total:
            print()

    def _parse_date(self, value: str | None) -> date | None:
        """Parse YYYY-MM-DD date strings to date objects."""

        if not value:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError as exc:
            raise InvoiceProcessingError(f"日期过滤参数格式错误，应为 YYYY-MM-DD: {value}") from exc

    def _is_pdf(self, path: Path) -> bool:
        """Return whether the file is a PDF."""

        return path.suffix.lower() == ".pdf"

    def _load_image_array(self, path: Path) -> "np.ndarray":
        """Load a raster image file into a numpy array."""

        if cv2 is not None:
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if image is not None:
                return image
        if fitz is not None:
            try:
                pixmap = fitz.Pixmap(str(path))
                return self.ocr_engine.pixmap_to_ndarray(pixmap)
            except Exception as exc:  # pragma: no cover
                raise ParseError(f"无法读取图像文件: {path} - {exc}") from exc
        raise ParseError(f"无法读取图像文件，缺少图像依赖: {path}")

    def extract_pdf_text_with_fallback(self, pdf_path: Path) -> tuple[str, int, str, List[OCRPageResult]]:
        """Extract text from PDF using native text first and OCR fallback second."""

        try:
            page_texts = self.extractor.extract_page_texts(pdf_path)
        except InvoiceProcessingError as exc:
            message = str(exc)
            if any(token in message.lower() for token in ("encrypt", "password", "damaged", "cannot", "failed", "格式")):
                raise ParseError(message) from exc
            raise ParseError(message) from exc

        page_count = len(page_texts)
        normalized = self.parser.normalize_text("\n".join(page_texts))
        if normalized and len("".join(normalized.split())) >= self.config.ocr.min_text_length_for_native:
            return normalized, page_count, "text", []
        if not self.ocr_engine.enabled:
            return normalized, page_count, "text", []

        candidate_pages = self.ocr_engine.detect_candidate_pages(page_texts)
        pixmaps, rendered_page_count = self.extractor.render_page_images(
            pdf_path,
            page_numbers=candidate_pages,
            dpi=self.config.ocr.dpi,
        )
        page_results = self._ocr_with_retry(
            lambda: self.ocr_engine.recognize_pixmaps(
                pixmaps,
                page_numbers=candidate_pages,
                dpi=self.config.ocr.dpi,
            )
        )
        return self._compose_ocr_text(page_results, rendered_page_count)

    def extract_image_text(self, image_path: Path) -> tuple[str, int, str, List[OCRPageResult]]:
        """Extract text from an image-only invoice file."""

        if not self.ocr_engine.enabled:
            raise OCRError("当前环境未启用 OCR，无法处理图片型发票。")
        image = self._load_image_array(image_path)
        page_results = self._ocr_with_retry(
            lambda: self.ocr_engine.recognize_images([image], page_numbers=[0], dpi=self.config.ocr.dpi)
        )
        return self._compose_ocr_text(page_results, 1)

    def _ocr_with_retry(self, func: Callable[[], List[OCRPageResult]]) -> List[OCRPageResult]:
        """Run OCR once and retry exactly one more time on failure."""

        last_error: Exception | None = None
        for _ in range(2):
            try:
                return func()
            except InvoiceProcessingError as exc:
                last_error = exc
            except Exception as exc:  # pragma: no cover
                last_error = exc
        raise OCRError(f"OCR识别失败，已重试1次: {last_error}")

    def _compose_ocr_text(
        self,
        page_results: Sequence[OCRPageResult],
        page_count: int,
    ) -> tuple[str, int, str, List[OCRPageResult]]:
        """Compose OCR page results into a normalized text payload."""

        combined_text = self.parser.normalize_text("\n".join(page_result.text for page_result in page_results))
        layouts = [page_result.layout for page_result in page_results if page_result.layout != InvoiceLayout.UNKNOWN]
        dominant_layout = layouts[0].value if layouts else InvoiceLayout.UNKNOWN.value
        average_confidence = (
            sum(page_result.average_confidence for page_result in page_results) / len(page_results)
            if page_results
            else 0.0
        )
        return combined_text, page_count, f"ocr:{dominant_layout}:{average_confidence:.2f}", list(page_results)

    def extract_text_with_fallback(self, path: Path) -> tuple[str, int, str, List[OCRPageResult]]:
        """Dispatch extraction by file type."""

        if self._is_pdf(path):
            return self.extract_pdf_text_with_fallback(path)
        return self.extract_image_text(path)

    def build_review_invoice(self, path: Path, error: InvoiceProcessingError) -> InvoiceRecord:
        """Create a review invoice placeholder for non-fatal failures."""

        invoice = InvoiceRecord(
            source_file=path.name,
            source_file_path=str(path),
            status="review",
            error_message=str(error),
        )
        invoice.add_validation_error(str(error))
        return invoice

    def classify_review_reason(self, invoice: InvoiceRecord) -> Optional[ValidationError]:
        """Return a ValidationError when the invoice requires manual review."""

        if invoice.validation_errors and self.config.strict_validation:
            return ValidationError("；".join(invoice.validation_errors))
        return None

    def _extract_layout_from_source(self, text_source: str) -> InvoiceLayout:
        """Parse layout information from text source string."""

        if not text_source.startswith("ocr:"):
            return InvoiceLayout.UNKNOWN
        parts = text_source.split(":")
        if len(parts) < 2:
            return InvoiceLayout.UNKNOWN
        try:
            return InvoiceLayout(parts[1])
        except ValueError:
            return InvoiceLayout.UNKNOWN

    def process_file(
        self,
        path: Path,
        review_dir: Path,
    ) -> tuple[Optional[InvoiceRecord], List[InvoiceItem], Optional[FailedFileRecord]]:
        """Process a single invoice file with error classification."""

        try:
            text, page_count, text_source, ocr_pages = self.extract_text_with_fallback(path)
            record, items = self.parser.build_record(text, path.name, page_count, text_source)
            record.source_file_path = str(path)
            if text_source.startswith("ocr:"):
                parts = text_source.split(":")
                if len(parts) >= 3:
                    try:
                        record.confidence = float(parts[2])
                    except ValueError:
                        record.confidence = 0.0

            detected_layout = self._extract_layout_from_source(text_source)
            # 当OCR识别成功但版式未知时，允许继续处理，但标记为需要复审
            if text_source.startswith("ocr:") and detected_layout == InvoiceLayout.UNKNOWN:
                record.add_validation_error("OCR识别成功，但无法识别发票版式，请检查发票类型")

            validated = self.validator.validate_record(record)
            review_reason = self.classify_review_reason(validated)
            if review_reason is not None:
                validated.status = "review"
                validated.error_message = "；".join(
                    dict.fromkeys(filter(None, [validated.error_message, *validated.validation_errors]))
                )
            else:
                validated.status = "success"
                validated.error_message = ""
            return validated, items, None
        except ParseError as exc:
            failed = FailedFileRecord(
                source_file=path.name,
                source_file_path=str(path),
                error_type="ParseError",
                error_message=str(exc),
            )
            return None, [], failed
        except ExtractError as exc:
            # ExtractError 现在不会被抛出，因为我们允许版式未知的情况继续处理
            self.save_review_artifact(path, review_dir)
            invoice = self.build_review_invoice(path, exc)
            return invoice, [], None
        except OCRError as exc:
            invoice = self.build_review_invoice(path, exc)
            return invoice, [], None
        except InvoiceProcessingError as exc:
            invoice = self.build_review_invoice(path, exc)
            return invoice, [], None
        except Exception as exc:  # pragma: no cover
            invoice = self.build_review_invoice(path, InvoiceProcessingError(str(exc)))
            return invoice, [], None

    def save_review_artifact(self, path: Path, review_dir: Path) -> Path:
        """Save a review screenshot/image for manual inspection."""

        review_dir.mkdir(parents=True, exist_ok=True)
        target = review_dir / f"{path.stem}_review.png"
        if self._is_pdf(path):
            if fitz is None:
                raise ExtractError("无法保存 PDF 截图，缺少 fitz 依赖。")
            pixmaps, _ = self.extractor.render_page_images(path, page_numbers=[0], dpi=self.config.ocr.preview_dpi)
            if not pixmaps:
                raise ExtractError("无法保存 PDF 截图，未渲染到页面。")
            pixmaps[0].save(str(target))
            return target
        shutil.copy2(path, target)
        return target

    def write_failed_files_json(self, failed_files: List[FailedFileRecord], output_dir: Path) -> Path:
        """Write failed file metadata to JSON."""

        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / "failed_files.json"
        target.write_text(
            json.dumps([failed_file.to_dict() for failed_file in failed_files], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target

    def write_report(self, result: BatchProcessResult, output_dir: Path) -> Path:
        """Write the batch processing report."""

        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / "report.txt"
        dedup_total = self.deduplicated_invoice_count(result.all_invoices)
        dedup_success = self.deduplicated_invoice_count(result.success_invoices)
        dedup_review = self.deduplicated_invoice_count(result.review_invoices)
        lines = [
            f"总文件数: {result.total_files}",
            f"成功数: {dedup_success}",
            f"需复核数: {dedup_review}",
            f"失败数: {len(result.failed_files)}",
            f"发票统计(去重后): {dedup_total}",
            "错误统计:",
        ]
        if result.error_stats:
            for error_type, count in sorted(result.error_stats.items()):
                lines.append(f"- {error_type}: {count}")
        else:
            lines.append("- 无")
        target.write_text("\n".join(lines), encoding="utf-8")
        return target

    def summarize_errors(
        self,
        review_invoices: Iterable[InvoiceRecord],
        failed_files: Iterable[FailedFileRecord],
    ) -> Dict[str, int]:
        """Build error statistics for the final report."""

        stats: Dict[str, int] = {}
        for failed in failed_files:
            stats[failed.error_type] = stats.get(failed.error_type, 0) + 1
        for invoice in review_invoices:
            if any("OCR识别失败" in message for message in invoice.validation_errors):
                stats["OCRError"] = stats.get("OCRError", 0) + 1
            elif any("无法识别版式" in message for message in invoice.validation_errors):
                stats["ExtractError"] = stats.get("ExtractError", 0) + 1
            else:
                stats["ValidationError"] = stats.get("ValidationError", 0) + 1
        return stats

    def deduplicated_invoice_count(self, invoices: Iterable[InvoiceRecord]) -> int:
        """Count invoices with duplicate groups collapsed to one."""

        seen_groups: set[str] = set()
        count = 0
        for invoice in invoices:
            group = (invoice.duplicate_group or "").strip()
            if group:
                if group in seen_groups:
                    continue
                seen_groups.add(group)
            count += 1
        return count

    def finalize_records(self, invoices: List[InvoiceRecord]) -> List[InvoiceRecord]:
        """Run final duplicate detection and normalize error messages."""

        normalized_invoices = list(invoices)
        self.validator.detect_duplicates(normalized_invoices)
        for invoice in normalized_invoices:
            unique_messages = list(dict.fromkeys(filter(None, [*invoice.validation_errors, *invoice.warnings])))
            if unique_messages:
                invoice.error_message = "；".join(unique_messages)
            if self.config.strict_validation and invoice.validation_errors and invoice.status == "success":
                invoice.status = "review"
        return normalized_invoices

    def process_directory(
        self,
        input_dir: Path,
        output_dir: Path | None = None,
        filename_pattern: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> BatchProcessResult:
        """Process all supported invoice files in a directory tree."""

        resolved_output_dir = output_dir or (input_dir / "output")
        review_dir = resolved_output_dir / "review"

        files = self.collect_files(
            input_dir,
            filename_pattern=filename_pattern,
            date_from=self._parse_date(date_from),
            date_to=self._parse_date(date_to),
        )

        all_invoices: List[InvoiceRecord] = []
        all_items: List[InvoiceItem] = []
        failed_files: List[FailedFileRecord] = []
        print(f"共找到 {len(files)} 个文件，开始提取...")

        for index, path in enumerate(files, start=1):
            self.print_progress(index, len(files), path.name)
            invoice, current_items, failed = self.process_file(path, review_dir)
            if failed is not None:
                failed_files.append(failed)
                continue
            if invoice is not None:
                all_invoices.append(invoice)
                all_items.extend(current_items)

        finalized_invoices = self.finalize_records(all_invoices)
        success_invoices = [invoice for invoice in finalized_invoices if invoice.status == "success"]
        review_invoices = [invoice for invoice in finalized_invoices if invoice.status != "success"]

        result = BatchProcessResult(
            all_invoices=finalized_invoices,
            success_invoices=success_invoices,
            review_invoices=review_invoices,
            all_items=all_items,
            failed_files=failed_files,
            total_files=len(files),
        )
        result.error_stats = self.summarize_errors(review_invoices, failed_files)
        result.failed_json_path = str(self.write_failed_files_json(failed_files, resolved_output_dir))
        result.report_path = str(self.write_report(result, resolved_output_dir))
        return result


if __name__ == "__main__":
    processor = BatchProcessor()
    print(f"OCR enabled: {processor.ocr_engine.enabled}")
    print(f"Supported suffixes: {sorted(processor.SUPPORTED_EXTENSIONS)}")
