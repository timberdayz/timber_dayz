from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from modules.components.base import ExecutionContext
from modules.components.date_picker.base import (
    DateOption,
    DatePickResult,
    DatePickerComponent,
)
from modules.platforms.miaoshou.components.click_utils import click_with_force_fallback
from modules.platforms.miaoshou.components.orders_config import OrdersSelectors
from modules.platforms.miaoshou.components.purchase_config import PurchaseSelectors

#: 自定义区间的**时间部分**：固定为「当天 00:00:00 ~ 当天 23:59:59」。
#:
#: ⚠ 2026-12-21 用户决策：业务上**只关心日期**，不需要自定义时分秒。
#:
#: ⚠ 2026-12-28 用户决策（第二次细化）：**平时根本不碰时间框**。
#:    面板里「开始时间 / 结束时间」两个格子一旦被 fill 就会弹出时/分/秒
#:    子面板（见用户截图），多两个字段 = 多两次写入 + 多两次回读校验，
#:    纯属自己给自己增加压力。
#:
#: ⚠ 但**不能一次都不写** —— 2026-12-21 真实页面实测：只改日期、完全不碰
#:    时间框时，妙手会**沿用页面上一次的时间值**（实测区间
#:    ``08:15:00 ~ 19:45:00`` 被原样带进新区间），不会自动回到全天。
#:
#: ⇒ 两段式（2026-12-28）：
#:    1. **只写日期**、只校验日期 —— 时间框一个都不碰；
#:    2. 提交后回读行内区间：时间已经是全天 ⇒ 直接通过；
#:       时间被妙手带成了脏值 ⇒ **才**走第二段补写时间框（纯时间）。
#:
#: ⇒ 正常路径零时间操作；异常路径仍有兜底，不会静默导出错误区间。
DEFAULT_START_TIME: Final[str] = "00:00:00"
DEFAULT_END_TIME: Final[str] = "23:59:59"


