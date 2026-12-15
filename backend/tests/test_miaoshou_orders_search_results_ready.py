"""妙手 orders 域「搜索结果就绪」信号的行为测试（2026-12-14 修复）。

背景
----
妙手改版后，利润明细页**没有**「订单信息」这段文案了（分组表头变成
「基础信息 / 利润数据 / 平台收入/支出 / 订单成本 / 操作」）⇒ 旧实现
``_wait_search_results_ready`` 等「订单信息」必然等满 15s 然后超时。

新的就绪信号（2026-12-14 真实页面取证）：

1. 表头出现「订单编号」列（页面上唯一且每次渲染都在）；
2. 表体行数**连续两次一致**（说明这次搜索已落定），**或**出现空态占位
   ``.pro-virtual-table__empty-text``（该区间确实没有订单）。
"""

from __future__ import annotations

import pytest

from modules.components.base import ExecutionContext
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


class _Locator:
    def __init__(self, *, count: int = 1, visible: bool = True) -> None:
        self._count = count
        self._visible = visible

    @property
    def first(self) -> "_Locator":
        return self

    async def count(self) -> int:
        return self._count

    async def is_visible(self) -> bool:
        return self._visible and self._count > 0

    async def wait_for(
        self, state: str = "visible", timeout: int | None = None
    ) -> None:
        if self._count == 0 or not self._visible:
            raise TimeoutError("locator not available")


class _Page:
    def __init__(
        self, *, rows: int = 0, empty: bool = False, header: bool = True
    ) -> None:
        self.rows = rows
        self.empty = empty
        self.header = header
        self.timeouts: list[int] = []

    def get_by_text(self, text: str, exact: bool = False) -> _Locator:
        if text == "数据汇总":
            return _Locator(count=1)
        if text == "订单编号":
            return _Locator(count=1 if self.header else 0)
        return _Locator(count=0)

    def locator(self, selector: str) -> _Locator:
        if selector == ".pro-virtual-table__row":
            return _Locator(count=self.rows)
        if selector == ".pro-virtual-table__empty-text":
            return _Locator(count=1 if self.empty else 0, visible=self.empty)
        return _Locator(count=0)

    async def wait_for_timeout(self, ms: int) -> None:
        self.timeouts.append(ms)


@pytest.mark.asyncio
async def test_wait_search_results_ready_returns_when_table_rows_are_stable() -> None:
    component = MiaoshouOrdersExportBase(_ctx())
    page = _Page(rows=20)

    await component._wait_search_results_ready(page)

    # 至少轮询两轮才能确认「行数稳定」
    assert len(page.timeouts) >= 1


@pytest.mark.asyncio
async def test_wait_search_results_ready_returns_when_table_shows_empty_state() -> None:
    """区间内没有订单时，表体会出现空态占位 ⇒ 同样算就绪。"""
    component = MiaoshouOrdersExportBase(_ctx())
    page = _Page(rows=0, empty=True)

    await component._wait_search_results_ready(page)


@pytest.mark.asyncio
async def test_wait_search_results_ready_raises_when_order_table_never_renders() -> (
    None
):
    """表头「订单编号」都不出现 ⇒ 订单明细表没渲染，必须快速失败。"""
    component = MiaoshouOrdersExportBase(_ctx())
    page = _Page(rows=0, header=False)

    with pytest.raises(RuntimeError):
        await component._wait_search_results_ready(page)


@pytest.mark.asyncio
async def test_wait_search_results_ready_raises_when_table_has_no_rows_and_no_empty_state() -> (
    None
):
    """既没有数据行也没有空态 ⇒ 搜索没落定，超时抛错（而不是静默继续）。"""
    component = MiaoshouOrdersExportBase(_ctx())
    page = _Page(rows=0, empty=False)

    with pytest.raises(RuntimeError):
        await component._wait_search_results_ready(page)


def test_orders_export_source_no_longer_waits_for_removed_order_info_text() -> None:
    """「订单信息」文案已被妙手移除，源码里不能再等它。"""
    from pathlib import Path

    source = Path(
        "modules/platforms/miaoshou/components/orders_export_base.py"
    ).read_text(encoding="utf-8")

    assert 'get_by_text("订单信息"' not in source
    assert "search_ready_header_texts" in source
