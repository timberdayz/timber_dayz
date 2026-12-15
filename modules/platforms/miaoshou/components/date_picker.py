from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from modules.components.base import ExecutionContext
from modules.components.date_picker.base import (
    DateOption,
    DatePickResult,
    DatePickerComponent,
)
from modules.platforms.miaoshou.components.click_utils import click_with_force_fallback
from modules.platforms.miaoshou.components.orders_config import OrdersSelectors
from modules.platforms.miaoshou.components.purchase_config import PurchaseSelectors


@dataclass(frozen=True)
class MiaoshouCustomDateRange:
    start_date: str
    end_date: str
    start_time: str = "00:00:00"
    end_time: str = "23:59:59"


class MiaoshouDatePicker(DatePickerComponent):
    platform = "miaoshou"
    component_type = "date_picker"
    data_domain = None

    def __init__(
        self,
        ctx: ExecutionContext,
        selectors: OrdersSelectors | PurchaseSelectors | None = None,
    ) -> None:
        super().__init__(ctx)
        self.sel: OrdersSelectors | PurchaseSelectors = selectors or OrdersSelectors()

    async def _date_panel_state(self, page: Any) -> bool | None:
        """日期面板当前状态。

        返回值：

        - ``True``  面板可见（点击生效了）
        - ``False`` 面板在 DOM 里但**没打开**（点击点空了）
        - ``None``  页面上没有这个结构（或判不出来）⇒ 按"不阻塞"处理

        ⚠ 为什么要区分 False 与 None：真实页面上 ``div.jx-picker-panel``
        一直存在于 DOM，只是收起时不可见；而老页面 / 测试替身根本没有这个
        结构 ⇒ 判不出来时不能当成"点空了"，否则会把可用路径判死。
        """
        try:
            panels = page.locator(self.sel.date_panel_selector)
            if await panels.count() == 0:
                return None
            return bool(await panels.first.is_visible())
        except Exception:
            return None

    async def _wait_panel_open(self, page: Any) -> bool:
        """等日期面板**真的打开**（点击之后面板是异步出现的）。

        ⚠ 2026-12-14 劣化网络实测
        ------------------------
        妙手的日期面板在触发器点击后要等一次 XHR 才展开（慢网下更久）。
        旧实现点击后**立刻**判一次「面板开没开」⇒ 把「还没打开」误判成
        「点空了」⇒ 换触发器 / 直接失败。

        ⇒ 改成轮询等待（整体预算 ``date_panel_open_timeout_ms``）。
        """
        deadline_ms = int(getattr(self.sel, "date_panel_open_timeout_ms", 15000))
        interval_ms = int(getattr(self.sel, "date_panel_open_poll_interval_ms", 250))
        waited_ms = 0
        while True:
            state = await self._date_panel_state(page)
            if state is True:
                return True
            if state is None:
                # 页面上没有面板结构（或判不出）⇒ 按"不阻塞"处理
                return True
            if waited_ms >= deadline_ms:
                return False
            await self._sleep(page, interval_ms)
            waited_ms += interval_ms

    async def _open(self, page: Any) -> None:
        """打开日期面板并确认就绪。

        2026-12-14 修复
        --------------
        * 旧实现：combobox 点击只给 1500ms，超时就**静默**回退到文本
          「下单时间」—— 而新版页面上「下单时间」是**时间维度 select** 的
          触发文本 ⇒ 点错控件、面板永远不开 ⇒ 后面白等 25s 才报
          「日期快捷按钮不可见」。
        * 现在：**按结构定位 → 点击 → 验证面板真的打开**；点不开就换下一个
          触发器；全都点不开才抛错（快速失败 + 把每次尝试写进错误信息）。
        * 文本回退改由 selectors 决定：orders 域为空（见 orders_config 的
          说明），采购域保留「创建日期 / 创建时间」。
        """
        attempts: list[str] = []

        async def _try_trigger(label: str, trigger: Any) -> bool:
            # 面板已经开着就别再点触发器（再点一次会把它**关掉**）。
            if await self._date_panel_state(page) is True:
                await self._wait_ready(page)
                return True
            try:
                await click_with_force_fallback(
                    trigger, timeout=self.sel.date_trigger_click_timeout_ms
                )
            except Exception as exc:
                attempts.append(f"{label}: 点击失败 {exc!r}")
                return False
            if not await self._wait_panel_open(page):
                attempts.append(f"{label}: 点击后日期面板未打开")
                return False
            await self._wait_ready(page)
            return True

        for name in self.sel.date_trigger_combobox_names:
            try:
                trigger = page.get_by_role("combobox", name=name).first
            except Exception as exc:
                attempts.append(f"combobox[{name}]: 定位失败 {exc!r}")
                continue
            if await _try_trigger(f"combobox[{name}]", trigger):
                return

        for name in self.sel.date_trigger_text_fallbacks:
            try:
                trigger = page.get_by_text(name, exact=False).first
            except Exception as exc:
                attempts.append(f"text[{name}]: 定位失败 {exc!r}")
                continue
            if await _try_trigger(f"text[{name}]", trigger):
                return

        fallbacks = "、".join(self.sel.date_trigger_text_fallbacks) or "（无文本回退）"
        raise RuntimeError(
            "日期控件 trigger 不可用："
            f"已尝试 combobox {'、'.join(self.sel.date_trigger_combobox_names)}"
            f" 与文本 {fallbacks}；明细：{'; '.join(attempts) or '（无）'}"
        )

    async def _wait_ready(self, page: Any) -> None:
        """等待日期面板就绪：面板可见 + 至少命中一个快捷按钮。

        2026-12-14 修复
        --------------
        旧实现对**每个**快捷词 ``wait_for(visible, 5000)`` ⇒ 面板没开时最多
        空等 5 × 5s = 25s 才报错。现在改成：

        1. 先做**一次**面板判定（开没开），没开直接快速失败；
        2. 再用**整体预算**（``date_ready_timeout_ms``）轮询快捷按钮，
           一轮里把所有快捷词都探一遍，命中即返回。
        """
        state = await self._date_panel_state(page)
        if state is False:
            raise RuntimeError("日期面板未打开")

        deadline_ms = self.sel.date_ready_timeout_ms
        interval_ms = self.sel.date_ready_poll_interval_ms
        waited_ms = 0
        while True:
            for name in self.sel.date_shortcuts:
                try:
                    locator = page.get_by_role("button", name=name).first
                    if await locator.count() > 0 and await locator.is_visible():
                        return
                except Exception:
                    continue
            if waited_ms >= deadline_ms:
                break
            await page.wait_for_timeout(interval_ms)
            waited_ms += interval_ms
        raise RuntimeError(
            f"日期快捷按钮不可见（已尝试：{'、'.join(self.sel.date_shortcuts)}）"
        )

    async def _fill_input_by_name(self, page: Any, name: str, value: str) -> None:
        locator = page.get_by_role("textbox", name=name).first
        await locator.wait_for(state="visible", timeout=5000)
        await locator.click(timeout=1000)
        try:
            await locator.press("Control+A")
        except Exception:
            pass
        await locator.fill(value, timeout=1500)

    async def _range_input(self, page: Any, index: int) -> Any | None:
        for selector in (
            ".jx-date-editor--datetimerange input.jx-range-input",
            "input.jx-range-input",
        ):
            try:
                inputs = page.locator(selector)
                if await inputs.count() > index:
                    return inputs.nth(index)
            except Exception:
                continue
        return None

    async def _fill_range_input(self, locator: Any, value: str) -> bool:
        """把值写进行内区间框（``input.jx-range-input``）。

        2026-12-14 实测
        ---------------
        妙手新版日期框的 ``click()`` 经常因为「元素不稳定」（页面上方有动画时
        尤其明显）而超时，但 ``fill()`` 只要求 visible + editable ⇒
        **先 fill**；fill 失败再退回「点击 → 全选 → fill」。

        写完按一次 Enter 提交（真实页面不回车时区间不会落到控件上）。
        """
        try:
            await locator.fill(value, timeout=self.sel.date_input_fill_timeout_ms)
            await self._commit_range_input(locator)
            return True
        except Exception:
            pass
        try:
            await click_with_force_fallback(
                locator, timeout=self.sel.date_input_click_timeout_ms
            )
            try:
                await locator.press("Control+A")
            except Exception:
                pass
            await locator.fill(value, timeout=self.sel.date_input_fill_timeout_ms)
            await self._commit_range_input(locator)
            return True
        except Exception:
            return False

    @staticmethod
    async def _commit_range_input(locator: Any) -> None:
        """回车提交区间值（失败不影响后续流程）。"""
        try:
            await locator.press("Enter")
        except Exception:
            pass

    async def _focus_time_combobox(self, page: Any, name: str) -> bool:
        try:
            locator = page.get_by_role("combobox", name=name).first
            await locator.click(timeout=1000)
            try:
                await page.wait_for_timeout(120)
            except Exception:
                pass
            return True
        except Exception:
            return False

    async def _type_range_inputs(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> bool:
        start_str = f"{date_range.start_date} {date_range.start_time}"
        end_str = f"{date_range.end_date} {date_range.end_time}"
        start_input = await self._range_input(page, 0)
        if start_input is None:
            return False
        if not await self._fill_range_input(start_input, start_str):
            return False

        try:
            await page.wait_for_timeout(120)
        except Exception:
            pass

        end_input = await self._range_input(page, 1)
        if end_input is None:
            return False
        if not await self._fill_range_input(end_input, end_str):
            await self._focus_time_combobox(page, "结束时间")
            end_input = await self._range_input(page, 1)
            if end_input is None:
                return False
            if not await self._fill_range_input(end_input, end_str):
                return False

        try:
            await page.wait_for_timeout(120)
        except Exception:
            pass
        return True

    async def _read_combobox_value(self, page: Any, name: str) -> str:
        locator = page.get_by_role("combobox", name=name).first
        await locator.wait_for(state="visible", timeout=5000)
        try:
            value = (await locator.input_value()).strip()
            if value:
                return value
        except Exception:
            pass
        try:
            value = (await locator.text_content() or "").strip()
            if value:
                return value
        except Exception:
            pass
        return ""

    @staticmethod
    def _matches_expected_display(actual: str, date_str: str, time_str: str) -> bool:
        normalized = " ".join((actual or "").split())
        if not normalized:
            return False
        if date_str not in normalized:
            return False

        variants = {
            time_str,
            time_str[:5],
        }
        try:
            variants.add(datetime.strptime(time_str, "%H:%M:%S").strftime("%H:%M"))
        except Exception:
            pass
        return any(part and part in normalized for part in variants)

    async def _wait_custom_range_applied(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> None:
        # 兼容妙手所有已知日期控件标签：
        # - "开始时间" / "结束时间"：orders
        # - "创建日期" / "创建时间"：purchase
        start_names = ("开始时间", "创建日期")
        end_names = ("结束时间", "创建时间")

        # ⚠ 2026-12-14：旧实现写死 10×200ms≈2s。慢网下控件值回落定 ⇒
        #    误报「自定义时间范围未正确应用」⇒ 改成**可配置的预算**。
        deadline_ms = int(getattr(self.sel, "date_applied_timeout_ms", 10000))
        interval_ms = int(getattr(self.sel, "date_applied_poll_interval_ms", 400))
        waited_ms = 0
        while True:
            start_value = ""
            end_value = ""
            for name in start_names:
                try:
                    start_value = await self._read_combobox_value(page, name)
                    if start_value:
                        break
                except Exception:
                    continue
            for name in end_names:
                try:
                    end_value = await self._read_combobox_value(page, name)
                    if end_value:
                        break
                except Exception:
                    continue
            if self._matches_expected_display(
                start_value, date_range.start_date, date_range.start_time
            ) and self._matches_expected_display(
                end_value, date_range.end_date, date_range.end_time
            ):
                return
            if waited_ms >= deadline_ms:
                break
            try:
                await page.wait_for_timeout(interval_ms)
            except Exception:
                # 页面替身可能不支持 wait_for_timeout ⇒ 不能因此跳过计数，
                # 否则这个循环永远退不出去。
                await asyncio.sleep(interval_ms / 1000)
            waited_ms += interval_ms
        raise RuntimeError(
            f"自定义时间范围未正确应用（{deadline_ms}ms 内未回读到目标区间："
            f"开始={start_value!r} 结束={end_value!r}）"
        )

    async def _click_confirm_if_visible(self, page: Any) -> None:
        """面板确实打开时才点「确定」。

        ⚠ 面板没开时，页面上叫「确定」的按钮可能是**别的弹窗**的按钮 ⇒
        必须先判面板状态。判不出来（老页面 / 测试替身）时按老行为点一次，
        保持向后兼容。
        """
        state = await self._date_panel_state(page)
        if state is False:
            return
        try:
            confirm = page.get_by_role("button", name="确定").first
            await confirm.click(timeout=1000)
        except Exception:
            return

    async def _open_date_panel(self, page: Any) -> bool:
        """点开日期面板并确认可见（不要求快捷按钮）。

        与 ``_open`` 的区别：``_open`` 用于「点快捷按钮」的场景（要校验
        快捷按钮可见）；这里只是要拿到面板里的四个输入框。

        ⚠ 2026-12-14 劣化网络实测：面板是**异步展开**的 ⇒ 点击后要轮询
        等它真的打开，不能点完立刻判一次。
        """
        for name in self.sel.date_trigger_combobox_names:
            # 面板已经开着就直接用（再点一次会把它关掉）。
            if await self._date_panel_state(page) is True:
                return True
            try:
                trigger = page.get_by_role("combobox", name=name).first
                await click_with_force_fallback(
                    trigger, timeout=self.sel.date_trigger_click_timeout_ms
                )
            except Exception:
                continue
            if await self._wait_panel_open(page):
                return True
        return False

    async def _panel_field(self, page: Any, placeholder: str) -> Any | None:
        """取日期面板里的输入框（按 placeholder + 可见性定位）。"""
        try:
            locator = page.locator(f'input[placeholder="{placeholder}"]:visible')
            if await locator.count() == 0:
                return None
            return locator.first
        except Exception:
            return None

    async def _read_panel_field(self, page: Any, placeholder: str) -> str:
        locator = await self._panel_field(page, placeholder)
        if locator is None:
            return ""
        try:
            return (await locator.input_value() or "").strip()
        except Exception:
            return ""

    @staticmethod
    async def _sleep(page: Any, ms: int) -> None:
        """等待（页面替身不支持 wait_for_timeout 时静默跳过）。"""
        try:
            await page.wait_for_timeout(ms)
        except Exception:
            pass

    async def _panel_structure_exists(self, page: Any) -> bool:
        """页面上**存在**日期面板结构吗（不管开没开）。

        ⚠ 妙手页面上 ``div.jx-picker-panel`` 一直挂在 DOM 里（收起时不可见）
        ⇒ count>0 表示「面板模型存在」，也就意味着「面板一旦关闭就会把模型
        回写到筛选条件」这条风险存在。老页面没有这个结构 ⇒ 没有这条风险。

        ⇒ 这是「能不能安全地退到行内直写兜底」的判据。
        """
        try:
            return await page.locator(self.sel.date_panel_selector).count() > 0
        except Exception:
            return False

    async def _fill_panel_field(self, page: Any, placeholder: str, value: str) -> bool:
        """写日期面板里的输入框。

        每次都**重新定位**（面板每次输入都会重渲染 DOM，旧节点会失效）
        ⇒ 失败时重试。

        ⚠ 2026-12-14 实测（劣化网络下 P5 脏数据复现的根因）
        ---------------------------------------------------
        面板刚打开时，四个输入框是**异步挂载**的 —— 立刻去定位会拿到
        「不存在」。旧实现此时**直接 return False**（不重试）⇒ 权威路径失败
        ⇒ 后面走了行内直写兜底 ⇒ 而面板模型仍是旧值（结束日期=今天）
        ⇒ 导出区间多带一整段（实测：行内显示 12-01~12-05，导出却是
        12-01~今天，1758 行 vs 正常 509 行）。

        ⇒ 定位不到时**等一等再重查**，而不是立刻放弃。
        """
        attempts = max(1, int(getattr(self.sel, "date_panel_field_fill_attempts", 5)))
        retry_ms = int(getattr(self.sel, "date_panel_field_fill_retry_ms", 300))
        for _ in range(attempts):
            locator = await self._panel_field(page, placeholder)
            if locator is None:
                # 面板输入框还没挂载 ⇒ 等一下再重查
                await self._sleep(page, retry_ms)
                continue
            try:
                await locator.fill(value, timeout=self.sel.date_input_fill_timeout_ms)
                await locator.press("Enter")
                await self._sleep(page, 200)
                return True
            except Exception:
                await self._sleep(page, retry_ms)
        return False

    async def _click_panel_confirm(self, page: Any) -> bool:
        """点日期面板里的「确定」——把面板模型提交给筛选条件。"""
        try:
            panel = page.locator(self.sel.date_panel_selector).first
            confirm = panel.get_by_role("button", name="确定").first
            await click_with_force_fallback(
                confirm, timeout=self.sel.date_trigger_click_timeout_ms
            )
            return True
        except Exception:
            return False

    @staticmethod
    def _panel_field_matches(actual: str, date_str: str, time_str: str) -> bool:
        """面板字段值是否等于目标区间。

        ⚠ 面板里的「开始时间 / 结束时间」存的是**完整时间戳**
        （``2026-12-01 00:00:00``）⇒ 只按"包含日期 + 包含时间"判定。
        """
        normalized = " ".join((actual or "").split())
        if not normalized:
            return False
        if date_str not in normalized:
            return False
        return time_str[:5] in normalized or time_str in normalized

    async def _apply_range_via_panel(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> bool:
        """通过日期**面板自身的字段**设置区间（权威路径）。

        2026-12-14 实测（这是本次最关键的一处修复）
        ---------------------------------------------
        只往行内 ``input.jx-range-input`` 写值**不够**：写完回读行内区间是
        正确的，但日期**面板内部模型只同步了开始日期、结束日期没同步**
        （面板 end 仍是「今天」）。随后面板一旦关闭（Escape / 确定 / 任意
        失焦），就会把结束日期**回写成今天** ⇒ 搜索看着正常，但导出的文件
        多带了一整段时间的数据（实测 12-01~12-05 被导成 12-01~今天）。

        ⇒ 必须走面板自己的四个输入框（开始日期/开始时间/结束日期/结束时间）
        再点「确定」，让面板模型与筛选条件一致。

        ⚠ 2026-12-14 劣化网络实测（这一步为什么不能"失败就兜底"）
        -----------------------------------------------------------
        权威路径失败后如果去点「确定」，等于**主动把面板里的旧值提交**给
        筛选条件（结束日期仍是「今天」）⇒ 后面再怎么走行内直写，面板模型
        和行内也已经脱节 ⇒ 导出区间多带一整段（实测：行内 12-01~12-05，
        导出 12-01~今天，1758 行 vs 正常 509 行）。

        ⇒ 面板结构**存在**时，权威路径失败 ⇒ **明确失败**，不退到行内兜底；
        面板结构**不存在**（老页面）⇒ 才允许行内兜底（没有"模型回写"风险）。
        """
        if not await self._panel_structure_exists(page):
            # 页面上没有日期面板结构 ⇒ 不存在「面板模型回写筛选条件」的风险
            # ⇒ 允许退到行内直写兜底。
            return False

        if not await self._open_date_panel(page):
            raise RuntimeError(
                "日期面板存在但打不开：无法保证区间与筛选条件一致，拒绝改用行内直写"
            )

        if not await self._fill_panel_fields(page, date_range):
            # ⚠ 这里**绝不能**点「确定」—— 那是把面板里的旧值（结束日期=
            #    「今天」）提交给筛选条件 ⇒ 导出区间会多带一整段。
            raise RuntimeError(
                "日期面板字段写入失败：面板模型仍是旧值，继续会导出错误区间"
            )

        # 「确定」= 提交面板模型（面板随即关闭，行内区间同步为新值）。
        if not await self._click_panel_confirm(page):
            raise RuntimeError("日期面板「确定」点击失败：区间未提交到筛选条件")
        return True

    async def _fill_panel_fields(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> bool:
        """写面板的四个输入框并回读校验。

        ⚠ 回读也带重试：慢网下 Vue 的响应式更新比 fill 慢 ⇒ 刚写完立刻回读
        可能拿到旧值 ⇒ 误判失败。
        """
        values = {
            "start_date": date_range.start_date,
            "end_date": date_range.end_date,
            "start_time": f"{date_range.start_date} {date_range.start_time}",
            "end_time": f"{date_range.end_date} {date_range.end_time}",
        }
        placeholders = dict(self.sel.date_panel_field_names)
        # 先写两个日期，再写两个时间戳（面板的「时间」框存的是完整时间戳）。
        for key in ("start_date", "end_date", "start_time", "end_time"):
            placeholder = placeholders.get(key)
            if placeholder is None:
                return False
            if not await self._fill_panel_field(page, placeholder, values[key]):
                return False

        # 回读校验面板模型（避免"写进去了但被面板重置"）。
        verify_attempts = max(
            1, int(getattr(self.sel, "date_panel_field_verify_attempts", 3))
        )
        for key, expected_date, expected_time in (
            ("start_date", date_range.start_date, date_range.start_time),
            ("end_date", date_range.end_date, date_range.end_time),
            ("start_time", date_range.start_date, date_range.start_time),
            ("end_time", date_range.end_date, date_range.end_time),
        ):
            placeholder = placeholders.get(key)
            matched = False
            for _ in range(verify_attempts):
                actual = await self._read_panel_field(page, placeholder or "")
                if key.endswith("_date"):
                    matched = actual == expected_date
                else:
                    matched = self._panel_field_matches(
                        actual, expected_date, expected_time
                    )
                if matched:
                    break
                await self._sleep(
                    page, int(getattr(self.sel, "date_panel_field_fill_retry_ms", 300))
                )
            if not matched:
                return False
        return True

    async def apply_custom_range(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> DatePickResult:
        """应用自定义时间区间。

        2026-12-14 修复
        --------------
        旧流程固定是「``_open()`` → 写行内区间框」，而 ``_open()`` 依赖
        「开始时间 combobox 点击 1500ms」—— 实测经常点不动 ⇒ 整个流程失败，
        退化成「点错控件 + 白等 25s」。

        现在改成「先权威后兜底」：

        1. **日期面板自身的字段 + 「确定」**（权威路径，唯一能保证导出区间
           与筛选条件一致的方式，见 ``_apply_range_via_panel`` 的说明）；
        2. 兜底（**仅当页面上没有日期面板结构时**，即老页面）：不开面板直接
           写行内区间框；
        3. 兜底：打开日期面板后再写行内区间框；
        4. 兜底：按可访问名填「开始日期 / 开始时间 / 结束日期 / 结束时间」。

        ⚠ 新版妙手页面上**有**面板结构 ⇒ 权威路径失败会**直接报错**，
        不会退到行内兜底 —— 因为行内值和面板模型一旦脱节，导出的区间就是错的
        （见 ``_apply_range_via_panel`` 的实测说明）。
        """
        if await self._apply_range_via_panel(page, date_range):
            await self._wait_custom_range_applied(page, date_range)
            return DatePickResult(
                success=True, message="ok", option=DateOption.YESTERDAY
            )

        if await self._type_range_inputs(page, date_range):
            await self._click_confirm_if_visible(page)
            await self._wait_custom_range_applied(page, date_range)
            return DatePickResult(
                success=True, message="ok", option=DateOption.YESTERDAY
            )

        # 兜底 1：打开日期面板后再写行内区间框。
        await self._open(page)
        if await self._type_range_inputs(page, date_range):
            await self._click_confirm_if_visible(page)
            await self._wait_custom_range_applied(page, date_range)
            return DatePickResult(
                success=True, message="ok", option=DateOption.YESTERDAY
            )

        # 兜底 2：按可访问名填日期/时间文本框。
        # 兼容妙手所有已知日期标签：开始/结束 或 创建日期/结束日期
        for start_name, end_name in (
            ("开始日期", "结束日期"),
            ("创建日期", "结束日期"),
        ):
            try:
                await self._fill_input_by_name(page, start_name, date_range.start_date)
                await self._fill_input_by_name(page, "开始时间", date_range.start_time)
                await self._fill_input_by_name(page, end_name, date_range.end_date)
                await self._fill_input_by_name(page, "结束时间", date_range.end_time)
                break
            except Exception:
                continue
        await self._click_confirm_if_visible(page)
        await self._wait_custom_range_applied(page, date_range)
        return DatePickResult(success=True, message="ok", option=DateOption.YESTERDAY)

    async def run(self, page: Any, option: DateOption) -> DatePickResult:  # type: ignore[override]
        await self._open(page)
        preset_map = {
            DateOption.TODAY_REALTIME: "今天",
            DateOption.YESTERDAY: "昨天",
            DateOption.LAST_7_DAYS: "近7天",
            DateOption.LAST_28_DAYS: "近30天",
            DateOption.LAST_30_DAYS: "近30天",
        }
        label = preset_map.get(option, "昨天")
        button = page.get_by_role("button", name=label).first
        await button.wait_for(state="visible", timeout=5000)
        await click_with_force_fallback(button, timeout=self.sel.click_timeout_ms)
        return DatePickResult(success=True, message="ok", option=option)
