from pathlib import Path

from modules.components.base import ExecutionContext
from modules.components.date_picker.base import DateOption
from modules.platforms.miaoshou.components.orders_config import OrdersSelectors
from modules.platforms.miaoshou.components.orders_export_base import (
    MiaoshouOrdersExportBase,
)
from modules.platforms.miaoshou.components.orders_shopee_export import (
    MiaoshouOrdersShopeeExport,
)
from modules.platforms.miaoshou.components.orders_tiktok_export import (
    MiaoshouOrdersTiktokExport,
)


def _ctx():
    return ExecutionContext(
        platform="miaoshou",
        account={"label": "acc", "store_name": "shop"},
        logger=None,
        config={},
    )


def test_miaoshou_orders_export_builds_orders_detail_url_by_subtype():
    component = MiaoshouOrdersExportBase(_ctx())

    assert (
        component._orders_detail_url("shopee")
        == "https://erp.91miaoshou.com/stat/profit_statistics/detail?platform=shopee"
    )
    assert (
        component._orders_detail_url("tiktok")
        == "https://erp.91miaoshou.com/stat/profit_statistics/detail?platform=tiktok"
    )


def test_miaoshou_orders_export_returns_success_message_and_file_path():
    component = MiaoshouOrdersExportBase(_ctx())

    result = type(component)._build_success_result(
        "ok", "data/raw/2026/miaoshou_orders_monthly_20260327_120000.xlsx"
    )

    assert result.success is True
    assert result.message == "ok"
    assert (
        result.file_path == "data/raw/2026/miaoshou_orders_monthly_20260327_120000.xlsx"
    )


def test_miaoshou_orders_export_returns_error_message_in_message_field():
    component = MiaoshouOrdersExportBase(_ctx())

    result = type(component)._build_error_result("download timeout")

    assert result.success is False
    assert result.message == "download timeout"
    assert result.file_path is None


def test_miaoshou_orders_export_resolves_preset_aliases_from_ui_runtime_config():
    component = MiaoshouOrdersExportBase(_ctx())

    assert component._resolve_preset_option("last_7_days") is DateOption.LAST_7_DAYS
    assert component._resolve_preset_option("last_30_days") is DateOption.LAST_30_DAYS
    assert component._resolve_preset_option("yesterday") is DateOption.YESTERDAY
    assert component._resolve_preset_option("今天") is DateOption.TODAY_REALTIME


def test_miaoshou_orders_config_declares_export_menu_entries_and_progress_titles():
    selectors = OrdersSelectors()

    assert "导出全部订单" in selectors.export_menu_items
    assert "正在导出" in selectors.export_progress_titles
    assert "正在导出订单" in selectors.export_progress_texts


def test_miaoshou_orders_config_declares_date_shortcuts_and_custom_inputs():
    selectors = OrdersSelectors()

    assert "昨天" in selectors.date_shortcuts
    assert "近7天" in selectors.date_shortcuts
    assert "近30天" in selectors.date_shortcuts
    assert "开始日期" in selectors.custom_date_input_names
    assert "结束日期" in selectors.custom_date_input_names
    assert "开始时间" in selectors.custom_time_input_names
    assert "结束时间" in selectors.custom_time_input_names


def test_miaoshou_orders_config_date_shortcuts_drop_stale_60_day_entry():
    """2026-12-14：新版妙手日期面板侧栏只有 近90天，没有 近60天。

    旧值里的「近60天」是改版前留下的 ⇒ 留着它只会让就绪判定多空转一次。
    """
    selectors = OrdersSelectors()

    assert "近90天" in selectors.date_shortcuts
    assert "近60天" not in selectors.date_shortcuts


def test_miaoshou_orders_config_declares_search_results_ready_signals():
    """2026-12-14：就绪信号换成「订单编号」表头 + 表体行数/空态。"""
    selectors = OrdersSelectors()

    assert "订单编号" in selectors.search_ready_header_texts
    assert selectors.search_ready_row_selector == ".pro-virtual-table__row"
    assert selectors.search_ready_empty_selector == ".pro-virtual-table__empty-text"
    assert selectors.date_trigger_text_fallbacks == ()


def test_miaoshou_orders_export_source_captures_download_before_menu_click():
    source = Path(
        "modules/platforms/miaoshou/components/orders_export_base.py"
    ).read_text(encoding="utf-8")

    assert "async with page.expect_download(" in source
    assert "导出全部订单" in source
    assert "正在导出" in source
    assert "await self._click_search(page)" in source


def test_miaoshou_orders_export_scopes_orders_subtype_to_platform_radio_instead_of_global_text_match():
    """平台定位必须落在**平台 radio** 上，不能用全局文本匹配。

    历史做法：``page.get_by_text("平台")`` → 往上找 radiogroup 祖先 →
    在里面按文案找平台名。2026-11-30 实测该结构成立，但「按文案找」
    仍依赖 label 文本，且结算状态那组 ``label.jx-radio`` 同样带
    ``is-checked`` ⇒ 容易误判。

    现在改成：**按 radio input 的 value 定位**（``shopee`` / ``tiktok`` /
    ``lazada``），与页面文案解耦，也不会撞上结算状态组。
    """
    source = Path(
        "modules/platforms/miaoshou/components/orders_export_base.py"
    ).read_text(encoding="utf-8")

    assert "target = page.get_by_text(label, exact=True).first" not in source
    assert 'page.get_by_text("平台", exact=True).first' not in source
    assert "label.jx-radio" in source
    assert "_find_radio_by_input_value" in source
    # 平台 radio 的选中态 class 是 is-checked（不是 aria-checked）
    assert "is-checked" in source


def test_miaoshou_order_export_wrappers_fix_sub_domains():
    assert MiaoshouOrdersShopeeExport.sub_domain == "shopee"
    assert MiaoshouOrdersTiktokExport.sub_domain == "tiktok"


def test_miaoshou_orders_export_maps_platform_subtype_to_ui_labels():
    component = MiaoshouOrdersExportBase(_ctx())

    assert component._orders_subtype_label("shopee") == "Shopee"
    assert component._orders_subtype_label("tiktok") == "TikTok"
    assert component._orders_subtype_label("lazada") == "Lazada"


def test_miaoshou_orders_config_declares_export_confirm_dialog_candidates():
    selectors = OrdersSelectors()

    assert "提示" in selectors.export_confirm_dialog_titles
    assert "确定导出" in selectors.export_confirm_button_texts
    assert any("字段" in text for text in selectors.export_confirm_body_texts)


def test_miaoshou_orders_export_source_confirms_export_when_dialog_appears():
    source = Path(
        "modules/platforms/miaoshou/components/orders_export_base.py"
    ).read_text(encoding="utf-8")

    assert "await self._confirm_export_if_needed(page)" in source
