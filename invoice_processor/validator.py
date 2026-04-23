"""Data validation helpers."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Dict, Iterable, List, Optional

from .config import AppConfig, DEFAULT_CONFIG
from .data_models import Invoice, InvoiceItem, InvoiceRecord


USCC_BASE_CODE = "0123456789ABCDEFGHJKLMNPQRTUWXY"
USCC_CHAR_MAP = {char: index for index, char in enumerate(USCC_BASE_CODE)}
USCC_WEIGHTS = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
ORG_CODE_CHAR_MAP = {**{str(num): num for num in range(10)}, **{chr(ord("A") + i): 10 + i for i in range(26)}}
ORG_CODE_WEIGHTS = [3, 7, 9, 10, 5, 8, 4, 2]
RESIDENT_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
RESIDENT_ID_CHECK_CODES = "10X98765432"


class InvoiceValidator:
    """Validate parsed invoice fields."""

    def __init__(self, config: AppConfig = DEFAULT_CONFIG) -> None:
        self.config = config

    def to_decimal(self, value: str) -> Optional[Decimal]:
        """Convert a string to Decimal if possible."""

        if not value:
            return None
        try:
            return Decimal(str(value).replace(",", "").replace(" ", "").replace("¥", ""))
        except (InvalidOperation, ValueError):
            return None

    def validate_amounts(self, invoice: Invoice) -> str:
        """Validate whether subtotal plus tax equals total price-tax amount."""

        subtotal = self.to_decimal(invoice.amount_without_tax)
        tax = self.to_decimal(invoice.total_tax)
        total = self.to_decimal(invoice.total_price_tax)
        if subtotal is None or tax is None or total is None:
            return "金额验算失败: 缺少不含税金额、税额或价税合计"
        diff = abs((subtotal + tax) - total)
        return "通过" if diff <= Decimal("0.01") else (
            f"金额验算失败: 不含税金额({subtotal:.2f}) + 税额({tax:.2f}) != 价税合计({total:.2f})"
        )

    def validate_detail_totals(self, invoice: Invoice) -> Dict[str, str]:
        """Validate detail sums against invoice totals."""

        amount_sum = Decimal("0.00")
        tax_sum = Decimal("0.00")
        has_amount = False
        has_tax = False

        for item in invoice.items:
            amount_value = self.to_decimal(item.amount)
            tax_value = self.to_decimal(item.tax_amount)
            if amount_value is not None:
                amount_sum += amount_value
                has_amount = True
            if tax_value is not None:
                tax_sum += tax_value
                has_tax = True

        subtotal = self.to_decimal(invoice.amount_without_tax)
        total_tax = self.to_decimal(invoice.total_tax)
        amount_result = "通过"
        tax_result = "通过"

        if has_amount and subtotal is not None:
            if abs(amount_sum - subtotal) > Decimal("0.01"):
                amount_result = f"明细金额校验失败: 明细金额之和({amount_sum:.2f}) != 合计金额({subtotal:.2f})"
        elif invoice.items:
            amount_result = "明细金额校验失败: 缺少明细金额或合计金额"

        if has_tax and total_tax is not None:
            if abs(tax_sum - total_tax) > Decimal("0.01"):
                tax_result = f"明细税额校验失败: 明细税额之和({tax_sum:.2f}) != 合计税额({total_tax:.2f})"
        elif invoice.items:
            tax_result = "明细税额校验失败: 缺少明细税额或合计税额"

        return {"detail_amount_check": amount_result, "detail_tax_check": tax_result}

    def _validate_org_code_checksum(self, org_code: str) -> bool:
        """Validate the checksum of a 9-char organization code."""

        if not re.fullmatch(r"[0-9A-Z]{8}[0-9X]", org_code):
            return False
        total = 0
        for index, char in enumerate(org_code[:8]):
            if char not in ORG_CODE_CHAR_MAP:
                return False
            total += ORG_CODE_CHAR_MAP[char] * ORG_CODE_WEIGHTS[index]
        check_value = 11 - (total % 11)
        expected = "X" if check_value == 10 else "0" if check_value == 11 else str(check_value)
        return org_code[-1] == expected

    def _validate_uscc_checksum(self, code: str) -> bool:
        """Validate the checksum of an 18-char unified social credit code."""

        if not re.fullmatch(r"[0-9A-HJ-NPQRTUWXY]{18}", code):
            return False
        total = 0
        for index, char in enumerate(code[:17]):
            total += USCC_CHAR_MAP[char] * USCC_WEIGHTS[index]
        logic_check_code = (31 - total % 31) % 31
        return code[-1] == USCC_BASE_CODE[logic_check_code]

    def _validate_resident_id_checksum(self, code: str) -> bool:
        """Validate an 18-digit Chinese resident ID checksum."""

        if not re.fullmatch(r"\d{17}[0-9X]", code):
            return False
        total = sum(int(char) * weight for char, weight in zip(code[:17], RESIDENT_ID_WEIGHTS))
        expected = RESIDENT_ID_CHECK_CODES[total % 11]
        return code[-1] == expected

    def validate_tax_id(self, tax_id: str) -> str:
        """Validate taxpayer identification numbers of 15/18/20 chars."""

        if not tax_id:
            return "缺失"
        normalized = tax_id.strip().upper()
        if len(normalized) not in {15, 18, 20}:
            return "税号校验失败: 长度必须为15/18/20位"

        if len(normalized) == 15:
            if not normalized.isdigit():
                return "税号校验失败: 15位税号必须为数字"
            return "通过" if self._validate_org_code_checksum(normalized[-9:]) else "税号校验失败: 15位税号校验码错误"

        if len(normalized) == 18:
            if self._validate_uscc_checksum(normalized) or self._validate_resident_id_checksum(normalized):
                return "通过"
            return "税号校验失败: 18位税号校验码错误"

        if not re.fullmatch(r"[0-9A-Z]{20}", normalized):
            return "税号校验失败: 20位税号格式异常"
        first_eighteen = normalized[:18]
        if re.fullmatch(r"\d{17}[0-9X]", first_eighteen):
            return "通过" if self._validate_resident_id_checksum(first_eighteen) else "税号校验失败: 20位税号前18位证件校验码错误"
        return "通过"

    def normalize_date(self, value: str) -> str:
        """Normalize dates into YYYY-MM-DD when possible."""

        normalized = value.strip()
        normalized = normalized.replace("年", "-").replace("月", "-").replace("日", "")
        normalized = normalized.replace("/", "-").replace(".", "-")
        parts = [part for part in normalized.split("-") if part]
        if len(parts) == 3 and all(part.isdigit() for part in parts):
            year, month, day = parts
            return f"{year}-{int(month):02d}-{int(day):02d}"
        return normalized

    def validate_date(self, value: str) -> str:
        """Validate invoice date format and ensure it is not in the future."""

        if not value:
            return "日期校验失败: 缺失"
        normalized = self.normalize_date(value)
        try:
            date_obj = datetime.strptime(normalized, "%Y-%m-%d").date()
        except ValueError:
            return "日期校验失败: 格式异常，应为 YYYY-MM-DD"
        if not (self.config.date_range[0] <= date_obj.year <= self.config.date_range[1]):
            return "日期校验失败: 超出允许年份范围"
        if date_obj > date.today():
            return "日期校验失败: 不能是未来日期"
        return "通过"

    def validate_required_fields(self, invoice: Invoice) -> List[str]:
        """Validate mandatory invoice fields."""

        missing_fields = []
        required_map = {
            "invoice_number": "发票号码",
            "invoice_date": "开票日期",
            "buyer_name": "购买方名称",
            "seller_name": "销售方名称",
            "total_amount": "价税合计",
        }
        for attr_name, label in required_map.items():
            if not getattr(invoice, attr_name, "").strip():
                missing_fields.append(f"必填项缺失: {label}")
        return missing_fields

    def detect_duplicates(self, invoices: Iterable[Invoice]) -> None:
        """Mark duplicate invoices by configured key combinations."""

        groups: Dict[str, List[Invoice]] = {}
        for invoice in invoices:
            if invoice.invoice_code and invoice.invoice_number:
                key = f"code_number::{invoice.invoice_code}_{invoice.invoice_number}"
            elif invoice.invoice_number and invoice.invoice_date and invoice.total_amount:
                key = f"number_date_amount::{invoice.invoice_number}_{invoice.invoice_date}_{invoice.total_amount}"
            else:
                key = ""
            if key:
                groups.setdefault(key, []).append(invoice)

        for key, grouped_invoices in groups.items():
            if len(grouped_invoices) <= 1:
                continue
            for invoice in grouped_invoices:
                invoice.is_duplicate = True
                invoice.duplicate_group = key
                invoice.add_validation_error(f"重复发票: 命中组合 {key}")

    def validate_record(self, invoice: Invoice) -> Invoice:
        """Apply all validations to a single invoice in place."""

        invoice.invoice_date = self.normalize_date(invoice.invoice_date) if invoice.invoice_date else invoice.invoice_date
        invoice.sync_detail_metadata()

        invoice.amount_check = self.validate_amounts(invoice)
        if invoice.amount_check != "通过":
            invoice.add_validation_error(invoice.amount_check)

        invoice.buyer_tax_id_check = self.validate_tax_id(invoice.buyer_tax_id)
        if invoice.buyer_tax_id and invoice.buyer_tax_id_check != "通过":
            invoice.add_validation_error(f"购买方税号异常: {invoice.buyer_tax_id_check}")

        invoice.seller_tax_id_check = self.validate_tax_id(invoice.seller_tax_id)
        if invoice.seller_tax_id and invoice.seller_tax_id_check != "通过":
            invoice.add_validation_error(f"销售方税号异常: {invoice.seller_tax_id_check}")

        invoice.date_check = self.validate_date(invoice.invoice_date)
        if invoice.date_check != "通过":
            invoice.add_validation_error(invoice.date_check)

        detail_checks = self.validate_detail_totals(invoice)
        invoice.detail_amount_check = detail_checks["detail_amount_check"]
        invoice.detail_tax_check = detail_checks["detail_tax_check"]
        if invoice.detail_amount_check != "通过":
            invoice.add_validation_error(invoice.detail_amount_check)
        if invoice.detail_tax_check != "通过":
            invoice.add_validation_error(invoice.detail_tax_check)

        for error_message in self.validate_required_fields(invoice):
            invoice.add_validation_error(error_message)

        invoice.error_message = "；".join(dict.fromkeys(filter(None, [invoice.error_message, *invoice.validation_errors])))
        return invoice

    def validate_records(self, invoices: Iterable[Invoice]) -> List[Invoice]:
        """Validate multiple invoices and run duplicate detection."""

        normalized_invoices = [self.validate_record(invoice) for invoice in invoices]
        self.detect_duplicates(normalized_invoices)
        for invoice in normalized_invoices:
            invoice.error_message = "；".join(dict.fromkeys(filter(None, [invoice.error_message, *invoice.validation_errors])))
        return normalized_invoices


if __name__ == "__main__":
    validator = InvoiceValidator()
    invoice = InvoiceRecord(
        source_file="demo.pdf",
        invoice_date="2024年01月02日",
        invoice_number="12345678",
        buyer_name="购买方A",
        seller_name="销售方B",
        buyer_tax_id="91350100M000100Y43",
        seller_tax_id="91350100M000100Y43",
        amount_without_tax="100.00",
        tax_amount="13.00",
        total_amount="113.00",
        items=[
            InvoiceItem(source_file="demo.pdf", item_index=1, goods_name="服务费", amount="100.00", tax_amount="13.00")
        ],
    )
    print(validator.validate_record(invoice).to_flat_dict())
