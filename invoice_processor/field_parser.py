"""Parse invoice fields and detail items from extracted text."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Dict, Iterable, List, Optional, Tuple

from .config import AppConfig, DEFAULT_CONFIG
from .data_models import DECIMAL_ZERO, InvoiceItem, InvoiceRecord
from .smart_field_extractor import SmartFieldExtractor


class FieldParser:
    """Extract structured invoice data from text."""

    def __init__(self, config: AppConfig = DEFAULT_CONFIG) -> None:
        self.config = config
        self.smart_extractor = SmartFieldExtractor()

    def normalize_text(self, text: str) -> str:
        """Normalize whitespace and common OCR artifacts."""

        replacements = {
            "\u3000": " ",
            "\xa0": " ",
            "\r": "\n",
            "￥": "¥",
        }
        for old, new in replacements.items():
            text = text.replace(old, new)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"[ ]*\n[ ]*", "\n", text)
        text = re.sub(r"\n{2,}", "\n", text)
        return text.strip()

    def normalize_date(self, value: str) -> str:
        """Normalize dates into YYYY-MM-DD."""

        value = value.strip()
        value = value.replace("年", "-").replace("月", "-").replace("日", "")
        value = value.replace("/", "-").replace(".", "-")
        parts = [part for part in value.split("-") if part]
        if len(parts) == 3:
            year, month, day = parts
            return f"{year}-{int(month):02d}-{int(day):02d}"
        return value

    def normalize_amount(self, value: str) -> str:
        """Normalize monetary values to 2 decimal places."""

        cleaned = value.replace(",", "").replace(" ", "").replace("¥", "").strip()
        try:
            return f"{Decimal(cleaned):.2f}"
        except (InvalidOperation, ValueError):
            return cleaned

    def clean_name(self, value: str) -> str:
        """Remove trailing tax ID/address content from names."""

        value = value.strip()
        value = re.split(
            r"\s+(?:纳税人识别号|统一社会信用代码|税号|地址、电话|开户行及账号)\s*[:：]?",
            value,
        )[0]
        return value.strip(" :：")

    def normalize_invoice_type(self, value: str) -> str:
        """Normalize invoice type aliases into canonical labels."""

        compact = (value or "").strip().replace(" ", "")
        if not compact:
            return ""
        if "专用发票" in compact:
            return "增值税专用发票"
        if "普通发票" in compact:
            return "增值税普通发票"
        return compact

    def to_decimal(self, value: str) -> Optional[Decimal]:
        """Convert a string to Decimal if possible."""

        if not value:
            return None
        try:
            return Decimal(value)
        except (InvalidOperation, ValueError):
            return None

    def extract_field(self, text: str, field_name: str) -> str:
        """Extract a single field with configured regexes."""

        # 检查字段名是否存在，避免KeyError
        if field_name not in self.config.field_patterns:
            return ""
        
        for pattern in self.config.field_patterns[field_name]:
            match = pattern.search(text)
            if match:
                value = match.group(1).strip()
                if field_name == "invoice_date":
                    return self.normalize_date(value)
                if field_name in {"amount_without_tax", "tax_amount", "total_amount"}:
                    return self.normalize_amount(value)
                if field_name in {"buyer_name", "seller_name"}:
                    return self.clean_name(value)
                return value
        return ""

    def extract_name_by_section(self, text: str, field_name: str) -> str:
        """Extract names from broader buyer/seller sections."""

        pattern = self.config.section_patterns.get(field_name)
        if pattern is None:
            return ""
        try:
            match = pattern.search(text)
            return self.clean_name(match.group(1)) if match else ""
        except Exception:
            return ""

    def likely_detail_line(self, line: str) -> bool:
        """Check whether a line resembles a detail row."""

        if not line:
            return False
        if any(keyword in line for keyword in self.config.excluded_detail_keywords):
            return False
        return bool(re.search(r"\d+\.\d{2}\s+(?:\d{1,2}%|免税|不征税|零税率)", line))

    def extract_detail_items(self, text: str, source_file: str) -> List[InvoiceItem]:
        """Extract line items from invoice text."""

        items: List[InvoiceItem] = []
        seen: set[Tuple[str, str, str, str]] = set()
        lines = [line.strip() for line in text.splitlines() if line.strip()]

        for line in lines:
            if not self.likely_detail_line(line):
                continue
            normalized_line = re.sub(r"\s+", " ", line)
            for pattern in self.config.detail_line_patterns:
                match = pattern.match(normalized_line)
                if not match:
                    continue
                groups = {key: (value or "").strip() for key, value in match.groupdict().items()}
                goods_name = groups["name"].lstrip("*")
                amount = self.normalize_amount(groups["amount"])
                tax_amount = (
                    ""
                    if groups.get("tax_amount") == "***"
                    else self.normalize_amount(groups.get("tax_amount", ""))
                )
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

    def infer_amounts_from_items(self, items: Iterable[InvoiceItem]) -> Tuple[str, str]:
        """Infer subtotal and tax from detail items."""

        amount_sum = DECIMAL_ZERO
        tax_sum = DECIMAL_ZERO
        has_amount = False
        has_tax = False
        for item in items:
            amount_value = self.to_decimal(item.amount)
            tax_value = self.to_decimal(item.tax_amount)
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

    def build_record(self, text: str, source_file: str, page_count: int, text_source: str) -> Tuple[InvoiceRecord, List[InvoiceItem]]:
        """Build an invoice record and its details from raw text."""

        normalized_text = self.normalize_text(text)
        items = self.extract_detail_items(normalized_text, source_file)
        
        # Use smart extractor first for better field recognition
        smart_fields = self.smart_extractor.extract_all_fields(normalized_text)
        project_name = smart_fields.get("project_name") or "；".join(
            list(dict.fromkeys([item.goods_name for item in items if item.goods_name]))
        )
        
        # Build record with smart extraction + fallback to traditional extraction
        record = InvoiceRecord(
            source_file=source_file,
            invoice_code=smart_fields.get("invoice_code") or self.extract_field(normalized_text, "invoice_code"),
            invoice_number=smart_fields.get("invoice_number") or self.extract_field(normalized_text, "invoice_number"),
            invoice_type=self.normalize_invoice_type(
                smart_fields.get("invoice_type") or self.extract_field(normalized_text, "invoice_type")
            ),
            invoice_date=smart_fields.get("invoice_date") or self.extract_field(normalized_text, "invoice_date"),
            buyer_name=smart_fields.get("buyer_name") or self.extract_name_by_section(normalized_text, "buyer_name")
            or self.extract_field(normalized_text, "buyer_name"),
            buyer_tax_id=smart_fields.get("buyer_tax_id") or self.extract_field(normalized_text, "buyer_tax_id"),
            seller_name=smart_fields.get("seller_name") or self.extract_name_by_section(normalized_text, "seller_name")
            or self.extract_field(normalized_text, "seller_name"),
            seller_tax_id=smart_fields.get("seller_tax_id") or self.extract_field(normalized_text, "seller_tax_id"),
            project_name=project_name,
            invoice_remark=smart_fields.get("invoice_remark") or self.extract_field(normalized_text, "invoice_remark"),
            amount_without_tax=smart_fields.get("amount_without_tax") or self.extract_field(normalized_text, "amount_without_tax"),
            tax_amount=smart_fields.get("tax_amount") or self.extract_field(normalized_text, "tax_amount"),
            total_amount=smart_fields.get("total_amount") or self.extract_field(normalized_text, "total_amount"),
            items=items,
            detail_count=len(items),
            text_source=text_source,
            page_count=page_count,
        )

        # Business rule: buyer can be personal and may have no tax ID.
        buyer_name_compact = (record.buyer_name or "").replace(" ", "")
        if "个人" in buyer_name_compact:
            record.buyer_tax_id = ""

        # If both tax IDs are identical and buyer is personal, keep seller tax ID only.
        if record.buyer_tax_id and record.seller_tax_id and record.buyer_tax_id == record.seller_tax_id:
            if "个人" in buyer_name_compact:
                record.buyer_tax_id = ""

        inferred_amount, inferred_tax = self.infer_amounts_from_items(items)
        if not record.amount_without_tax and inferred_amount:
            record.amount_without_tax = inferred_amount
            record.warnings.append("不含税金额由明细汇总推断")
        if not record.tax_amount and inferred_tax:
            record.tax_amount = inferred_tax
            record.warnings.append("税额由明细汇总推断")
        if not items:
            record.warnings.append("未识别到发票明细项")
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
        record.detail_items = json.dumps(
            [
                {
                    "goods_name": item.goods_name,
                    "amount": item.amount,
                    "tax_rate": item.tax_rate,
                    "tax_amount": item.tax_amount,
                    "confidence": item.confidence,
                }
                for item in items
            ],
            ensure_ascii=False,
        )
        record.sync_detail_metadata()
        return record, items
