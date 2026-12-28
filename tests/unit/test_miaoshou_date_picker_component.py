"""妙手订单域日期控件组件单测（2026-12-21 回归）。

覆盖生产实测暴露的三个结构性脆弱点：

1. 面板字段写完**按回车** ⇒ 面板提前收起 ⇒ 权威路径失败，报
   「面板模型是旧值，继续会导出错误区间」；
2. 面板字段用**全页** ``input[placeholder=...]`` 定位 ⇒ 命中**行内**同名
   输入框 ⇒ 值写错对象 + 回读校验假通过；
3. 面板可见性只看 ``.jx-picker-panel`` 的**第一个**实例 ⇒ 判定恒为
   False ⇒ 触发器被反复点击（第二次点击正好把已开的面板关掉）⇒
   表现为「日期控件操作后又重复打开 / 卡在日期控件上」。

这些用例是**回归锁**：任何把上述行为改回去的实现都会让它们变红。

页面模型（按妙手真实结构简化）::

    行内区间框  role=combobox  name=开始时间/结束时间
                placeholder=开始日期/结束日期   ← 同时是「打开面板」的触发器
    日期面板    .jx-picker-panel
                └ input[placeholder=开始日期/开始时间/结束日期/结束时间]
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from modules.components.base import ExecutionContext
from modules.platforms.miaoshou.components.date_picker import (
    MiaoshouCustomDateRange,
    MiaoshouDatePicker,
)
from modules.platforms.miaoshou.components.orders_config import OrdersSelectors

RANGE = MiaoshouCustomDateRange(
    start_date="2026-12-01",
    end_date="2026-12-05",
    start_time="00:00:00",
    end_time="23:59:59",
)

PANEL_PLACEHOLDERS = ("开始日期", "开始时间", "结束日期", "结束时间")


class _FakeInput:
    """行内 / 面板内的输入框替身。"""

    def __init__(
        self,
        placeholder: str,
        *,
        visible: bool = True,
        value: str = "",
        on_fill: Callable[[], None] | None = None,
        transform: Callable[[str], str] | None = None,
    ) -> None:
        self.placeholder = placeholder
        self.visible = visible
        self.value = value
        #: 写入的**原值**（``transform`` 只影响回读，不影响模型里的值）
        self.raw_value = value
        self.filled: list[str] = []
        self.pressed: list[str] = []
        self._on_fill = on_fill
        self._transform = transform

    async def fill(self, value: str, timeout: int | None = None) -> None:
        self.filled.append(value)
        self.raw_value = value
        self.value = value
        if self._transform is not None:
            self.value = self._transform(value)
        if self._on_fill is not None:
            self._on_fill()

    async def press(self, key: str) -> None:
        self.pressed.append(key)

    async def input_value(self) -> str:
        return self.value

    async def is_visible(self) -> bool:
        return self.visible


class _FakePanel:
    """日期面板替身（``.jx-picker-panel``）。

    ⚠ 2026-12-28：时间框在页面上**本来就有值**（妙手沿用上一次的时间），
    所以替身要能模拟两种页面状态：

    * ``initial_times=("00:00:00", "23:59:59")`` —— 干净页面（时间恰巧全天）
    * ``initial_times=("08:15:00", "19:45:00")`` —— 脏时间页面（只改日期时
      妙手会把这两个值原样带进新区间）
    """

    def __init__(
        self,
        *,
        visible: bool = False,
        inputs: list[_FakeInput] | None = None,
        on_confirm: Callable[["_FakePanel"], None] | None = None,
        initial_times: tuple[str, str] = ("00:00:00", "23:59:59"),
    ) -> None:
        self.visible = visible
        if inputs is None:
            inputs = [
                _FakeInput("开始日期"),
                _FakeInput("开始时间", value=initial_times[0]),
                _FakeInput("结束日期"),
                _FakeInput("结束时间", value=initial_times[1]),
            ]
        self.inputs: list[_FakeInput] = inputs
        self.confirm_clicks = 0
        self._on_confirm = on_confirm

    def input(self, placeholder: str) -> _FakeInput:
        for item in self.inputs:
            if item.placeholder == placeholder:
                return item
        raise AssertionError(f"面板缺少字段 {placeholder}")

    async def is_visible(self) -> bool:
        return self.visible

    async def click(self, timeout: int | None = None, force: bool = False) -> None:
        # 面板里的「确定」＝提交面板模型 ⇒ 面板关闭、行内区间同步为新值
        self.confirm_clicks += 1
        if self._on_confirm is not None:
            self._on_confirm(self)
        self.visible = False


class _FakeLocator:
    """极简 locator 替身（只实现组件用到的那些方法）。"""

    def __init__(self, nodes: list[Any]) -> None:
        self._nodes = nodes

    async def count(self) -> int:
        return len(self._nodes)

    @property
    def first(self) -> _FakeLocator:
        return _FakeLocator(self._nodes[:1])

    def nth(self, index: int) -> _FakeLocator:
        return _FakeLocator(self._nodes[index : index + 1])

    async def is_visible(self) -> bool:
        if not self._nodes:
            return False
        return bool(await self._nodes[0].is_visible())

    async def fill(self, value: str, timeout: int | None = None) -> None:
        if not self._nodes:
            raise AssertionError("fill 目标不存在")
        await self._nodes[0].fill(value, timeout=timeout)

    async def press(self, key: str) -> None:
        if not self._nodes:
            raise AssertionError("press 目标不存在")
        await self._nodes[0].press(key)

    async def input_value(self) -> str:
        if not self._nodes:
            return ""
        return await self._nodes[0].input_value()

    async def text_content(self) -> str:
        if not self._nodes:
            return ""
        return await self._nodes[0].input_value()

    async def click(self, timeout: int | None = None, force: bool = False) -> None:
        if not self._nodes:
            raise AssertionError("click 目标不存在")
        await self._nodes[0].click(timeout=timeout, force=force)

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        if not self._nodes:
            raise AssertionError("wait_for 目标不存在")

    def locator(self, selector: str) -> _FakeLocator:
        """在当前匹配集合**内部**再按子选择器过滤（面板内找输入框）。"""
        found: list[Any] = []
        for node in self._nodes:
            children = getattr(node, "inputs", None)
            if children is None:
                continue
            placeholder = _placeholder_from_selector(selector)
            for child in children:
                if placeholder is None or child.placeholder == placeholder:
                    found.append(child)
        return _FakeLocator(found)

    def get_by_role(self, role: str, name: str | None = None) -> _FakeLocator:
        found: list[Any] = []
        for node in self._nodes:
            if role == "button" and name == "确定":
                found.append(node)
        return _FakeLocator(found)


def _placeholder_from_selector(selector: str) -> str | None:
    """从 ``input[placeholder="X"]`` 里取出 X（不是该形态则返回 None）。"""
    prefix = 'input[placeholder="'
    if not selector.startswith(prefix):
        return None
    return selector[len(prefix) : -2]


class _FakePage:
    """妙手利润明细页的最小替身。"""

    def __init__(
        self,
        *,
        panels: list[_FakePanel] | None = None,
        line_start: _FakeInput | None = None,
        line_end: _FakeInput | None = None,
    ) -> None:
        self.panels = panels if panels is not None else []
        self.line_start = line_start or _FakeInput("开始日期")
        self.line_end = line_end or _FakeInput("结束日期")
        self.inline_inputs = [self.line_start, self.line_end]
        self.trigger_clicks = 0

    # -- 构造辅助 ---------------------------------------------------
    @classmethod
    def with_panel(cls, *, panel_visible: bool = True) -> _FakePage:
        """标准场景：一个日期面板 + 行内区间框（行内框即面板触发器）。"""
        page = cls(panels=[_FakePanel(visible=panel_visible)])
        page._bind_confirm(page.panels[0])
        return page

    def _bind_confirm(self, panel: _FakePanel) -> None:
        """点「确定」后，把面板里的值同步到行内区间框（真实页面行为）。

        行内区间框显示的是**完整时间戳**（``2026-12-01 00:00:00``），
        由面板的「开始日期 + 开始时间」拼出来。
        """

        def _sync(target: _FakePanel) -> None:
            start_date = target.input("开始日期").raw_value
            start_time = target.input("开始时间").raw_value
            end_date = target.input("结束日期").raw_value
            end_time = target.input("结束时间").raw_value
            if start_date and start_time:
                self.line_start.value = f"{start_date} {start_time}"
            if end_date and end_time:
                self.line_end.value = f"{end_date} {end_time}"

        panel._on_confirm = _sync

    # -- page API ---------------------------------------------------
    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    def locator(self, selector: str) -> _FakeLocator:
        if "jx-picker-panel" in selector:
            if ":visible" in selector:
                return _FakeLocator([p for p in self.panels if p.visible])
            return _FakeLocator(list(self.panels))
        if selector.startswith('input[placeholder="'):
            # 全页定位：妙手行内输入框的 placeholder 与面板内**同名**，
            # 且行内 DOM 顺序在前 ⇒ 旧实现会命中行内那个。
            placeholder = _placeholder_from_selector(selector)
            return _FakeLocator(
                [i for i in self.inline_inputs if i.placeholder == placeholder]
            )
        if "jx-range-input" in selector:
            return _FakeLocator(list(self.inline_inputs))
        return _FakeLocator([])

    def get_by_role(self, role: str, name: str | None = None) -> _FakeLocator:
        if role == "combobox":
            if name == "开始时间":
                return _FakeLocator([self.line_start])
            if name == "结束时间":
                return _FakeLocator([self.line_end])
            return _FakeLocator([])
        return _FakeLocator([])


class _FakeCombobox(_FakeInput):
    """行内区间框：既是「打开面板」的触发器，也是区间值的载体。"""

    def __init__(self, placeholder: str, page: _FakePage) -> None:
        super().__init__(placeholder)
        self._page = page

    async def click(self, timeout: int | None = None, force: bool = False) -> None:
        self._page.trigger_clicks += 1
        for panel in self._page.panels:
            panel.visible = True


def _picker() -> MiaoshouDatePicker:
    ctx = ExecutionContext(platform="miaoshou", account={})
    return MiaoshouDatePicker(ctx, OrdersSelectors())


def _build_page(
    *, panel_visible: bool = True, initial_times: tuple[str, str] = ("00:00:00", "23:59:59")
) -> _FakePage:
    page = _FakePage(
        panels=[_FakePanel(visible=panel_visible, initial_times=initial_times)]
    )
    page.line_start = _FakeCombobox("开始日期", page)
    page.line_end = _FakeCombobox("结束日期", page)
    page.inline_inputs = [page.line_start, page.line_end]
    page._bind_confirm(page.panels[0])
    return page


async def test_panel_fields_are_written_without_pressing_enter() -> None:
    """回归点 1：面板字段写完**不能**按回车（回车 = 确认并收起面板）。"""
    page = _build_page()
    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    panel = page.panels[0]
    for placeholder in PANEL_PLACEHOLDERS:
        assert (
            panel.input(placeholder).pressed == []
        ), f"{placeholder} 被按了回车 —— 妙手面板里回车会收起面板"
    assert panel.confirm_clicks == 1


async def test_panel_fields_are_written_inside_panel_not_inline_inputs() -> None:
    """回归点 2：面板字段必须写在**面板内部**，不能命中行内同名输入框。

    ⚠ 2026-12-28：正常路径**只写日期** —— 时间框一个都不碰
    （碰时间框会弹出时/分/秒子面板，纯属自己增加压力）。
    """
    page = _build_page()
    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    panel = page.panels[0]
    assert panel.input("开始日期").filled == ["2026-12-01"]
    assert panel.input("结束日期").filled == ["2026-12-05"]
    # 正常路径**不写时间框**
    assert panel.input("开始时间").filled == []
    assert panel.input("结束时间").filled == []

    # 行内输入框一个都不该被写（写了就说明定位跑到了行内）
    assert page.line_start.filled == []
    assert page.line_end.filled == []


async def test_clean_page_never_touches_time_fields() -> None:
    """2026-12-28 核心回归：页面时间恰巧是全天时 ⇒ **全程不碰时间框**。

    只写两个日期、只提交一次「确定」，行内区间直接就是全天。
    """
    page = _build_page(initial_times=("00:00:00", "23:59:59"))
    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    panel = page.panels[0]
    assert panel.input("开始时间").filled == []
    assert panel.input("结束时间").filled == []
    assert panel.confirm_clicks == 1
    assert page.line_start.value == "2026-12-01 00:00:00"
    assert page.line_end.value == "2026-12-05 23:59:59"


async def test_dirty_time_page_triggers_time_fallback() -> None:
    """妙手沿用上一次的时间（实测 ``08:15:00``）⇒ 触发第二段兜底。

    兜底只写**纯时间**，并重新提交；最终行内区间必须是全天。
    """
    page = _build_page(initial_times=("08:15:00", "19:45:00"))
    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    panel = page.panels[0]
    # 第一段只写日期；第二段才补写时间
    assert panel.input("开始时间").filled == ["00:00:00"]
    assert panel.input("结束时间").filled == ["23:59:59"]
    assert panel.confirm_clicks == 2
    assert page.line_start.value == "2026-12-01 00:00:00"
    assert page.line_end.value == "2026-12-05 23:59:59"


async def test_dirty_time_fallback_failure_is_explicit() -> None:
    """兜底也失败 ⇒ **明确报错**（绝不静默带着脏时间去导出）。"""
    page = _build_page(initial_times=("08:15:00", "19:45:00"))
    panel = page.panels[0]
    # 妙手拒绝纯时间值 ⇒ 回读变成别的时间 ⇒ 兜底必然失败
    panel.input("开始时间")._transform = lambda _v: "20:06:12"
    panel.input("结束时间")._transform = lambda _v: "20:06:12"

    with pytest.raises(RuntimeError, match="面板模型仍是旧值"):
        await _picker().apply_custom_range(page, RANGE)


async def test_date_mismatch_after_confirm_is_explicit() -> None:
    """面板提交后行内日期对不上 ⇒ 明确报错（不静默通过）。"""
    page = _build_page()
    panel = page.panels[0]
    # 行内回读始终拿不到目标日期（面板提交后不同步行内区间）
    panel._on_confirm = None

    with pytest.raises(RuntimeError, match="未正确应用"):
        await _picker().apply_custom_range(page, RANGE)


async def test_open_panel_is_idempotent_when_a_later_panel_is_visible() -> None:
    """回归点 3：多个 picker panel 时，任一可见即视为已打开 ⇒ 不再点触发器。"""
    page = _build_page(panel_visible=True)
    extra_hidden = _FakePanel(visible=False)
    page.panels.insert(0, extra_hidden)

    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    # 面板本来就开着 ⇒ 触发器一次都不该点（再点一次会把面板关掉）
    assert page.trigger_clicks == 0


async def test_reopens_panel_and_rewrites_when_panel_collapses_midway() -> None:
    """面板在写入过程中被收起 ⇒ 自动重开并整体重写一次。"""
    page = _build_page()
    panel = page.panels[0]
    collapsed = {"done": False}

    def _collapse() -> None:
        # 第一次写入时面板被收起（模拟动画 / 焦点丢失）
        if not collapsed["done"]:
            collapsed["done"] = True
            panel.visible = False

    panel.input("开始日期")._on_fill = _collapse

    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    assert panel.confirm_clicks == 1
    # 面板初始就是开着的 ⇒ 初次不用点；中途收起后重开**一次**
    assert page.trigger_clicks == 1


async def test_failure_never_confirms_stale_panel_model() -> None:
    """两轮都失败 ⇒ 明确报错，且**绝不**点「确定」提交旧模型。"""
    page = _build_page()
    # 面板结构在，但里面没有可写的输入框 ⇒ 权威路径必然失败
    page.panels[0].inputs = []

    with pytest.raises(RuntimeError, match="面板模型仍是旧值"):
        await _picker().apply_custom_range(page, RANGE)

    assert page.panels[0].confirm_clicks == 0


async def test_date_field_comparison_tolerates_slash_format() -> None:
    """面板日期框用 ``2026/12/01`` 格式时也应判为匹配。"""
    page = _build_page()
    panel = page.panels[0]
    panel.input("开始日期")._transform = lambda _v: "2026/12/01"
    panel.input("结束日期")._transform = lambda _v: "2026/12/05"

    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True


async def test_panel_time_field_is_written_as_pure_time() -> None:
    """2026-12-21 实测：面板时间框只吃 ``HH:mm:ss``。

    写完整时间戳（``2026-12-01 00:00:00``）会被妙手解析失败 ⇒ 回读变成
    **打开面板那一刻的当前时间**（实测 ``20:06:12``）⇒ 区间整体偏移。

    ⚠ 2026-12-28：时间框只在**第二段兜底**里才被写，且必须是纯时间。
    """
    page = _build_page(initial_times=("08:15:00", "19:45:00"))
    panel = page.panels[0]
    # 模拟妙手：收到非纯时间值 ⇒ 回落到当前时间
    panel.input("开始时间")._transform = lambda v: "20:06:12" if " " in v else v
    panel.input("结束时间")._transform = lambda v: "20:06:12" if " " in v else v

    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    assert panel.input("开始时间").filled == ["00:00:00"]
    assert panel.input("结束时间").filled == ["23:59:59"]


async def test_full_timestamp_in_time_field_is_rejected() -> None:
    """反向锁：时间框若拿到完整时间戳，回读必然不匹配 ⇒ 明确失败（不静默通过）。"""
    page = _build_page(initial_times=("08:15:00", "19:45:00"))
    panel = page.panels[0]
    panel.input("开始时间")._transform = lambda _v: "20:06:12"
    panel.input("结束时间")._transform = lambda _v: "20:06:12"

    with pytest.raises(RuntimeError, match="面板模型仍是旧值"):
        await _picker().apply_custom_range(page, RANGE)

    assert panel.confirm_clicks == 1  # 只有第一段（提交日期）点过确定


async def test_custom_time_is_normalised_to_full_day() -> None:
    """2026-12-21 决策：业务只关心日期，调用方传的时间**不生效**。

    ⚠ 2026-12-28：正常路径连时间框都不写 ⇒ 页面时间恰巧全天时区间就是
    全天；页面时间是脏的 ⇒ 兜底补写成全天。
    """
    page = _build_page()
    result = await _picker().apply_custom_range(
        page,
        MiaoshouCustomDateRange(
            start_date="2026-12-01",
            end_date="2026-12-05",
            start_time="08:15:00",
            end_time="19:45:00",
        ),
    )

    assert result.success is True
    panel = page.panels[0]
    assert panel.input("开始时间").filled == []
    assert panel.input("结束时间").filled == []
    assert page.line_start.value == "2026-12-01 00:00:00"
    assert page.line_end.value == "2026-12-05 23:59:59"


async def test_legacy_page_without_panel_structure_falls_back_to_inline() -> None:
    """老页面（无面板结构）⇒ 走行内兜底，不抛错。"""
    page = _build_page(panel_visible=False)
    page.panels = []

    result = await _picker().apply_custom_range(page, RANGE)

    assert result.success is True
    assert page.line_start.filled == ["2026-12-01 00:00:00"]
    assert page.line_end.filled == ["2026-12-05 23:59:59"]
