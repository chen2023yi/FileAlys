"""PyQt6 desktop GUI for invoice batch processing."""

from __future__ import annotations

from dataclasses import replace
import logging
from pathlib import Path
import sys
from typing import Optional

from PyQt6.QtCore import QObject, QSettings, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QProgressBar,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .batch_processor import BatchProcessor
from .config import DEFAULT_CONFIG, AppConfig, load_config
from .data_models import BatchProcessResult, FailedFileRecord, InvoiceRecord


LOGGER = logging.getLogger(__name__)


class BatchWorker(QObject):
    """Background worker that runs invoice processing sequentially."""

    progress_changed = pyqtSignal(int, int, str)
    status_changed = pyqtSignal(str)
    log_message = pyqtSignal(str)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, input_dir: Path, output_dir: Path, base_config: AppConfig) -> None:
        super().__init__()
        self.input_dir = input_dir
        self.output_dir = output_dir
        self.base_config = replace(base_config, input_dir=input_dir, output_dir=output_dir)
        self._cancel_requested = False

    def cancel(self) -> None:
        """Request graceful cancellation."""

        self._cancel_requested = True

    def run(self) -> None:
        """Run the batch process and emit progress events."""

        try:
            processor = BatchProcessor(self.base_config.validate(require_input=True))
            review_dir = self.output_dir / "review"
            files = processor.collect_files(self.input_dir)
            invoices: list[InvoiceRecord] = []
            items: list = []
            failed_files: list[FailedFileRecord] = []

            self.status_changed.emit(f"已发现 {len(files)} 个文件，开始处理")
            self.log_message.emit(f"已发现 {len(files)} 个待处理文件")
            total = len(files)

            for index, path in enumerate(files, start=1):
                if self._cancel_requested:
                    self.status_changed.emit("用户已取消，本次仅保留已完成结果")
                    self.log_message.emit("用户取消了处理任务")
                    break

                self.progress_changed.emit(index, total, path.name)
                self.log_message.emit(f"开始处理: {path.name}")
                invoice, current_items, failed = processor.process_file(path, review_dir)
                if failed is not None:
                    failed_files.append(failed)
                    self.log_message.emit(f"失败: {path.name} -> {failed.error_type}: {failed.error_message}")
                elif invoice is not None:
                    invoices.append(invoice)
                    items.extend(current_items)
                    if invoice.status == "success":
                        self.log_message.emit(f"成功: {path.name}")
                    else:
                        self.log_message.emit(f"需复核: {path.name} -> {invoice.error_message}")

            finalized_invoices = processor.finalize_records(invoices)
            success_invoices = [invoice for invoice in finalized_invoices if invoice.status == "success"]
            review_invoices = [invoice for invoice in finalized_invoices if invoice.status != "success"]

            result = BatchProcessResult(
                all_invoices=finalized_invoices,
                success_invoices=success_invoices,
                review_invoices=review_invoices,
                all_items=items,
                failed_files=failed_files,
                total_files=total,
            )
            result.error_stats = processor.summarize_errors(review_invoices, failed_files)
            result.failed_json_path = str(processor.write_failed_files_json(failed_files, self.output_dir))
            result.report_path = str(processor.write_report(result, self.output_dir))
            self.log_message.emit(
                f"处理完成: 成功 {len(success_invoices)}，待复核 {len(review_invoices)}，失败 {len(failed_files)}"
            )
            self.finished.emit(result)
        except Exception as exc:  # pragma: no cover
            LOGGER.exception("GUI 后台处理失败")
            self.failed.emit(str(exc))


class InvoiceDetailDialog(QDialog):
    """Dialog to display full invoice or failure details."""

    def __init__(self, title: str, detail_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 560)

        layout = QVBoxLayout(self)
        self.detail_text = QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setPlainText(detail_text)
        layout.addWidget(self.detail_text)

        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.accept)
        layout.addWidget(close_button)


