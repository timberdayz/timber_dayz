"""
Miaoshou ERP orders performance config for the Shopee/TikTok profit-detail page.

This module is import-side-effect free and only defines selectors/constants.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

BASE_URL: Final[str] = "https://erp.91miaoshou.com"
ORDER_SUBTYPES: Final[list[str]] = ["shopee", "tiktok"]
DEEP_LINK_TEMPLATE: Final[str] = "/stat/profit_statistics/detail?platform={platform}"

#: 利润明细页的**维度** radio 组（2026-11-30 真实页面取证）。
#:
#: 页面结构（``/stat/profit_statistics/detail``）:
#:
#:   ``div.jx-radio-group.dimension-radio-group[role=radiogroup]``
#:     ├─ ``label.jx-radio-button`` → ``input[value=order]``        「订单」
#:     ├─ ``label.jx-radio-button`` → ``input[value=orderAndItem]``  「订单&产品」
#:     ├─ ``label.jx-radio-button`` → ``input[value=shop]``         「店铺」
#:     └─ ``label.jx-radio-button`` → ``input[value=package]``      「包裹」
#:
#: 选中态标记是 ``label`` 上的 ``is-active``（**不是** ``aria-checked``）。
#:
#: ⚠ **为什么订单采集必须显式切到「订单&产品」**
#: --------------------------------------------------
#: 1. 「订单」维度是**订单级汇总**，导出文件里**没有** SKU 列
#:    ⇒ 采集不到 ``sku_id`` / ``platform_sku`` / ``product_sku``。
#: 2. 切换**平台**时页面会把维度**重置**成该平台的默认维度 —— 实测
#:    （2026-11-30）：先把维度钉在「店铺」，再切平台，维度落回
#:    ``orderAndItem`` ⇒ **每次换平台后维度都会被重置**。
#:    ⇒ 不能假设「切完平台维度还对」，必须**显式重切并校验**。
#:
#: ⇒ 组件里固定执行「先切平台 → 再切维度 → 校验维度生效」。
#:
#: ⚠ 选择器写法：这里存**不带点**的 class 名（``jx-radio-group`` 与
#:    ``dimension-radio-group``），由组件拼成 ``.jx-radio-group.dimension-radio-group``。
#:    **不能**写成 ``"jx-radio-group dimension-radio-group"`` —— 那是 CSS 的
#:    「后代组合符」，会去找「jx-radio-group 的**后代**里的
#:    dimension-radio-group」，匹配不到任何东西。
DIMENSION_RADIO_GROUP_CLASS: Final[str] = "jx-radio-group.dimension-radio-group"

#: 订单采集使用的维度值（``input[value]``）与页面文案。
DIMENSION_ORDER: Final[str] = "order"
DIMENSION_ORDER_AND_ITEM: Final[str] = "orderAndItem"
DIMENSION_LABELS: Final[dict[str, str]] = {
    DIMENSION_ORDER: "订单",
    DIMENSION_ORDER_AND_ITEM: "订单&产品",
    "shop": "店铺",
    "package": "包裹",
}

#: 平台 radio 的选中态 class（**不是** ``is-active``）。
PLATFORM_CHECKED_CLASS: Final[str] = "is-checked"

#: 平台 radio 内部的可见文本节点 —— ``label.jx-radio`` 本身被 tooltip
#: 包裹层覆盖，直接点 ``label`` 会超时 ⇒ 点内部这个 span。
PLATFORM_ITEM_CLASS: Final[str] = "platform-item"

#: 切换平台 / 维度后等待状态落定的轮询参数。
SWITCH_SETTLE_TIMEOUT_MS: Final[int] = 15000
SWITCH_SETTLE_POLL_INTERVAL_MS: Final[int] = 250

EXPORT_BUTTON_TEXTS: Final[list[str]] = [
    "导出数据",
]

EXPORT_MENU_ITEMS: Final[list[str]] = [
    "导出全部订单",
    "导出所选订单",
    "导出任务记录",
]

EXPORT_PROGRESS_TITLES: Final[list[str]] = [
    "正在导出",
]

EXPORT_PROGRESS_TEXTS: Final[list[str]] = [
    "正在导出订单",
    "正在导出",
    "导出成功,正在下载",
    "导出成功",
    "正在下载",
]

EXPORT_CONFIRM_DIALOG_TITLES: Final[list[str]] = [
    "提示",
]

EXPORT_CONFIRM_BODY_TEXTS: Final[list[str]] = [
    "导出的数据字段与当前列表显示的字段相同",
]

EXPORT_CONFIRM_BUTTON_TEXTS: Final[list[str]] = [
    "确定导出",
]

#: 日期面板侧栏的快捷按钮（2026-12-14 真实页面取证）。
#:
#: ⚠ 旧值里混了一个「近60天」—— 新版妙手面板的侧栏只有
#:    今天 / 昨天 / 近7天 / 近30天 / **近90天** / 本周 / 上周 / 本月 / 上月，
#:    「近60天」**不存在** ⇒ 留着它只会让就绪判定多空转一次。
DATE_SHORTCUTS: Final[list[str]] = [
    "今天",
    "昨天",
    "近7天",
    "近30天",
    "近90天",
]

#: 妙手页面上的默认点击超时（毫秒）。
#:
#: ⚠ 2026-12-14 实测：旧值 1500ms 在真实页面上是**随机失败源** ——
#:    「搜索」按钮 timeout=1500 必超时、5000 成功（Playwright 的
#:    actionability 判定在妙手页面上经常超过 1.5s）。
CLICK_TIMEOUT_MS: Final[int] = 5000

#: 日期面板容器（``div.jx-picker-panel``）—— 用来判定「点击之后面板真的开了吗」。
DATE_PANEL_SELECTOR: Final[str] = ".jx-picker-panel"

#: 日期控件的 combobox 触发器（按 role=combobox + 可访问名定位）。
DATE_TRIGGER_COMBOBOX_NAMES: Final[tuple[str, ...]] = ("开始时间", "结束时间")

#: 文本触发器回退 —— **orders 域故意留空**。
#:
#: ⚠ 为什么 orders 域不能再用「下单时间」文本回退（2026-12-14 修复）
#:    --------------------------------------------------------------
#: 新版利润明细页里，「下单时间」是**时间维度 select**（下单时间/结算时间/
#: 付款时间/发货时间/截止发货时间/采购时间/采购发货）的触发文本，
#: **不是**日期控件 ⇒ 点它只会展开那个下拉，日期面板永远不会打开。
#: 旧实现「combobox 点击超时 → 静默回退文本」正是失败根因：
#: 点错控件后白等 25s，最后报「日期快捷按钮不可见」。
#:
#: ⇒ orders 域只认结构定位（combobox / 行内 ``input.jx-range-input``）。
#:    采购域仍是文本触发（``创建日期`` / ``创建时间``），见 purchase_config。
DATE_TRIGGER_TEXT_FALLBACKS: Final[tuple[str, ...]] = ()

#: 点击日期控件触发器的超时（毫秒）。旧值 1500ms 太脆，实测经常点不动。
DATE_TRIGGER_CLICK_TIMEOUT_MS: Final[int] = 5000

#: 日期面板就绪（面板可见 + 命中一个快捷按钮）的整体预算（毫秒）。
#:
#: ⚠ 旧实现是「每个快捷词各等 5s」⇒ 面板没开时最多空等 5×5s=25s。
DATE_READY_TIMEOUT_MS: Final[int] = 8000
DATE_READY_POLL_INTERVAL_MS: Final[int] = 250

#: 「面板真的打开」的等待预算（毫秒）与轮询间隔。
#:
#: ⚠ 2026-12-14 劣化网络实测：面板在触发器点击后要等一次 XHR 才展开 ⇒
#:    点击后**立刻**判一次会把「还没打开」误判成「点空了」。
DATE_PANEL_OPEN_TIMEOUT_MS: Final[int] = 15000
DATE_PANEL_OPEN_POLL_INTERVAL_MS: Final[int] = 250

#: 行内区间框（``input.jx-range-input``）写入超时（毫秒）。
DATE_INPUT_FILL_TIMEOUT_MS: Final[int] = 3000
DATE_INPUT_CLICK_TIMEOUT_MS: Final[int] = 1500

#: 日期面板里四个输入框的 placeholder（2026-12-14 取证，2026-12-21 复核）。
#:
#: ⚠ 2026-12-21 真实页面复核（实测值）：
#:    - 「开始日期 / 结束日期」框存**纯日期**（``2026-12-01``）；
#:    - 「开始时间 / 结束时间」框存**纯时间**（``00:00:00`` / ``23:59:59``）。
#:
#: ⇒ 写入时必须按这个格式给值：日期框给 ``YYYY-MM-DD``，时间框给 ``HH:mm:ss``。
#:    写完整时间戳（``2026-12-01 00:00:00``）会被妙手解析失败 ⇒ 回读变成
#:    **打开面板那一刻的当前时间**（实测 ``20:06:12``）⇒ 导出区间整体偏移。
#:
#: ⚠ 另一个坑：妙手**行内**区间框的 placeholder 也是「开始时间 / 结束时间」
#:    ⇒ 全页按 placeholder 定位会命中**行内**那个 ⇒ 必须限定在面板内部找。
DATE_PANEL_FIELD_NAMES: Final[tuple[tuple[str, str], ...]] = (
    ("start_date", "开始日期"),
    ("start_time", "开始时间"),
    ("end_date", "结束日期"),
    ("end_time", "结束时间"),
)

#: 面板输入框的写入重试次数 / 重试间隔（毫秒）。
#:
#: ⚠ 2026-12-14 实测（劣化网络）：面板刚打开时四个输入框是**异步挂载**的
#:    ⇒ 立刻定位会拿到「不存在」。旧实现此时**直接放弃**（不重试）⇒ 权威
#:    路径失败 ⇒ 退到行内兜底 ⇒ 面板模型仍是旧值（结束日期=今天）⇒ 导出
#:    区间多带一整段（实测 12-01~12-05 被导成 12-01~今天）。
DATE_PANEL_FIELD_FILL_ATTEMPTS: Final[int] = 5
DATE_PANEL_FIELD_FILL_RETRY_MS: Final[int] = 300

#: 面板字段写入后的**回读校验**重试次数（慢网下响应式更新比 fill 慢）。
DATE_PANEL_FIELD_VERIFY_ATTEMPTS: Final[int] = 3

#: 「搜索结果就绪」信号（2026-12-14 真实页面取证）。
#:
#: ⚠ 旧实现等的是「数据汇总」+「**订单信息**」两段文本。妙手改版后订单明细页
#:    **没有**「订单信息」这段文案了（分组表头变成「基础信息 / 利润数据 /
#:    平台收入/支出 / 订单成本 / 操作」）⇒ 旧实现必然等满 15s 再超时。
#:
#: 新的稳定信号：表头列「订单编号」（唯一且每次渲染都在）+ 表体行数稳定 /
#: 无数据时的空态占位 ``.pro-virtual-table__empty-text``。
SEARCH_READY_HEADER_TEXTS: Final[tuple[str, ...]] = ("订单编号",)
SEARCH_READY_ROW_SELECTOR: Final[str] = ".pro-virtual-table__row"
SEARCH_READY_EMPTY_SELECTOR: Final[str] = ".pro-virtual-table__empty-text"

#: 搜索就绪的整体预算（毫秒）。
#:
#: ⚠ 2026-12-14 实测：数据接口 +4s、每 7 个失败 1 个的劣化下，页面标题要
#:    **11.1s** 才出现 ⇒ 旧值 20000ms 对「表格也要跟着重渲染」来说偏紧。
SEARCH_READY_TIMEOUT_MS: Final[int] = 45000

#: 搜索就绪的轮询间隔（毫秒）。
#:
#: ⚠ 旧值 400ms 太快：慢网下表格是**分批**渲染的，间隔太短会把
#:    「还没渲染完」误判成「行数已稳定」。
SEARCH_READY_POLL_INTERVAL_MS: Final[int] = 800

#: 需要连续多少次读到**同样的行数**才判定搜索结果已落定。
#:
#: ⚠ 2026-12-14 实测（数据正确性）：搜索接口失败时页面弹 ``.jx-message``
#:    "Network Error"，而订单明细表**保留旧数据**（行数、内容都不变）⇒
#:    旧判据「连续两次行数一致」会**立刻放行** ⇒ 静默导出上一次的旧数据。
#:    ⇒ 需要连续多次一致 + 配合 :data:`ERROR_TOAST_SELECTOR` 的失败检查。
SEARCH_READY_STABLE_READS: Final[int] = 3

#: 妙手的错误提示（toast）—— 接口失败时弹的就是它（``Network Error``）。
ERROR_TOAST_SELECTOR: Final[str] = ".jx-message"

#: 错误提示的**文案特征**（小写匹配；命中才判定为「接口失败」）。
#:
#: ⚠ 只有 ``.jx-message`` 可见还不够：妙手的 toast 也用于普通提示 ⇒ 必须
#:    命中错误特征才判失败，避免把无关提示当成接口失败。
ERROR_TOAST_TEXT_KEYWORDS: Final[tuple[str, ...]] = (
    "network error",
    "网络异常",
    "请求失败",
    "系统繁忙",
    "服务异常",
    "失败",
    "error",
)

#: 页面就绪信号（标题可见）的等待预算（毫秒，单次尝试）。
#:
#: ⚠ 2026-12-14 实测：接口劣化下标题需要 **11.1s** 才出现 ⇒ 旧值 15000ms
#:    余量只有 26%，稍微再慢一点整条采集链路就挂。
NAV_READY_TIMEOUT_MS: Final[int] = 40000

#: 页面就绪失败时的**总尝试次数**（含首次）—— 每次重试都重新加载页面。
#:
#: ⚠ 妙手这类 SPA 在接口失败后**不会自己重试**，重新加载才是恢复手段。
NAV_READY_ATTEMPTS: Final[int] = 2

#: 重载重试的退避基数（秒，指数退避）。
NAV_READY_BACKOFF_BASE_S: Final[float] = 2.0

#: 自定义区间「已生效」的判定预算（毫秒）与轮询间隔。
#:
#: ⚠ 旧实现是写死 10×200ms≈2s，慢网下控件值回落定 ⇒ 误报「未正确应用」。
DATE_APPLIED_TIMEOUT_MS: Final[int] = 10000
DATE_APPLIED_POLL_INTERVAL_MS: Final[int] = 400

CUSTOM_DATE_INPUT_NAMES: Final[list[str]] = [
    "开始日期",
    "结束日期",
]

CUSTOM_TIME_INPUT_NAMES: Final[list[str]] = [
    "开始时间",
    "结束时间",
]

SEARCH_BUTTON_TEXTS: Final[list[str]] = [
    "搜索",
]

POPUP_CLOSE_SELECTORS: Final[list[str]] = [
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
    "button:has-text('我知道了')",
    "button:has-text('知道了')",
    "button:has-text('关闭')",
    "button:has-text('确认')",
    "button:has-text('确定')",
    "button:has-text('OK')",
    "button:has-text('取消')",
]

CLOSE_POLL_MAX_ROUNDS: Final[int] = 20
CLOSE_POLL_INTERVAL_MS: Final[int] = 300

PROGRESS_TEXTS: Final[list[str]] = [
    "导出成功,正在下载",
    "导出成功",
    "正在下载",
    "正在导出",
    "生成中",
    "处理中",
    "排队中",
    "Generating",
    "Processing",
]

DATA_TYPE_DIR: Final[str] = "orders"


@dataclass(frozen=True)
class OrdersSelectors:
    base_url: str = BASE_URL
    deep_link_template: str = DEEP_LINK_TEMPLATE
    subtypes: tuple[str, ...] = tuple(ORDER_SUBTYPES)

    dimension_radio_group_class: str = DIMENSION_RADIO_GROUP_CLASS
    platform_checked_class: str = PLATFORM_CHECKED_CLASS
    platform_item_class: str = PLATFORM_ITEM_CLASS
    switch_settle_timeout_ms: int = SWITCH_SETTLE_TIMEOUT_MS
    switch_settle_poll_interval_ms: int = SWITCH_SETTLE_POLL_INTERVAL_MS
    click_timeout_ms: int = CLICK_TIMEOUT_MS

    export_button_texts: tuple[str, ...] = tuple(EXPORT_BUTTON_TEXTS)
    export_menu_items: tuple[str, ...] = tuple(EXPORT_MENU_ITEMS)
    export_progress_titles: tuple[str, ...] = tuple(EXPORT_PROGRESS_TITLES)
    export_progress_texts: tuple[str, ...] = tuple(EXPORT_PROGRESS_TEXTS)
    export_confirm_dialog_titles: tuple[str, ...] = tuple(EXPORT_CONFIRM_DIALOG_TITLES)
    export_confirm_body_texts: tuple[str, ...] = tuple(EXPORT_CONFIRM_BODY_TEXTS)
    export_confirm_button_texts: tuple[str, ...] = tuple(EXPORT_CONFIRM_BUTTON_TEXTS)
    date_shortcuts: tuple[str, ...] = tuple(DATE_SHORTCUTS)
    date_panel_selector: str = DATE_PANEL_SELECTOR
    date_trigger_combobox_names: tuple[str, ...] = DATE_TRIGGER_COMBOBOX_NAMES
    date_trigger_text_fallbacks: tuple[str, ...] = DATE_TRIGGER_TEXT_FALLBACKS
    date_trigger_click_timeout_ms: int = DATE_TRIGGER_CLICK_TIMEOUT_MS
    date_ready_timeout_ms: int = DATE_READY_TIMEOUT_MS
    date_ready_poll_interval_ms: int = DATE_READY_POLL_INTERVAL_MS
    date_panel_open_timeout_ms: int = DATE_PANEL_OPEN_TIMEOUT_MS
    date_panel_open_poll_interval_ms: int = DATE_PANEL_OPEN_POLL_INTERVAL_MS
    date_input_fill_timeout_ms: int = DATE_INPUT_FILL_TIMEOUT_MS
    date_input_click_timeout_ms: int = DATE_INPUT_CLICK_TIMEOUT_MS
    date_panel_field_names: tuple[tuple[str, str], ...] = DATE_PANEL_FIELD_NAMES
    date_panel_field_fill_attempts: int = DATE_PANEL_FIELD_FILL_ATTEMPTS
    date_panel_field_fill_retry_ms: int = DATE_PANEL_FIELD_FILL_RETRY_MS
    date_panel_field_verify_attempts: int = DATE_PANEL_FIELD_VERIFY_ATTEMPTS
    custom_date_input_names: tuple[str, ...] = tuple(CUSTOM_DATE_INPUT_NAMES)
    custom_time_input_names: tuple[str, ...] = tuple(CUSTOM_TIME_INPUT_NAMES)
    search_button_texts: tuple[str, ...] = tuple(SEARCH_BUTTON_TEXTS)
    search_ready_header_texts: tuple[str, ...] = SEARCH_READY_HEADER_TEXTS
    search_ready_row_selector: str = SEARCH_READY_ROW_SELECTOR
    search_ready_empty_selector: str = SEARCH_READY_EMPTY_SELECTOR
    search_ready_timeout_ms: int = SEARCH_READY_TIMEOUT_MS
    search_ready_poll_interval_ms: int = SEARCH_READY_POLL_INTERVAL_MS
    search_ready_stable_reads: int = SEARCH_READY_STABLE_READS
    error_toast_selector: str = ERROR_TOAST_SELECTOR
    error_toast_text_keywords: tuple[str, ...] = ERROR_TOAST_TEXT_KEYWORDS
    nav_ready_timeout_ms: int = NAV_READY_TIMEOUT_MS
    nav_ready_attempts: int = NAV_READY_ATTEMPTS
    nav_ready_backoff_base_s: float = NAV_READY_BACKOFF_BASE_S
    date_applied_timeout_ms: int = DATE_APPLIED_TIMEOUT_MS
    date_applied_poll_interval_ms: int = DATE_APPLIED_POLL_INTERVAL_MS
    popup_close_buttons: tuple[str, ...] = tuple(POPUP_CLOSE_SELECTORS)
    close_poll_max_rounds: int = CLOSE_POLL_MAX_ROUNDS
    close_poll_interval_ms: int = CLOSE_POLL_INTERVAL_MS
    progress_texts: tuple[str, ...] = tuple(PROGRESS_TEXTS)
    data_type_dir: str = DATA_TYPE_DIR
