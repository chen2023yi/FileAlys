"""Central configuration for invoice processing."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Pattern, Tuple

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

from .data_models import InvoiceProcessingError


ENV_PREFIX = "INVOICE_"


@dataclass(frozen=True)
class OCRConfig:
    """Configuration for OCR behavior."""

    lang: str = "ch"
    use_angle_cls: bool = True
    show_log: bool = False
    dpi: int = 300
    preview_dpi: int = 160
    minimum_effective_dpi: int = 300
    upscale_factor: float = 1.5
    min_text_length_for_native: int = 20
    det_db_thresh: float = 0.3
    det_db_box_thresh: float = 0.5
    confidence_threshold: float = 0.8
    candidate_page_limit: int = 2
    keyword_preview_page_limit: int = 3
    sharpen_strength: float = 1.5
    deskew_max_angle: float = 15.0
    invoice_keywords: Tuple[str, ...] = (
        "发票",
        "增值税",
        "电子发票",
        "发票号码",
        "开票日期",
        "价税合计",
    )
    layout_keywords: Dict[str, Tuple[str, ...]] = field(
        default_factory=lambda: {
            "special_vat": ("增值税专用发票", "专用发票"),
            "normal_vat": ("增值税普通发票", "普通发票"),
            "electronic_normal": ("电子发票", "电子普通发票"),
            "fully_digital": ("全电发票", "数电发票", "电子发票(增值税专用发票)", "电子发票（普通发票）"),
            "roll": ("卷式发票", "卷票"),
        }
    )
    layout_anchor_keywords: Dict[str, Dict[str, Tuple[str, ...]]] = field(
        default_factory=lambda: {
            "special_vat": {
                "invoice_number": ("发票号码",),
                "invoice_date": ("开票日期",),
                "buyer_section": ("购买方",),
                "seller_section": ("销售方",),
            },
            "normal_vat": {
                "invoice_number": ("发票号码",),
                "invoice_date": ("开票日期",),
                "buyer_section": ("购买方",),
                "seller_section": ("销售方",),
            },
            "electronic_normal": {
                "invoice_number": ("发票号码",),
                "invoice_date": ("开票日期",),
                "buyer_section": ("购买方信息", "购买方"),
                "seller_section": ("销售方信息", "销售方"),
            },
            "fully_digital": {
                "invoice_number": ("发票号码",),
                "invoice_date": ("开票日期",),
                "buyer_section": ("购买方信息", "购买方"),
                "seller_section": ("销售方信息", "销售方"),
            },
            "roll": {
                "invoice_number": ("发票号码",),
                "invoice_date": ("开票日期",),
                "buyer_section": ("购买方",),
                "seller_section": ("销售方",),
            },
        }
    )


@dataclass(frozen=True)
class AppConfig:
    """Application-wide settings."""

    input_dir: Path | None = None
    output_dir: Path | None = None
    output_filename: str = "invoice_extract_result.xlsx"
    config_path: Path | None = None
    workers: int = 1
    executor_type: Literal["thread", "process"] = "thread"
    preprocess_enabled: bool = True
    strict_validation: bool = True
    log_level: str = "INFO"
    pdf_glob: str = "*.pdf"
    excel_summary_sheet: str = "发票汇总"
    excel_detail_sheet: str = "发票明细"
    tax_id_pattern: Pattern[str] = re.compile(r"^[0-9A-Z]{15,20}$")
    date_range: Tuple[int, int] = (2000, 2100)
    field_patterns: Dict[str, List[Pattern[str]]] = field(default_factory=dict)
    section_patterns: Dict[str, Pattern[str]] = field(default_factory=dict)
    detail_line_patterns: List[Pattern[str]] = field(default_factory=list)
    excluded_detail_keywords: Tuple[str, ...] = (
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
    ocr: OCRConfig = field(default_factory=OCRConfig)

    def validate(self, require_input: bool = True) -> "AppConfig":
        """Validate runtime configuration values."""

        if require_input:
            if self.input_dir is None:
                raise InvoiceProcessingError("配置校验失败: 未设置输入文件夹。")
            if not self.input_dir.exists():
                raise InvoiceProcessingError(f"配置校验失败: 输入路径不存在: {self.input_dir}")
            if not self.input_dir.is_dir():
                raise InvoiceProcessingError(f"配置校验失败: 输入路径不是文件夹: {self.input_dir}")

        if self.output_dir is not None:
            self.output_dir.mkdir(parents=True, exist_ok=True)

        if self.workers < 1:
            raise InvoiceProcessingError("配置校验失败: workers 必须大于等于 1。")
        if self.executor_type not in {"thread", "process"}:
            raise InvoiceProcessingError("配置校验失败: executor_type 仅支持 thread 或 process。")
        return self

    @property
    def output_excel_path(self) -> Path | None:
        """Return the resolved Excel output path when output_dir is configured."""

        if self.output_dir is None:
            return None
        return self.output_dir / self.output_filename


def build_default_config() -> AppConfig:
    """Build the default application configuration."""

    field_patterns: Dict[str, List[Pattern[str]]] = {
        "invoice_code": [
            re.compile(r"(?:发票代码|票据代码)\s*[:：]?\s*([0-9]{10,12})"),
            re.compile(r"代码\s*[:：]?\s*([0-9]{10,12})"),
        ],
        "invoice_number": [
            re.compile(r"(?:发票号码|票据号码)\s*[:：]?\s*([0-9]{8,20})"),
            re.compile(r"发票号\s*[:：]?\s*([0-9]{8,20})"),
        ],
        "invoice_type": [
            re.compile(r"(增值税专用发票|增值税普通发票)"),
            re.compile(r"(专用发票|普通发票)"),
            re.compile(r"电子发票\s*[（(]\s*(增值税专用发票|增值税普通发票)\s*[)）]"),
            re.compile(r"电子发票\s*[（(]\s*(专用发票|普通发票)\s*[)）]"),
        ],
        "invoice_date": [
            re.compile(
                r"(?:开票日期|开票日|日期)\s*[:：]?\s*((?:20\d{2}|19\d{2})[年\-/\.]\d{1,2}[月\-/\.]\d{1,2}日?)"
            ),
        ],
        "buyer_name": [
            re.compile(r"购买方(?:名称)?\s*[:：]?\s*([^\n]+)"),
        ],
        "buyer_tax_id": [
            re.compile(r"购买方[\s\S]*?(?:纳税人识别号|税号|统一社会信用代码)\s*[:：]?\s*([0-9A-Z]{15,20})"),
        ],
        "seller_name": [
            re.compile(r"销售方(?:名称)?\s*[:：]?\s*([^\n]+)"),
        ],
        "seller_tax_id": [
            re.compile(r"销售方[\s\S]*?(?:纳税人识别号|税号|统一社会信用代码)\s*[:：]?\s*([0-9A-Z]{15,20})"),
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
        "project_name": [
            re.compile(r"项目名称\s*[:：]?\s*([^\n]+)"),
        ],
        "invoice_remark": [
            re.compile(r"备注\s*[:：]?\s*([^\n]+)"),
        ],
    }
    section_patterns: Dict[str, Pattern[str]] = {
        "buyer_name": re.compile(r"购买方[\s\S]*?(?:名称\s*[:：]?\s*)([^\n]+)"),
        "seller_name": re.compile(r"销售方[\s\S]*?(?:名称\s*[:：]?\s*)([^\n]+)"),
    }
    detail_line_patterns = [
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
    return AppConfig(
        field_patterns=field_patterns,
        section_patterns=section_patterns,
        detail_line_patterns=detail_line_patterns,
    )


DEFAULT_CONFIG = build_default_config()


def default_output_path(base_dir: Path, config: AppConfig = DEFAULT_CONFIG) -> Path:
    """Build the default output path from a base directory."""

    output_dir = config.output_dir or base_dir
    return output_dir / config.output_filename


def _parse_bool(value: Any) -> bool:
    """Parse common truthy/falsey values."""

    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _load_yaml_config(config_path: Path) -> Dict[str, Any]:
    """Load configuration values from a YAML file."""

    if yaml is None:
        raise InvoiceProcessingError("读取 config.yaml 需要安装 PyYAML。")
    if not config_path.exists():
        raise InvoiceProcessingError(f"配置文件不存在: {config_path}")
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise InvoiceProcessingError("配置文件格式错误，根节点必须是对象。")
    return data


def _load_env_config() -> Dict[str, Any]:
    """Load configuration overrides from environment variables."""

    env_config: Dict[str, Any] = {}
    input_dir = os.getenv(f"{ENV_PREFIX}INPUT")
    output_dir = os.getenv(f"{ENV_PREFIX}OUTPUT")
    config_path = os.getenv(f"{ENV_PREFIX}CONFIG")
    workers = os.getenv(f"{ENV_PREFIX}WORKERS")
    log_level = os.getenv(f"{ENV_PREFIX}LOG_LEVEL")
    strict_validation = os.getenv(f"{ENV_PREFIX}STRICT_VALIDATION")
    preprocess_enabled = os.getenv(f"{ENV_PREFIX}PREPROCESS_ENABLED")
    executor_type = os.getenv(f"{ENV_PREFIX}EXECUTOR_TYPE")
    ocr_lang = os.getenv(f"{ENV_PREFIX}OCR_LANG")

    if input_dir:
        env_config["input_dir"] = input_dir
    if output_dir:
        env_config["output_dir"] = output_dir
    if config_path:
        env_config["config_path"] = config_path
    if workers:
        env_config["workers"] = int(workers)
    if log_level:
        env_config["log_level"] = log_level
    if strict_validation is not None:
        env_config["strict_validation"] = _parse_bool(strict_validation)
    if preprocess_enabled is not None:
        env_config["preprocess_enabled"] = _parse_bool(preprocess_enabled)
    if executor_type:
        env_config["executor_type"] = executor_type
    if ocr_lang:
        env_config["ocr"] = {"lang": ocr_lang}
    return env_config


def _normalize_paths(config_data: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize path-like values into Path objects."""

    normalized = dict(config_data)
    for key in ("input_dir", "output_dir", "config_path"):
        value = normalized.get(key)
        if value:
            normalized[key] = Path(value).expanduser().resolve()
    return normalized