class InvoiceMainWindow(QMainWindow):
    """Main desktop window for batch invoice processing."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("发票批量处理工具")
        self.resize(1100, 700)

        self.current_result: Optional[BatchProcessResult] = None
        self.current_output_path: Optional[Path] = None
        self.worker_thread: Optional[QThread] = None
        self.worker: Optional[BatchWorker] = None
        self.table_row_payloads: list[tuple[str, object]] = []
        self.settings = QSettings("OpenAI", "InvoiceProcessorGUI")

        self.folder_input = QLineEdit()
        self.folder_input.setPlaceholderText("请选择发票文件夹")
        self.folder_input.setReadOnly(True)

        self.output_input = QLineEdit()
        self.output_input.setPlaceholderText("请选择输出 Excel 路径")
        self.output_input.setReadOnly(True)

        self.config_input = QLineEdit()
        self.config_input.setPlaceholderText("可选：选择 config.yaml")
        self.config_input.setReadOnly(True)

        self.workers_input = QSpinBox()
        self.workers_input.setRange(1, 64)
        self.workers_input.setValue(DEFAULT_CONFIG.workers)

        self.select_button = QPushButton("选择文件夹")
        self.output_button = QPushButton("输出路径")
        self.config_button = QPushButton("选择配置")
        self.start_button = QPushButton("开始处理")
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setEnabled(False)
        self.export_button = QPushButton("导出结果")
        self.export_button.setEnabled(False)
        self.open_output_button = QPushButton("打开输出")
        self.open_output_button.setEnabled(False)
        self.open_report_button = QPushButton("打开报告")
        self.open_report_button.setEnabled(False)
        self.open_review_button = QPushButton("打开复核目录")
        self.open_review_button.setEnabled(False)
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(["全部结果", "仅成功", "仅待复核", "仅失败"])

        self.status_label = QLabel("请选择文件夹后开始处理")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        self.result_table = QTableWidget(0, 10)
        self.result_table.setHorizontalHeaderLabels(
            ["状态", "文件名", "发票号码", "发票种类", "开票日期", "购买方", "销售方", "价税合计", "项目名称", "错误原因"]
        )
        self.result_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.result_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.result_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.log_panel = QPlainTextEdit()
        self.log_panel.setReadOnly(True)
        self.log_panel.setPlaceholderText("处理日志将在这里实时显示")

        self._build_layout()
        self._bind_events()
        self._load_history()

    def _build_layout(self) -> None:
        """Build the main UI layout."""

        root = QWidget()
        main_layout = QVBoxLayout(root)

        folder_layout = QHBoxLayout()
        folder_layout.addWidget(QLabel("发票目录"))
        folder_layout.addWidget(self.folder_input)
        folder_layout.addWidget(self.select_button)

        output_layout = QHBoxLayout()
        output_layout.addWidget(QLabel("输出文件"))
        output_layout.addWidget(self.output_input)
        output_layout.addWidget(self.output_button)

        config_layout = QHBoxLayout()
        config_layout.addWidget(QLabel("配置文件"))
        config_layout.addWidget(self.config_input)
        config_layout.addWidget(self.config_button)

        options_layout = QFormLayout()
        options_layout.addRow("工作线程", self.workers_input)
        options_layout.addRow("结果筛选", self.filter_combo)

        action_layout = QHBoxLayout()
        action_layout.addWidget(self.start_button)
        action_layout.addWidget(self.cancel_button)
        action_layout.addWidget(self.export_button)
        action_layout.addWidget(self.open_output_button)
        action_layout.addWidget(self.open_report_button)
        action_layout.addWidget(self.open_review_button)
        action_layout.addStretch(1)

        main_layout.addLayout(folder_layout)
        main_layout.addLayout(output_layout)
        main_layout.addLayout(config_layout)
        main_layout.addLayout(options_layout)
        main_layout.addLayout(action_layout)
        main_layout.addWidget(self.status_label)
        main_layout.addWidget(self.progress_bar)
        main_layout.addWidget(self.result_table)
        main_layout.addWidget(QLabel("运行日志"))
        main_layout.addWidget(self.log_panel)
        self.setCentralWidget(root)

    def _bind_events(self) -> None:
        """Bind UI events."""

        self.select_button.clicked.connect(self.choose_folder)
        self.output_button.clicked.connect(self.choose_output)
        self.config_button.clicked.connect(self.choose_config)
        self.start_button.clicked.connect(self.start_processing)
        self.cancel_button.clicked.connect(self.cancel_processing)
        self.export_button.clicked.connect(self.export_results)
        self.open_output_button.clicked.connect(self.open_output_location)
        self.open_report_button.clicked.connect(self.open_report_file)
        self.open_review_button.clicked.connect(self.open_review_directory)
        self.result_table.itemDoubleClicked.connect(self.show_selected_detail)
        self.filter_combo.currentIndexChanged.connect(self.refresh_table)
        self.result_table.customContextMenuRequested.connect(self.show_table_context_menu)

    def _load_history(self) -> None:
        """Load persisted UI history."""

        folder = self.settings.value("last_input_dir", "", str)
        output_path = self.settings.value("last_output_path", "", str)
        config_path = self.settings.value("last_config_path", "", str)
        workers = self.settings.value("last_workers", DEFAULT_CONFIG.workers, int)
        filter_value = self.settings.value("last_filter", "全部结果", str)

        if folder:
            self.folder_input.setText(folder)
        if output_path:
            self.output_input.setText(output_path)
        if config_path:
            self.config_input.setText(config_path)
        self.workers_input.setValue(max(1, int(workers)))
        filter_index = self.filter_combo.findText(filter_value)
        if filter_index >= 0:
            self.filter_combo.setCurrentIndex(filter_index)

    def _save_history(self) -> None:
        """Persist UI history."""

        self.settings.setValue("last_input_dir", self.folder_input.text().strip())
        self.settings.setValue("last_output_path", self.output_input.text().strip())
        self.settings.setValue("last_config_path", self.config_input.text().strip())
        self.settings.setValue("last_workers", self.workers_input.value())
        self.settings.setValue("last_filter", self.filter_combo.currentText())

    def choose_folder(self) -> None:
        """Open a directory chooser."""

        folder = QFileDialog.getExistingDirectory(self, "选择发票文件夹")
        if folder:
            self.folder_input.setText(folder)
            if not self.output_input.text().strip():
                default_output = Path(folder).expanduser().resolve() / "output" / DEFAULT_CONFIG.output_filename
                self.output_input.setText(str(default_output))
            self.status_label.setText("文件夹已选择，点击开始处理")
            self._save_history()

    def choose_output(self) -> None:
        """Choose the Excel output path."""

        default_path = self.output_input.text().strip() or str(Path.cwd() / DEFAULT_CONFIG.output_filename)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "选择输出 Excel",
            default_path,
            "Excel 文件 (*.xlsx)",
        )
        if file_path:
            self.output_input.setText(file_path)
            self.status_label.setText("输出路径已选择")
            self._save_history()

    def choose_config(self) -> None:
        """Open a config file chooser."""

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择配置文件",
            str(Path.cwd()),
            "YAML 文件 (*.yaml *.yml)",
        )
        if file_path:
            self.config_input.setText(file_path)
            self.status_label.setText("配置文件已选择，可直接开始处理")
            self._save_history()

    def build_runtime_config(self, input_dir: Path, output_dir: Path) -> AppConfig:
        """Build runtime config from selected GUI options."""

        cli_overrides = {
            "input_dir": input_dir,
            "output_dir": output_dir,
            "workers": self.workers_input.value(),
        }
        config_path = self.config_input.text().strip() or None
        return load_config(config_path=config_path, cli_overrides=cli_overrides).validate(require_input=True)

    def start_processing(self) -> None:
        """Start background processing."""

        folder_value = self.folder_input.text().strip()
        if not folder_value:
            QMessageBox.warning(self, "提示", "请先选择一个文件夹。")
            return

        input_dir = Path(folder_value).expanduser().resolve()
        if not input_dir.exists() or not input_dir.is_dir():
            QMessageBox.critical(self, "错误", f"输入目录无效: {input_dir}")
            return

        output_value = self.output_input.text().strip()
        output_path = (
            Path(output_value).expanduser().resolve()
            if output_value
            else input_dir / "output" / DEFAULT_CONFIG.output_filename
        )
        if output_path.suffix.lower() != ".xlsx":
            output_path = output_path / DEFAULT_CONFIG.output_filename
        output_dir = output_path.parent
        try:
            runtime_config = self.build_runtime_config(input_dir, output_dir)
        except Exception as exc:
            QMessageBox.critical(self, "配置错误", str(exc))
            return

        self.current_output_path = output_path
        self.current_result = None
        self.table_row_payloads = []
        self.result_table.setRowCount(0)
        self.log_panel.clear()
        self.progress_bar.setValue(0)
        self.export_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self.select_button.setEnabled(False)
        self.output_button.setEnabled(False)
        self.config_button.setEnabled(False)
        self.workers_input.setEnabled(False)
        self.filter_combo.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.status_label.setText("正在初始化任务...")
        self.append_log(f"任务开始，输出文件: {self.current_output_path}")
        self._save_history()

        self.worker_thread = QThread(self)
        self.worker = BatchWorker(input_dir, output_dir, runtime_config)
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.progress_changed.connect(self.update_progress)
        self.worker.status_changed.connect(self.update_status)
        self.worker.log_message.connect(self.append_log)
        self.worker.finished.connect(self.handle_result)
        self.worker.failed.connect(self.handle_error)
        self.worker.finished.connect(self.cleanup_worker)
        self.worker.failed.connect(self.cleanup_worker)
        self.worker_thread.start()

    def cancel_processing(self) -> None:
        """Request cancellation of the running task."""

        if self.worker is not None:
            self.worker.cancel()
            self.status_label.setText("正在取消，请稍候...")
            self.cancel_button.setEnabled(False)

    def update_progress(self, current: int, total: int, file_name: str) -> None:
        """Update progress bar and status text."""

        percent = int(current * 100 / max(total, 1))
        self.progress_bar.setValue(percent)
        self.status_label.setText(f"正在处理 {current}/{total}: {file_name}")

    def update_status(self, text: str) -> None:
        """Update status label."""

        self.status_label.setText(text)

    def handle_result(self, result: BatchProcessResult) -> None:
        """Handle completed processing results."""

        self.current_result = result
        self.refresh_table()
        self.export_button.setEnabled(bool(result.all_invoices or result.failed_files))
        self.open_output_button.setEnabled(self.current_output_path is not None)
        self.open_report_button.setEnabled(bool(result.report_path))
        self.open_review_button.setEnabled(True)
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        success_count = len(result.success_invoices)
        review_count = len(result.review_invoices)
        failed_count = len(result.failed_files)
        self.progress_bar.setValue(100)
        self.status_label.setText(
            f"处理完成: 成功 {success_count} 个，待复核 {review_count} 个，失败 {failed_count} 个"
        )
        self.append_log(
            f"处理完成，报告: {result.report_path}，失败清单: {result.failed_json_path}"
        )

    def handle_error(self, message: str) -> None:
        """Handle worker failure."""

        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.status_label.setText("处理失败")
        self.append_log(f"处理失败: {message}")
        QMessageBox.critical(self, "处理失败", message)

    def cleanup_worker(self) -> None:
        """Clean up thread resources."""

        if self.worker_thread is not None:
            self.worker_thread.quit()
            self.worker_thread.wait()
        self.worker_thread = None
        self.worker = None
        self.start_button.setEnabled(True)
        self.select_button.setEnabled(True)
        self.output_button.setEnabled(True)
        self.config_button.setEnabled(True)
        self.workers_input.setEnabled(True)
        self.filter_combo.setEnabled(True)
        self._save_history()

    def append_log(self, message: str) -> None:
        """Append a timestamped line to the log panel."""

        from datetime import datetime

        stamped = f"{datetime.now().strftime('%H:%M:%S')}  {message}"
        self.log_panel.appendPlainText(stamped)

    def _get_filtered_rows(self) -> list[tuple[str, object]]:
        """Return rows matching the current filter."""

        if self.current_result is None:
            return []
        filter_text = self.filter_combo.currentText()
        rows: list[tuple[str, object]] = []
        if filter_text in {"全部结果", "仅成功", "仅待复核"}:
            if filter_text == "全部结果":
                rows.extend(("invoice", invoice) for invoice in self.current_result.success_invoices)
                rows.extend(("invoice", invoice) for invoice in self.current_result.review_invoices)
            elif filter_text == "仅成功":
                rows.extend(("invoice", invoice) for invoice in self.current_result.success_invoices)
            else:
                rows.extend(("invoice", invoice) for invoice in self.current_result.review_invoices)
        if filter_text in {"全部结果", "仅失败"}:
            rows.extend(("failed", failed) for failed in self.current_result.failed_files)
        return rows

    def refresh_table(self) -> None:
        """Refresh table according to the current result filter."""

        rows = self._get_filtered_rows()
        total_rows = len(rows)
        self.result_table.setRowCount(total_rows)
        self.table_row_payloads = []

        for row_index, (row_type, payload) in enumerate(rows):
            self.table_row_payloads.append((row_type, payload))
            if row_type == "invoice":
                invoice = payload
                values = [
                    invoice.status,
                    invoice.source_file,
                    invoice.invoice_number,
                    invoice.invoice_type,
                    invoice.invoice_date,
                    invoice.buyer_name,
                    invoice.seller_name,
                    invoice.total_amount,
                    invoice.project_name,
                    invoice.error_message,
                ]
                bg_color = Qt.GlobalColor.yellow if invoice.status != "success" else None
            else:
                failed = payload
                values = [
                    "failed",
                    failed.source_file,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    f"{failed.error_type}: {failed.error_message}",
                ]
                bg_color = Qt.GlobalColor.red

            for column_index, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                if column_index == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if bg_color is not None:
                    item.setBackground(bg_color)
                self.result_table.setItem(row_index, column_index, item)
        self._save_history()

    def show_table_context_menu(self, position) -> None:
        """Show the table context menu."""

        menu = QMenu(self)
        copy_cell_action = QAction("复制单元格", self)
        copy_row_action = QAction("复制整行", self)
        export_filtered_action = QAction("导出当前筛选结果", self)

        copy_cell_action.triggered.connect(self.copy_selected_cell)
        copy_row_action.triggered.connect(self.copy_selected_row)
        export_filtered_action.triggered.connect(self.export_filtered_results)

        menu.addAction(copy_cell_action)
        menu.addAction(copy_row_action)
        menu.addSeparator()
        menu.addAction(export_filtered_action)
        menu.exec(self.result_table.viewport().mapToGlobal(position))

    def copy_selected_cell(self) -> None:
        """Copy the currently selected cell text."""

        item = self.result_table.currentItem()
        if item is None:
            return
        QGuiApplication.clipboard().setText(item.text())
        self.append_log("已复制单元格内容")

    def copy_selected_row(self) -> None:
        """Copy the currently selected row text."""

        row = self.result_table.currentRow()
        if row < 0:
            return
        values = []
        for column in range(self.result_table.columnCount()):
            item = self.result_table.item(row, column)
            values.append(item.text() if item is not None else "")
        QGuiApplication.clipboard().setText("\t".join(values))
        self.append_log("已复制整行内容")

    def export_filtered_results(self) -> None:
        """Export rows matching the current filter to Excel."""

        rows = self._get_filtered_rows()
        if not rows:
            QMessageBox.information(self, "提示", "当前筛选结果为空。")
            return

        default_path = str((self.current_output_path or Path.cwd() / "filtered_results.xlsx").with_name("filtered_results.xlsx"))
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出当前筛选结果",
            default_path,
            "Excel 文件 (*.xlsx)",
        )
        if not file_path:
            return

        output_path = Path(file_path).expanduser().resolve()
        try:
            import pandas as pd
        except ImportError as exc:  # pragma: no cover
            QMessageBox.critical(self, "导出失败", f"缺少 pandas 依赖: {exc}")
            return

        invoice_rows = [payload.to_flat_dict() for row_type, payload in rows if row_type == "invoice"]
        failed_rows = [
            {
                "状态": "failed",
                "文件名": payload.source_file,
                "文件路径": payload.source_file_path,
                "错误类型": payload.error_type,
                "错误信息": payload.error_message,
            }
            for row_type, payload in rows
            if row_type == "failed"
        ]
        try:
            with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
                if invoice_rows:
                    from .exporter import InvoiceExporter

                    exporter = InvoiceExporter(DEFAULT_CONFIG)
                    exporter._to_chinese_columns(pd.DataFrame(invoice_rows)).to_excel(
                        writer,
                        index=False,
                        sheet_name="筛选发票",
                    )
                if failed_rows:
                    pd.DataFrame(failed_rows).to_excel(writer, index=False, sheet_name="筛选失败")
        except Exception as exc:  # pragma: no cover
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        self.append_log(f"已导出当前筛选结果到: {output_path}")
        QMessageBox.information(self, "导出成功", f"当前筛选结果已导出到:\n{output_path}")

    def open_output_location(self) -> None:
        """Open the exported file or its parent directory."""

        if self.current_output_path is None:
            return
        target = self.current_output_path if self.current_output_path.exists() else self.current_output_path.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def open_report_file(self) -> None:
        """Open the generated report file."""

        if self.current_result is None or not self.current_result.report_path:
            return
        report_path = Path(self.current_result.report_path)
        target = report_path if report_path.exists() else report_path.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def open_review_directory(self) -> None:
        """Open the review directory."""

        if self.current_output_path is None:
            return
        review_dir = self.current_output_path.parent / "review"
        review_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(review_dir)))

    def show_selected_detail(self, item: QTableWidgetItem) -> None:
        """Show full details for the double-clicked row."""

        row = item.row()
        if row < 0 or row >= len(self.table_row_payloads):
            return
        payload_type, payload = self.table_row_payloads[row]
        if payload_type == "invoice":
            invoice = payload
            detail_text = self._format_invoice_detail(invoice)
            dialog = InvoiceDetailDialog(f"发票详情 - {invoice.source_file}", detail_text, self)
            dialog.exec()
            return
        failed = payload
        detail_text = (
            f"文件名: {failed.source_file}\n"
            f"文件路径: {failed.source_file_path}\n"
            f"错误类型: {failed.error_type}\n"
            f"错误信息: {failed.error_message}\n"
        )
        dialog = InvoiceDetailDialog(f"失败详情 - {failed.source_file}", detail_text, self)
        dialog.exec()

    def _format_invoice_detail(self, invoice: InvoiceRecord) -> str:
        """Format invoice details for the detail dialog."""

        invoice.sync_detail_metadata()
        lines = [
            f"文件名: {invoice.source_file}",
            f"文件路径: {invoice.source_file_path}",
            f"状态: {invoice.status}",
            f"发票代码: {invoice.invoice_code}",
            f"发票号码: {invoice.invoice_number}",
            f"发票种类: {invoice.invoice_type}",
            f"开票日期: {invoice.invoice_date}",
            f"购买方: {invoice.buyer_name}",
            f"购买方税号: {invoice.buyer_tax_id}",
            f"购买方地址电话: {invoice.buyer_address}",
            f"购买方开户行及账号: {invoice.buyer_bank_account}",
            f"销售方: {invoice.seller_name}",
            f"销售方税号: {invoice.seller_tax_id}",
            f"销售方地址电话: {invoice.seller_address}",
            f"销售方开户行及账号: {invoice.seller_bank_account}",
            f"项目名称: {invoice.project_name}",
            f"发票备注: {invoice.invoice_remark}",
            f"不含税金额: {invoice.amount_without_tax}",
            f"税额: {invoice.tax_amount}",
            f"价税合计: {invoice.total_amount}",
            f"文本来源: {invoice.text_source}",
            f"置信度: {invoice.confidence}",
            f"重复发票: {invoice.is_duplicate}",
            f"重复组: {invoice.duplicate_group}",
            f"金额校验: {invoice.amount_check}",
            f"日期校验: {invoice.date_check}",
            f"购买方税号校验: {invoice.buyer_tax_id_check}",
            f"销售方税号校验: {invoice.seller_tax_id_check}",
            f"明细金额校验: {invoice.detail_amount_check}",
            f"明细税额校验: {invoice.detail_tax_check}",
            f"错误信息: {invoice.error_message}",
            "校验错误:",
            "  " + ("\n  ".join(invoice.validation_errors) if invoice.validation_errors else "无"),
            "明细项目:",
        ]
        if invoice.items:
            for item in invoice.items:
                lines.append(
                    f"  {item.item_index}. {item.goods_name} | 数量 {item.quantity} | 单价 {item.unit_price} | "
                    f"金额 {item.amount} | 税率 {item.tax_rate} | 税额 {item.tax_amount}"
                )
        else:
            lines.append("  无")
        return "\n".join(lines)

    def export_results(self) -> None:
        """Export current results to an Excel file."""

        if self.current_result is None:
            QMessageBox.information(self, "提示", "当前没有可导出的结果。")
            return

        default_path = str(self.current_output_path or Path.cwd() / DEFAULT_CONFIG.output_filename)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出 Excel",
            default_path,
            "Excel 文件 (*.xlsx)",
        )
        if not file_path:
            return

        output_path = Path(file_path).expanduser().resolve()
        try:
            from .exporter import InvoiceExporter

            exporter = InvoiceExporter(DEFAULT_CONFIG)
            exporter.export_excel(self.current_result, output_path)
        except Exception as exc:  # pragma: no cover
            QMessageBox.critical(self, "导出失败", str(exc))
            return

        QMessageBox.information(self, "导出成功", f"结果已导出到:\n{output_path}")
        self.current_output_path = output_path
        self._save_history()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Persist UI state before closing."""

        self._save_history()
        super().closeEvent(event)


def main() -> int:
    """Launch the desktop application."""

    app = QApplication(sys.argv)
    window = InvoiceMainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
