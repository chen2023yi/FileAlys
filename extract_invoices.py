import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import fitz  # PyMuPDF
import pandas as pd

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    from paddleocr import PaddleOCR
except ImportError:  # pragma: no cover
    PaddleOCR = None


DECIMAL_ZERO = Decimal("0.00")


@dataclass
class InvoiceItem:
    source_file: str
    item_index: int
    goods_name: str = ""
    model: str = ""
    unit: str = ""
    quantity: str = ""
    unit_price: str = ""
    amount: str = ""
    tax_rate: str = ""
    tax_amount: str = ""


@dataclass
class InvoiceRecord:
    source_file: str
    invoice_code: str = ""
    invoice_number: str = ""
    invoice_date: str = ""
    buyer_name: str = ""
    seller_name: str = ""
    amount_without_tax: str = ""
    tax_amount: str = ""
    total_amount: str = ""
    detail_count: int = 0
    detail_items: str = ""
    text_source: str = ""
    is_duplicate: bool = False
    duplicate_group: str = ""
    amount_check: str = ""
    page_count: int = 0
    status: str = "success"
    error_message: str = ""
    warnings: List[str] = field(default_factory=list)


FIELD_PATTERNS: Dict[str, List[re.Pattern[str]]] = {
    "invoice_code": [
        re.compile(r"(?:发票代码|票据代码)\s*[:：]?\s*([0-9]{10,12})"),
        re.compile(r"代码\s*[:：]?\s*([0-9]{10,12})"),
    ],
    "invoice_number": [
        re.compile(r"(?:发票号码|票据号码)\s*[:：]?\s*([0-9]{8})"),
        re.compile(r"号码\s*[:：]?\s*([0-9]{8})"),
    ],
    "invoice_date": [
        re.compile(
            r"(?:开票日期|开票日|日期)\s*[:：]?\s*((?:20\d{2}|19\d{2})[年\-/\.]\d{1,2}[月\-/\.]\d{1,2}日?)"
        ),
    ],
    "buyer_name": [
        re.compile(r"购买方(?:名称)?\s*[:：]?\s*([^\n]+)"),
    ],
    "seller_name": [
        re.compile(r"销售方(?:名称)?\s*[:：]?\s*([^\n]+)"),
    ],
    "amount_without_tax": [
        re.compile(r"合\s*计\s*[￥¥]?\s*([0-9,]+\.\d{2})\s+[0-9,]+\.\d{2}\s*$", re.MULTILINE),
        re.compile(r"(?:金额合计|不含税金额|金额)\s*[:：]?\s*[￥¥]?\s*([0-9,]+\.\d{2})"),
    ],
    "tax_amount": [
        re.compile(r"合\s*计\s*[￥¥]?\s*[0-9,]+\.\d{2}\s+([0-9,]+\.\d{2})\s*$", re.MULTILINE),
        re.compile(r"(?:税额合计|税额)\s*[:：]?\s*[￥¥]?\s*([0-9,]+\.\d{2})"),
    ],
    "total_amount": [
        re.compile(
            r"价税合计[（(]大写[)）][^\n]*?[（(]小写[)）]\s*[￥¥]?\s*([0-9,]+\.\d{2})"
        ),
        re.compile(r"价税合计\s*[:：]?\s*[￥¥]?\s*([0-9,]+\.\d{2})"),
        re.compile(r"小写\s*[:：]?\s*[￥¥]?\s*([0-9,]+\.\d{2})"),
    ],
}