@dataclass(frozen=True)
class MiaoshouCustomDateRange:
    start_date: str
    end_date: str
    start_time: str = DEFAULT_START_TIME
    end_time: str = DEFAULT_END_TIME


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

        ⚠ 2026-12-21 修复：旧实现只看 ``.jx-picker-panel`` 的**第一个**
        实例 —— 妙手页面上同时存在多个 picker panel 时，第一个可能永远收起
        ⇒ 判定恒为 False ⇒ 触发器被反复点击（第二次点击正好把已开的面板
        **关掉**）⇒ 表现为「日期控件操作后又重复打开 / 卡在日期控件上」。
        ⇒ 现在改成**任一**面板可见即视为打开。
        """
        try:
            panels = page.locator(self.sel.date_panel_selector)
            count = await panels.count()
            if count == 0:
                return None
            judged = 0
            for index in range(count):
                try:
                    if await panels.nth(index).is_visible():
                        return True
                    judged += 1
                except Exception:
                    continue
            if judged == 0:
                # 一个实例都判不出来 ⇒ 判不出「开没开」⇒ 按"不阻塞"处理，
                # 不能误判成"点空了"（否则会把可用路径判死）。
                return None
            return False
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

    async def _read_inline_range_values(self, page: Any) -> tuple[str, str]:
        """回读行内区间的开始 / 结束值。

        兼容妙手所有已知日期控件标签：
        - "开始时间" / "结束时间"：orders
        - "创建日期" / "创建时间"：purchase
        """
        start_value = ""
        end_value = ""
        for name in ("开始时间", "创建日期"):
            try:
                start_value = await self._read_combobox_value(page, name)
                if start_value:
                    break
            except Exception:
                continue
        for name in ("结束时间", "创建时间"):
            try:
                end_value = await self._read_combobox_value(page, name)
                if end_value:
                    break
            except Exception:
                continue
        return start_value, end_value

    @staticmethod
    def _split_inline_value(value: str) -> tuple[str, str]:
        """把行内区间值拆成 ``(日期, 时间)``。

        ``2026-12-01 08:15:00`` → ``("2026-12-01", "08:15:00")``；
        只有日期时时间部分为空串。
        """
        parts = (value or "").split()
        if not parts:
            return "", ""
        return parts[0], (parts[1] if len(parts) > 1 else "")

    @classmethod
    def _inline_times_are_full_day(cls, start_value: str, end_value: str) -> bool:
        """行内区间的时间部分是不是「全天」。

        ⚠ 2026-12-28：妙手行内区间框显示的是「日期 + 时间」拼起来的完整
        时间戳（``2026-12-01 08:15:00``）。**只改日期时妙手会沿用页面上
        一次的时间** ⇒ 这里判 False ⇒ 触发第二段兜底（补写时间框）。

        ⚠ 行内值**没有时间部分**时（老页面只有日期）⇒ 视为全天。
        """
        start_time = cls._split_inline_value(start_value)[1]
        end_time = cls._split_inline_value(end_value)[1]
        if not start_time and not end_time:
            return True
        return start_time in {"00:00:00", "00:00"} and end_time in {
            "23:59:59",
            "23:59",
        }

    async def _wait_inline_range(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> dict[str, Any]:
        """轮询回读行内区间，返回判定结果（**不抛错**）。

        返回 ``{"dates_ok": bool, "full_day": bool, "start": str, "end": str}``：
        - ``dates_ok``：行内显示的**日期**是不是目标区间；
        - ``full_day``：行内显示的**时间**是不是全天。

        ⚠ 2026-12-28：这两件事**分开判** —— 日期对但时间脏（妙手沿用了上
        一次的时间）不该判成失败，而该触发时间兜底。
        """
        deadline_ms = int(getattr(self.sel, "date_applied_timeout_ms", 10000))
        interval_ms = int(getattr(self.sel, "date_applied_poll_interval_ms", 400))
        waited_ms = 0
        start_value = ""
        end_value = ""
        while True:
            start_value, end_value = await self._read_inline_range_values(page)
            dates_ok = self._date_matches(
                start_value, date_range.start_date
            ) and self._date_matches(end_value, date_range.end_date)
            full_day = self._inline_times_are_full_day(start_value, end_value)
            if dates_ok:
                return {
                    "dates_ok": True,
                    "full_day": full_day,
                    "start": start_value,
                    "end": end_value,
                }
            if waited_ms >= deadline_ms:
                break
            try:
                await page.wait_for_timeout(interval_ms)
            except Exception:
                # 页面替身可能不支持 wait_for_timeout ⇒ 不能因此跳过计数，
                # 否则这个循环永远退不出去。
                await asyncio.sleep(interval_ms / 1000)
            waited_ms += interval_ms
        return {
            "dates_ok": False,
            "full_day": False,
            "start": start_value,
            "end": end_value,
        }

    async def _wait_custom_range_applied(
        self, page: Any, date_range: MiaoshouCustomDateRange
    ) -> None:
        # 兼容妙手所有已知日期控件标签：
        # - "开始时间" / "结束时间"：orders
        # - "创建日期" / "创建时间"：purchase

        # ⚠ 2026-12-14：旧实现写死 10×200ms≈2s。慢网下控件值回落定 ⇒
        #    误报「自定义时间范围未正确应用」⇒ 改成**可配置的预算**。
        deadline_ms = int(getattr(self.sel, "date_applied_timeout_ms", 10000))
        interval_ms = int(getattr(self.sel, "date_applied_poll_interval_ms", 400))
        waited_ms = 0
        while True:
            start_value, end_value = await self._read_inline_range_values(page)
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

    async def _ensure_panel_open(self, page: Any) -> None:
        """幂等地打开日期面板（**已经开着就不再点触发器**）。

        ⚠ 2026-12-21 修复：旧实现（``_open_date_panel``）在面板判定失败时
        会**换第二个触发器再点一次** —— 而再点一次正好把已开的面板**关掉**
        ⇒ 表现为「日期控件操作后又重复打开 / 卡在日期控件上」，且每次白等
        15s + 15s。

        ⇒ 现在：同一个触发器最多点两次（点完没开才点第二次），两次都不开
        才换下一个触发器；每次点完都用「任一面板可见」判定。
        """
        if await self._date_panel_state(page) is True:
            return

        attempts: list[str] = []
        for name in self.sel.date_trigger_combobox_names:
            try:
                trigger = page.get_by_role("combobox", name=name).first
            except Exception as exc:
                attempts.append(f"combobox[{name}]: 定位失败 {exc!r}")
                continue
            for round_no in range(1, 3):
                try:
                    await click_with_force_fallback(
                        trigger, timeout=self.sel.date_trigger_click_timeout_ms
                    )
                except Exception as exc:
                    attempts.append(f"combobox[{name}]#{round_no}: 点击失败 {exc!r}")
                    break
                if await self._wait_panel_open(page):
                    return
                attempts.append(f"combobox[{name}]#{round_no}: 点击后日期面板未打开")

        raise RuntimeError(
            "日期面板存在但打不开：无法保证区间与筛选条件一致，拒绝改用行内直写；"
            f"明细：{'; '.join(attempts) or '（无）'}"
        )

    async def _wait_panel_closed(self, page: Any) -> bool:
        """等日期面板**收起**（点「确定」提交后面板会关闭）。

        ⚠ 2026-12-21：面板还开着时，面板里的输入框与行内 combobox 可能
        同名 ⇒ ``_wait_custom_range_applied`` 有可能读到面板里的值而不是
        行内的 ⇒ 误判「已生效」。先确认面板已收起再回读行内值。
        """
        deadline_ms = int(getattr(self.sel, "date_panel_open_timeout_ms", 15000))
        interval_ms = int(getattr(self.sel, "date_panel_open_poll_interval_ms", 250))
        waited_ms = 0
        while True:
            if await self._date_panel_state(page) is not True:
                return True
            if waited_ms >= deadline_ms:
                return False
            await self._sleep(page, interval_ms)
            waited_ms += interval_ms

    async def _panel_field(self, page: Any, placeholder: str) -> Any | None:
        """取日期面板里的输入框（限定在**可见面板内部**）。

        ⚠ 2026-12-21 修复：旧实现用全页 ``input[placeholder=...]`` 定位，
        而妙手**行内**区间框的 placeholder 同样是「开始日期 / 结束日期」，
        且行内 DOM 顺序在前 ⇒ ``.first`` 会取到行内输入框而不是面板里的
        ⇒ 值写错对象（面板模型没变）+ 回读校验假通过 ⇒ 导出错误区间。

        ⇒ 改为只在**可见面板内部**找，与 ``_click_panel_confirm`` 口径一致。
        """
        try:
            panel = page.locator(f"{self.sel.date_panel_selector}:visible").first
            if await panel.count() == 0:
                return None
            locator = panel.locator(f'input[placeholder="{placeholder}"]')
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

    async def _fill_panel_field(
        self, page: Any, placeholder: str, value: str
    ) -> tuple[bool, str]:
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

        ⚠ 2026-12-21 修复：**写完不按回车**。
        妙手面板里输入框按 Enter = 确认并**收起面板** ⇒ 第一个字段写完面板
        就关掉，后面三个字段全部定位不到 ⇒ 权威路径失败 ⇒ 报「面板模型是
        旧值，继续会导出错误区间」（2026-12-21 生产实测复现）。

        ⇒ 面板内四个字段全部写完、校验通过后，统一由「确定」提交。
        """
        attempts = max(1, int(getattr(self.sel, "date_panel_field_fill_attempts", 5)))
        retry_ms = int(getattr(self.sel, "date_panel_field_fill_retry_ms", 300))
        last_reason = "面板输入框始终未挂载"
        for _ in range(attempts):
            locator = await self._panel_field(page, placeholder)
            if locator is None:
                # 面板输入框还没挂载（或面板已被收起）⇒ 等一下再重查
                await self._sleep(page, retry_ms)
                continue
            try:
                await locator.fill(value, timeout=self.sel.date_input_fill_timeout_ms)
                await self._sleep(page, 200)
                return True, ""
            except Exception as exc:
                last_reason = f"写入失败 {exc!r}"
                await self._sleep(page, retry_ms)
        return False, f"{placeholder}: {last_reason}"

    async def _click_panel_confirm(self, page: Any) -> bool:
        """点日期面板里的「确定」——把面板模型提交给筛选条件。

        ⚠ 2026-12-21 修复：旧实现取 ``.jx-picker-panel`` 的 **first** ⇒
        页面上有多个 picker panel 时，可能点到**别的**（收起的）那个面板上
        ⇒ 目标面板的模型根本没被提交，而代码却以为提交成功。

        ⇒ 与 ``_panel_field`` 口径统一：**只认可见面板**。
        """
        try:
            panel = page.locator(f"{self.sel.date_panel_selector}:visible").first
            if await panel.count() == 0:
                return False
            confirm = panel.get_by_role("button", name="确定").first
            await click_with_force_fallback(
                confirm, timeout=self.sel.date_trigger_click_timeout_ms
            )
            return True
        except Exception:
            return False

    @staticmethod
    def _panel_field_matches(actual: str, date_str: str, time_str: str) -> bool:
        """面板字段值是否同时命中目标日期与目标时间。

        ⚠ 2026-12-21 真实页面取证：面板里的「开始时间 / 结束时间」框存的是
        **纯时间**（``00:00:00``）⇒ 时间比较请用 ``_time_matches``；本方法
        仅用于「日期 + 时间同框」的历史形态（保留以兼容老页面）。
        """
        normalized = " ".join((actual or "").split())
        if not normalized:
            return False
        if date_str not in normalized:
            return False
        return time_str[:5] in normalized or time_str in normalized

    async def _apply_range_via_panel(
        self,
        page: Any,
        date_range: MiaoshouCustomDateRange,
        *,
        include_time: bool = True,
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

        ⚠ 2026-12-21 修复：整体重试一轮。
        写面板字段的过程中面板可能被意外收起（动画、焦点丢失、外部点击）⇒
        一轮失败后**重新打开面板、整体重写一次**，避免一次抖动就让整条
        采集链断掉。

        ⚠ 但「重试」≠「兜底」：两轮都失败仍然**明确报错**，既不退到行内
        直写、也**绝不**点「确定」提交旧模型 —— 那会把结束日期回写成
        「今天」，导出多带一整段数据。

        ⚠ 2026-12-28：``include_time=False`` 时**只写日期、完全不碰时间框**
        （正常路径）。``include_time=True`` 只在「妙手沿用了脏时间」时用于
        第二段兜底。
        """
        if not await self._panel_structure_exists(page):
            # 页面上没有日期面板结构 ⇒ 不存在「面板模型回写筛选条件」的风险
            # ⇒ 允许退到行内直写兜底。
            return False

        last_reason = ""
        for _ in range(2):
            await self._ensure_panel_open(page)
            ok, last_reason = await self._fill_panel_fields(
                page, date_range, include_time=include_time
            )
            if ok:
                # 「确定」= 提交面板模型（面板随即关闭，行内区间同步为新值）。
                if not await self._click_panel_confirm(page):
                    raise RuntimeError("日期面板「确定」点击失败：区间未提交到筛选条件")
                return True
            # 失败后等一下再重试：若是「面板被收起」，下一轮 _ensure_panel_open
            # 会重新把它打开。
            await self._sleep(page, 300)

        raise RuntimeError(
            f"日期面板字段写入失败（已重试 2 轮）：{last_reason}；"
            "面板模型仍是旧值，继续会导出错误区间"
        )

    @staticmethod
    def _date_matches(actual: str, expected: str) -> bool:
        """日期字段是否等于目标日期（归一化后比较）。

        ⚠ 2026-12-21 修复：旧实现用 ``actual == expected_date`` **严格相等**
        ⇒ 面板日期框只要不是 ``2026-12-01`` 这种精确格式（``2026/12/01``、
        带时间后缀、多余空格……）就永远判不匹配 ⇒ 误报「面板模型是旧值」。

        ⇒ 归一化（去空白 + 斜杠转横杠）后做**包含**比较。
        """
        normalized = "".join((actual or "").split()).replace("/", "-")
        if not normalized or not expected:
            return False
        return expected in normalized

    @staticmethod
    def _time_matches(actual: str, expected: str) -> bool:
        """时间字段是否等于目标时间（``HH:mm:ss`` 或 ``HH:mm``）。

        ⚠ 2026-12-21 真实页面取证：面板里的「开始时间 / 结束时间」框存的是
        **纯时间**（``00:00:00`` / ``23:59:59``）⇒ 写入时也必须给纯时间。
        写完整时间戳（``2026-12-01 00:00:00``）会被妙手解析失败 ⇒ 回读变成
        **打开面板那一刻的当前时间**（实测 ``20:06:12``）⇒ 区间整体偏移。
        """
        normalized = " ".join((actual or "").split())
        if not normalized or not expected:
            return False
        expected_norm = expected.strip()
        variants = {expected_norm, expected_norm[:5]}
        return any(part and part in normalized for part in variants)

    async def _fill_panel_fields(
        self,
        page: Any,
        date_range: MiaoshouCustomDateRange,
        *,
        include_time: bool = True,
    ) -> tuple[bool, str]:
        """写面板的输入框并回读校验。

        ⚠ 回读也带重试：慢网下 Vue 的响应式更新比 fill 慢 ⇒ 刚写完立刻回读
        可能拿到旧值 ⇒ 误判失败。

        ⚠ 2026-12-21 真实页面取证（写入格式）：
        * 面板的「开始日期 / 结束日期」框存**纯日期**（``2026-12-01``）；
        * 面板的「开始时间 / 结束时间」框存**纯时间**（``00:00:00``），
          **不是**完整时间戳 ⇒ 写完整时间戳会被解析成当前时刻。

        ⚠ 2026-12-28：``include_time=False`` 时**只写日期、完全不碰时间框**
        （业务只关心日期；碰时间框会弹出时/分/秒子面板，纯属自找麻烦）。
        时间兜底（脏时间纠正）走 ``include_time=True``。

        ⚠ 2026-12-21：返回 ``(是否成功, 失败原因)`` —— 失败原因会带进
        上层异常信息，排查时能直接看到是哪个字段、读到什么值。
        """
        values = {
            "start_date": date_range.start_date,
            "end_date": date_range.end_date,
            "start_time": date_range.start_time,
            "end_time": date_range.end_time,
        }
        placeholders = dict(self.sel.date_panel_field_names)
        # 先写两个日期；时间框**只在 include_time=True 时**才写（2026-12-28）。
        write_order = ["start_date", "end_date"]
        if include_time:
            write_order += ["start_time", "end_time"]
        for key in write_order:
            placeholder = placeholders.get(key)
            if placeholder is None:
                return False, f"缺少面板字段配置：{key}"
            ok, reason = await self._fill_panel_field(page, placeholder, values[key])
            if not ok:
                return False, reason

        # 回读校验面板模型（避免"写进去了但被面板重置"）。
        verify_attempts = max(
            1, int(getattr(self.sel, "date_panel_field_verify_attempts", 3))
        )
        verify_targets = [
            ("start_date", date_range.start_date, date_range.start_time),
            ("end_date", date_range.end_date, date_range.end_time),
        ]
        if include_time:
            verify_targets += [
                ("start_time", date_range.start_date, date_range.start_time),
                ("end_time", date_range.end_date, date_range.end_time),
            ]
        for key, expected_date, expected_time in verify_targets:
            placeholder = placeholders.get(key)
            matched = False
            actual = ""
            for _ in range(verify_attempts):
                if await self._date_panel_state(page) is not True:
                    # 面板已被收起 ⇒ 后面几个字段不可能再写进去 ⇒ 立刻失败，
                    # 交由上层重新打开面板重写（诊断信息也更明确）。
                    return False, f"{placeholder} 回读失败：日期面板已被收起"
                actual = await self._read_panel_field(page, placeholder or "")
                if key.endswith("_date"):
                    matched = self._date_matches(actual, expected_date)
                else:
                    matched = self._time_matches(actual, expected_time)
                if matched:
                    break
                await self._sleep(
                    page, int(getattr(self.sel, "date_panel_field_fill_retry_ms", 300))
                )
            if not matched:
                return False, (
                    f"{placeholder} 回读不匹配：期望 {expected_date} "
                    f"{expected_time}，实际 {actual!r}"
                )
        return True, ""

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

        ⚠ 2026-12-21：**时间部分固定为全天**（``00:00:00 ~ 23:59:59``）。
        业务只关心日期，调用方传入的时分秒一律被规整为默认值。

        ⚠ 2026-12-28：**两段式** —— 平时只碰日期，时间只在必要时兜底：
        1. 第一段：面板**只写日期**、只校验日期，时间框一个都不碰
           （碰时间框会弹出时/分/秒子面板，纯属自己增加压力）；
        2. 提交后回读行内区间：时间已是全天 ⇒ 直接通过；时间被妙手沿用成
           脏值（实测 ``08:15:00``）⇒ **第二段**才补写时间框（纯时间）。

        ⇒ 正常路径零时间操作；异常路径有兜底，且失败时**明确报错**，
        绝不静默带着脏时间去导出。
        """
        date_range = MiaoshouCustomDateRange(
            start_date=date_range.start_date,
            end_date=date_range.end_date,
            start_time=DEFAULT_START_TIME,
            end_time=DEFAULT_END_TIME,
        )
        if await self._apply_range_via_panel(page, date_range, include_time=False):
            # 先确认面板已收起，再回读行内区间值 —— 否则可能读到面板里的
            # 输入框（同名）⇒ 误判「已生效」。
            await self._wait_panel_closed(page)
            outcome = await self._wait_inline_range(page, date_range)
            if outcome["dates_ok"] and outcome["full_day"]:
                # 正常路径：日期对、时间是全天 ⇒ **全程没碰过时间框**。
                return DatePickResult(
                    success=True, message="ok", option=DateOption.YESTERDAY
                )
            if outcome["dates_ok"]:
                # 妙手沿用了上一次的时间（实测 ``08:15:00``）⇒ 只有这种
                # 情况才走第二段兜底：补写两个时间框（纯时间）。
                if await self._apply_range_via_panel(page, date_range, include_time=True):
                    await self._wait_panel_closed(page)
                    fixed = await self._wait_inline_range(page, date_range)
                    if fixed["dates_ok"] and fixed["full_day"]:
                        return DatePickResult(
                            success=True, message="ok", option=DateOption.YESTERDAY
                        )
                    raise RuntimeError(
                        "日期区间已生效，但时间不是全天且自动纠正失败："
                        f"开始={fixed['start']!r} 结束={fixed['end']!r}"
                    )
                raise RuntimeError(
                    "日期区间已生效，但妙手沿用了上一次的时间且自动纠正失败："
                    f"开始={outcome['start']!r} 结束={outcome['end']!r}"
                )
            raise RuntimeError(
                "自定义时间范围未正确应用（面板已提交，但行内区间不匹配）："
                f"开始={outcome['start']!r} 结束={outcome['end']!r}"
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
