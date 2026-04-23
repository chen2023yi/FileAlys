"""Data models and shared exceptions."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
import json
from typing import Any, Dict, List, Optional


class InvoiceProcessingError(Exception):
    """Unified exception used across the invoice processing pipeline."""


class ParseError(InvoiceProcessingError):
    """Raised when a file cannot be parsed, such as broken or encrypted PDFs."""


class ExtractError(InvoiceProcessingError):
    """Raised when extraction succeeds structurally but layout/field parsing is not reliable."""


class ValidationError(InvoiceProcessingError):
    """Raised when parsed data fails business validation and needs review."""


class OCRError(InvoiceProcessingError):
    """Raised when OCR fails after retry."""


DECIMAL_ZERO = Decimal("0.00")


@dataclass
class InvoiceItem:
    """Structured invoice line item."""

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
    confidence: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """Return the full dictionary form of the item."""

        return asdict(self)

    def to_flat_dict(self) -> Dict[str, Any]:
        """Return the flat dictionary form of the item."""

        return self.to_dict()


@dataclass
class Invoice:
    """Structured invoice summary record."""

    source_file: str
    invoice_code: str = ""
    invoice_number: str = ""
    invoice_type: str = ""
    invoice_date: str = ""
    buyer_name: str = ""
    buyer_tax_id: str = ""
    buyer_address: str = ""
    buyer_bank_account: str = ""
    seller_name: str = ""
    seller_tax_id: str = ""
    seller_address: str = ""
    seller_bank_account: str = ""
    project_name: str = ""
    invoice_remark: str = ""
    amount_without_tax: str = ""
    tax_amount: str = ""
    total_amount: str = ""
    items: List[InvoiceItem] = field(default_factory=list)
    source_file_path: str = ""
    text_source: str = ""
    confidence: float = 0.0
    detail_count: int = 0
    detail_items: str = ""
    is_duplicate: bool = False
    duplicate_group: str = ""
    amount_check: str = ""
    buyer_tax_id_check: str = ""
    seller_tax_id_check: str = ""
    date_check: str = ""
    detail_amount_check: str = ""
    detail_tax_check: str = ""
    page_count: int = 0
    status: str = "success"
    error_message: str = ""
    validation_errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Keep compatibility between warnings and validation errors."""

        if self.warnings and not self.validation_errors:
            self.validation_errors = list(self.warnings)
        elif self.validation_errors and not self.warnings:
            self.warnings = list(self.validation_errors)
        elif self.validation_errors and self.warnings:
            merged = list(dict.fromkeys([*self.validation_errors, *self.warnings]))
            self.validation_errors = merged
            self.warnings = list(merged)

    @property
    def total_tax(self) -> str:
        """Alias for tax amount."""

        return self.tax_amount

    @total_tax.setter
    def total_tax(self, value: str) -> None:
        self.tax_amount = value

    @property
    def total_price_tax(self) -> str:
        """Alias for price-tax total."""

        return self.total_amount

    @total_price_tax.setter
    def total_price_tax(self, value: str) -> None:
        self.total_amount = value

    def add_validation_error(self, message: str) -> None:
        """Append a validation error without duplication."""

        if not message:
            return
        if message not in self.validation_errors:
            self.validation_errors.append(message)
        if message not in self.warnings:
            self.warnings.append(message)
        if self.status == "success":
            self.status = "warning"

    def sync_detail_metadata(self) -> None:
        """Sync derived detail fields from the items list."""

        self.detail_count = len(self.items)
        self.detail_items = json.dumps(
            [
                {
                    "goods_name": item.goods_name,
                    "amount": item.amount,
                    "tax_rate": item.tax_rate,
                    "tax_amount": item.tax_amount,
                    "confidence": item.confidence,
                }
                for item in self.items
            ],
            ensure_ascii=False,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Return the full dictionary form, including nested items."""

        data = asdict(self)
        data["items"] = [item.to_dict() for item in self.items]
        return data

    def to_flat_dict(self) -> Dict[str, Any]:
        """Return a flattened dictionary suitable for Excel export."""

        self.sync_detail_metadata()
        return {
            "source_file": self.source_file,
            "source_file_path": self.source_file_path,
            "invoice_number": self.invoice_number,
            "invoice_type": self.invoice_type,
            "invoice_date": self.invoice_date,
            "buyer_name": self.buyer_name,
            "buyer_tax_id": self.buyer_tax_id,
            "buyer_address": self.buyer_address,
            "buyer_bank_account": self.buyer_bank_account,
            "seller_name": self.seller_name,
            "seller_tax_id": self.seller_tax_id,
            "seller_address": self.seller_address,
            "seller_bank_account": self.seller_bank_account,
            "project_name": self.project_name,
            "invoice_remark": self.invoice_remark,
            "amount_without_tax": self.amount_without_tax,
            "tax_amount": self.tax_amount,
            "total_amount": self.total_amount,
            "detail_count": self.detail_count,
            "detail_items": self.detail_items,
            "text_source": self.text_source,
            "confidence": self.confidence,
            "is_duplicate": self.is_duplicate,
            "duplicate_group": self.duplicate_group,
            "amount_check": self.amount_check,
            "buyer_tax_id_check": self.buyer_tax_id_check,
            "seller_tax_id_check": self.seller_tax_id_check,
            "date_check": self.date_check,
            "detail_amount_check": self.detail_amount_check,
            "detail_tax_check": self.detail_tax_check,
            "page_count": self.page_count,
            "status": self.status,
            "error_message": self.error_message,
            "validation_errors": "；".join(self.validation_errors),
        }


InvoiceRecord = Invoice


@dataclass
class FailedFileRecord:
    """Structured failed-file entry for JSON reporting."""

    source_file: str
    source_file_path: str
    error_type: str
    error_message: str

    def to_dict(self) -> Dict[str, Any]:
        """Return dictionary form for JSON output."""

        return asdict(self)


@dataclass
class BatchProcessResult:
    """Structured result of a batch processing run."""

    all_invoices: List[Invoice] = field(default_factory=list)
    success_invoices: List[Invoice] = field(default_factory=list)
    review_invoices: List[Invoice] = field(default_factory=list)
    all_items: List[InvoiceItem] = field(default_factory=list)
    failed_files: List[FailedFileRecord] = field(default_factory=list)
    error_stats: Dict[str, int] = field(default_factory=dict)
    total_files: int = 0
    report_path: str = ""
    failed_json_path: str = ""


if __name__ == "__main__":
    invoice = Invoice(
        source_file="demo.pdf",
        invoice_number="12345678",
        buyer_name="购买方A",
        seller_name="销售方B",
        total_amount="113.00",
        items=[InvoiceItem(source_file="demo.pdf", item_index=1, goods_name="服务费", amount="100.00", tax_amount="13.00")],
    )
    invoice.sync_detail_metadata()
    invoice.add_validation_error("示例校验错误")
    print(invoice.to_dict())
    print(invoice.to_flat_dict())