DETAIL_LINE_PATTERNS: List[re.Pattern[str]] = [
    re.compile(
        r"^(?P<name>\*?[A-Za-z0-9\u4e00-\u9fa5\-\(\)（）/%·、\[\]【】]+)"
        r"(?:\s+(?P<model>[A-Za-z0-9\u4e00-\u9fa5\-\(\)（）/%.*]+))?"
        r"(?:\s+(?P<unit>[A-Za-z\u4e00-\u9fa5]+))?"
        r"(?:\s+(?P<quantity>-?[0-9]+(?:\.[0-9]+)?))?"
        r"(?:\s+(?P<unit_price>-?[0-9]+(?:\.[0-9]{1,6})?))?"
        r"\s+(?P<amount>-?[0-9,]+\.\d{2})"
        r"\s+(?P<tax_rate>\d{1,2}%|免税|不征税|零税率)"
        r"(?:\s+(?P<tax_amount>-?[0-9,]+\.\d{2}|\*{3}))?$"
    ),
    re.compile(
        r"^(?P<name>\*?[A-Za-z0-9\u4e00-\u9fa5\-\(\)（）/%·、\[\]【】]+)"
        r"\s+(?P<amount>-?[0-9,]+\.\d{2})"
        r"\s+(?P<tax_rate>\d{1,2}%|免税|不征税|零税率)"
        r"(?:\s+(?P<tax_amount>-?[0-9,]+\.\d{2}|\*{3}))?$"
    ),
]


SECTION_PATTERNS: Dict[str, re.Pattern[str]] = {
    "buyer_name": re.compile(r"购买方[\s\S]*?(?:名称\s*[:：]?\s*)([^\n]+)"),
    "seller_name": re.compile(r"销售方[\s\S]*?(?:名称\s*[:：]?\s*)([^\n]+)"),
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="批量提取 PDF 发票信息，支持文本 PDF 与扫描件 OCR，并导出 Excel。"
    )
    parser.add_argument("input_dir", help="包含 PDF 文件的文件夹路径")
    parser.add_argument(
        "-o",
        "--output",
        default="invoice_extract_result.xlsx",
        help="输出 Excel 路径，默认当前目录下 invoice_extract_result.xlsx",
    )
    parser.add_argument(
        "--lang",
        default="ch",
        help="PaddleOCR 语言包，默认 ch",
    )
    return parser.parse_args()


def normalize_text(text: str) -> str:
    replacements = {
        "\u3000": " ",
        "\xa0": " ",
        "\r": "\n",
        "￥": "¥",
        "Y": "¥",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"[ ]*\n[ ]*", "\n", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def normalize_date(value: str) -> str:
    value = value.strip()
    value = value.replace("年", "-").replace("月", "-").replace("日", "")
    value = value.replace("/", "-").replace(".", "-")
    parts = [part for part in value.split("-") if part]
    if len(parts) == 3:
        year, month, day = parts
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return value


def normalize_amount(value: str) -> str:
    cleaned = value.replace(",", "").replace(" ", "").replace("¥", "").strip()
    try:
        return f"{Decimal(cleaned):.2f}"
    except (InvalidOperation, ValueError):
        return cleaned


def clean_name(value: str) -> str:
    value = value.strip()
    value = re.split(
        r"\s+(?:纳税人识别号|统一社会信用代码|税号|地址、电话|开户行及账号)\s*[:：]?",
        value,
    )[0]
    return value.strip(" :：")


def to_decimal(value: str) -> Optional[Decimal]:
    if not value:
        return None
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError):
        return None


def extract_field(text: str, field_name: str) -> str:
    # 检查字段名是否存在
    if field_name not in FIELD_PATTERNS:
        return ""
    
    for pattern in FIELD_PATTERNS[field_name]:
        match = pattern.search(text)
        if match:
            value = match.group(1).strip()
            if field_name == "invoice_date":
                return normalize_date(value)
            if field_name in {"amount_without_tax", "tax_amount", "total_amount"}:
                return normalize_amount(value)
            if field_name in {"buyer_name", "seller_name"}:
                return clean_name(value)
            return value
    return ""


def extract_name_by_section(text: str, field_name: str) -> str:
    try:
        match = SECTION_PATTERNS[field_name].search(text)
        if not match:
            return ""
        return clean_name(match.group(1))
    except (KeyError, Exception):
        return ""


