# SmartFieldExtractor

<cite>
**引用文件**
- [invoice_processor/smart_field_extractor.py](file://invoice_processor/smart_field_extractor.py)
</cite>

## 职责
- 规则优先的字段抽取器，处理版式不规范、竖排文本碎片等情况。
- 提供 `extract_all_fields(text)` 入口，返回字典形式字段。

## 主要方法
- `normalize_text_for_parsing(text)`：规范换行与竖排文本。
- `extract_invoice_type(text)`：识别“增值税专用发票 / 增值税普通发票”及简称。
- `extract_buyer_seller_name(text, field_type)`：购买方/销售方名称解析，支持数字化（每字一行）场景回补。
- `extract_tax_id_by_section(text, field_type)`：在购买/销售区块附近寻找税号。
- `extract_amounts(text)`：多策略抽取不含税/税额/总额并做补充计算。

## 扩展点
- 增加语言/区域规则
- 将 pattern 配置化以动态热更新
