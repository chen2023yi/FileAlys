# GUI 模块

<cite>
**引用文件**
- [invoice_processor/gui.py](file://invoice_processor/gui.py)
- [gui_main.py](file://gui_main.py)
</cite>

## 职责
- 提供桌面操作界面（选择输入目录、输出路径、启动/取消任务、导出筛选结果等）。
- 表格展示处理结果并支持双击查看详情、右键导出当前筛选结果。

## 主要组件
- `InvoiceMainWindow`：主窗口，包含 `BatchWorker` 后台线程。
- `InvoiceDetailDialog`：显示发票完整字段与明细。

## 运行
见 [快速开始](../快速开始.md) 的 GUI 部分。