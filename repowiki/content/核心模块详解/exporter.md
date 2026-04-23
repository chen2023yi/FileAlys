# Exporter

<cite>
**引用文件**
- [invoice_processor/exporter.py](file://invoice_processor/exporter.py)
</cite>

## 职责
- 将 `InvoiceRecord` 导出为 Excel/CSV。
- 生成三张表：`成功发票`、`需复核发票`、`采购方汇总`（去重后汇总）。

## 关键功能
- `export_excel(result, output_path)`：写入三张工作表并为复核表着色。
- `_build_buyer_summary_df(invoices)`：按购买方聚合，去重后统计金额。

## 注意点
- 导出时会将内部字段映射为中文表头（见 `COLUMN_LABELS`）。
- 采样环境下 Excel 中文在某些终端会有编码显示问题，但文件内容与结构正常。