def init_ocr_engine(lang: str) -> Optional["PaddleOCR"]:
    if PaddleOCR is None:
        return None
    try:
        return PaddleOCR(use_angle_cls=True, lang=lang, show_log=False)
    except Exception as exc:
        print(f"初始化 PaddleOCR 失败，将跳过 OCR: {exc}", file=sys.stderr)
        return None


def page_to_ndarray(page: fitz.Page, dpi: int = 200) -> "np.ndarray":
    if np is None:
        raise RuntimeError("缺少 numpy，无法将 PDF 页面转换为 OCR 图像。")

    pix = page.get_pixmap(dpi=dpi, alpha=False)
    channels = 3 if pix.n >= 3 else 1
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if channels == 1:
        return image[:, :, 0]
    return image[:, :, :3]


def extract_text_from_pdf(
    pdf_path: Path, ocr_engine: Optional["PaddleOCR"]
) -> Tuple[str, int, str]:
    texts: List[str] = []
    used_ocr = False

    with fitz.open(pdf_path) as document:
        for page_index, page in enumerate(document, start=1):
            try:
                page_text = page.get_text("text")
            except Exception as exc:
                raise RuntimeError(f"第 {page_index} 页文本提取失败: {exc}") from exc

            normalized_page_text = normalize_text(page_text)
            if normalized_page_text and len(re.sub(r"\s+", "", normalized_page_text)) >= 20:
                texts.append(normalized_page_text)
                continue

            if ocr_engine is None:
                texts.append(normalized_page_text)
                continue

            try:
                page_image = page_to_ndarray(page)
                ocr_result = ocr_engine.ocr(page_image, cls=True)
            except Exception as exc:
                raise RuntimeError(f"第 {page_index} 页 OCR 失败: {exc}") from exc

            page_lines: List[str] = []
            for block in ocr_result or []:
                for line in block or []:
                    if len(line) >= 2 and line[1]:
                        text_piece = str(line[1][0]).strip()
                        if text_piece:
                            page_lines.append(text_piece)
            texts.append("\n".join(page_lines))
            used_ocr = True

        return normalize_text("\n".join(texts)), document.page_count, ("ocr" if used_ocr else "text")


def likely_detail_line(line: str) -> bool:
    if not line:
        return False
    excluded_keywords = (
        "价税合计",
        "合计",
        "开票人",
        "收款人",
        "复核",
        "销售方",
        "购买方",
        "税额",
        "金额",
        "机器编号",
        "校验码",
        "发票代码",
        "发票号码",
    )
    if any(keyword in line for keyword in excluded_keywords):
        return False
    return bool(re.search(r"\d+\.\d{2}\s+(?:\d{1,2}%|免税|不征税|零税率)", line))


def extract_detail_items(text: str, source_file: str) -> List[InvoiceItem]:
    items: List[InvoiceItem] = []
    seen: set[Tuple[str, str, str, str]] = set()
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    for line in lines:
        if not likely_detail_line(line):
            continue
        normalized_line = re.sub(r"\s+", " ", line)
        for pattern in DETAIL_LINE_PATTERNS:
            match = pattern.match(normalized_line)
            if not match:
                continue

            groups = {key: (value or "").strip() for key, value in match.groupdict().items()}
            goods_name = groups["name"].lstrip("*")
            amount = normalize_amount(groups["amount"])
            tax_amount = "" if groups.get("tax_amount") == "***" else normalize_amount(groups.get("tax_amount", ""))
            item_key = (goods_name, amount, groups.get("tax_rate", ""), tax_amount)
            if item_key in seen:
                break

            seen.add(item_key)
            items.append(
                InvoiceItem(
                    source_file=source_file,
                    item_index=len(items) + 1,
                    goods_name=goods_name,
                    model=groups.get("model", ""),
                    unit=groups.get("unit", ""),
                    quantity=groups.get("quantity", ""),
                    unit_price=groups.get("unit_price", ""),
                    amount=amount,
                    tax_rate=groups.get("tax_rate", ""),
                    tax_amount=tax_amount,
                )
            )
            break

    return items


