"""CLI entrypoint for the invoice processor package."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, ThreadPoolExecutor, wait
from datetime import datetime
import json
import logging
from pathlib import Path
import signal
import sys
import threading
from typing import Iterable

from .config import AppConfig, default_output_path, load_config
from .data_models import BatchProcessResult, FailedFileRecord, InvoiceProcessingError, InvoiceRecord


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""

    parser = argparse.ArgumentParser(
        description="批量提取 PDF/图片发票信息，支持 OCR、校验、复核分流与并发处理。"
    )
    parser.add_argument("--input", required=True, help="输入文件夹路径")
    parser.add_argument("--output", help="输出 Excel 路径或输出文件夹路径")
    parser.add_argument("--config", help="配置文件路径，例如 config.yaml")
    parser.add_argument("--workers", type=int, help="并发工作数")
    return parser.parse_args()


def _resolve_output_overrides(output_value: str | None) -> dict:
    """Resolve CLI output argument into config overrides."""

    if not output_value:
        return {}
    output_path = Path(output_value).expanduser().resolve()
    if output_path.suffix.lower() == ".xlsx":
        return {"output_dir": output_path.parent, "output_filename": output_path.name}
    return {"output_dir": output_path}


def _build_cli_overrides(args: argparse.Namespace) -> dict:
    """Build config overrides from CLI args."""

    overrides = {
        "input_dir": Path(args.input).expanduser().resolve(),
        "config_path": Path(args.config).expanduser().resolve() if args.config else None,
        "workers": args.workers,
    }
    overrides.update(_resolve_output_overrides(args.output))
    return {key: value for key, value in overrides.items() if value is not None}


def setup_logging(config: AppConfig) -> Path:
    """Configure logging to console and file."""

    logs_dir = Path.cwd() / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"invoice_{datetime.now().strftime('%Y%m%d')}.log"
    log_level = getattr(logging, config.log_level.upper(), logging.INFO)

    logger = logging.getLogger()
    logger.handlers.clear()
    logger.setLevel(log_level)

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return log_path


def _process_one_file(path_str: str, config: AppConfig, review_dir: str) -> tuple[InvoiceRecord | None, list, FailedFileRecord | None]:
    """Worker-safe wrapper for processing a single file."""

    from .batch_processor import BatchProcessor

    processor = BatchProcessor(config)
    return processor.process_file(Path(path_str), Path(review_dir))


def _aggregate_result(
    config: AppConfig,
    invoices: list[InvoiceRecord],
    items: list,
    failed_files: list[FailedFileRecord],
    output_dir: Path,
) -> BatchProcessResult:
    """Finalize processed records and build a batch result."""

    from .batch_processor import BatchProcessor

    processor = BatchProcessor(config)
    finalized_invoices = processor.finalize_records(invoices)
    success_invoices = [invoice for invoice in finalized_invoices if invoice.status == "success"]
    review_invoices = [invoice for invoice in finalized_invoices if invoice.status != "success"]

    result = BatchProcessResult(
        all_invoices=finalized_invoices,
        success_invoices=success_invoices,
        review_invoices=review_invoices,
        all_items=items,
        failed_files=failed_files,
        total_files=len(finalized_invoices) + len(failed_files),
    )
    result.error_stats = processor.summarize_errors(review_invoices, failed_files)
    result.failed_json_path = str(processor.write_failed_files_json(failed_files, output_dir))
    result.report_path = str(processor.write_report(result, output_dir))
    return result


def save_progress_snapshot(
    output_dir: Path,
    processed_files: Iterable[str],
    invoices: list[InvoiceRecord],
    failed_files: list[FailedFileRecord],
) -> Path:
    """Persist current progress on interruption."""

    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = output_dir / "progress_snapshot.json"
    payload = {
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "processed_files": list(processed_files),
        "processed_count": len(list(processed_files)),
        "invoice_count": len(invoices),
        "failed_count": len(failed_files),
        "review_count": sum(1 for invoice in invoices if invoice.status != "success"),
        "failed_files": [failed.to_dict() for failed in failed_files],
    }
    snapshot_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot_path


def main() -> int:
    """Run the batch processing flow."""

    args = parse_args()
    cli_overrides = _build_cli_overrides(args)
    config = load_config(config_path=args.config, cli_overrides=cli_overrides).validate(require_input=True)
    if config.output_dir is None:
        config = load_config(
            cli_overrides={
                **cli_overrides,
                "output_dir": Path.cwd(),
            }
        ).validate(require_input=True)

    output_path = default_output_path(config.output_dir or Path.cwd(), config).resolve()
    log_path = setup_logging(config)
    logger = logging.getLogger(__name__)
    logger.info("配置加载完成，日志文件: %s", log_path)

    from .batch_processor import BatchProcessor
    from .exporter import InvoiceExporter

    processor = BatchProcessor(config)
    exporter = InvoiceExporter(config)
    files = processor.collect_files(config.input_dir)
    logger.info("发现 %s 个待处理文件", len(files))

    stop_event = threading.Event()
    interrupted = {"value": False}

    def _handle_sigint(signum: int, frame: object) -> None:
        interrupted["value"] = True
        stop_event.set()
        logger.warning("收到 Ctrl+C，正在保存当前进度并优雅退出...")

    previous_handler = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, _handle_sigint)

    review_dir = (config.output_dir or Path.cwd()) / "review"
    processed_files: list[str] = []
    invoices: list[InvoiceRecord] = []
    all_items: list = []
    failed_files: list[FailedFileRecord] = []

    executor_cls = ProcessPoolExecutor if config.executor_type == "process" else ThreadPoolExecutor
    future_map: dict[Future, Path] = {}

    try:
        with executor_cls(max_workers=config.workers) as executor:
            for path in files:
                future = executor.submit(_process_one_file, str(path), config, str(review_dir))
                future_map[future] = path

            completed = 0
            pending = set(future_map)
            while pending:
                done, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                if stop_event.is_set():
                    for future in pending:
                        future.cancel()
                    break
                for future in done:
                    path = future_map[future]
                    try:
                        invoice, current_items, failed = future.result()
                    except Exception as exc:  # pragma: no cover
                        failed = FailedFileRecord(
                            source_file=path.name,
                            source_file_path=str(path),
                            error_type="RuntimeError",
                            error_message=str(exc),
                        )
                        invoice = None
                        current_items = []

                    processed_files.append(str(path))
                    completed += 1
                    logger.info("处理进度 %s/%s: %s", completed, len(files), path.name)
                    if failed is not None:
                        failed_files.append(failed)
                        logger.error("处理失败 %s: %s", path.name, failed.error_message)
                        continue
                    if invoice is not None:
                        invoices.append(invoice)
                        all_items.extend(current_items)
                        if invoice.status == "success":
                            logger.info("处理成功 %s", path.name)
                        else:
                            logger.warning("需复核 %s: %s", path.name, invoice.error_message)
    except KeyboardInterrupt:
        interrupted["value"] = True
        stop_event.set()
        logger.warning("处理中断，开始保存当前进度...")
    finally:
        signal.signal(signal.SIGINT, previous_handler)

    result = _aggregate_result(config, invoices, all_items, failed_files, config.output_dir or Path.cwd())
    snapshot_path = save_progress_snapshot(config.output_dir or Path.cwd(), processed_files, result.all_invoices, failed_files)
    logger.info("当前进度已保存到 %s", snapshot_path)

    if result.all_invoices or result.failed_files:
        exporter.export_excel(result, output_path)
        logger.info("Excel 已导出到 %s", output_path)

    if interrupted["value"]:
        logger.warning("任务已中断，已输出当前阶段结果。")
        print(f"处理中断，当前进度已保存到: {snapshot_path}")
        print(f"当前阶段 Excel 已保存到: {output_path}")
        return 130

    success_count = len(result.success_invoices)
    review_count = len(result.review_invoices)
    failed_count = len(result.failed_files)
    duplicate_count = sum(record.is_duplicate for record in result.all_invoices)
    dedup_success_count = processor.deduplicated_invoice_count(result.success_invoices)
    dedup_review_count = processor.deduplicated_invoice_count(result.review_invoices)
    dedup_total_count = processor.deduplicated_invoice_count(result.all_invoices)
    logger.info(
        "处理完成: 成功 %s(去重后%s)，待复核 %s(去重后%s)，失败 %s，重复提醒 %s，发票统计(去重后)%s",
        success_count,
        dedup_success_count,
        review_count,
        dedup_review_count,
        failed_count,
        duplicate_count,
        dedup_total_count,
    )
    print(f"处理完成，结果已保存到: {output_path}")
    print(
        f"统计信息: 成功 {dedup_success_count} 个，待复核 {dedup_review_count} 个，失败 {failed_count} 个，重复提醒 {duplicate_count} 个，发票统计(去重后) {dedup_total_count} 个。"
    )
    print(f"报告文件: {result.report_path}")
    print(f"失败清单: {result.failed_json_path}")
    print(f"日志文件: {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
