from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from modules.components.base import ExecutionContext
from modules.components.date_picker.base import DateOption
from modules.platforms.miaoshou.components.date_picker import (
    MiaoshouCustomDateRange,
    MiaoshouDatePicker,
)


def _ctx() -> ExecutionContext:
    return ExecutionContext(
        platform="miaoshou",
        account={"label": "acc", "store_name": "shop"},
        logger=None,
        config={},
    )


class _FakeLocator:
    def __init__(self) -> None:
        self.clicked = 0
        self.wait_calls: list[tuple[str, int | None]] = []
        self.filled_values: list[str] = []
        self.pressed: list[str] = []
        self.current_value = ""

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def count(self) -> int:
        return 1

    async def click(self, timeout: int | None = None) -> None:
        self.clicked += 1

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        self.wait_calls.append((state, timeout))

    async def press(self, key: str) -> None:
        self.pressed.append(key)

    async def fill(self, value: str, timeout: int | None = None) -> None:
        self.filled_values.append(value)
        self.current_value = value

    async def input_value(self) -> str:
        return self.current_value

    async def text_content(self) -> str:
        return self.current_value


class _FakeLocatorList:
    def __init__(self, locators: list[_FakeLocator]) -> None:
        self.locators = locators

    async def count(self) -> int:
        return len(self.locators)

    def nth(self, index: int) -> _FakeLocator:
        return self.locators[index]


class _UnexpectedLocator(_FakeLocator):
    async def click(self, timeout: int | None = None) -> None:
        raise AssertionError("unexpected click")


class _StaleLocator(_FakeLocator):
    """模拟「节点已被替换」的失效 locator。

    ⚠ 2026-12-14：生产代码的写入顺序改成「先 fill → 失败再 click+fill」
    （真实页面上 jx-range-input 的 click 常因「元素不稳定」超时，但 fill 可用）。
    ⇒ 失效节点的正确表现是 **fill 抛错**（Playwright 里 detach 的节点 fill
    会抛 "Element is not attached to the DOM"），click 抛错只是附带。
    """

    async def fill(self, value: str, timeout: int | None = None) -> None:
        raise RuntimeError("stale locator")

    async def click(self, timeout: int | None = None) -> None:
        raise RuntimeError("stale locator")


class _FakePage:
    def __init__(self) -> None:
        self.start_time = _FakeLocator()
        self.end_time = _FakeLocator()
        self.text_trigger = _UnexpectedLocator()

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "combobox" and name == "开始时间":
            return self.start_time
        if role == "combobox" and name == "结束时间":
            return self.end_time
        raise AssertionError(f"unexpected get_by_role({role!r}, {name!r})")

    def get_by_text(self, text: str, exact: bool = False):  # noqa: ANN001
        if "下单时间" in text:
            return self.text_trigger
        raise AssertionError(f"unexpected get_by_text({text!r})")


@pytest.mark.asyncio
async def test_miaoshou_date_picker_open_prefers_named_time_combobox_trigger() -> None:
    component = MiaoshouDatePicker(_ctx())
    page = _FakePage()
    component._wait_ready = AsyncMock()  # type: ignore[method-assign]

    await component._open(page)

    assert page.start_time.clicked == 1
    assert page.end_time.clicked == 0


@pytest.mark.asyncio
async def test_miaoshou_date_picker_preset_path_does_not_click_confirm_button() -> None:
    component = MiaoshouDatePicker(_ctx())
    page = _FakePage()
    preset_button = _FakeLocator()
    confirm_button = _UnexpectedLocator()

    async def _fake_open(current_page) -> None:
        return None

    component._open = _fake_open  # type: ignore[method-assign]

    def _get_by_role(role: str, name=None):  # noqa: ANN001
        if role == "button" and name == "昨天":
            return preset_button
        if role == "button" and name == "确定":
            return confirm_button
        raise AssertionError(f"unexpected get_by_role({role!r}, {name!r})")

    page.get_by_role = _get_by_role  # type: ignore[method-assign]

    result = await component.run(page, option=DateOption.YESTERDAY)

    assert result.success is True
    assert preset_button.clicked == 1


