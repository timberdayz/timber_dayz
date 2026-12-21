"""妙手采集组件的**网络抖动韧性**行为测试（2026-12-14）。

为什么要有这个文件
------------------
2026-12-14 在真实妙手页面上实测出三处「网络一抖就出问题」的缺口：

1. **导航就绪是一次性硬超时**：旧实现「等标题 15s」。实测数据接口
   +4s、每 7 个失败 1 个的劣化下，标题需要 **11.1s** 才出现 ⇒ 余量只有
   26%；再慢一点整条采集链路就挂。妙手这类 SPA 在接口失败后**不会自己
   重试** ⇒ 必须有「重新加载再试」的重试预算。
2. **搜索失败会静默导出旧数据**（最严重）：把搜索接口拦掉之后，页面弹
   ``.jx-message`` "Network Error"，但**订单明细表保留旧数据**（行数、
   内容都不变）⇒ 旧的「行数连续两次一致」判据会**立刻放行** ⇒ 导出的是
   上一次的旧数据，全程无报错。
3. **自定义区间回读预算写死 2s**：慢网下控件值回落定 ⇒ 误报「未正确应用」。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from modules.components.base import ExecutionContext
from modules.components.navigation.base import TargetPage
from modules.platforms.miaoshou.components.date_picker import (
    MiaoshouCustomDateRange,
    MiaoshouDatePicker,
)
from modules.platforms.miaoshou.components.navigation import MiaoshouNavigation
from modules.platforms.miaoshou.components.orders_config import OrdersSelectors
from modules.platforms.miaoshou.components.orders_export_base import (
    MiaoshouOrdersExportBase,
)


def _ctx() -> ExecutionContext:
    return ExecutionContext(
        platform="miaoshou",
        account={"label": "acc", "store_name": "shop"},
        logger=None,
        config={},
    )


# ---------------------------------------------------------------------------
# 导航：就绪信号失败时必须重载重试，而不是一次硬等
# ---------------------------------------------------------------------------


class _TitleLocator:
    """标题定位器：前 ``fail_times`` 次 ``wait_for`` 超时。"""

    def __init__(self, *, fail_times: int) -> None:
        self._fail_times = fail_times
        self.calls = 0
        self.first = self

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        self.calls += 1
        if self.calls <= self._fail_times:
            raise TimeoutError("title not visible")


class _NavPage:
    def __init__(self, *, fail_times: int) -> None:
        self.goto_calls: list[str] = []
        self.url = "about:blank"
        self.title = _TitleLocator(fail_times=fail_times)

    async def goto(
        self, url: str, wait_until: str = "domcontentloaded", timeout: int = 0
    ) -> None:
        self.goto_calls.append(url)
        self.url = url

    def get_by_text(
        self, text: str, exact: bool = False
    ) -> _TitleLocator:  # noqa: ARG002
        return self.title


def _fast_selectors(**overrides) -> OrdersSelectors:
    """退避基数设为 0 ⇒ 测试不用真等 2 秒。"""
    base = {
        "nav_ready_attempts": 2,
        "nav_ready_backoff_base_s": 0.0,
        "nav_ready_timeout_ms": 1000,
    }
    base.update(overrides)
    return replace(OrdersSelectors(), **base)


@pytest.mark.asyncio
async def test_navigation_reloads_and_retries_when_ready_signal_times_out() -> None:
    """第一次就绪信号超时 ⇒ 重新加载页面再试 ⇒ 成功。"""
    component = MiaoshouNavigation(_ctx(), selectors=_fast_selectors())
    page = _NavPage(fail_times=1)

    result = await component.run(page, TargetPage.ORDERS)

    assert result.success is True
    # 关键：真的**重新加载**过一次（不是原地干等）
    assert len(page.goto_calls) == 2
    assert all("platform=shopee" in url for url in page.goto_calls)


@pytest.mark.asyncio
async def test_navigation_reports_diagnosable_failure_after_retry_budget_exhausted() -> (
    None
):
    """重试预算用完 ⇒ 返回**可诊断**失败（带每次尝试明细），不是裸异常。"""
    component = MiaoshouNavigation(_ctx(), selectors=_fast_selectors())
    page = _NavPage(fail_times=99)

    result = await component.run(page, TargetPage.ORDERS)

    assert result.success is False
    assert "页面就绪失败" in result.message
    assert "明细" in result.message
    assert len(page.goto_calls) == 2  # 预算 = 2 次尝试


@pytest.mark.asyncio
async def test_navigation_does_not_use_a_hardcoded_15s_ready_timeout() -> None:
    """旧实现写死 15000ms ⇒ 契约上不能再出现。"""
    from pathlib import Path

    source = Path("modules/platforms/miaoshou/components/navigation.py").read_text(
        encoding="utf-8"
    )

    assert "timeout=15000" not in source
    assert "nav_ready_timeout_ms" in source


# ---------------------------------------------------------------------------
# 搜索：接口失败（页面弹 .jx-message）必须被识别，不能静默导出旧数据
# ---------------------------------------------------------------------------


class _ToastLocator:
    def __init__(self, *, visible: bool, text: str, count: int = 1) -> None:
        self._visible = visible
        self._text = text
        self._count = count
        self.first = self

    async def count(self) -> int:
        return self._count

    async def is_visible(self) -> bool:
        return self._visible

    async def text_content(self) -> str:
        return self._text

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        if not self._visible or self._count == 0:
            raise TimeoutError("locator not available")

    def nth(self, index: int) -> "_ToastLocator":
        return self


class _SearchPage:
    def __init__(self, *, rows: int = 20, toast: str | None = None) -> None:
        self.rows = rows
        self.toast = toast
        self.timeouts: list[int] = []

    def get_by_text(self, text: str, exact: bool = False) -> _ToastLocator:
        return _ToastLocator(visible=True, text=text)

    def locator(self, selector: str) -> _ToastLocator:
        if selector == ".pro-virtual-table__row":
            return _ToastLocator(visible=True, text="", count=self.rows)
        if selector == ".pro-virtual-table__empty-text":
            return _ToastLocator(visible=False, text="", count=0)
        if selector == ".jx-message":
            return _ToastLocator(
                visible=self.toast is not None,
                text=self.toast or "",
                count=1 if self.toast is not None else 0,
            )
        return _ToastLocator(visible=False, text="", count=0)

    async def wait_for_timeout(self, ms: int) -> None:
        self.timeouts.append(ms)


@pytest.mark.asyncio
async def test_search_ready_fails_when_page_shows_interface_error_toast() -> None:
    """搜索接口失败时妙手弹 .jx-message，表格却保留旧数据 ⇒ 必须报错。"""
    component = MiaoshouOrdersExportBase(_ctx())
    page = _SearchPage(rows=20, toast="Network Error")

    with pytest.raises(RuntimeError, match="搜索失败"):
        await component._wait_search_results_ready(page)


@pytest.mark.asyncio
async def test_search_ready_ignores_non_error_toast() -> None:
    """普通提示（不是错误文案）不能被误判成接口失败。"""
    component = MiaoshouOrdersExportBase(_ctx())
    page = _SearchPage(rows=20, toast="已切换到订单&产品")

    await component._wait_search_results_ready(page)


@pytest.mark.asyncio
async def test_search_ready_passes_when_no_error_toast_is_present() -> None:
    """没有错误提示 ⇒ 正常按「行数稳定」判定就绪。"""
    component = MiaoshouOrdersExportBase(_ctx())
    page = _SearchPage(rows=20, toast=None)

    await component._wait_search_results_ready(page)

    # ⚠ 契约：必须连续读到 3 次同样的行数才算落定（防止慢网下过早放行）
    assert len(page.timeouts) >= OrdersSelectors().search_ready_stable_reads - 1


def test_search_ready_requires_multiple_stable_reads() -> None:
    """契约：稳定判定次数 ≥ 3（2026-12-14 实测慢网下表格是分批渲染的）。"""
    assert OrdersSelectors().search_ready_stable_reads >= 3


def test_nav_ready_budget_is_wider_than_the_old_15s_hard_timeout() -> None:
    """实测劣化下标题要 11.1s ⇒ 预算必须明显宽于旧值 15s。"""
    assert OrdersSelectors().nav_ready_timeout_ms >= 30000
    assert OrdersSelectors().nav_ready_attempts >= 2


# ---------------------------------------------------------------------------
# 自定义区间：回读预算可配（不再写死 2s）
# ---------------------------------------------------------------------------


class _ValueLocator:
    def __init__(self, value: str) -> None:
        self._value = value
        self.first = self

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        return None

    async def input_value(self) -> str:
        return self._value

    async def text_content(self) -> str:
        return self._value


class _RangePage:
    """前 ``slow_rounds`` 次回读返回旧值，模拟慢网下控件值回落定。"""

    def __init__(self, *, slow_rounds: int) -> None:
        self._slow_rounds = slow_rounds
        self.reads = 0

    def get_by_role(self, role: str, name: str) -> _ValueLocator:
        self.reads += 1
        if self.reads <= self._slow_rounds:
            return _ValueLocator("")
        return _ValueLocator(
            "2026-12-01 00:00:00" if name == "开始时间" else "2026-12-05 23:59:59"
        )

    async def wait_for_timeout(self, ms: int) -> None:
        return None


@pytest.mark.asyncio
async def test_custom_range_wait_tolerates_slow_settling() -> None:
    """慢网下控件值晚几轮才落定 ⇒ 旧实现（写死 10×200ms）会误报失败。"""
    component = MiaoshouDatePicker(_ctx(), selectors=OrdersSelectors())
    page = _RangePage(slow_rounds=6)

    await component._wait_custom_range_applied(
        page,
        MiaoshouCustomDateRange(start_date="2026-12-01", end_date="2026-12-05"),
    )

    assert page.reads >= 7


def test_date_applied_budget_is_configurable_and_wider_than_2s() -> None:
    """旧实现写死 10×200ms≈2s ⇒ 预算必须可配且明显更宽。"""
    sel = OrdersSelectors()
    assert sel.date_applied_timeout_ms >= 5000
    assert sel.date_applied_poll_interval_ms >= 100


# ---------------------------------------------------------------------------
# 日期区间：面板存在时权威路径失败必须**明确失败**（不退到行内兜底）
#
# 2026-12-14 劣化网络实测：行内显示 12-01~12-05，导出却是 12-01~今天，
# 1758 行 vs 正常 509 行 —— 根因是「面板字段写不进去 → 点确定提交旧模型 →
# 退到行内直写」，面板模型与行内脱节。
# ---------------------------------------------------------------------------

_FIELD_PREFIX = 'input[placeholder="'


def _placeholder_of(selector: str) -> str | None:
    """从 ``input[placeholder="X"]``（可带 ``:visible``）里取出 X。"""
    if not selector.startswith(_FIELD_PREFIX):
        return None
    tail = selector[len(_FIELD_PREFIX) :]
    if tail.endswith('"]:visible'):
        tail = tail[: -len('"]:visible')]
    elif tail.endswith('"]'):
        tail = tail[:-2]
    else:
        return None
    return tail


class _PanelFieldLocator:
    def __init__(self, page: "_PanelPage", placeholder: str) -> None:
        self._page = page
        self._placeholder = placeholder
        self.first = self

    async def count(self) -> int:
        self._page.lookups[self._placeholder] = (
            self._page.lookups.get(self._placeholder, 0) + 1
        )
        return 1 if self._page.mounted(self._placeholder) else 0

    async def is_visible(self) -> bool:
        return self._page.panel_visible() and self._page.mounted(self._placeholder)

    async def fill(self, value: str, timeout: int | None = None) -> None:
        if not self._page.mounted(self._placeholder):
            raise TimeoutError("panel input not mounted yet")
        self._page.values[self._placeholder] = value

    async def press(self, key: str) -> None:
        return None

    async def input_value(self) -> str:
        return self._page.values.get(self._placeholder, "")


class _ConfirmButton:
    def __init__(self, page: "_PanelPage") -> None:
        self._page = page
        self.first = self

    async def click(
        self, timeout: int | None = None, force: bool | None = None
    ) -> None:
        self._page.confirm_clicked += 1


class _PanelLocator:
    def __init__(self, page: "_PanelPage") -> None:
        self._page = page
        self.first = self

    def nth(self, index: int) -> "_PanelLocator":  # noqa: ARG002
        return self

    async def count(self) -> int:
        return 1 if self._page.panel_exists else 0

    async def is_visible(self) -> bool:
        return self._page.panel_visible()

    def get_by_role(self, role: str, name: str) -> _ConfirmButton:
        return _ConfirmButton(self._page)

    def locator(self, selector: str) -> "_PanelFieldLocator":
        """面板**内部**按 placeholder 取输入框。"""
        placeholder = _placeholder_of(selector)
        if placeholder is None:
            raise AssertionError(f"unexpected panel.locator({selector!r})")
        return _PanelFieldLocator(self._page, placeholder)


class _MissingLocator:
    first = None

    def __init__(self) -> None:
        self.first = self

    async def count(self) -> int:
        return 0

    async def is_visible(self) -> bool:
        return False

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        raise TimeoutError("not available")


class _PanelPage:
    def __init__(self, *, panel_exists: bool = True, mount_delay: int = 0) -> None:
        self.panel_exists = panel_exists
        self.mount_delay = mount_delay
        self.lookups: dict[str, int] = {}
        self.values: dict[str, str] = {}
        self.confirm_clicked = 0
        self.timeouts: list[int] = []

    def mounted(self, placeholder: str) -> bool:
        return self.lookups.get(placeholder, 0) >= self.mount_delay

    def panel_visible(self) -> bool:
        return self.panel_exists

    def locator(self, selector: str):
        placeholder = _placeholder_of(selector)
        if placeholder is not None:
            return _PanelFieldLocator(self, placeholder)
        if selector in (".jx-picker-panel", ".jx-picker-panel:visible"):
            return _PanelLocator(self)
        return _MissingLocator()

    async def wait_for_timeout(self, ms: int) -> None:
        self.timeouts.append(ms)


class _AsyncPanelPage(_PanelPage):
    """面板要等几次轮询之后才可见（模拟慢网下的异步展开）。"""

    def __init__(self, *, visible_after: int = 3) -> None:
        super().__init__(panel_exists=True)
        self._visible_after = visible_after
        self.checks = 0

    def panel_visible(self) -> bool:
        self.checks += 1
        return self.checks >= self._visible_after


@pytest.mark.asyncio
async def test_panel_open_is_awaited_because_it_expands_asynchronously() -> None:
    """面板异步展开 ⇒ 点击后必须等，不能点完立刻判「没打开」。"""
    component = MiaoshouDatePicker(_ctx(), selectors=OrdersSelectors())
    page = _AsyncPanelPage(visible_after=3)

    assert await component._wait_panel_open(page) is True
    assert page.checks >= 3


@pytest.mark.asyncio
async def test_panel_input_mounting_late_is_retried_not_abandoned() -> None:
    """面板输入框异步挂载 ⇒ 要等一等重查，而不是直接放弃。"""
    component = MiaoshouDatePicker(_ctx(), selectors=OrdersSelectors())
    page = _PanelPage(mount_delay=2)

    ok, reason = await component._fill_panel_field(page, "开始日期", "2026-12-01")

    assert ok is True
    assert reason == ""
    assert page.values["开始日期"] == "2026-12-01"


@pytest.mark.asyncio
async def test_authoritative_path_failure_raises_and_never_confirms_stale_panel() -> (
    None
):
    """面板存在但字段写不进去 ⇒ 明确失败，且**绝不**点「确定」提交旧值。"""
    component = MiaoshouDatePicker(_ctx(), selectors=OrdersSelectors())
    page = _PanelPage(mount_delay=999)  # 永远挂不上

    with pytest.raises(RuntimeError, match="日期面板"):
        await component.apply_custom_range(
            page,
            MiaoshouCustomDateRange(start_date="2026-12-01", end_date="2026-12-05"),
        )

    # 关键断言：没有点过「确定」—— 那是提交旧模型（结束日期=今天）的动作
    assert page.confirm_clicked == 0


@pytest.mark.asyncio
async def test_inline_fallback_allowed_when_page_has_no_date_panel_structure() -> None:
    """老页面没有日期面板结构 ⇒ 允许退到行内直写兜底。"""
    component = MiaoshouDatePicker(_ctx(), selectors=OrdersSelectors())
    page = _PanelPage(panel_exists=False)

    assert (
        await component._apply_range_via_panel(
            page,
            MiaoshouCustomDateRange(start_date="2026-12-01", end_date="2026-12-05"),
        )
        is False
    )
