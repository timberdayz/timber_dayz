from __future__ import annotations

import re
from typing import Any

from modules.apps.collection_center.retry_strategy import RetryStrategy
from modules.components.base import ComponentBase, ExecutionContext, ResultBase
from modules.platforms.miaoshou.components.click_utils import click_with_force_fallback


class MiaoshouFilters(ComponentBase):
    platform = "miaoshou"
    component_type = "filters"
    data_domain = None
    _ALL_STATUS_SUMMARY_TOKEN = "+ 4"
    _KNOWN_ORDER_STATUS_LABELS = ("待发货", "已发货", "已完成", "售后中", "已关闭")
    _STATUS_COMBOBOX_NAME = re.compile(r"^订单状态\s*[:：]?$", re.IGNORECASE)
    #: 触发器点击超时（毫秒）。
    #:
    #: ⚠ 2026-12-14：旧值 1500ms 在真实页面上偶发超时（Playwright 的
    #:    actionability 判定在妙手页面上经常超过 1.5s）⇒ 放宽到 5s。
    _TRIGGER_CLICK_TIMEOUT_MS = 5000
    #: 「全选」控件的点击超时（毫秒）。
    _FULL_SELECT_CLICK_TIMEOUT_MS = 3000
    #: 下拉浮层出现 / 全选生效的等待预算（毫秒）。
    #:
    #: ⚠ 2026-12-14：旧值 1500 / 3000ms 在慢网下偏紧（浮层渲染、控件重绘
    #:    都是异步的）⇒ 放宽一档。
    _OVERLAY_READY_TIMEOUT_MS = 3000
    _ALL_SELECTED_TIMEOUT_MS = 6000

    def __init__(self, ctx: ExecutionContext) -> None:
        super().__init__(ctx)

    async def _status_overlay(self, page: Any) -> Any | None:
        """找到「订单状态」下拉浮层。

        2026-12-14：新版妙手下拉浮层里「全选」是 **button**（老版是
        checkbox），而且页面上同时存在多个 ``role=tooltip`` 的浮层 ⇒
        不能再盲取 ``get_by_role("tooltip").first``（可能命中别的浮层），
        要在拿不到具名浮层时**扫描第一个可见浮层**。
        """
        candidates = [
            lambda: page.get_by_role(
                "tooltip", name=re.compile(r"全选", re.IGNORECASE)
            ).first,
        ]
        for build in candidates:
            try:
                overlay = build()
                await overlay.wait_for(
                    state="visible", timeout=self._OVERLAY_READY_TIMEOUT_MS
                )
                return overlay
            except Exception:
                continue

        # 扫描出第一个**可见**的浮层（下拉打开时只有它是可见的）。
        try:
            tooltips = page.get_by_role("tooltip")
            total = await tooltips.count()
            for index in range(total):
                candidate = tooltips.nth(index)
                if await candidate.is_visible():
                    return candidate
        except Exception:
            pass

        try:
            overlay = page.get_by_role("tooltip").first
            await overlay.wait_for(
                state="visible", timeout=self._OVERLAY_READY_TIMEOUT_MS
            )
            return overlay
        except Exception:
            return None

    async def _wait_ready(self, page: Any) -> Any:
        """等下拉面板就绪，返回「操作作用域」（浮层或页面）。

        ⚠ 2026-12-14 契约变更
        ---------------------
        旧实现最后一步是等 ``role=checkbox`` 且名为「全选」的控件
        （``state="attached"``）。**新版妙手把「全选」改成了 button** ⇒
        那个 checkbox 在页面上根本不存在 ⇒ 旧实现必然等满 5s 然后报错
        （真实采集失败点之二）。

        ⇒ 现在：浮层找不到时，先等「全选」**button**；再退到老的 checkbox。
        """
        overlay = await self._status_overlay(page)
        if overlay is not None:
            try:
                await overlay.get_by_role("option").first.wait_for(
                    state="visible", timeout=5000
                )
            except Exception:
                try:
                    await overlay.get_by_text("全选", exact=True).first.wait_for(
                        state="visible", timeout=5000
                    )
                except Exception:
                    pass
            return overlay

        # 新版 UI：下拉里「全选」是 button。
        try:
            await page.get_by_role("button", name="全选").first.wait_for(
                state="visible", timeout=5000
            )
            return page
        except Exception:
            pass

        # 老版 UI：全选是 checkbox。
        full_select = page.get_by_role("checkbox", name="全选").first
        await full_select.wait_for(state="attached", timeout=5000)
        return page

    async def _is_checkbox_selected(self, locator: Any) -> bool:
        try:
            if await locator.is_checked():
                return True
        except Exception:
            pass

        try:
            checked = await locator.evaluate(
                """el => {
                    const root = el.closest(
                        '[role="checkbox"], label, .ant-checkbox-wrapper, .arco-checkbox, .jx-checkbox, .el-checkbox'
                    ) || el;
                    return root.getAttribute('aria-checked') === 'true'
                        || root.className.includes('checked')
                        || !!root.querySelector('input[type="checkbox"]:checked');
                }"""
            )
            return bool(checked)
        except Exception:
            return False

    @staticmethod
    async def _sleep(page: Any, ms: int) -> None:
        """等待（页面替身不支持 wait_for_timeout 时静默跳过）。"""
        try:
            await page.wait_for_timeout(ms)
        except Exception:
            pass

    async def _close_status_dropdown(self, page: Any) -> None:
        """把可能开着的「订单状态」下拉关掉。

        2026-12-14 实测
        ---------------
        下拉**打开**时，jx-select 只渲染首个状态标签（「+ N」折叠标签不可见）
        ⇒ 直接读标签会把「已经全选」误判成「只选了一个状态」，进而去点
        「全选」（多余动作，还可能把状态清掉）。

        ⇒ 读标签**之前**先 Escape 关掉可能开着的下拉。
        """
        try:
            await page.keyboard.press("Escape")
        except Exception:
            return
        await self._sleep(page, 200)

    async def _collapsed_summary_already_shows_all_selected(self, page: Any) -> bool:
        """判断"订单状态"是否已选了多个状态（大概率已全选）。

        妙手 jx-select 多选模式下，选中 ≥ 2 个状态时 selected-item 区域会
        渲染：第 1 个状态标签（完整文本，如"待发货"）+ 1 个"+ N"折叠提示
        标签（也是 jx-tag）。这里只看 DOM 结构，不依赖任何文本内容，
        不会被 label 文本渲染方式、`+ 4` token 是否出现、状态标签是否
        被截断等因素影响。

        ⚠ 2026-12-14：折叠标签在真实页面上可能是「+ 4」也可能是「+4」
        （空格宽度不定）⇒ 判定时把空格去掉再比；且标签分散在多个
        ``.jx-select__selected-item`` 容器里 ⇒ 统一走
        ``_selected_status_tags`` 取全量标签。
        """
        tags = await self._selected_status_tags(page)
        if len(tags) < 2:
            return False
        for tag_text in tags:
            if tag_text.replace(" ", "").startswith("+"):
                return True
        return False

    async def _status_select(self, page: Any) -> Any | None:
        """定位「订单状态」对应的 select 容器（``.jx-select__wrapper``）。

        用「订单状态」那个 combobox 往上找，避免在页面上误认别的 select。
        """
        try:
            trigger = page.get_by_role(
                "combobox", name=self._STATUS_COMBOBOX_NAME
            ).first
            wrapper = trigger.locator(
                "xpath=ancestor::*[contains(@class,'jx-select__wrapper')][1]"
            )
            if await wrapper.count() > 0:
                return wrapper
        except Exception:
            pass
        return None

    async def _select_tags(self, container: Any) -> list[str]:
        """取一个 select 容器下的全部状态标签。

        ⚠ 2026-12-14 实测
        ---------------
        真实页面上同一个 select 里有**多个** ``.jx-select__selected-item``
        容器：首个状态一个、「+ N」折叠提示一个（``.jx-select__collapse-item``）、
        输入框容器一个 ⇒ 只看 ``.first`` 会漏掉「+ 4」，
        把「已经全选」误判成「只选了一个状态」（进而白点一次「全选」，
        甚至把状态清掉）。
        """
        try:
            tags = container.locator(".jx-select__selected-item .jx-tag")
            count = await tags.count()
            if count:
                texts: list[str] = []
                for index in range(count):
                    texts.append((await tags.nth(index).text_content() or "").strip())
                return texts
        except Exception:
            pass
        try:
            selected = container.locator(".jx-select__selected-item").first
            tags = selected.locator(".jx-tag")
            count = await tags.count()
            texts = []
            for index in range(count):
                texts.append((await tags.nth(index).text_content() or "").strip())
            return texts
        except Exception:
            return []

    async def _selected_status_tags(self, page: Any) -> list[str]:
        """读取「订单状态」当前选中的标签文本（取不到返回空列表）。"""
        container = await self._status_select(page)
        if container is not None:
            tags = await self._select_tags(container)
            if tags:
                return tags
        try:
            containers = page.locator(".jx-select")
            count = await containers.count()
            for i in range(count):
                tags = await self._select_tags(containers.nth(i))
                if tags:
                    return tags
            return []
        except Exception:
            return []

    async def _click_full_select(self, scope: Any) -> bool:
        """点「全选」。

        新版妙手：「全选」是 **button**（``button.jx-button.pro-button``）⇒
        直接点按钮；老版是 checkbox ⇒ 先点文本、失败再点 checkbox。
        """
        builders = (
            lambda: scope.get_by_role("button", name="全选").first,
            lambda: scope.get_by_text("全选", exact=True).first,
            lambda: scope.get_by_role("checkbox", name="全选").first,
        )
        for build in builders:
            try:
                control = build()
                await click_with_force_fallback(
                    control, timeout=self._FULL_SELECT_CLICK_TIMEOUT_MS
                )
                return True
            except Exception:
                continue
        return False

    async def _wait_all_status_selected(self, page: Any) -> None:
        """复验「订单状态」确实是多选（全选生效）。

        ⚠ 2026-12-14：点完「全选」后控件是**异步**重绘的 ⇒ 读标签要轮询，
        不能只读一次（否则会读到点击前的旧值，误报失败）。

        只有在**连续**读到「只剩一个已知状态标签」时才判定全选没生效；
        读不到标签（页面结构不可判定）时放行。
        """
        deadline_ms = self._ALL_SELECTED_TIMEOUT_MS
        waited_ms = 0
        last_single = ""
        while waited_ms <= deadline_ms:
            tags = await self._selected_status_tags(page)
            if len(tags) != 1 or tags[0] not in self._KNOWN_ORDER_STATUS_LABELS:
                return
            last_single = tags[0]
            await self._sleep(page, 300)
            waited_ms += 300
        raise RuntimeError(f"订单状态全选未生效（当前仅选中「{last_single}」）")

    async def run(self, page: Any, filters: dict[str, Any] | None = None) -> ResultBase:  # type: ignore[override]
        filters = filters or {}
        statuses = list(filters.get("order_statuses") or [])
        select_all = filters.get("select_all", True)

        # 读标签前先关掉可能开着的下拉（否则会把「已全选」误判成「只选了一个」）
        await self._close_status_dropdown(page)

        if select_all and await self._collapsed_summary_already_shows_all_selected(
            page
        ):
            return ResultBase(
                success=True,
                message="ok",
                details={
                    "select_all": select_all,
                    "statuses": statuses,
                    "skipped": True,
                },
            )

        trigger = page.get_by_role("combobox", name=self._STATUS_COMBOBOX_NAME).first

        # 全选状态下 selected-item 区域堆着 jx-tag,盖住 trigger(input)
        # 的可点击区。force=True 穿透遮挡点击。
        #
        # ⚠ 2026-12-14：这里原先是自造的内联重试循环（``for _ in range(2)``），
        #    与《规范》§6「关键步骤配合既有 RetryStrategy，不自造内联重试循环」
        #    相悖 ⇒ 改成既有 ``RetryStrategy``（与 warehouse_filters 同款）。
        async def _open_dropdown() -> None:
            await trigger.click(timeout=self._TRIGGER_CLICK_TIMEOUT_MS, force=True)

        try:
            await RetryStrategy().execute_with_retry(
                _open_dropdown,
                retry_config={
                    "max_attempts": 2,
                    "backoff_strategy": "exponential",
                    "backoff_base": 0.5,
                    "backoff_multiplier": 2.0,
                },
                step_id="miaoshou.filters.open_status_dropdown",
            )
        except Exception as exc:
            raise RuntimeError("无法点开订单状态下拉框") from exc
        overlay = await self._wait_ready(page)

        if select_all:
            full_select = overlay.get_by_role("checkbox", name="全选").first
            checked = await self._is_checkbox_selected(full_select)
            if not checked:
                # 先在浮层里找「全选」；浮层不对（新 UI 有多个 popper）时
                # 退到页面级定位 —— 下拉打开时页面上的「全选」按钮是唯一的。
                clicked = await self._click_full_select(overlay)
                if not clicked:
                    clicked = await self._click_full_select(page)
                if not clicked:
                    raise RuntimeError("订单状态「全选」控件不可用")
        else:
            for status in statuses:
                box = overlay.get_by_role("checkbox", name=status).first
                if not await self._is_checkbox_selected(box):
                    try:
                        await overlay.get_by_role("option", name=status).first.click(
                            timeout=1000
                        )
                    except Exception:
                        await box.click(timeout=1000)

        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass

        if select_all:
            # 复验：全选之后下拉应该显示多个状态（折叠成「首项 + N」），
            # 只剩一个状态说明「全选」没生效 ⇒ 直接报错，别让采集静默
            # 只导出一个状态的订单。
            await self._wait_all_status_selected(page)

        return ResultBase(
            success=True,
            message="ok",
            details={"select_all": select_all, "statuses": statuses},
        )
