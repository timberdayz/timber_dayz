from __future__ import annotations

import pytest

from miaoshou_page_fakes import FakeJxSelect, FakeJxSelectList
from modules.components.base import ExecutionContext
from modules.platforms.miaoshou.components.filters import MiaoshouFilters


def _ctx() -> ExecutionContext:
    return ExecutionContext(
        platform="miaoshou",
        account={"label": "acc", "store_name": "shop"},
        logger=None,
        config={},
    )


class _FakeLocator:
    def __init__(
        self,
        *,
        checked: bool = False,
        evaluate_checked: bool | None = None,
        raise_on_visible_wait: bool = False,
        fail_clicks: int = 0,
    ) -> None:
        self.checked = checked
        self.evaluate_checked = evaluate_checked
        self.raise_on_visible_wait = raise_on_visible_wait
        self.fail_clicks = fail_clicks
        self.clicked = 0
        self.click_calls: list[tuple[int | None, bool | None]] = []
        self.wait_calls: list[tuple[str, int | None]] = []

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        if state == "visible" and self.raise_on_visible_wait:
            raise TimeoutError("locator remained hidden")
        self.wait_calls.append((state, timeout))

    async def click(
        self, timeout: int | None = None, force: bool | None = None
    ) -> None:
        self.click_calls.append((timeout, force))
        if self.fail_clicks > 0:
            self.fail_clicks -= 1
            raise TimeoutError("locator.click: Timeout 1500ms exceeded")
        self.clicked += 1

    async def is_checked(self) -> bool:
        return self.checked

    async def evaluate(self, script: str) -> bool:
        if self.evaluate_checked is None:
            raise RuntimeError("evaluate not configured")
        return self.evaluate_checked


class _FakeKeyboard:
    def __init__(self) -> None:
        self.pressed: list[str] = []

    async def press(self, key: str) -> None:
        self.pressed.append(key)


class _FakeTooltip:
    def __init__(
        self,
        *,
        option: _FakeLocator,
        full_select_checkbox: _FakeLocator,
        full_select_label: _FakeLocator,
    ) -> None:
        self.option = option
        self.full_select_checkbox = full_select_checkbox
        self.full_select_label = full_select_label
        self.wait_calls: list[tuple[str, int | None]] = []

    @property
    def first(self) -> "_FakeTooltip":
        return self

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        self.wait_calls.append((state, timeout))

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "checkbox" and name == "全选":
            return self.full_select_checkbox
        if role == "option":
            return self.option
        raise AssertionError(f"unexpected tooltip.get_by_role({role!r}, {name!r})")

    def get_by_text(self, text: str, exact: bool = False):  # noqa: ANN001
        if text == "全选":
            return self.full_select_label
        raise AssertionError(f"unexpected tooltip.get_by_text({text!r})")


class _FakePage:
    def __init__(
        self,
        *,
        trigger: _FakeLocator,
        full_select: _FakeLocator,
        tooltip: _FakeTooltip | None = None,
        selects: list[list[str]] | None = None,
    ) -> None:
        self.trigger = trigger
        self.full_select = full_select
        self.tooltip = tooltip
        self.keyboard = _FakeKeyboard()
        self._selects = [FakeJxSelect(tags) for tags in (selects or [])]

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "combobox":
            return self.trigger
        if role == "checkbox" and name == "全选":
            return self.full_select
        if role == "tooltip" and self.tooltip is not None:
            return self.tooltip
        raise AssertionError(f"unexpected get_by_role({role!r}, {name!r})")

    def locator(self, query: str) -> FakeJxSelectList:
        if query == ".jx-select":
            return FakeJxSelectList(self._selects)
        raise AssertionError(f"unexpected page.locator({query!r})")


@pytest.mark.asyncio
async def test_miaoshou_filters_does_not_click_full_select_when_overlay_checkbox_is_already_selected() -> (
    None
):
    component = MiaoshouFilters(_ctx())
    trigger = _FakeLocator()
    full_select = _FakeLocator(
        checked=False,
        evaluate_checked=True,
    )
    page = _FakePage(trigger=trigger, full_select=full_select)

    result = await component.run(page, {"select_all": True})

    assert result.success is True
    assert trigger.clicked == 1
    # ⚠ 2026-12-14 契约变更：触发器点击超时 1500ms → 5000ms。
    # 原因：真实妙手页面上 Playwright 的 actionability 判定经常超过 1.5s
    # （2026-12-14 实测：1500ms 偶发超时、5000ms 稳定）。
    assert trigger.click_calls == [(5000, True)]
    assert full_select.clicked == 0
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ Escape 多一次。
    assert page.keyboard.pressed == ["Escape", "Escape"]


@pytest.mark.asyncio
async def test_miaoshou_filters_clicks_full_select_when_overlay_checkbox_is_not_selected() -> (
    None
):
    component = MiaoshouFilters(_ctx())
    trigger = _FakeLocator()
    full_select = _FakeLocator(
        checked=False,
        evaluate_checked=False,
    )
    page = _FakePage(trigger=trigger, full_select=full_select)

    result = await component.run(page, {"select_all": True})

    assert result.success is True
    assert trigger.clicked == 1
    assert trigger.click_calls == [(5000, True)]
    assert full_select.clicked == 1
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ Escape 多一次。
    assert page.keyboard.pressed == ["Escape", "Escape"]