def merge_config(
    base: AppConfig,
    yaml_data: Dict[str, Any] | None = None,
    env_data: Dict[str, Any] | None = None,
    cli_data: Dict[str, Any] | None = None,
) -> AppConfig:
    """Merge config sources into one AppConfig instance."""

    merged: Dict[str, Any] = {}
    for source in (yaml_data or {}, env_data or {}, cli_data or {}):
        for key, value in source.items():
            if value is not None:
                merged[key] = value

    ocr_overrides = merged.pop("ocr", {})
    normalized = _normalize_paths(merged)
    config = replace(base, **normalized)
    if ocr_overrides:
        config = replace(config, ocr=replace(config.ocr, **ocr_overrides))
    config.validate(require_input=config.input_dir is not None)
    return config


def load_config(config_path: str | Path | None = None, cli_overrides: Dict[str, Any] | None = None) -> AppConfig:
    """Load config from defaults, optional YAML, environment variables, and CLI overrides."""

    resolved_cli = cli_overrides or {}
    cli_config_path = resolved_cli.get("config_path") or config_path
    env_data = _load_env_config()
    yaml_path_value = cli_config_path or env_data.get("config_path")
    yaml_data: Dict[str, Any] = {}

    if yaml_path_value:
        yaml_path = Path(yaml_path_value).expanduser().resolve()
        yaml_data = _load_yaml_config(yaml_path)
        yaml_data["config_path"] = yaml_path

    config = merge_config(DEFAULT_CONFIG, yaml_data=yaml_data, env_data=env_data, cli_data=resolved_cli)
    return config


if __name__ == "__main__":
    config = load_config(cli_overrides={})
    print("Loaded config:")
    print(f"Input dir: {config.input_dir}")
    print(f"Output dir: {config.output_dir}")
    print(f"Workers: {config.workers}")
    print(f"OCR language: {config.ocr.lang}")