class _CustomRangePage:
    def __init__(
        self,
        *,
        displayed_start: str,
        displayed_end: str,
        confirm_clickable: bool = True,
    ) -> None:
        self.start_date = _FakeLocator()
        self.start_time = _FakeLocator()
        self.end_date = _FakeLocator()
        self.end_time = _FakeLocator()
        self.confirm = _FakeLocator()
        self.confirm_clickable = confirm_clickable
        self.range_start = _FakeLocator()
        self.range_end = _FakeLocator()
        self.display_start = _FakeLocator()
        self.display_start.current_value = displayed_start
        self.display_end = _FakeLocator()
        self.display_end.current_value = displayed_end
        self.timeout_calls: list[int] = []

    def locator(self, selector: str):  # noqa: ANN001
        if selector in (
            ".jx-date-editor--datetimerange input.jx-range-input",
            "input.jx-range-input",
        ):
            return _FakeLocatorList([self.range_start, self.range_end])
        raise AssertionError(f"unexpected locator({selector!r})")

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "textbox" and name == "开始日期":
            return self.start_date
        if role == "textbox" and name == "开始时间":
            return self.start_time
        if role == "textbox" and name == "结束日期":
            return self.end_date
        if role == "textbox" and name == "结束时间":
            return self.end_time
        if role == "button" and name == "确定":
            if not self.confirm_clickable:
                raise AssertionError("confirm button not available")
            return self.confirm
        if role == "combobox" and name == "开始时间":
            return self.display_start
        if role == "combobox" and name == "结束时间":
            return self.display_end
        raise AssertionError(f"unexpected get_by_role({role!r}, {name!r})")

    async def wait_for_timeout(self, ms: int) -> None:
        self.timeout_calls.append(ms)


class _RequeryRangeInputPage:
    def __init__(self) -> None:
        self.range_start = _FakeLocator()
        self.stale_range_end = _StaleLocator()
        self.fresh_range_end = _FakeLocator()
        self.locator_calls = 0
        self.timeout_calls: list[int] = []

    def locator(self, selector: str):  # noqa: ANN001
        if selector in (
            ".jx-date-editor--datetimerange input.jx-range-input",
            "input.jx-range-input",
        ):
            self.locator_calls += 1
            if self.locator_calls == 1:
                return _FakeLocatorList([self.range_start, self.stale_range_end])
            return _FakeLocatorList([self.range_start, self.fresh_range_end])
        raise AssertionError(f"unexpected locator({selector!r})")

    async def wait_for_timeout(self, ms: int) -> None:
        self.timeout_calls.append(ms)


class _FallbackAfterRangeFailurePage(_CustomRangePage):
    def __init__(self, *, displayed_start: str, displayed_end: str) -> None:
        super().__init__(displayed_start=displayed_start, displayed_end=displayed_end)
        self.failing_range_end = _StaleLocator()

    def locator(self, selector: str):  # noqa: ANN001
        if selector in (
            ".jx-date-editor--datetimerange input.jx-range-input",
            "input.jx-range-input",
        ):
            return _FakeLocatorList([self.range_start, self.failing_range_end])
        raise AssertionError(f"unexpected locator({selector!r})")


@pytest.mark.asyncio
async def test_miaoshou_date_picker_custom_range_fails_when_displayed_values_do_not_match_requested_range() -> (
    None
):
    component = MiaoshouDatePicker(_ctx())
    page = _CustomRangePage(
        displayed_start="2026-01-01 00:00:00",
        displayed_end="2026-01-31 23:59:59",
    )

    async def _fake_open(current_page) -> None:
        return None

    component._open = _fake_open  # type: ignore[method-assign]

    with pytest.raises(RuntimeError):
        await component.apply_custom_range(
            page,
            MiaoshouCustomDateRange(
                start_date="2026-02-01",
                end_date="2026-02-28",
                start_time="00:00:00",
                end_time="23:59:59",
            ),
        )


@pytest.mark.asyncio
async def test_miaoshou_date_picker_custom_range_prefers_range_inputs_and_clicks_confirm() -> (
    None
):
    component = MiaoshouDatePicker(_ctx())
    page = _CustomRangePage(
        displayed_start="2026-02-01 00:00",
        displayed_end="2026-02-28 23:59",
    )

    async def _fake_open(current_page) -> None:
        return None

    component._open = _fake_open  # type: ignore[method-assign]

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-02-01",
            end_date="2026-02-28",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    assert page.range_start.filled_values == ["2026-02-01 00:00:00"]
    assert page.range_end.filled_values == ["2026-02-28 23:59:59"]
    assert page.confirm.clicked == 1


@pytest.mark.asyncio
async def test_miaoshou_date_picker_custom_range_succeeds_when_range_inputs_apply_and_confirm_is_already_gone() -> (
    None
):
    component = MiaoshouDatePicker(_ctx())
    page = _CustomRangePage(
        displayed_start="2026-03-01 00:00",
        displayed_end="2026-03-31 23:59",
        confirm_clickable=False,
    )

    async def _fake_open(current_page) -> None:
        return None

    component._open = _fake_open  # type: ignore[method-assign]

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-03-01",
            end_date="2026-03-31",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    assert page.range_start.filled_values == ["2026-03-01 00:00:00"]
    assert page.range_end.filled_values == ["2026-03-31 23:59:59"]