def infer_amounts_from_items(items: Iterable[InvoiceItem]) -> Tuple[str, str]:
    amount_sum = DECIMAL_ZERO
    tax_sum = DECIMAL_ZERO
    has_amount = False
    has_tax = False

    for item in items:
        amount_value = to_decimal(item.amount)
        tax_value = to_decimal(item.tax_amount)
        if amount_value is not None:
            amount_sum += amount_value
            has_amount = True
        if tax_value is not None:
            tax_sum += tax_value
            has_tax = True

    return (
        f"{amount_sum:.2f}" if has_amount else "",
        f"{tax_sum:.2f}" if has_tax else "",
    )


def validate_amounts(record: InvoiceRecord) -> str:
    subtotal = to_decimal(record.amount_without_tax)
    tax = to_decimal(record.tax_amount)
    total = to_decimal(record.total_amount)
    if subtotal is None or tax is None or total is None:
        return "缺少校验金额"

    diff = abs((subtotal + tax) - total)
    if diff <= Decimal("0.01"):
        return "通过"
    return f"不通过: 不含税金额({subtotal:.2f}) + 税额({tax:.2f}) != 价税合计({total:.2f})"


def build_duplicate_key(record: InvoiceRecord) -> str:
    if record.invoice_code and record.invoice_number:
        return f"{record.invoice_code}_{record.invoice_number}"
    fallback_parts = [
        record.invoice_date,
        record.buyer_name,
        record.seller_name,
        record.total_amount,
    ]
    if any(fallback_parts):
        return "|".join(part or "-" for part in fallback_parts)
    return ""


def finalize_records(records: List[InvoiceRecord]) -> None:
    groups: Dict[str, List[InvoiceRecord]] = {}
    for record in records:
        duplicate_key = build_duplicate_key(record)
        if not duplicate_key:
            continue
        groups.setdefault(duplicate_key, []).append(record)

    for duplicate_key, group in groups.items():
        if len(group) <= 1:
            continue
        for record in group:
            record.is_duplicate = True
            record.duplicate_group = duplicate_key
            record.warnings.append("检测到重复发票")

    for record in records:
        record.amount_check = validate_amounts(record)
        if record.amount_check != "通过":
            record.warnings.append(record.amount_check)
        if record.warnings and record.status == "success":
            record.status = "warning"
        record.error_message = "；".join(dict.fromkeys(filter(None, [record.error_message, *record.warnings])))


def extract_invoice_info(pdf_path: Path, ocr_engine: Optional["PaddleOCR"]) -> Tuple[InvoiceRecord, List[InvoiceItem]]:
    try:
        raw_text, page_count, text_source = extract_text_from_pdf(pdf_path, ocr_engine)
        record = InvoiceRecord(
            source_file=pdf_path.name,
            invoice_code=extract_field(raw_text, "invoice_code"),
            invoice_number=extract_field(raw_text, "invoice_number"),
            invoice_date=extract_field(raw_text, "invoice_date"),
            buyer_name=extract_name_by_section(raw_text, "buyer_name") or extract_field(raw_text, "buyer_name"),
            seller_name=extract_name_by_section(raw_text, "seller_name") or extract_field(raw_text, "seller_name"),
            amount_without_tax=extract_field(raw_text, "amount_without_tax"),
            tax_amount=extract_field(raw_text, "tax_amount"),
            total_amount=extract_field(raw_text, "total_amount"),
            page_count=page_count,
            text_source=text_source,
        )

        detail_items = extract_detail_items(raw_text, pdf_path.name)
        inferred_amount, inferred_tax = infer_amounts_from_items(detail_items)
        if not record.amount_without_tax and inferred_amount:
            record.amount_without_tax = inferred_amount
            record.warnings.append("不含税金额由明细汇总推断")
        if not record.tax_amount and inferred_tax:
            record.tax_amount = inferred_tax
            record.warnings.append("税额由明细汇总推断")

        record.detail_count = len(detail_items)
        record.detail_items = json.dumps(
            [
                {
                    "goods_name": item.goods_name,
                    "amount": item.amount,
                    "tax_rate": item.tax_rate,
                    "tax_amount": item.tax_amount,
                }
                for item in detail_items
            ],
            ensure_ascii=False,
        )

        if not any(
            [
                record.invoice_code,
                record.invoice_number,
                record.invoice_date,
                record.buyer_name,
                record.seller_name,
                record.total_amount,
            ]
        ):
            record.status = "warning"
            record.warnings.append("未匹配到核心字段，请检查 PDF 文本质量或 OCR 结果")

        if not detail_items:
            record.warnings.append("未识别到发票明细项")

        return record, detail_items
    except Exception as exc:
        return (
            InvoiceRecord(
                source_file=pdf_path.name,
                status="failed",
                error_message=str(exc),
            ),
            [],
        )


