"""OCR wrapper around PaddleOCR with image preprocessing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Dict, Iterable, List, Optional, Sequence

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    from paddleocr import PaddleOCR
except ImportError:  # pragma: no cover
    PaddleOCR = None

try:
    from .config import AppConfig, DEFAULT_CONFIG
    from .data_models import InvoiceProcessingError
except ImportError:  # pragma: no cover
    from config import AppConfig, DEFAULT_CONFIG
    from data_models import InvoiceProcessingError


class InvoiceLayout(Enum):
    """Supported invoice layouts."""

    SPECIAL_VAT = "special_vat"
    NORMAL_VAT = "normal_vat"
    ELECTRONIC_NORMAL = "electronic_normal"
    FULLY_DIGITAL = "fully_digital"
    ROLL = "roll"
    UNKNOWN = "unknown"


@dataclass
class OCRTextBlock:
    """Single OCR text block with confidence metadata."""

    text: str
    confidence: float
    bbox: List[List[float]]
    needs_review: bool = False


@dataclass
class OCRPageResult:
    """OCR result for one page."""

    page_number: int
    text: str
    blocks: List[OCRTextBlock]
    average_confidence: float
    layout: InvoiceLayout
    rotation_applied: int
    anchor_hits: Dict[str, str]


class OCREngine:
    """Encapsulate OCR initialization, preprocessing, and inference."""

    _shared_engine: "PaddleOCR | None" = None

    def __init__(self, config: AppConfig = DEFAULT_CONFIG) -> None:
        self.config = config
        self._engine = self._init_engine()

    def _init_engine(self) -> "PaddleOCR | None":
        if PaddleOCR is None:
            return None
        if OCREngine._shared_engine is not None:
            return OCREngine._shared_engine
        try:
            OCREngine._shared_engine = PaddleOCR(
                use_angle_cls=self.config.ocr.use_angle_cls,
                lang=self.config.ocr.lang,
                show_log=self.config.ocr.show_log,
                det_db_thresh=self.config.ocr.det_db_thresh,
                det_db_box_thresh=self.config.ocr.det_db_box_thresh,
            )
            return OCREngine._shared_engine
        except Exception as exc:
            raise InvoiceProcessingError(f"初始化 PaddleOCR 失败: {exc}") from exc

    @property
    def enabled(self) -> bool:
        """Whether OCR is available."""

        return self._engine is not None

    def preprocess_pixmap(self, pixmap: object, dpi: Optional[int] = None) -> "np.ndarray":
        """Convert a PyMuPDF pixmap to a preprocessed image array."""

        image = self.pixmap_to_ndarray(pixmap)
        effective_dpi = dpi or getattr(pixmap, "xres", 0) or self.config.ocr.dpi
        return self.preprocess_image(image, effective_dpi)

    def pixmap_to_ndarray(self, pixmap: object) -> "np.ndarray":
        """Convert a PyMuPDF pixmap to a numpy array."""

        if np is None:
            raise InvoiceProcessingError("缺少 numpy，无法执行 OCR 图像预处理。")
        samples = getattr(pixmap, "samples", None)
        width = getattr(pixmap, "width", None)
        height = getattr(pixmap, "height", None)
        channels = getattr(pixmap, "n", None)
        if not all(value is not None for value in (samples, width, height, channels)):
            raise InvoiceProcessingError("无效的 pixmap，无法转换为 OCR 图像。")
        image = np.frombuffer(samples, dtype=np.uint8).reshape(height, width, channels)
        return image[:, :, :3] if channels >= 3 else image[:, :, 0]

    def preprocess_image(self, image: "np.ndarray", dpi: int) -> "np.ndarray":
        """Apply the full preprocessing pipeline before OCR."""

        if np is None:
            raise InvoiceProcessingError("缺少 numpy，无法执行 OCR 图像预处理。")
        if not self.config.preprocess_enabled:
            return image

        working = self.to_grayscale(image)
        working = self.upscale_if_needed(working, dpi)
        working = self.adaptive_binarize(working)
        working = self.denoise(working)
        working = self.correct_skew(working)
        working = self.enhance_edges(working)
        return working

    def to_grayscale(self, image: "np.ndarray") -> "np.ndarray":
        """Convert an image to grayscale."""

        if image.ndim == 2:
            return image
        if cv2 is not None:
            return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        return np.dot(image[..., :3], [0.114, 0.587, 0.299]).astype(np.uint8)

    def adaptive_binarize(self, image: "np.ndarray") -> "np.ndarray":
        """Apply adaptive thresholding for uneven lighting."""

        if cv2 is not None:
            return cv2.adaptiveThreshold(
                image,
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                31,
                11,
            )
        threshold = int(image.mean())
        return np.where(image > threshold, 255, 0).astype(np.uint8)

    def denoise(self, image: "np.ndarray") -> "np.ndarray":
        """Reduce noise with median or Gaussian filtering."""

        if cv2 is not None:
            return cv2.medianBlur(image, 3)
        padded = np.pad(image, ((1, 1), (1, 1)), mode="edge")
        result = np.empty_like(image)
        for row in range(image.shape[0]):
            for col in range(image.shape[1]):
                result[row, col] = int(np.median(padded[row : row + 3, col : col + 3]))
        return result

    def correct_skew(self, image: "np.ndarray") -> "np.ndarray":
        """Deskew image using Hough-based angle estimation when available."""

        angle = self.detect_skew_angle(image)
        if abs(angle) < 0.1:
            return image
        if cv2 is not None:
            center = (image.shape[1] / 2, image.shape[0] / 2)
            matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
            return cv2.warpAffine(
                image,
                matrix,
                (image.shape[1], image.shape[0]),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )
        return image

    def detect_skew_angle(self, image: "np.ndarray") -> float:
        """Detect skew angle with Hough transform."""

        if cv2 is None:
            return 0.0
        edges = cv2.Canny(image, 50, 150, apertureSize=3)
        lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180,
            threshold=100,
            minLineLength=max(30, image.shape[1] // 8),
            maxLineGap=20,
        )
        if lines is None:
            return 0.0
        angles: List[float] = []
        for line_group in lines[:200]:
            x1, y1, x2, y2 = line_group[0]
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
            if abs(angle) <= self.config.ocr.deskew_max_angle:
                angles.append(angle)
        if not angles:
            return 0.0
        angles.sort()
        return angles[len(angles) // 2]

    def upscale_if_needed(self, image: "np.ndarray", dpi: int) -> "np.ndarray":
        """Upscale low-resolution images before OCR."""

        if dpi >= self.config.ocr.minimum_effective_dpi:
            return image
        factor = max(self.config.ocr.upscale_factor, self.config.ocr.minimum_effective_dpi / max(dpi, 1))
        new_size = (int(image.shape[1] * factor), int(image.shape[0] * factor))
        if cv2 is not None:
            return cv2.resize(image, new_size, interpolation=cv2.INTER_CUBIC)
        y_scale = max(1, int(round(factor)))
        x_scale = max(1, int(round(factor)))
        return np.repeat(np.repeat(image, y_scale, axis=0), x_scale, axis=1)

    def enhance_edges(self, image: "np.ndarray") -> "np.ndarray":
        """Sharpen the image to improve text edges."""

        if cv2 is not None:
            blurred = cv2.GaussianBlur(image, (0, 0), 1.2)
            return cv2.addWeighted(
                image,
                1.0 + self.config.ocr.sharpen_strength,
                blurred,
                -self.config.ocr.sharpen_strength,
                0,
            )
        return image

    def detect_candidate_pages(self, page_texts: Sequence[str]) -> List[int]:
        """Choose likely invoice pages by keyword matching."""

        keywords = self.config.ocr.invoice_keywords
        scores: List[tuple[int, int]] = []
        for index, text in enumerate(page_texts):
            content = text or ""
            score = sum(1 for keyword in keywords if keyword in content)
            scores.append((index, score))
        positive = [index for index, score in scores if score > 0]
        if positive:
            return positive[: self.config.ocr.candidate_page_limit]
        fallback_limit = min(len(page_texts), self.config.ocr.keyword_preview_page_limit)
        return list(range(fallback_limit))

    def detect_layout(self, text: str) -> InvoiceLayout:
        """Detect invoice layout from keywords."""

        for layout_name, keywords in self.config.ocr.layout_keywords.items():
            if any(keyword in text for keyword in keywords):
                try:
                    return InvoiceLayout(layout_name)
                except ValueError:
                    continue
        return InvoiceLayout.UNKNOWN

    def extract_anchor_hits(self, text: str, layout: InvoiceLayout) -> Dict[str, str]:
        """Extract layout anchor hits for downstream layout-specific parsing."""

        anchors = self.config.ocr.layout_anchor_keywords.get(layout.value, {})
        hits: Dict[str, str] = {}
        for field_name, keywords in anchors.items():
            for keyword in keywords:
                if keyword in text:
                    hits[field_name] = keyword
                    break
        return hits

    def rotate_image(self, image: "np.ndarray", angle: int) -> "np.ndarray":
        """Rotate an image by a fixed angle."""

        if angle % 360 == 0:
            return image
        if cv2 is not None:
            if angle == 90:
                return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
            if angle == 180:
                return cv2.rotate(image, cv2.ROTATE_180)
            if angle == 270:
                return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
        if angle == 90:
            return np.rot90(image, 3)
        if angle == 180:
            return np.rot90(image, 2)
        if angle == 270:
            return np.rot90(image, 1)
        return image

    def perform_ocr(self, image: "np.ndarray") -> List[object]:
        """Run PaddleOCR over one image."""

        if not self.enabled:
            return []
        return self._engine.ocr(image, cls=self.config.ocr.use_angle_cls)

    def auto_orient_and_ocr(self, image: "np.ndarray") -> tuple[List[object], int]:
        """Try multiple orientations and keep the best OCR result."""

        best_result: List[object] = []
        best_score = -1.0
        best_rotation = 0
        for rotation in (0, 90, 180, 270):
            rotated = self.rotate_image(image, rotation)
            result = self.perform_ocr(rotated)
            score = self.score_ocr_result(result)
            if score > best_score:
                best_score = score
                best_result = result
                best_rotation = rotation
        return best_result, best_rotation

    def score_ocr_result(self, result: List[object]) -> float:
        """Score OCR output for orientation selection."""

        total_score = 0.0
        for block in result or []:
            for line in block or []:
                if len(line) >= 2 and line[1]:
                    text = str(line[1][0]).strip()
                    confidence = float(line[1][1]) if len(line[1]) > 1 else 0.0
                    total_score += len(text) * max(confidence, 0.0)
        return total_score

    def parse_ocr_result(self, result: List[object]) -> tuple[str, List[OCRTextBlock], float]:
        """Convert raw PaddleOCR output into text blocks."""

        blocks: List[OCRTextBlock] = []
        total_confidence = 0.0
        total_count = 0
        lines: List[str] = []

        for block in result or []:
            for line in block or []:
                if len(line) < 2 or not line[1]:
                    continue
                text_piece = str(line[1][0]).strip()
                confidence = float(line[1][1]) if len(line[1]) > 1 else 0.0
                if not text_piece:
                    continue
                needs_review = confidence < self.config.ocr.confidence_threshold
                rendered_text = f"{text_piece} [待确认]" if needs_review else text_piece
                lines.append(rendered_text)
                blocks.append(
                    OCRTextBlock(
                        text=text_piece,
                        confidence=confidence,
                        bbox=[[float(point[0]), float(point[1])] for point in line[0]],
                        needs_review=needs_review,
                    )
                )
                total_confidence += confidence
                total_count += 1

        average_confidence = total_confidence / total_count if total_count else 0.0
        return "\n".join(lines), blocks, average_confidence

    def recognize_pixmaps(
        self,
        pixmaps: Iterable[object],
        page_numbers: Optional[Iterable[int]] = None,
        dpi: Optional[int] = None,
    ) -> List[OCRPageResult]:
        """Run OCR over rendered page images and return rich page results."""

        if not self.enabled:
            return []

        results: List[OCRPageResult] = []
        resolved_page_numbers = list(page_numbers) if page_numbers is not None else []
        for page_index, pixmap in enumerate(pixmaps, start=1):
            try:
                page_image = self.preprocess_pixmap(pixmap, dpi=dpi)
                raw_result, rotation = self.auto_orient_and_ocr(page_image)
            except Exception as exc:
                raise InvoiceProcessingError(f"第 {page_index} 页 OCR 失败: {exc}") from exc

            text, blocks, average_confidence = self.parse_ocr_result(raw_result)
            layout = self.detect_layout(text)
            anchor_hits = self.extract_anchor_hits(text, layout)
            logical_page_number = (
                resolved_page_numbers[page_index - 1]
                if page_index - 1 < len(resolved_page_numbers)
                else page_index - 1
            )
            results.append(
                OCRPageResult(
                    page_number=logical_page_number,
                    text=text,
                    blocks=blocks,
                    average_confidence=average_confidence,
                    layout=layout,
                    rotation_applied=rotation,
                    anchor_hits=anchor_hits,
                )
            )
        return results

    def recognize_images(
        self,
        images: Iterable["np.ndarray"],
        page_numbers: Optional[Iterable[int]] = None,
        dpi: Optional[int] = None,
    ) -> List[OCRPageResult]:
        """Run OCR over raw image arrays and return rich page results."""

        if not self.enabled:
            return []

        results: List[OCRPageResult] = []
        resolved_page_numbers = list(page_numbers) if page_numbers is not None else []
        effective_dpi = dpi or self.config.ocr.dpi

        for page_index, image in enumerate(images, start=1):
            try:
                preprocessed = self.preprocess_image(image, effective_dpi)
                raw_result, rotation = self.auto_orient_and_ocr(preprocessed)
            except Exception as exc:
                raise InvoiceProcessingError(f"第 {page_index} 张图像 OCR 失败: {exc}") from exc

            text, blocks, average_confidence = self.parse_ocr_result(raw_result)
            layout = self.detect_layout(text)
            anchor_hits = self.extract_anchor_hits(text, layout)
            logical_page_number = (
                resolved_page_numbers[page_index - 1]
                if page_index - 1 < len(resolved_page_numbers)
                else page_index - 1
            )
            results.append(
                OCRPageResult(
                    page_number=logical_page_number,
                    text=text,
                    blocks=blocks,
                    average_confidence=average_confidence,
                    layout=layout,
                    rotation_applied=rotation,
                    anchor_hits=anchor_hits,
                )
            )
        return results


if __name__ == "__main__":
    try:
        engine = OCREngine()
        print(f"OCR enabled: {engine.enabled}")
        print(f"Shared engine reused: {engine._engine is OCREngine._shared_engine}")
        print(f"Supported layouts: {[layout.value for layout in InvoiceLayout]}")
    except InvoiceProcessingError as exc:
        print(exc)