@pytest.mark.asyncio
async def test_miaoshou_date_picker_requeries_end_range_input_after_start_field_changes_dom() -> (
    None
):
    component = MiaoshouDatePicker(_ctx())
    page = _RequeryRangeInputPage()

    result = await component._type_range_inputs(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-04-01",
            end_date="2026-04-30",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result is True
    assert page.locator_calls >= 2
    assert page.range_start.filled_values == ["2026-04-01 00:00:00"]
    assert page.stale_range_end.filled_values == []
    assert page.fresh_range_end.filled_values == ["2026-04-30 23:59:59"]


@pytest.mark.asyncio
async def test_miaoshou_date_picker_reopens_panel_before_named_field_fallback_after_range_failure() -> (
    None
):
    component = MiaoshouDatePicker(_ctx())
    page = _FallbackAfterRangeFailurePage(
        displayed_start="2026-05-01 00:00",
        displayed_end="2026-05-31 23:59",
    )
    open_calls = 0

    async def _fake_open(current_page) -> None:
        nonlocal open_calls
        open_calls += 1

    component._open = _fake_open  # type: ignore[method-assign]

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-05-01",
            end_date="2026-05-31",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    # ⚠ 2026-12-14 契约变更（原因见下）：
    # 旧流程是「_open() → 写行内框；失败再 _open() 一次 → 按名字填」⇒ 2 次。
    # 新流程是「**先不开面板直写行内框** → 失败才 _open() 一次 → 失败再按名字填」
    # ⇒ 只开 **1** 次面板。
    # 变更原因：真实妙手页面「开始时间 combobox 点击 1500ms」经常超时（2026-12-14
    # 实测），先直写行内 `input.jx-range-input` 可绕开该不稳定点。
    assert open_calls == 1
    assert page.start_date.filled_values == ["2026-05-01"]
    assert page.start_time.filled_values == ["00:00:00"]
    assert page.end_date.filled_values == ["2026-05-31"]
    assert page.end_time.filled_values == ["23:59:59"]


@pytest.mark.asyncio
async def test_miaoshou_date_picker_custom_range_writes_inline_inputs_without_opening_panel() -> (
    None
):
    """2026-12-14：自定义区间**先直写行内区间框**，整个过程不开日期面板。

    真实页面取证：``input.jx-range-input`` 可以直接 fill + Enter 生效，
    且不会误触「下单时间」那个时间维度 select。
    """
    component = MiaoshouDatePicker(_ctx())
    page = _CustomRangePage(
        displayed_start="2026-06-01 00:00",
        displayed_end="2026-06-30 23:59",
    )
    open_calls = 0

    async def _fake_open(current_page) -> None:
        nonlocal open_calls
        open_calls += 1

    component._open = _fake_open  # type: ignore[method-assign]

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-06-01",
            end_date="2026-06-30",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    assert open_calls == 0
    assert page.range_start.filled_values == ["2026-06-01 00:00:00"]
    assert page.range_end.filled_values == ["2026-06-30 23:59:59"]


@pytest.mark.asyncio
async def test_miaoshou_date_picker_custom_range_commits_inline_value_with_enter_key() -> (
    None
):
    """写入后必须按一次 Enter 提交，否则真实页面不会把区间落到控件上。"""
    component = MiaoshouDatePicker(_ctx())
    page = _CustomRangePage(
        displayed_start="2026-07-01 00:00",
        displayed_end="2026-07-31 23:59",
    )

    async def _fake_open(current_page) -> None:
        return None

    component._open = _fake_open  # type: ignore[method-assign]

    await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-07-01",
            end_date="2026-07-31",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert page.range_start.pressed == ["Enter"]
    assert page.range_end.pressed == ["Enter"]


class _PanelFieldLocator(_FakeLocator):
    """日期面板里的输入框（值存在 current_value 里）。"""


class _PanelConfirmLocator(_FakeLocator):
    """面板里的「确定」：点击 = 提交面板模型 → 行内区间同步。"""

    def __init__(self, page: "_PanelDatePage") -> None:
        super().__init__()
        self._page = page

    async def click(self, timeout: int | None = None, force: bool = False) -> None:
        await super().click(timeout=timeout)
        # 行内区间框显示的是「日期 + 时间」拼起来的完整时间戳
        self._page.inline_start.current_value = (
            f"{self._page.start_date.current_value} "
            f"{self._page.start_time.current_value}"
        )
        self._page.inline_end.current_value = (
            f"{self._page.end_date.current_value} {self._page.end_time.current_value}"
        )
        # 点「确定」后面板随即关闭
        self._page.panel_open = False


class _PanelTriggerLocator(_FakeLocator):
    """日期控件触发器：点击 = 打开面板。"""

    def __init__(self, page: "_PanelDatePage") -> None:
        super().__init__()
        self._page = page

    async def click(self, timeout: int | None = None, force: bool = False) -> None:
        await super().click(timeout=timeout)
        self._page.panel_open = True


class _PanelNode:
    """``div.jx-picker-panel`` 替身（面板本身 + 里面的四个输入框）。

    ⚠ ``visible_only`` 模拟 Playwright 的 ``:visible`` 伪类：**面板收起时
    匹配数为 0**（真实页面上面板结构一直在 DOM 里，只是收起时不可见）。
    """

    def __init__(self, page: "_PanelDatePage", *, visible_only: bool = False) -> None:
        self._page = page
        self._visible_only = visible_only

    @property
    def first(self) -> "_PanelNode":
        return self

    def nth(self, index: int) -> "_PanelNode":  # noqa: ARG002
        return self

    async def count(self) -> int:
        if self._visible_only and not self._page.panel_open:
            return 0
        return 1

    async def is_visible(self) -> bool:
        return self._page.panel_open

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "button" and name == "确定":
            return self._page.confirm
        raise AssertionError(f"unexpected panel.get_by_role({role!r}, {name!r})")

    def locator(self, selector: str):  # noqa: ANN001
        """面板**内部**按 placeholder 取输入框。"""
        if selector.startswith('input[placeholder="'):
            placeholder = selector.split('"')[1]
            return {
                "开始日期": self._page.start_date,
                "开始时间": self._page.start_time,
                "结束日期": self._page.end_date,
                "结束时间": self._page.end_time,
            }[placeholder]
        raise AssertionError(f"unexpected panel.locator({selector!r})")


class _InlineDisplayLocator(_FakeLocator):
    """行内区间框（combobox）：既是**区间值的载体**，也是**打开面板的触发器**。

    ⚠ 2026-12-21 真实页面取证：妙手行内区间框的 ``placeholder`` 就是
    「开始时间 / 结束时间」，且它 ``role=combobox`` ⇒ 点击它会打开日期面板。
    """

    def __init__(self, source: _FakeLocator, page: "_PanelDatePage") -> None:
        super().__init__()
        self._source = source
        self._page = page

    async def click(self, timeout: int | None = None, force: bool = False) -> None:
        await super().click(timeout=timeout)
        self._page.panel_open = True

    async def input_value(self) -> str:
        return self._source.current_value

    async def text_content(self) -> str:
        return self._source.current_value


class _PanelDatePage:
    """新版妙手日期面板的替身。

    真实结构（**2026-12-21 实测复核**）：面板里四个输入框
    ``开始日期 / 开始时间 / 结束日期 / 结束时间``：

    * 「开始日期 / 结束日期」存**纯日期**（``2026-12-01``）；
    * 「开始时间 / 结束时间」存**纯时间**（``00:00:00`` / ``23:59:59``）——
      写完整时间戳（``2026-12-01 00:00:00``）会被妙手解析失败 ⇒ 回读变成
      **打开面板那一刻的当前时间**。

    ⚠ 另一个坑：行内区间框的 ``placeholder`` 与面板内字段**同名**
    （都是「开始时间 / 结束时间」）⇒ 定位必须限定在面板内部。
    """

    def __init__(self) -> None:
        self.start_date = _PanelFieldLocator()
        self.start_date.current_value = "2026-11-14"
        self.start_time = _PanelFieldLocator()
        self.start_time.current_value = "00:00:00"
        self.end_date = _PanelFieldLocator()
        self.end_date.current_value = "2026-12-14"
        self.end_time = _PanelFieldLocator()
        self.end_time.current_value = "23:59:59"
        self.confirm = _PanelConfirmLocator(self)
        self.trigger = _PanelTriggerLocator(self)
        self.inline_start = _FakeLocator()
        self.inline_end = _FakeLocator()
        self.display_start = _InlineDisplayLocator(self.inline_start, self)
        self.display_end = _InlineDisplayLocator(self.inline_end, self)
        self.panel_open = False
        self.locator_calls: list[str] = []

    def get_by_role(self, role: str, name=None):  # noqa: ANN001
        if role == "combobox" and name == "开始时间":
            return self.display_start
        if role == "combobox" and name == "结束时间":
            return self.display_end
        raise AssertionError(f"unexpected get_by_role({role!r}, {name!r})")

    def locator(self, selector: str):  # noqa: ANN001
        self.locator_calls.append(selector)
        if selector.startswith('input[placeholder="'):
            placeholder = selector.split('"')[1]
            return {
                "开始日期": self.start_date,
                "开始时间": self.start_time,
                "结束日期": self.end_date,
                "结束时间": self.end_time,
            }[placeholder]
        if selector in (".jx-picker-panel", ".jx-picker-panel:visible"):
            return _PanelNode(self, visible_only=selector.endswith(":visible"))
        if selector in (
            ".jx-date-editor--datetimerange input.jx-range-input",
            "input.jx-range-input",
        ):
            return _FakeLocatorList([self.inline_start, self.inline_end])
        raise AssertionError(f"unexpected locator({selector!r})")

    async def wait_for_timeout(self, ms: int) -> None:
        return None


@pytest.mark.asyncio
async def test_miaoshou_date_picker_applies_custom_range_through_date_panel_fields() -> (
    None
):
    """2026-12-14：自定义区间必须走日期**面板自身的字段** + 「确定」。

    只写行内 ``input.jx-range-input`` 是不够的 —— 实测行内值会变，但面板
    内部模型只同步了开始日期、结束日期没同步；面板后续关闭（Escape/确定/
    失焦）会把结束日期回写成「今天」⇒ 导出的文件多带一整段时间的数据。

    ⚠ 2026-12-21 实测更正：面板时间框存的是**纯时间**（``00:00:00``），
    写完整时间戳会被妙手解析成当前时刻 ⇒ 断言改为纯时间。
    """
    component = MiaoshouDatePicker(_ctx())
    page = _PanelDatePage()

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-12-01",
            end_date="2026-12-05",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    # 面板的**日期**字段被写了
    assert page.start_date.filled_values == ["2026-12-01"]
    assert page.end_date.filled_values == ["2026-12-05"]
    # ⚠ 2026-12-28：正常路径**只写日期** —— 时间框一个都不碰
    # （碰时间框会弹出时/分/秒子面板，纯属自己增加压力）。
    assert page.start_time.filled_values == []
    assert page.end_time.filled_values == []
    # 「确定」被点了（= 提交面板模型）
    assert page.confirm.clicked == 1
    # 权威路径下**不**直接写行内区间框
    assert page.inline_start.filled_values == []
    assert page.inline_end.filled_values == []


@pytest.mark.asyncio
async def test_miaoshou_date_picker_writes_time_fields_only_when_page_keeps_stale_time() -> (
    None
):
    """2026-12-28：妙手沿用上一次的时间 ⇒ **第二段**才补写时间框。

    只改日期时妙手会把页面上一次的时间（实测 ``08:15:00``）带进新区间 ⇒
    行内区间的时间不是全天 ⇒ 触发兜底：补写两个时间框（**纯时间**）并重新
    提交；最终行内区间必须是全天。
    """
    component = MiaoshouDatePicker(_ctx())
    page = _PanelDatePage()
    # 页面遗留的脏时间（面板时间框里的初值）
    page.start_time.current_value = "08:15:00"
    page.end_time.current_value = "19:45:00"

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-12-01",
            end_date="2026-12-05",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    # 兜底写的是**纯时间**（写完整时间戳会被妙手解析成当前时刻）
    assert page.start_time.filled_values == ["00:00:00"]
    assert page.end_time.filled_values == ["23:59:59"]
    # 第一段提交日期 + 第二段提交时间 = 两次「确定」
    assert page.confirm.clicked == 2
    # 最终行内区间 = 全天
    assert page.inline_start.current_value == "2026-12-01 00:00:00"
    assert page.inline_end.current_value == "2026-12-05 23:59:59"


@pytest.mark.asyncio
async def test_miaoshou_date_picker_falls_back_to_inline_inputs_when_panel_fields_missing() -> (
    None
):
    """面板字段取不到（老页面 / 测试替身）时，回退到写行内区间框。"""
    component = MiaoshouDatePicker(_ctx())
    page = _CustomRangePage(
        displayed_start="2026-08-01 00:00",
        displayed_end="2026-08-31 23:59",
    )

    result = await component.apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-08-01",
            end_date="2026-08-31",
            start_time="00:00:00",
            end_time="23:59:59",
        ),
    )

    assert result.success is True
    assert page.range_start.filled_values == ["2026-08-01 00:00:00"]
    assert page.range_end.filled_values == ["2026-08-31 23:59:59"]