def collect_pdfs(input_dir: Path) -> List[Path]:
    if not input_dir.exists():
        raise FileNotFoundError(f"输入目录不存在: {input_dir}")
    if not input_dir.is_dir():
        raise NotADirectoryError(f"输入路径不是文件夹: {input_dir}")
    pdf_files = sorted(input_dir.glob("*.pdf"))
    if not pdf_files:
        raise FileNotFoundError(f"目录中未找到 PDF 文件: {input_dir}")
    return pdf_files


def save_to_excel(records: List[InvoiceRecord], items: List[InvoiceItem], output_path: Path) -> None:
    records_data = []
    for record in records:
        row = asdict(record)
        row["warnings"] = "；".join(record.warnings)
        records_data.append(row)

    record_df = pd.DataFrame(records_data)
    item_df = pd.DataFrame([asdict(item) for item in items])
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        record_df.to_excel(writer, index=False, sheet_name="发票汇总")
        if not item_df.empty:
            item_df.to_excel(writer, index=False, sheet_name="发票明细")


def print_progress(current: int, total: int, file_name: str) -> None:
    bar_length = 30
    filled = int(bar_length * current / total)
    bar = "#" * filled + "-" * (bar_length - filled)
    print(f"\r[{bar}] {current}/{total} 正在处理: {file_name}", end="", flush=True)
    if current == total:
        print()


def main() -> int:
    args = parse_args()
    input_dir = Path(args.input_dir).expanduser().resolve()
    output_path = Path(args.output).expanduser().resolve()

    try:
        pdf_files = collect_pdfs(input_dir)
    except Exception as exc:
        print(f"初始化失败: {exc}", file=sys.stderr)
        return 1

    ocr_engine = init_ocr_engine(args.lang)
    if ocr_engine is None:
        print("未启用 PaddleOCR，仅处理带文本层的 PDF。")
    else:
        print("PaddleOCR 已启用，扫描件将自动走 OCR。")

    print(f"共找到 {len(pdf_files)} 个 PDF 文件，开始提取...")
    records: List[InvoiceRecord] = []
    all_items: List[InvoiceItem] = []

    for index, pdf_path in enumerate(pdf_files, start=1):
        print_progress(index, len(pdf_files), pdf_path.name)
        record, items = extract_invoice_info(pdf_path, ocr_engine)
        records.append(record)
        all_items.extend(items)

    finalize_records(records)

    try:
        save_to_excel(records, all_items, output_path)
    except Exception as exc:
        print(f"保存 Excel 失败: {exc}", file=sys.stderr)
        return 1

    success_count = sum(record.status == "success" for record in records)
    warning_count = sum(record.status == "warning" for record in records)
    failed_count = sum(record.status == "failed" for record in records)
    duplicate_count = sum(record.is_duplicate for record in records)

    print(f"处理完成，结果已保存到: {output_path}")
    print(
        f"统计信息: 成功 {success_count} 个，警告 {warning_count} 个，失败 {failed_count} 个，重复 {duplicate_count} 个。"
    )
    if warning_count or failed_count:
        print("请重点查看 Excel 中的 status、warnings、amount_check 和 error_message 列。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