@pytest.mark.asyncio
async def test_miaoshou_filters_uses_visible_overlay_instead_of_waiting_on_hidden_checkbox_input() -> (
    None
):
    component = MiaoshouFilters(_ctx())
    trigger = _FakeLocator()
    hidden_checkbox = _FakeLocator(
        checked=False,
        evaluate_checked=False,
        raise_on_visible_wait=True,
    )
    full_select_label = _FakeLocator()
    tooltip = _FakeTooltip(
        option=_FakeLocator(),
        full_select_checkbox=hidden_checkbox,
        full_select_label=full_select_label,
    )
    page = _FakePage(trigger=trigger, full_select=hidden_checkbox, tooltip=tooltip)

    result = await component.run(page, {"select_all": True})

    assert result.success is True
    assert trigger.clicked == 1
    assert trigger.click_calls == [(5000, True)]
    assert full_select_label.clicked == 1
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ Escape 多一次。
    assert page.keyboard.pressed == ["Escape", "Escape"]


@pytest.mark.asyncio
async def test_miaoshou_filters_skips_overlay_when_summary_already_shows_all_selected() -> (
    None
):
    component = MiaoshouFilters(_ctx())
    trigger = _FakeLocator()
    full_select = _FakeLocator(
        checked=False,
        evaluate_checked=False,
    )
    page = _FakePage(
        trigger=trigger, full_select=full_select, selects=[["待发货", "+ 4"]]
    )

    result = await component.run(page, {"select_all": True})

    assert result.success is True
    assert trigger.clicked == 0
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ 走 skip 分支
    # 时只会有这一次 Escape。
    assert page.keyboard.pressed == ["Escape"]


@pytest.mark.asyncio
async def test_miaoshou_filters_retries_trigger_click_when_first_attempt_is_intercepted() -> (
    None
):
    """全选状态下 jx-tag 遮住触发器：首次点击超时后应重试并最终打开下拉。"""
    component = MiaoshouFilters(_ctx())
    trigger = _FakeLocator(fail_clicks=1)
    full_select = _FakeLocator(
        checked=False,
        evaluate_checked=True,
    )
    page = _FakePage(trigger=trigger, full_select=full_select)

    result = await component.run(page, {"select_all": True})

    assert result.success is True
    # ⚠ 2026-12-14 契约变更：触发器点击超时 1500ms → 5000ms（见上方说明）。
    assert trigger.click_calls == [(5000, True), (5000, True)]
    assert trigger.clicked == 1
    assert full_select.clicked == 0
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ Escape 多一次。
    assert page.keyboard.pressed == ["Escape", "Escape"]


@pytest.mark.asyncio
async def test_miaoshou_filters_raises_when_trigger_cannot_be_opened() -> None:
    """两次点击都被遮挡时必须显式报错，不能静默继续。"""
    component = MiaoshouFilters(_ctx())
    trigger = _FakeLocator(fail_clicks=5)
    full_select = _FakeLocator(
        checked=False,
        evaluate_checked=True,
    )
    page = _FakePage(trigger=trigger, full_select=full_select)

    with pytest.raises(RuntimeError, match="无法点开订单状态下拉框"):
        await component.run(page, {"select_all": True})

    # ⚠ 2026-12-14 契约变更：触发器点击超时 1500ms → 5000ms（见上方说明）。
    assert trigger.click_calls == [(5000, True), (5000, True)]
    assert trigger.clicked == 0
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ 这一步已有一次。
    assert page.keyboard.pressed == ["Escape"]


class _NewUiPage:
    """新版妙手下拉：**只有「全选」button，没有 checkbox**（2026-12-14 实测）。"""

    def __init__(self, *, selects: list[list[str]] | None = None) -> None:
        self.trigger = _FakeLocator()
        self.full_select_button = _FakeLocator()
        self.absent = _FakeLocator(raise_on_visible_wait=True)
        self.keyboard = _FakeKeyboard()
        self._selects = [FakeJxSelect(tags) for tags in (selects or [])]

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "combobox":
            return self.trigger
        if role == "button" and name == "全选":
            return self.full_select_button
        if role == "tooltip":
            return self.absent
        if role == "checkbox" and name == "全选":
            # 新版页面里**没有**这个 checkbox（它是 button）⇒ 永远选不中。
            return _FakeLocator(checked=False, evaluate_checked=False)
        raise AssertionError(f"unexpected get_by_role({role!r}, {name!r})")

    def locator(self, query: str) -> FakeJxSelectList:
        if query == ".jx-select":
            return FakeJxSelectList(self._selects)
        raise AssertionError(f"unexpected page.locator({query!r})")


@pytest.mark.asyncio
async def test_miaoshou_filters_clicks_full_select_button_in_new_ui_without_checkbox() -> (
    None
):
    """2026-12-14：新版妙手的「全选」是 **button**（老版是 checkbox）。

    旧实现最后一步等的是 ``role=checkbox`` 且名为「全选」的控件 ⇒ 在新版
    页面上那个控件根本不存在 ⇒ 必然等满 5s 后报错（真实采集失败点之二）。
    """
    component = MiaoshouFilters(_ctx())
    page = _NewUiPage()

    result = await component.run(page, {"select_all": True})

    assert result.success is True
    assert page.full_select_button.clicked == 1
    # ⚠ 2026-12-14：读标签前会先 Escape 关掉可能开着的下拉 ⇒ Escape 多一次。
    assert page.keyboard.pressed == ["Escape", "Escape"]


@pytest.mark.asyncio
async def test_miaoshou_filters_raises_when_full_select_leaves_single_status() -> None:
    """全选没生效（仍只有一个状态）时必须报错，别让采集静默少导订单。"""
    component = MiaoshouFilters(_ctx())
    page = _NewUiPage(selects=[["待发货"]])

    with pytest.raises(RuntimeError, match="订单状态全选未生效"):
        await component.run(page, {"select_all": True})
