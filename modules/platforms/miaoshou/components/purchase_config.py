"""
Miaoshou ERP purchase (采购单) component config

Centralizes selectors used by the async-export purchase flow.
Mirrors the orders_config / inventory_config convention.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Tuple

BASE_URL: Final[str] = "https://erp.91miaoshou.com"
PURCHASE_GOODS_PATH: Final[str] = "/purchase/goods"
PURCHASE_EXPORT_RECORD_PATH: Final[str] = "/purchase/export_record"

STATUS_TABS: Final[Tuple[str, ...]] = (
    "全部",
    "草稿箱",
    "待审核",
    "待收货",
    "已完成",
    "已取消/退货",
)

FILTER_FIELD_NAMES: Final[Tuple[str, ...]] = (
    "采购单号",
    "货源单号",
    "商品SKU",
    "中文名称",
    "收货仓库",
    "供货商",
    "有无物流单号",
    "备注",
    "采购员",
    "创建日期",
    "采购单类型",
    "关联包裹号",
)

DATE_SHORTCUTS: Final[Tuple[str, ...]] = (
    "今天",
    "昨天",
    "近7天",
    "近30天",
    "近90天",
)

#: 妙手页面上的默认点击超时（毫秒）——1500ms 在真实页面上是随机失败源。
CLICK_TIMEOUT_MS: Final[int] = 5000

#: 日期面板容器（``div.jx-picker-panel``）—— 判定「点击之后面板真的开了吗」。
DATE_PANEL_SELECTOR: Final[str] = ".jx-picker-panel"

#: 日期控件的 combobox 触发器（按 role=combobox + 可访问名定位）。
DATE_TRIGGER_COMBOBOX_NAMES: Final[Tuple[str, ...]] = ("开始时间", "结束时间")

#: 文本触发器回退 —— 采购域**保留**（采购单列表的日期筛选仍是「创建日期」/
#: 「创建时间」文本触发），与 orders 域故意留空形成对照。
DATE_TRIGGER_TEXT_FALLBACKS: Final[Tuple[str, ...]] = ("创建日期", "创建时间")

#: 点击日期控件触发器的超时（毫秒）。
DATE_TRIGGER_CLICK_TIMEOUT_MS: Final[int] = 3000

#: 日期面板就绪的整体预算（毫秒）——旧实现每个快捷词各等 5s，最多空等 25s。
DATE_READY_TIMEOUT_MS: Final[int] = 8000
DATE_READY_POLL_INTERVAL_MS: Final[int] = 250

#: 「面板真的打开」的等待预算（毫秒）与轮询间隔。
#:
#: ⚠ 面板在触发器点击后要等一次 XHR 才展开 ⇒ 点击后立刻判一次会把
#:    「还没打开」误判成「点空了」。
DATE_PANEL_OPEN_TIMEOUT_MS: Final[int] = 15000
DATE_PANEL_OPEN_POLL_INTERVAL_MS: Final[int] = 250

#: 行内区间框写入超时（毫秒）。
DATE_INPUT_FILL_TIMEOUT_MS: Final[int] = 3000
DATE_INPUT_CLICK_TIMEOUT_MS: Final[int] = 1500

#: 日期面板里四个输入框的 placeholder。
DATE_PANEL_FIELD_NAMES: Final[Tuple[Tuple[str, str], ...]] = (
    ("start_date", "开始日期"),
    ("start_time", "开始时间"),
    ("end_date", "结束日期"),
    ("end_time", "结束时间"),
)

#: 面板输入框的写入重试次数 / 重试间隔（毫秒）。
#:
#: ⚠ 面板刚打开时输入框是**异步挂载**的 ⇒ 定位不到时要等一等再重查，
#:    而不是立刻放弃（放弃会导致退到行内兜底、面板模型与行内脱节）。
DATE_PANEL_FIELD_FILL_ATTEMPTS: Final[int] = 5
DATE_PANEL_FIELD_FILL_RETRY_MS: Final[int] = 300

#: 面板字段写入后的**回读校验**重试次数。
DATE_PANEL_FIELD_VERIFY_ATTEMPTS: Final[int] = 3

#: 页面就绪信号（标题可见）的等待预算（毫秒，单次尝试）。
#:
#: ⚠ 2026-12-14 实测：数据接口劣化时页面标题要 **11.1s** 才出现 ⇒ 旧值
#:    15000ms 余量太小。
NAV_READY_TIMEOUT_MS: Final[int] = 40000

#: 页面就绪失败时的**总尝试次数**（含首次）—— 每次重试都重新加载页面。
NAV_READY_ATTEMPTS: Final[int] = 2

#: 重载重试的退避基数（秒，指数退避）。
NAV_READY_BACKOFF_BASE_S: Final[float] = 2.0

#: 自定义区间「已生效」的判定预算（毫秒）与轮询间隔。
DATE_APPLIED_TIMEOUT_MS: Final[int] = 10000
DATE_APPLIED_POLL_INTERVAL_MS: Final[int] = 400

CUSTOM_DATE_INPUT_NAMES: Final[Tuple[str, ...]] = (
    "开始日期",
    "结束日期",
)

CUSTOM_TIME_INPUT_NAMES: Final[Tuple[str, ...]] = (
    "开始时间",
    "结束时间",
)

IMPORT_EXPORT_BUTTON_TEXT: Final[str] = "导入/导出"

EXPORT_MENU_ITEMS: Final[Tuple[str, ...]] = (
    "导入采购单",
    "导出选中",
    "导出全部搜索结果",
    "导出记录",
)

EXPORT_FIELD_GROUPS: Final[Tuple[str, ...]] = (
    "采购单信息",
    "商品信息",
    "关联运单信息",
)

EXPORT_FIELD_GROUPS_FULL_SELECT_TEXT: Final[str] = "全选"

PROGRESS_DIALOG_TITLE: Final[str] = "正在导出"

PROGRESS_TEXT_VARIANTS: Final[Tuple[str, ...]] = (
    "正在导出包裹",
    "正在导出",
    "生成中",
    "处理中",
    "排队中",
)

EXPORT_RECORD_ROW_READY_TEXTS: Final[Tuple[str, ...]] = (
    "导出成功",
    "可下载",
    "下载",
)

EXPORT_BTN_TEXTS: Final[Tuple[str, ...]] = (
    "导出",
    "确定导出",
)

CANCEL_BTN_TEXTS: Final[Tuple[str, ...]] = ("取消",)

CLOSE_BTN_TEXTS: Final[Tuple[str, ...]] = (
    "关闭",
    "我知道了",
)

EXPORT_RECORD_POLL_INTERVAL_S: Final[int] = 5
EXPORT_RECORD_POLL_TIMEOUT_S: Final[int] = 300

POPUP_CLOSE_SELECTORS: Final[Tuple[str, ...]] = (
    ".ant-modal-close",
    ".ant-modal-wrap .ant-modal-close",
    ".ant-drawer-close",
    ".ant-notification-notice-close",
    ".ant-popover .ant-popover-close",
    "button[aria-label='关闭此对话框']",
    ".jx-dialog__headerbtn",
    ".jx-dialog__close",
    ".notice-message-box-dialog .jx-dialog__headerbtn",
    ".notice-message-box-dialog footer .pro-button",
    "button:has-text(我知道了)",
    "button:has-text(知道了)",
    "button:has-text(关闭)",
    "button:has-text(确认)",
    "button:has-text(确定)",
    "button:has-text(取消)",
    "button:has-text(OK)",
)

CLOSE_POLL_MAX_ROUNDS: Final[int] = 20
CLOSE_POLL_INTERVAL_MS: Final[int] = 300

DATA_TYPE_DIR: Final[str] = "purchase"


@dataclass(frozen=True)
class PurchaseSelectors:
    base_url: str = BASE_URL
    purchase_path: str = PURCHASE_GOODS_PATH
    export_record_path: str = PURCHASE_EXPORT_RECORD_PATH
    # miaoshou /purchase/goods 状态 tab 通过 URL 参数切换（默认 "全部"）。
    # 与 orders 的 subtype 用 URL 参数表达的哲学一致 —— 避免依赖 UI click
    # （purchase 状态 tab 用 role="label" 渲染，Playwright actionability 检查会超时）。
    purchase_tab_param: str = "all"
    status_tabs: Tuple[str, ...] = STATUS_TABS
    filter_field_names: Tuple[str, ...] = FILTER_FIELD_NAMES
    date_shortcuts: Tuple[str, ...] = DATE_SHORTCUTS
    click_timeout_ms: int = CLICK_TIMEOUT_MS
    date_panel_selector: str = DATE_PANEL_SELECTOR
    date_trigger_combobox_names: Tuple[str, ...] = DATE_TRIGGER_COMBOBOX_NAMES
    date_trigger_text_fallbacks: Tuple[str, ...] = DATE_TRIGGER_TEXT_FALLBACKS
    date_trigger_click_timeout_ms: int = DATE_TRIGGER_CLICK_TIMEOUT_MS
    date_ready_timeout_ms: int = DATE_READY_TIMEOUT_MS
    date_ready_poll_interval_ms: int = DATE_READY_POLL_INTERVAL_MS
    date_panel_open_timeout_ms: int = DATE_PANEL_OPEN_TIMEOUT_MS
    date_panel_open_poll_interval_ms: int = DATE_PANEL_OPEN_POLL_INTERVAL_MS
    date_input_fill_timeout_ms: int = DATE_INPUT_FILL_TIMEOUT_MS
    date_input_click_timeout_ms: int = DATE_INPUT_CLICK_TIMEOUT_MS
    date_panel_field_names: Tuple[Tuple[str, str], ...] = DATE_PANEL_FIELD_NAMES
    date_panel_field_fill_attempts: int = DATE_PANEL_FIELD_FILL_ATTEMPTS
    date_panel_field_fill_retry_ms: int = DATE_PANEL_FIELD_FILL_RETRY_MS
    date_panel_field_verify_attempts: int = DATE_PANEL_FIELD_VERIFY_ATTEMPTS
    nav_ready_timeout_ms: int = NAV_READY_TIMEOUT_MS
    nav_ready_attempts: int = NAV_READY_ATTEMPTS
    nav_ready_backoff_base_s: float = NAV_READY_BACKOFF_BASE_S
    date_applied_timeout_ms: int = DATE_APPLIED_TIMEOUT_MS
    date_applied_poll_interval_ms: int = DATE_APPLIED_POLL_INTERVAL_MS
    custom_date_input_names: Tuple[str, ...] = CUSTOM_DATE_INPUT_NAMES
    custom_time_input_names: Tuple[str, ...] = CUSTOM_TIME_INPUT_NAMES
    import_export_button_text: str = IMPORT_EXPORT_BUTTON_TEXT
    export_menu_items: Tuple[str, ...] = EXPORT_MENU_ITEMS
    export_field_groups: Tuple[str, ...] = EXPORT_FIELD_GROUPS
    export_field_groups_full_select_text: str = EXPORT_FIELD_GROUPS_FULL_SELECT_TEXT
    progress_dialog_title: str = PROGRESS_DIALOG_TITLE
    progress_text_variants: Tuple[str, ...] = PROGRESS_TEXT_VARIANTS
    export_record_row_ready_texts: Tuple[str, ...] = EXPORT_RECORD_ROW_READY_TEXTS
    export_btn_texts: Tuple[str, ...] = EXPORT_BTN_TEXTS
    cancel_btn_texts: Tuple[str, ...] = CANCEL_BTN_TEXTS
    close_btn_texts: Tuple[str, ...] = CLOSE_BTN_TEXTS
    export_record_poll_interval_s: int = EXPORT_RECORD_POLL_INTERVAL_S
    export_record_poll_timeout_s: int = EXPORT_RECORD_POLL_TIMEOUT_S
    popup_close_buttons: Tuple[str, ...] = POPUP_CLOSE_SELECTORS
    close_poll_max_rounds: int = CLOSE_POLL_MAX_ROUNDS
    close_poll_interval_ms: int = CLOSE_POLL_INTERVAL_MS
    data_type_dir: str = DATA_TYPE_DIR
