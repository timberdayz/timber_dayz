from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from typing import Any

from modules.components.base import ExecutionContext
from modules.components.date_picker.base import DateOption
from modules.components.export.base import (
    ExportComponent,
    ExportMode,
    ExportResult,
    build_standard_output_root,
)
from modules.components.navigation.base import TargetPage
from modules.platforms.miaoshou.components.click_utils import click_with_force_fallback
from modules.platforms.miaoshou.components.date_picker import (
    MiaoshouCustomDateRange,
    MiaoshouDatePicker,
)
from modules.platforms.miaoshou.components.filters import MiaoshouFilters
from modules.platforms.miaoshou.components.navigation import MiaoshouNavigation
from modules.platforms.miaoshou.components.orders_config import (
    DIMENSION_ORDER_AND_ITEM,
    OrdersSelectors,
)
from modules.utils.path_sanitizer import build_filename


@dataclass(frozen=True)
class CustomDateRange:
    start_date: str
    end_date: str
    start_time: str = "00:00:00"
    end_time: str = "23:59:59"


class MiaoshouOrdersExportBase(ExportComponent):
    platform = "miaoshou"
    component_type = "export"
    data_domain = "orders"
    sub_domain: str | None = None

    def __init__(
        self, ctx: ExecutionContext, selectors: OrdersSelectors | None = None
    ) -> None:
        super().__init__(ctx)
        self.sel = selectors or OrdersSelectors()
        self.navigation_component = MiaoshouNavigation(ctx, self.sel)
        self.date_picker_component = MiaoshouDatePicker(ctx, self.sel)
        self.filters_component = MiaoshouFilters(ctx)

    def _resolved_subtype(self) -> str:
        cfg = self.ctx.config or {}
        return (
            str(cfg.get("orders_subtype") or self.sub_domain or "shopee")
            .strip()
            .lower()
        )

    @staticmethod
    def _orders_subtype_label(subtype: str) -> str:
        normalized = str(subtype or "").strip().lower()
        mapping = {
            "shopee": "Shopee",
            "tiktok": "TikTok",
            "lazada": "Lazada",
        }
        return mapping.get(normalized, normalized.capitalize())

    def _orders_detail_url(self, subtype: str) -> str:
        subtype_norm = (subtype or "shopee").strip().lower()
        return f"{self.sel.base_url}{self.sel.deep_link_template.format(platform=subtype_norm)}"

    @staticmethod
    def _build_success_result(message: str, file_path: str) -> ExportResult:
        return ExportResult(success=True, message=message, file_path=file_path)

    @staticmethod
    def _build_error_result(message: str) -> ExportResult:
        return ExportResult(success=False, message=message, file_path=None)

    @staticmethod
    def _resolve_preset_option(raw: str | None) -> DateOption:
        value = str(raw or "").strip()
        normalized = value.lower()
        mapping = {
            "今天": DateOption.TODAY_REALTIME,
            "today": DateOption.TODAY_REALTIME,
            "today_realtime": DateOption.TODAY_REALTIME,
            "昨天": DateOption.YESTERDAY,
            "yesterday": DateOption.YESTERDAY,
            "近7天": DateOption.LAST_7_DAYS,
            "last_7_days": DateOption.LAST_7_DAYS,
            "last7days": DateOption.LAST_7_DAYS,
            "近30天": DateOption.LAST_30_DAYS,
            "last_30_days": DateOption.LAST_30_DAYS,
            "last30days": DateOption.LAST_30_DAYS,
            "近60天": DateOption.LAST_30_DAYS,
            "last_60_days": DateOption.LAST_30_DAYS,
        }
        return mapping.get(value, mapping.get(normalized, DateOption.YESTERDAY))

    async def _first_visible(
        self, page: Any, names: list[str], *, role: str = "button", timeout: int = 1500
    ) -> Any | None:
        for name in names:
            try:
                locator = page.get_by_role(role, name=name).first
                await locator.wait_for(state="visible", timeout=timeout)
                return locator
            except Exception:
                continue
        return None

    async def _ensure_popup_closed(self, page: Any) -> None:
        for _ in range(self.sel.close_poll_max_rounds):
            closed_any = False
            for selector in self.sel.popup_close_buttons:
                try:
                    locator = page.locator(selector).first
                    if await locator.count() > 0 and await locator.is_visible():
                        await locator.click(timeout=500)
                        closed_any = True
                except Exception:
                    continue
            if not closed_any:
                break
            await page.wait_for_timeout(self.sel.close_poll_interval_ms)

    async def _ensure_orders_subtype_selected(self, page: Any, subtype: str) -> None:
        """切到目标平台，并**等待平台真正落定**。

        为什么必须等（2026-11-30 实测）
        ------------------------------
        平台 radio 的选中态是 ``label.jx-radio.is-checked``，而点击后页面会
        **异步**重新渲染整块利润明细 ⇒ 点击返回的瞬间 ``is-checked`` 可能
        还没落到目标平台上。

        ⇒ 这里轮询回读，直到「选中的平台 == 目标平台」才返回，
        否则后续切维度会作用在**上一个平台**的页面上。
        """
        subtype_norm = (subtype or "shopee").strip().lower()
        radio = await self._find_radio_by_input_value(
            page,
            "label.jx-radio",
            subtype_norm,
            timeout=10000,
        )

        radio_class = await radio.get_attribute("class") or ""
        if self.sel.platform_checked_class not in radio_class:
            # ⚠ ``label.jx-radio`` 外面裹着 tooltip 触发层，直接点 label
            #   会被覆盖 ⇒ 点内部可见的文本节点（``platform-item``）。
            await self._click_platform_radio(page, radio)

        await self._wait_for_state(
            page,
            self._active_platform_value,
            subtype_norm,
            label=f"platform={subtype_norm}",
        )

    async def _find_radio_by_input_value(
        self,
        page: Any,
        label_selector: str,
        value: str,
        *,
        timeout: int,
    ) -> Any:
        """按「label 内部 radio input 的 value」定位对应的 label 元素。

        为什么不用 ``label:has(input[value=...])``
        ------------------------------------------
        ``:has()`` 是 Playwright 独有的扩展选择器，仓库内的测试假对象
        （``backend/tests/miaoshou_page_fakes.py``）的迷你 CSS 解析器
        **不支持**它 ⇒ 用它写生产代码就没法做行为级测试。

        ⇒ 改成「先按 label 定位候选集合 → 逐个读内部 input 的 value」，
        语义完全等价，且真实 Playwright 与假对象都能跑。
        """
        candidates = page.locator(label_selector)
        deadline_ms = timeout
        waited_ms = 0
        while True:
            total = await candidates.count()
            for index in range(total):
                candidate = candidates.nth(index)
                try:
                    input_el = candidate.locator('input[type="radio"]').first
                    if await input_el.count() == 0:
                        continue
                    if await input_el.get_attribute("value") == value:
                        return candidate
                except Exception:
                    continue
            if waited_ms >= deadline_ms:
                raise RuntimeError(
                    f"未找到 {label_selector} 中 value={value} 的 radio（等待 {deadline_ms}ms）"
                )
            await page.wait_for_timeout(self.sel.switch_settle_poll_interval_ms)
            waited_ms += self.sel.switch_settle_poll_interval_ms

    async def _click_platform_radio(self, page: Any, radio: Any) -> None:
        """点击平台 radio：优先点内部可见节点，被遮挡时强制点击兜底。"""
        inner = radio.locator(f".{self.sel.platform_item_class}").first
        try:
            await inner.click(timeout=6000)
            return
        except Exception:
            pass
        await radio.click(timeout=8000, force=True)

    async def _active_platform_value(self, page: Any) -> str | None:
        """回读当前**选中**的平台。

        ⚠ 两个坑（2026-11-30 实测）
        ---------------------------
        1. 不能直接用 ``label.jx-radio.is-checked``：页面上**还有一组**
           ``label.jx-radio``（结算状态：全部/已结算/未结算），它同样带
           ``is-checked`` ⇒ 该选择器命中 **2 个**元素。
        2. 不能只看「是不是平台那三个」就返回：``shopee`` / ``tiktok`` /
           ``lazada`` 三项**永远都在 DOM 里**（未选中也在）⇒ 必须**同时**
           校验 ``is-checked``，否则永远返回第一个平台。

        ⇒ 遍历 ``label.jx-radio`` 集合，取「value 是平台 + 带 is-checked」
        的那一个。
        """
        candidates = page.locator("label.jx-radio")
        try:
            total = await candidates.count()
        except Exception:
            return None
        for index in range(total):
            candidate = candidates.nth(index)
            try:
                input_el = candidate.locator('input[type="radio"]').first
                if await input_el.count() == 0:
                    continue
                value = await input_el.get_attribute("value")
                if value not in self.sel.subtypes:
                    continue
                css_class = await candidate.get_attribute("class") or ""
            except Exception:
                continue
            if self.sel.platform_checked_class in css_class:
                return value
        return None

    async def _active_dimension_value(self, page: Any) -> str | None:
        """回读当前选中的维度。

        维度 radio 在 ``div.jx-radio-group.dimension-radio-group`` 里，选中态
        是 ``label`` 上的 ``is-active``（**不是** ``aria-checked``）。
        限定在 dimension 组内 ⇒ 不会与结算状态那组 radio 混淆。
        """
        active = page.locator(
            '.{0} label.jx-radio-button.is-active input[type="radio"]'.format(
                self.sel.dimension_radio_group_class
            )
        ).first
        try:
            if await active.count() == 0:
                return None
            return await active.get_attribute("value")
        except Exception:
            return None

    async def _wait_for_state(
        self,
        page: Any,
        reader: Any,
        expected: str,
        *,
        label: str,
    ) -> None:
        """轮询回读页面状态直到落定，超时抛错。"""
        deadline_ms = self.sel.switch_settle_timeout_ms
        waited_ms = 0
        last: str | None = None
        while waited_ms <= deadline_ms:
            last = await reader(page)
            if last == expected:
                return
            await page.wait_for_timeout(self.sel.switch_settle_poll_interval_ms)
            waited_ms += self.sel.switch_settle_poll_interval_ms
        raise RuntimeError(
            f"{label} 未在 {deadline_ms}ms 内落定（期望 {expected}，实际 {last}）"
        )

    async def _ensure_order_and_item_dimension(self, page: Any) -> None:
        """切到「订单&产品」维度并校验生效。

        为什么必须显式切（2026-11-30 实测）
        ------------------------------------
        * 「订单」维度导出的文件**没有 SKU 列** ⇒ 采不到 ``sku_id`` /
          ``platform_sku`` / ``product_sku``。
        * **切换平台会把维度重置**：实测先把维度钉在「店铺」，再切平台，
          维度落回 ``orderAndItem`` ⇒ 不能假设「切完平台维度还对」。
          ⇒ 顺序必须是「先切平台 → 再切维度」，且每次换平台都要重切。

        维度 radio 的选中态是 ``label`` 上的 ``is-active``（**不是**
        ``aria-checked``），所以按 class 判定。
        """
        target_value = DIMENSION_ORDER_AND_ITEM
        current = await self._active_dimension_value(page)
        if current == target_value:
            return

        label = await self._find_radio_by_input_value(
            page,
            "label.jx-radio-button",
            target_value,
            timeout=10000,
        )
        await label.click(timeout=8000)

        await self._wait_for_state(
            page,
            self._active_dimension_value,
            target_value,
            label=f"dimension={target_value}",
        )

    async def _click_search(self, page: Any) -> None:
        search_button = await self._first_visible(
            page, list(self.sel.search_button_texts)
        )
        if search_button is None:
            raise RuntimeError("搜索按钮不可见")
        # 2026-12-14：1500ms 在真实页面上必超时（actionability 判定太慢）
        # ⇒ 放宽超时 + force 穿透兜底。
        await click_with_force_fallback(
            search_button, timeout=self.sel.click_timeout_ms
        )

    async def _table_row_count(self, page: Any) -> int:
        """订单明细表当前渲染出来的数据行数（取不到按 0 处理）。"""
        try:
            return await page.locator(self.sel.search_ready_row_selector).count()
        except Exception:
            return 0

    async def _table_empty_visible(self, page: Any) -> bool:
        """表格空态占位是否可见（查无数据时出现）。"""
        try:
            locator = page.locator(self.sel.search_ready_empty_selector)
            if await locator.count() == 0:
                return False
            return bool(await locator.first.is_visible())
        except Exception:
            return False

    async def _error_toast_text(self, page: Any) -> str:
        """页面上有没有「接口失败」的错误提示（妙手用 ``.jx-message``）。

        ⚠ 2026-12-14 真实页面实测（**数据正确性**）
        ----------------------------------------------
        把搜索接口 ``/api/order/data/profit/searchOrderAndItemList`` 拦掉之后，
        页面会弹一个 ``.jx-message`` 「Network Error」，但**订单明细表保留
        旧数据** —— 行数不变（13 行）、首行内容不变。

        ⇒ 只用「行数连续两次一致」判定就绪，会**立刻放行** ⇒ 后面导出的是
        **上一次搜索的旧数据**，而且全程没有任何报错。

        ⇒ 搜索就绪判定必须先排除「页面报了错」这种情况。

        ⚠ 只有 toast **可见**还不够：妙手的 ``.jx-message`` 也用于普通提示 ⇒
        还要求文案命中错误特征（``error_toast_text_keywords``），否则会把
        无关提示误判成接口失败。
        """
        try:
            locator = page.locator(self.sel.error_toast_selector)
            count = await locator.count()
            keywords = tuple(self.sel.error_toast_text_keywords)
            for index in range(min(count, 5)):
                node = locator.nth(index)
                if not await node.is_visible():
                    continue
                text = (await node.text_content() or "").strip()
                if not text:
                    continue
                lowered = text.lower()
                if keywords and not any(kw.lower() in lowered for kw in keywords):
                    # 有 toast，但不是错误文案 ⇒ 当作普通提示放过
                    continue
                return text
        except Exception:
            return ""
        return ""

    async def _wait_search_results_ready(self, page: Any) -> None:
        """等待「搜索结果就绪」。

        2026-12-14 修复
        --------------
        旧实现等「数据汇总」+「**订单信息**」两段文本。妙手改版后订单明细页
        **没有**「订单信息」这段文案了（分组表头变成「基础信息 / 利润数据 /
        平台收入/支出 / 订单成本 / 操作」）⇒ 旧实现必然等满 15s 然后超时，
        是修完日期控件后立刻会撞上的第二个硬故障。

        新的就绪信号（2026-12-14 真实页面取证）：

        1. 表头出现「订单编号」列 —— 订单明细表已渲染（页面上唯一且稳定）；
        2. 表体行数**连续多次一致**（说明这次搜索已经落定），**或**出现空态
           占位 ``.pro-virtual-table__empty-text``（该区间确实没有订单）；
        3. **页面没有接口失败提示** —— 否则表格保留的是旧数据（见
           :meth:`_error_toast_text` 的实测说明）。
        """
        # ① 先排除「接口失败」：妙手失败时弹 .jx-message，表格却保留旧数据。
        toast = await self._error_toast_text(page)
        if toast:
            raise RuntimeError(f"搜索失败：页面提示「{toast}」")

        await page.get_by_text("数据汇总", exact=False).first.wait_for(
            state="visible", timeout=self.sel.search_ready_timeout_ms
        )
        header_text = self.sel.search_ready_header_texts[0]
        try:
            await page.get_by_text(header_text, exact=False).first.wait_for(
                state="visible", timeout=self.sel.search_ready_timeout_ms
            )
        except Exception as exc:
            raise RuntimeError(
                f"订单明细表未渲染：表头「{header_text}」不可见（{exc!r}）"
            )

        deadline_ms = self.sel.search_ready_timeout_ms
        interval_ms = self.sel.search_ready_poll_interval_ms
        required_stable_reads = max(1, self.sel.search_ready_stable_reads)
        waited_ms = 0
        last_rows = -1
        stable_reads = 0
        while True:
            # 轮询期间也可能弹错误提示（接口是异步回来的）⇒ 每轮都复查。
            toast = await self._error_toast_text(page)
            if toast:
                raise RuntimeError(f"搜索失败：页面提示「{toast}」")
            if await self._table_empty_visible(page):
                return
            rows = await self._table_row_count(page)
            if rows > 0 and rows == last_rows:
                stable_reads += 1
                if stable_reads >= required_stable_reads:
                    return
            else:
                stable_reads = 0
            last_rows = rows
            if waited_ms >= deadline_ms:
                raise RuntimeError(
                    f"搜索结果未就绪：订单明细表行数={rows}，且未出现空态占位"
                )
            await page.wait_for_timeout(interval_ms)
            waited_ms += interval_ms

    async def _ensure_export_menu_open(self, page: Any) -> None:
        button = await self._first_visible(page, list(self.sel.export_button_texts))
        if button is None:
            raise RuntimeError("导出数据按钮不可见")
        try:
            await click_with_force_fallback(button, timeout=self.sel.click_timeout_ms)
        except Exception:
            await button.hover(timeout=1500)
        await page.get_by_role("menuitem", name="导出全部订单").first.wait_for(
            state="visible", timeout=5000
        )

    async def _click_export_all_orders(self, page: Any) -> None:
        await click_with_force_fallback(
            page.get_by_role("menuitem", name="导出全部订单").first,
            timeout=self.sel.click_timeout_ms,
        )

    async def _confirm_export_if_needed(self, page: Any) -> None:
        for title in self.sel.export_confirm_dialog_titles:
            dialog = page.get_by_role("dialog", name=title).last
            try:
                await dialog.wait_for(state="visible", timeout=2500)
            except Exception:
                continue

            body_matched = not self.sel.export_confirm_body_texts
            for body_text in self.sel.export_confirm_body_texts:
                try:
                    body = dialog.get_by_text(body_text, exact=False).first
                    await body.wait_for(state="visible", timeout=500)
                    body_matched = True
                    break
                except Exception:
                    continue
            if not body_matched:
                continue

            for button_text in self.sel.export_confirm_button_texts:
                try:
                    confirm_button = dialog.get_by_role(
                        "button", name=button_text
                    ).first
                    await confirm_button.wait_for(state="visible", timeout=1000)
                    await click_with_force_fallback(
                        confirm_button, timeout=self.sel.click_timeout_ms
                    )
                    return
                except Exception:
                    continue

    async def _wait_export_progress_ready(self, page: Any) -> None:
        title = page.get_by_role("heading", name="正在导出").first
        await title.wait_for(state="visible", timeout=10000)
        progress = page.get_by_role("progressbar").first
        await progress.wait_for(state="visible", timeout=10000)

    async def _wait_export_complete(
        self, page: Any, download: Any, *, subtype: str
    ) -> Path:
        try:
            await self._wait_export_progress_ready(page)
        except Exception:
            pass

        out_root = build_standard_output_root(
            self.ctx, data_type="orders", granularity="manual", subtype=subtype
        )
        out_root.mkdir(parents=True, exist_ok=True)

        raw_name = getattr(download, "suggested_filename", None) or "orders.xlsx"
        tmp_path = out_root / raw_name
        await download.save_as(str(tmp_path))

        if not tmp_path.exists() or tmp_path.stat().st_size <= 0:
            raise RuntimeError("download file missing or empty")

        account = self.ctx.account or {}
        cfg = self.ctx.config or {}
        account_label = (
            account.get("label")
            or account.get("store_name")
            or account.get("username")
            or "unknown"
        )
        shop_name = cfg.get("shop_name") or account.get("store_name") or "unknown_shop"
        target = out_root / build_filename(
            ts=datetime.now().strftime("%Y%m%d_%H%M%S"),
            account_label=account_label,
            shop_name=shop_name,
            data_type="orders",
            granularity="manual",
            start_date=cfg.get("start_date"),
            end_date=cfg.get("end_date"),
            suffix=tmp_path.suffix or ".xlsx",
        )
        try:
            tmp_path.rename(target)
        except Exception:
            if target != tmp_path:
                target.write_bytes(tmp_path.read_bytes())
                tmp_path.unlink(missing_ok=True)

        return target

    async def run(
        self, page: Any, mode: ExportMode = ExportMode.STANDARD
    ) -> ExportResult:  # type: ignore[override]
        try:
            cfg = self.ctx.config or {}
            subtype = self._resolved_subtype()
            cfg.setdefault("orders_subtype", subtype)
            self.ctx.config = cfg

            time_selection = cfg.get("time_selection") or {}
            time_mode = str(time_selection.get("mode") or "").strip().lower()
            date_preset = str(time_selection.get("preset") or "").strip()
            custom_range = cfg.get("custom_date_range")
            if not custom_range and time_mode == "custom":
                custom_range = {
                    "start_date": time_selection.get("start_date"),
                    "end_date": time_selection.get("end_date"),
                    "start_time": time_selection.get("start_time", "00:00:00"),
                    "end_time": time_selection.get("end_time", "23:59:59"),
                }

            nav_result = await self.navigation_component.run(page, TargetPage.ORDERS)
            if not nav_result.success:
                raise RuntimeError(nav_result.message or "navigation failed")
            await self.stabilize_safe_notices(page, label="before-first-action cleanup")
            await self._ensure_popup_closed(page)
            # 顺序有讲究：先切平台（平台切换会把维度重置），再切维度。
            await self._ensure_orders_subtype_selected(page, subtype)
            await self._ensure_order_and_item_dimension(page)

            if custom_range:
                date_result = await self.date_picker_component.apply_custom_range(
                    page,
                    MiaoshouCustomDateRange(
                        start_date=str(custom_range["start_date"]),
                        end_date=str(custom_range["end_date"]),
                        start_time=str(custom_range.get("start_time", "00:00:00")),
                        end_time=str(custom_range.get("end_time", "23:59:59")),
                    ),
                )
            else:
                preset_option = self._resolve_preset_option(date_preset or "昨天")
                date_result = await self.date_picker_component.run(page, preset_option)
            if not date_result.success:
                raise RuntimeError(date_result.message or "date picker failed")

            filter_result = await self.filters_component.run(page, {"select_all": True})
            if not filter_result.success:
                raise RuntimeError(filter_result.message or "filters failed")
            await self._click_search(page)
            await self._wait_search_results_ready(page)

            await self._ensure_export_menu_open(page)
            async with page.expect_download(timeout=180000) as dl_info:
                await self._click_export_all_orders(page)
                await self._confirm_export_if_needed(page)
            download = await dl_info.value

            target = await self._wait_export_complete(page, download, subtype=subtype)
            return self._build_success_result("download complete", str(target))
        except Exception as e:
            return self._build_error_result(str(e))
