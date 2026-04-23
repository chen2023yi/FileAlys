"""Smart invoice field extractor with multi-strategy approach."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Tuple


class SmartFieldExtractor:
    """
    Advanced field extraction with multiple strategies:
    1. Normalize text (remove excessive line breaks)
    2. Context-aware extraction (find keywords and nearby content)
    3. Flexible pattern matching
    4. Amount detection with fuzzy matching
    """

    CONTEXT_KEYWORDS = (
        "发票",
        "增值税",
        "电子发票",
        "发票号码",
        "开票日期",
        "价税合计",
    )
    INVOICE_TYPE_PATTERNS = (
        r"电子发票\s*[（(]\s*(增值税专用发票|增值税普通发票|专用发票|普通发票)\s*[)）]",
        r"(增值税专用发票|增值税普通发票)",
    )
    ABBR_TYPE_PATTERNS = (r"专用发票", r"普通发票")

    def __init__(self):
        pass

    def normalize_text_for_parsing(self, text: str) -> str:
        """
        Normalize text that might be extracted vertically or with excessive breaks.
        
        Example:
            "购\n买\n方\n名\n称：ABC公司" -> "购买方名称：ABC公司"
        """
        # Merge only clear vertical-text sequences: consecutive 1-char Chinese lines.
        # This avoids over-merging normal content lines.
        lines = text.split('\n')
        normalized_lines: List[str] = []
        i = 0
        while i < len(lines):
            line = lines[i].strip()
            if len(line) == 1 and re.match(r'[一-龥]', line):
                merged = line
                j = i + 1
                while j < len(lines):
                    nxt = lines[j].strip()
                    if len(nxt) == 1 and re.match(r'[一-龥]', nxt):
                        merged += nxt
                        j += 1
                    else:
                        break
                if len(merged) >= 3:
                    normalized_lines.append(merged)
                    i = j
                    continue
            if line:
                normalized_lines.append(line)
            i += 1
        text = '\n'.join(normalized_lines)
        
        # Normalize whitespace and special characters
        replacements = {
            "\u3000": " ",      # Full-width space
            "\xa0": " ",        # Non-breaking space
            "\r": "\n",         # Normalize line endings
            "￥": "¥",           # Normalize currency symbol
        }
        for old, new in replacements.items():
            text = text.replace(old, new)
        
        # Remove excessive spaces and newlines
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"[ ]*\n[ ]*", "\n", text)
        text = re.sub(r"\n{2,}", "\n", text)
        
        return text.strip()

    def extract_invoice_type(self, text: str) -> str:
        """Extract invoice type: 增值税专用发票 or 增值税普通发票."""
        for pattern in self.INVOICE_TYPE_PATTERNS:
            match = re.search(pattern, text)
            if match:
                return self._normalize_invoice_type(match.group(1))

        # Fallback: match abbreviations only when they appear near invoice context.
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        for idx, line in enumerate(lines):
            if not any(re.search(pattern, line) for pattern in self.ABBR_TYPE_PATTERNS):
                continue
            window = "\n".join(lines[max(0, idx - 3): min(len(lines), idx + 4)])
            if any(keyword in window for keyword in self.CONTEXT_KEYWORDS):
                abbr_match = re.search(r"(专用发票|普通发票)", line)
                if abbr_match:
                    return self._normalize_invoice_type(abbr_match.group(1))

        # Last fallback: locate the first type keyword in reading order.
        candidates: List[Tuple[int, str]] = []
        for pattern in [r"增值税专用发票", r"增值税普通发票", *self.ABBR_TYPE_PATTERNS]:
            m = re.search(pattern, text)
            if m:
                candidates.append((m.start(), self._normalize_invoice_type(m.group(0))))
        if candidates:
            candidates.sort(key=lambda x: x[0])
            return candidates[0][1]
        return ""

    def _normalize_invoice_type(self, value: str) -> str:
        """Normalize invoice type aliases to canonical Chinese values."""
        raw = (value or "").strip().replace(" ", "")
        if not raw:
            return ""
        if "专用发票" in raw:
            return "增值税专用发票"
        if "普通发票" in raw:
            return "增值税普通发票"
        return raw

    def extract_buyer_seller_name(self, text: str, field_type: str) -> str:
        """
        Extract buyer or seller name with multiple strategies.
        Handles both formats:
        1. "名称：公司名" (inline, normal format)
        2. "名 称:" on one line, company name on next lines (digital format)
        
        Args:
            text: Full text
            field_type: "buyer" or "seller"
        """
        lines = [line.strip() for line in text.split('\n') if line.strip()]
        if not lines:
            return ""

        section_keywords = {
            "buyer": ["购买方信息", "购买方", "买方信息", "买方"],
            "seller": ["销售方信息", "销售方", "卖方信息", "卖方"],
        }

        def is_name_label(line: str) -> bool:
            return bool(
                re.match(r'^\s*名\s*称\s*[:：]?\s*$', line)
                or re.match(r'^\s*名\s*称\s*[:：].*$', line)
            )

        def is_noise(line: str) -> bool:
            compact = line.replace(" ", "")
            noise_words = [
                "统一社会信用代码", "纳税人识别号", "税号", "项目名称", "规格型号", "单位",
                "数量", "单价", "金额", "税率", "税额", "电子发票", "发票号码", "开票日期",
                "价税合计", "合计", "备注", "开票人"
            ]
            return any(w in compact for w in noise_words)

        # Primary rule: find section -> nearest 名称 -> content after 名称
        section_idx = -1
        for i, line in enumerate(lines):
            if any(k in line for k in section_keywords.get(field_type, [])):
                section_idx = i
                break

        # Digital layout fallback (single merged section header):
        # "销售方信息购买方信息" + the last "名称" block holds both names in order.
        merged_section_line = ""
        for line in lines:
            if "销售方信息" in line and "购买方信息" in line:
                merged_section_line = line
                break

        if merged_section_line:
            label_indexes = [i for i, line in enumerate(lines) if is_name_label(line)]
            if label_indexes:
                start = label_indexes[-1] + 1
                values: List[str] = []
                for i in range(start, min(start + 20, len(lines))):
                    candidate = lines[i]
                    if not candidate or is_noise(candidate):
                        continue
                    if candidate.startswith('*'):
                        continue
                    if re.fullmatch(r'[A-Z0-9\-]+', candidate):
                        continue
                    values.append(self._clean_entity_name(candidate))
                    if len(values) >= 2:
                        break

                if len(values) >= 2:
                    seller_first = merged_section_line.find("销售方信息") < merged_section_line.find("购买方信息")
                    if seller_first:
                        return values[1] if field_type == "buyer" else values[0]
                    return values[0] if field_type == "buyer" else values[1]

        if section_idx >= 0:
            search_end = min(len(lines), section_idx + 35)
            name_line_idx = -1
            for i in range(section_idx, search_end):
                if is_name_label(lines[i]):
                    name_line_idx = i
                    break

            if name_line_idx >= 0:
                same_line = lines[name_line_idx]
                same_match = re.search(r'^\s*(?:名\s*称)\s*[:：]\s*(.+)$', same_line)
                if same_match:
                    return self._clean_entity_name(same_match.group(1))

                for i in range(name_line_idx + 1, min(name_line_idx + 20, len(lines))):
                    candidate = lines[i]
                    if not candidate or is_noise(candidate):
                        continue
                    if is_name_label(candidate):
                        continue
                    if re.match(r'^\s*名\s*称\s*[:：]?\s*$', candidate):
                        continue
                    if re.match(r'^\s*[^\u4e00-\u9fa5A-Za-z0-9]*[:：]\s*$', candidate):
                        continue
                    if candidate.startswith('*'):
                        continue
                    if re.fullmatch(r'[A-Z0-9\-]+', candidate):
                        continue
                    return self._clean_entity_name(candidate)

        # Fallback for digital layout: use company-like lines and section order.
        candidates = []
        for i, line in enumerate(lines):
            if is_noise(line):
                continue
            if line.startswith('*'):
                continue
            if any(ind in line for ind in ["有限公司", "有限责任", "公司", "集团", "中心", "工厂"]):
                candidates.append((i, self._clean_entity_name(line)))

        if len(candidates) >= 2:
            section_line = ""
            for line in lines:
                if "销售方信息" in line and "购买方信息" in line:
                    section_line = line
                    break

            # If section line contains both and seller appears first, map first->seller second->buyer.
            if section_line and section_line.find("销售方信息") < section_line.find("购买方信息"):
                return candidates[1][1] if field_type == "buyer" else candidates[0][1]

            # Default map by natural order: buyer first, seller second.
            return candidates[0][1] if field_type == "buyer" else candidates[1][1]

        if len(candidates) == 1:
            return candidates[0][1]

        return ""

    def extract_invoice_number(self, text: str) -> str:
        """Extract invoice number with multiple patterns."""
        patterns = [
            r"(?:发票号码|票据号码)\s*[:：]?\s*(\d{8,20})",
            r"(?:发票号)\s*[:：]?\s*(\d{8,20})",
        ]
        
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                value = match.group(1).strip()
                if 8 <= len(value) <= 20 and value.isdigit():
                    return value

        # Fallback: if number is on the next line after "发票号码"
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        for i, line in enumerate(lines):
            if "发票号码" in line or "票据号码" in line or "发票号" in line:
                for j in range(i + 1, min(i + 80, len(lines))):
                    candidate = lines[j]
                    if re.fullmatch(r"\d{8,20}", candidate):
                        return candidate

        # Fallback: invoice number usually appears before a date line.
        for i in range(0, len(lines) - 1):
            if re.fullmatch(r"\d{8,20}", lines[i]) and re.search(r"\d{4}年\d{1,2}月\d{1,2}日", lines[i + 1]):
                return lines[i]
        
        return ""

    def extract_tax_id_by_section(self, text: str, field_type: str) -> str:
        """Extract buyer/seller tax ID near corresponding section."""
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        if not lines:
            return ""

        section_keywords = {
            "buyer": ["购买方信息", "购买方", "买方信息", "买方"],
            "seller": ["销售方信息", "销售方", "卖方信息", "卖方"],
        }

        section_idx = -1
        for i, line in enumerate(lines):
            if any(k in line for k in section_keywords.get(field_type, [])):
                section_idx = i
                break

        def is_probable_tax_id(value: str) -> bool:
            if not re.fullmatch(r"[0-9A-Z]{15,20}", value):
                return False
            # 20位纯数字更可能是发票号码而非税号
            if len(value) == 20 and value.isdigit():
                return False
            return True

        merged_section_line = ""
        for line in lines:
            if "销售方信息" in line and "购买方信息" in line:
                merged_section_line = line
                break

        # Build ordered tax-id candidates from tax-id labels first.
        ids_from_labels: List[str] = []
        for i, line in enumerate(lines):
            if any(k in line for k in ["纳税人识别号", "统一社会信用代码", "税号"]):
                for j in range(i, min(i + 6, len(lines))):
                    candidate = lines[j]
                    if is_probable_tax_id(candidate) and candidate not in ids_from_labels:
                        ids_from_labels.append(candidate)
                        break

        if len(ids_from_labels) < 2:
            ordered_ids = [line for line in lines if is_probable_tax_id(line)]
            for candidate in ordered_ids:
                if candidate not in ids_from_labels:
                    ids_from_labels.append(candidate)

        # In merged digital header, seller appears before buyer in one line.
        if merged_section_line and len(ids_from_labels) >= 2:
            seller_first = merged_section_line.find("销售方信息") < merged_section_line.find("购买方信息")
            if seller_first:
                return ids_from_labels[1] if field_type == "buyer" else ids_from_labels[0]
            return ids_from_labels[0] if field_type == "buyer" else ids_from_labels[1]

        if section_idx >= 0:
            for i in range(section_idx, min(section_idx + 35, len(lines))):
                line = lines[i]
                if any(k in line for k in ["纳税人识别号", "统一社会信用代码", "税号"]):
                    same_line = re.search(r"([0-9A-Z]{15,20})", line)
                    if same_line and is_probable_tax_id(same_line.group(1)):
                        return same_line.group(1)
                    for j in range(i + 1, min(i + 4, len(lines))):
                        nxt = lines[j]
                        if is_probable_tax_id(nxt):
                            return nxt

        # Fallback for digital merged layout: collect all tax IDs and map by section order.
        ids = ids_from_labels or [line for line in lines if is_probable_tax_id(line)]
        if len(ids) >= 2:
            if merged_section_line and merged_section_line.find("销售方信息") < merged_section_line.find("购买方信息"):
                return ids[1] if field_type == "buyer" else ids[0]
            return ids[0] if field_type == "buyer" else ids[1]
        if len(ids) == 1:
            return ids[0]
        return ""

    def extract_project_names(self, text: str) -> str:
        """Extract project/item names under the 项目名称 column."""
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        if not lines:
            return ""

        # First preference: lines that explicitly look like item names (often wrapped with '*').
        starred_items: List[str] = []
        for line in lines:
            if "*" in line and re.search(r"[一-龥]", line):
                cleaned = re.sub(r"\s+", "", line).strip("*")
                if cleaned and cleaned not in starred_items:
                    starred_items.append(cleaned)
        if starred_items:
            return "；".join(starred_items)

        header_idx = -1
        for i, line in enumerate(lines):
            if "项目名称" in line:
                header_idx = i
                break

        if header_idx < 0:
            return ""

        stop_words = ["价税合计", "合计", "备注", "开票人", "发票号码", "开票日期"]
        skip_words = ["规格型号", "单位", "数量", "单价", "金额", "税率", "税额", "统一社会信用代码", "纳税人识别号", "电子发票", "名称"]

        projects: List[str] = []
        for i in range(header_idx + 1, min(header_idx + 120, len(lines))):
            line = lines[i]
            if any(w in line for w in stop_words):
                break
            if any(w in line for w in skip_words):
                continue
            if re.fullmatch(r"[0-9A-Z%\-\.¥￥]+", line):
                continue
            compact = line.replace(" ", "")
            if compact in {"合", "计", "备注", "注"}:
                continue
            if not re.search(r"[一-龥]", line):
                continue
            name = line.lstrip("*").strip()
            if name and name not in projects:
                projects.append(name)
            if len(projects) >= 10:
                break

        return "；".join(projects)

    def extract_remark(self, text: str) -> str:
        """Extract invoice remark content near 备注."""
        # Same-line format: 备注: xxx
        same_line = re.search(r"备注\s*[:：]\s*([^\n]+)", text)
        if same_line:
            return same_line.group(1).strip()
        same_line_no_colon = re.search(r"备注\s*([^\n]{3,})", text)
        if same_line_no_colon:
            return same_line_no_colon.group(1).strip(" ：:")

        lines = [line.strip() for line in text.split("\n") if line.strip()]
        for i, line in enumerate(lines):
            if line in {"备注", "备", "注"} or line.startswith("备注"):
                parts: List[str] = []
                for j in range(i + 1, min(i + 6, len(lines))):
                    nxt = lines[j]
                    if nxt in {"备", "注"}:
                        continue
                    if any(stop in nxt for stop in ["开票人", "发票号码", "开票日期", "价税合计", "项目名称"]):
                        break
                    parts.append(nxt)
                return " ".join(parts).strip()
        return ""

    def extract_invoice_code(self, text: str) -> str:
        """Extract invoice code with multiple patterns."""
        patterns = [
            r"发票代码[:：]\s*(\d{10,12})",
            r"票据代码[:：]\s*(\d{10,12})",
            r"代码[:：]\s*(\d{10,12})",
        ]
        
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1).strip()
        
        return ""

    def extract_date(self, text: str) -> str:
        """
        Extract and normalize date.
        
        Supports formats: 2024年04月22日, 2024-04-22, 2024/04/22, etc.
        """
        # First try: Look for date after "开票日期"
        patterns = [
            r"开票日期[:：]\s*((?:20\d{2}|19\d{2})[年\-/\.]\d{1,2}[月\-/\.]\d{1,2}日?)",
            r"开票日[:：]\s*((?:20\d{2}|19\d{2})[年\-/\.]\d{1,2}[月\-/\.]\d{1,2}日?)",
            r"日期[:：]\s*((?:20\d{2}|19\d{2})[年\-/\.]\d{1,2}[月\-/\.]\d{1,2}日?)",
        ]
        
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                date_str = match.group(1)
                return self._normalize_date(date_str)
        
        # Second try: Look for date pattern anywhere in text (YYYY年MM月DD日)
        date_pattern = r"(20\d{2}|19\d{2})年(\d{1,2})月(\d{1,2})日?"
        matches = re.findall(date_pattern, text)
        if matches:
            # Use the last match (usually the actual invoice date, not reference dates)
            year, month, day = matches[-1]
            try:
                return f"{year}-{int(month):02d}-{int(day):02d}"
            except (ValueError, IndexError):
                pass
        
        return ""

    def extract_amounts(self, text: str) -> Dict[str, str]:
        """
        Extract all monetary amounts intelligently.
        
        Returns:
            Dict with keys: "amount_without_tax", "tax_amount", "total_amount"
        """
        result = {
            "amount_without_tax": "",
            "tax_amount": "",
            "total_amount": ""
        }

        # Rule-first extraction: 价税合计 行后面 (小写) 后面的金额就是总金额。
        total_patterns = [
            r"价税合计[^\n]{0,30}[\n\s]*[（(]?小写[)）]?\s*[:：]?\s*[¥￥]?\s*([\d,]+(?:\.\d{1,2})?)",
            r"[（(]?小写[)）]?\s*[:：]?\s*[¥￥]\s*([\d,]+(?:\.\d{1,2})?)",
            r"价税合计[^\n]{0,30}[¥￥]\s*([\d,]+(?:\.\d{1,2})?)",
        ]
        for pattern in total_patterns:
            m = re.search(pattern, text, re.DOTALL)
            if m:
                result["total_amount"] = self._normalize_amount(m.group(1))
                break
        
        # Strategy 1: Look for specific amount labels
        # 价税合计 should be the total, not just "合计"
        amount_patterns = [
            (r"(?:不含税|不含)[\s]*(?:金额|合计)[:：\s]*[¥￥]?\s*([\d,]+\.?\d{0,2})", "amount_without_tax"),
            (r"(?:含税|税前)[\s]*(?:金额|合计)[:：\s]*[¥￥]?\s*([\d,]+\.?\d{0,2})", "amount_without_tax"),
            (r"(?:税额|税|应缴税)[:：\s]*[¥￥]?\s*([\d,]+\.?\d{0,2})", "tax_amount"),
            # 价税合计 should be matched first for total
            (r"价税合计[（(](?:大写|小写)[)）]?.*?[（(](?:小写|大写)[)）]?\s*[¥￥]?\s*([\d,]+\.?\d{2})", "total_amount"),
            (r"价税合计[:：\s]*[¥￥]?\s*([\d,]+\.?\d{2})", "total_amount"),
            # Digital invoice format: 小写 ¥XXX.XX
            (r"(?:小写)[\s\n]*[¥￥]\s*([\d,]+\.?\d{2})", "total_amount"),
        ]
        
        for pattern, field_name in amount_patterns:
            match = re.search(pattern, text, re.DOTALL)
            if match and not result[field_name]:
                value = match.group(1)
                result[field_name] = self._normalize_amount(value)
        
        # Strategy 2: Find table rows with amounts and tax info
        # Usually format: 金额 税率 税额
        table_patterns = [
            # Pattern: number% number (e.g., "399.94 13% 51.99")
            r"([\d,]+\.?\d{2})\s+(\d{1,2}%|免税|不征税|零税率)\s+([\d,]+\.?\d{2})",
        ]
        
        for pattern in table_patterns:
            matches = re.findall(pattern, text)
            for amount_str, tax_rate, tax_amount_str in matches:
                if not result["amount_without_tax"]:
                    result["amount_without_tax"] = self._normalize_amount(amount_str)
                if not result["tax_amount"]:
                    result["tax_amount"] = self._normalize_amount(tax_amount_str)
        
        # Strategy 3: If we have amount and tax, calculate total
        if result["amount_without_tax"] and result["tax_amount"] and not result["total_amount"]:
            try:
                amount = Decimal(result["amount_without_tax"])
                tax = Decimal(result["tax_amount"])
                total = amount + tax
                result["total_amount"] = f"{total:.2f}"
            except (InvalidOperation, ValueError):
                pass
        
        # Strategy 4: Look for "¥" followed by numbers - for digital invoices, collect all amounts
        if not result["total_amount"] or not result["amount_without_tax"]:
            currency_matches = re.findall(r"[¥￥]\s*([\d,]+\.?\d{2})", text)
            if currency_matches:
                # Normalize all amounts
                amounts = [self._normalize_amount(m) for m in currency_matches]
                # Remove duplicates by converting to Decimal
                try:
                    unique_amounts = []
                    seen = set()
                    for a in amounts:
                        d = Decimal(a)
                        if d not in seen:
                            unique_amounts.append(a)
                            seen.add(d)
                    amounts = unique_amounts
                except (InvalidOperation, ValueError):
                    pass
                
                if amounts:
                    # For digital invoices: usually ¥no_tax ¥tax ¥total
                    if len(amounts) >= 3:
                        if not result["amount_without_tax"]:
                            result["amount_without_tax"] = amounts[0]
                        if not result["tax_amount"]:
                            result["tax_amount"] = amounts[1]
                        result["total_amount"] = amounts[-1]  # Last is usually total
                    elif len(amounts) == 2:
                        if not result["amount_without_tax"]:
                            result["amount_without_tax"] = amounts[0]
                        result["total_amount"] = amounts[1]
                    else:
                        result["total_amount"] = amounts[0]
        
        return result

    def _clean_entity_name(self, name: str) -> str:
        """Remove trailing tax ID and other metadata from name."""
        name = name.strip()

        # Remove leading labels only when they are true prefixes, avoid truncating words like "信息技术有限公司".
        name = re.sub(r"^\s*(?:购买方信息|销售方信息|买方信息|卖方信息)?\s*名\s*称\s*[:：]?\s*", "", name)
        name = re.sub(r"^\s*名称\s*[:：]?\s*", "", name)
        
        # Split at common delimiters before tax ID info
        name = re.split(
            r"(?:\s+|/)?(?:纳税人识别号|统一社会信用代码|税号|地址|电话|开户行|账号)\s*[:：]?",
            name,
        )[0]
        
        # Remove trailing metadata
        name = re.sub(r"(?:/|、)\s*(?:纳税人识别号|统一社会信用代码|税号|地址|电话).*$", "", name)
        
        return name.strip(" :：/")

    def _normalize_amount(self, value: str) -> str:
        """Convert amount to standard format XX.XX."""
        if not value:
            return ""
        cleaned = value.replace(",", "").replace(" ", "").replace("¥", "").replace("￥", "").strip()
        try:
            return f"{Decimal(cleaned):.2f}"
        except (InvalidOperation, ValueError):
            return cleaned

    def _normalize_date(self, value: str) -> str:
        """Normalize various date formats to YYYY-MM-DD."""
        value = value.strip()
        value = value.replace("年", "-").replace("月", "-").replace("日", "")
        value = value.replace("/", "-").replace(".", "-")
        parts = [part for part in value.split("-") if part]
        if len(parts) == 3:
            year, month, day = parts
            try:
                return f"{year}-{int(month):02d}-{int(day):02d}"
            except (ValueError, IndexError):
                return value
        return value

    def extract_all_fields(self, text: str) -> Dict[str, str]:
        """
        Extract all known fields from invoice text.
        
        Returns:
            Dictionary with all extracted fields
        """
        # First normalize the text
        normalized_text = self.normalize_text_for_parsing(text)
        
        result = {
            "invoice_code": self.extract_invoice_code(normalized_text),
            "invoice_number": self.extract_invoice_number(normalized_text),
            "invoice_type": self.extract_invoice_type(normalized_text),
            "invoice_date": self.extract_date(normalized_text),
            "buyer_name": self.extract_buyer_seller_name(normalized_text, "buyer"),
            "buyer_tax_id": self.extract_tax_id_by_section(normalized_text, "buyer"),
            "seller_name": self.extract_buyer_seller_name(normalized_text, "seller"),
            "seller_tax_id": self.extract_tax_id_by_section(normalized_text, "seller"),
            "project_name": self.extract_project_names(normalized_text),
            "invoice_remark": self.extract_remark(normalized_text),
        }
        
        # Extract amounts
        amounts = self.extract_amounts(normalized_text)
        result.update(amounts)
        
        return result
