# FieldParser

<cite>
**引用文件**
- [invoice_processor/field_parser.py](file://invoice_processor/field_parser.py)
</cite>

## 职责
- 将原始提取文本解析为 `Invoice` 数据模型。
- 兼具规则（`SmartFieldExtractor`）与回退正则（`config.field_patterns`）。
- 负责明细行解析、金额推断、业务规则（个人买方清空税号等）。

## 主要方法
- `build_record(text, source_file, page_count, text_source)`：主入口，返回 `InvoiceRecord` 与明细列表。
- `extract_detail_items(text, source_file)`：解析明细行并去重。
- `normalize_invoice_type(value)`：将简称规范为标准值。

## 重要业务规则
- 若买方名称含“个人”，会清空买方税号。
- 当税额/不含税金额缺失时，会基于明细推断并加入警告。
