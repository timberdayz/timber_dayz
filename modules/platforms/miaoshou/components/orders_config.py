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

DATE_SHORTCUTS: Final[list[str]] = [
    "今天",
    "昨天",
    "近7天",
    "近30天",
    "近60天",
]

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

    export_button_texts: tuple[str, ...] = tuple(EXPORT_BUTTON_TEXTS)
    export_menu_items: tuple[str, ...] = tuple(EXPORT_MENU_ITEMS)
    export_progress_titles: tuple[str, ...] = tuple(EXPORT_PROGRESS_TITLES)
    export_progress_texts: tuple[str, ...] = tuple(EXPORT_PROGRESS_TEXTS)
    export_confirm_dialog_titles: tuple[str, ...] = tuple(EXPORT_CONFIRM_DIALOG_TITLES)
    export_confirm_body_texts: tuple[str, ...] = tuple(EXPORT_CONFIRM_BODY_TEXTS)
    export_confirm_button_texts: tuple[str, ...] = tuple(EXPORT_CONFIRM_BUTTON_TEXTS)
    date_shortcuts: tuple[str, ...] = tuple(DATE_SHORTCUTS)
    custom_date_input_names: tuple[str, ...] = tuple(CUSTOM_DATE_INPUT_NAMES)
    custom_time_input_names: tuple[str, ...] = tuple(CUSTOM_TIME_INPUT_NAMES)
    search_button_texts: tuple[str, ...] = tuple(SEARCH_BUTTON_TEXTS)
    popup_close_buttons: tuple[str, ...] = tuple(POPUP_CLOSE_SELECTORS)
    close_poll_max_rounds: int = CLOSE_POLL_MAX_ROUNDS
    close_poll_interval_ms: int = CLOSE_POLL_INTERVAL_MS
    progress_texts: tuple[str, ...] = tuple(PROGRESS_TEXTS)
    data_type_dir: str = DATA_TYPE_DIR
