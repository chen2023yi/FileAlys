"""Export invoice data to files."""

from __future__ import annotations

from pathlib import Path
from decimal import Decimal, InvalidOperation
from typing import Iterable, List

from openpyxl.styles import PatternFill
import pandas as pd

from .config import AppConfig, DEFAULT_CONFIG
from .data_models import BatchProcessResult, InvoiceProcessingError, InvoiceRecord


class InvoiceExporter:
    """Write invoice results to files."""

    REVIEW_FILL = PatternFill(fill_type="solid", start_color="FFC7CE", end_color="FFC7CE")
    COLUMN_LABELS = {
        "source_file": "文件名",
        "source_file_path": "文件路径",
        "invoice_number": "发票号码",
        "invoice_type": "发票种类",
        "invoice_date": "开票日期",
        "buyer_name": "购买方名称",
        "buyer_tax_id": "购买方纳税人识别号",
        "buyer_address": "购买方地址电话",
        "buyer_bank_account": "购买方开户行及账号",
        "seller_name": "销售方名称",
        "seller_tax_id": "销售方纳税人识别号",
        "seller_address": "销售方地址电话",
        "seller_bank_account": "销售方开户行及账号",
        "project_name": "项目名称",
        "invoice_remark": "发票备注",
        "amount_without_tax": "不含税金额",
        "tax_amount": "税额",
        "total_amount": "价税合计",
        "detail_count": "明细条数",
        "detail_items": "明细JSON",
        "text_source": "文本来源",
        "confidence": "置信度",
        "is_duplicate": "是否重复",
        "duplicate_group": "重复分组",
        "amount_check": "金额校验",
        "buyer_tax_id_check": "购买方税号校验",
        "seller_tax_id_check": "销售方税号校验",
        "date_check": "日期校验",
        "detail_amount_check": "明细金额校验",
        "detail_tax_check": "明细税额校验",
        "page_count": "页数",
        "status": "状态",
        "error_message": "错误信息",
        "validation_errors": "校验错误",
    }

    def __init__(self, config: AppConfig = DEFAULT_CONFIG) -> None:
        self.config = config

    def _to_rows(self, invoices: Iterable[InvoiceRecord]) -> List[dict]:
        """Flatten invoice rows for export."""

        return [invoice.to_flat_dict() for invoice in invoices]

    def _to_chinese_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Rename dataframe columns to Chinese labels."""

        if df.empty:
            return df
        return df.rename(columns=self.COLUMN_LABELS)

    def _deduplicate_for_stats(self, invoices: Iterable[InvoiceRecord]) -> List[InvoiceRecord]:
        """Keep one invoice per duplicate group for statistics/summary."""

        selected: List[InvoiceRecord] = []
        seen_groups: set[str] = set()
        for invoice in invoices:
            group = (invoice.duplicate_group or "").strip()
            if group:
                if group in seen_groups:
                    continue
                seen_groups.add(group)
            selected.append(invoice)
        return selected

    def _to_decimal(self, value: str) -> Decimal:
        """Safe decimal conversion for amount fields."""

        if not value:
            return Decimal("0.00")
        try:
            cleaned = str(value).replace(",", "").replace("¥", "").replace("￥", "").strip()
            return Decimal(cleaned)
        except (InvalidOperation, ValueError):
            return Decimal("0.00")

    def _build_buyer_summary_df(self, invoices: Iterable[InvoiceRecord]) -> pd.DataFrame:
        """Build buyer-level summary with duplicate-aware counting."""

        deduped = self._deduplicate_for_stats(invoices)
        stats: dict[str, dict[str, Decimal | int]] = {}

        for invoice in deduped:
            buyer = (invoice.buyer_name or "").strip() or "未识别购买方"
            if buyer not in stats:
                stats[buyer] = {
                    "发票数量": 0,
                    "不含税金额合计": Decimal("0.00"),
                    "税额合计": Decimal("0.00"),
                    "价税合计": Decimal("0.00"),
                }

            stats[buyer]["发票数量"] = int(stats[buyer]["发票数量"]) + 1
            stats[buyer]["不含税金额合计"] = stats[buyer]["不含税金额合计"] + self._to_decimal(invoice.amount_without_tax)
            stats[buyer]["税额合计"] = stats[buyer]["税额合计"] + self._to_decimal(invoice.tax_amount)
            stats[buyer]["价税合计"] = stats[buyer]["价税合计"] + self._to_decimal(invoice.total_amount)

        rows = []
        for buyer, values in stats.items():
            rows.append(
                {
                    "购买方名称": buyer,
                    "发票数量(去重后)": int(values["发票数量"]),
                    "不含税金额合计": f"{values['不含税金额合计']:.2f}",
                    "税额合计": f"{values['税额合计']:.2f}",
                    "价税合计": f"{values['价税合计']:.2f}",
                }
            )

        if not rows:
            return pd.DataFrame(columns=["购买方名称", "发票数量(去重后)", "不含税金额合计", "税额合计", "价税合计"])

        df = pd.DataFrame(rows)
        return df.sort_values(by=["价税合计", "购买方名称"], ascending=[False, True])

    def export_excel(self, result: BatchProcessResult, output_path: Path) -> None:
        """Export successful and review invoices to separate sheets."""

        success_df = self._to_chinese_columns(pd.DataFrame(self._to_rows(result.success_invoices)))
        review_df = self._to_chinese_columns(pd.DataFrame(self._to_rows(result.review_invoices)))
        summary_df = self._build_buyer_summary_df(result.all_invoices)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
                success_df.to_excel(writer, index=False, sheet_name="成功发票")
                review_df.to_excel(writer, index=False, sheet_name="需复核发票")
                summary_df.to_excel(writer, index=False, sheet_name="采购方汇总")

                review_sheet = writer.book["需复核发票"]
                if review_sheet.max_row > 1:
                    for row in review_sheet.iter_rows(min_row=2, max_row=review_sheet.max_row):
                        for cell in row:
                            cell.fill = self.REVIEW_FILL
        except Exception as exc:
            raise InvoiceProcessingError(f"导出 Excel 失败: {exc}") from exc

    def export_csv(self, records: List[InvoiceRecord], output_path: Path) -> None:
        """Export invoice summaries to CSV."""

        try:
            self._to_chinese_columns(pd.DataFrame(self._to_rows(records))).to_csv(
                output_path,
                index=False,
                encoding="utf-8-sig",
            )
        except Exception as exc:
            raise InvoiceProcessingError(f"导出 CSV 失败: {exc}") from exc
