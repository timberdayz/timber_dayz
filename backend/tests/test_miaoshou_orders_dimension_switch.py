"""订单采集组件的「平台 + 订单&产品维度」切换行为测试（2026-11-30）。

背景
----
妙手利润明细页（``/stat/profit_statistics/detail``）有两个**互相独立**的
radio 组：

* **平台组**（``label.jx-radio``）：``shopee`` / ``tiktok`` / ``lazada``，
  选中态是 ``is-checked``；
* **维度组**（``label.jx-radio-button``，在
  ``div.jx-radio-group.dimension-radio-group`` 内）：``order``（订单）/
  ``orderAndItem``（订单&产品）/ ``shop``（店铺）/ ``package``（包裹），
  选中态是 ``is-active``。

真实页面取证（2026-11-30，CDP 实连浏览器）得到的**三条硬事实**：

1. 「订单」维度导出的文件**没有 SKU 列** ⇒ 采不到 ``sku_id`` /
   ``platform_sku`` / ``product_sku`` ⇒ 订单采集必须显式切到「订单&产品」。
2. **切换平台会把维度重置** ⇒ 顺序必须是「先切平台 → 再切维度」，
   且每次换平台都要重切。
3. 平台 radio 与结算状态 radio **都**用 ``label.jx-radio`` + ``is-checked``
   ⇒ ``label.jx-radio.is-checked`` 命中 **2 个**元素，不能直接 ``.first``。

本文件把这三条事实固化成行为级测试。

⚠ **为什么全部写成同步用例**
----------------------------
CI 的根契约清单**只收同步用例**：``backend/tests/conftest.py`` 用
``@pytest.fixture(scope="session")`` 覆盖了 event_loop，在 CI 钉的
pytest==7.4.3 / pytest-asyncio==0.21.1 下这个覆盖**会生效** ⇒ 混跑时
async 用例会拿到**已关闭**的 session 事件循环，报
``RuntimeError: Event loop is closed``（2026-11-14 / 2026-11-20 实测两次）。

⇒ 这里用 ``asyncio.run(...)`` 驱动协程，**不走 pytest-asyncio**
⇒ 本文件可以进 CI 根契约清单，成为**真正会执行**的守护
（约定不挂 CI 等于没写）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from modules.components.base import ExecutionContext
from modules.platforms.miaoshou.components.orders_config import (
    DIMENSION_ORDER,
    DIMENSION_ORDER_AND_ITEM,
    OrdersSelectors,
)
from modules.platforms.miaoshou.components.orders_export_base import (
    MiaoshouOrdersExportBase,
)

from miaoshou_page_fakes import FakeLocator, FakePage

PLATFORM_VALUES = ("shopee", "tiktok", "lazada")
DIMENSION_VALUES = (
    (DIMENSION_ORDER, "订单"),
    (DIMENSION_ORDER_AND_ITEM, "订单&产品"),
    ("shop", "店铺"),
    ("package", "包裹"),
)


def _ctx() -> ExecutionContext:
    return ExecutionContext(
        platform="miaoshou",
        account={"label": "acc", "store_name": "shop"},
        logger=None,
        config={},
    )


def _component() -> MiaoshouOrdersExportBase:
    return MiaoshouOrdersExportBase(_ctx())


def _radio_input(value: str) -> FakeLocator:
    """radio 组里那个隐藏的 ``input[type=radio]``。"""
    return FakeLocator(
        selector="input",
        attributes={"type": "radio", "value": value},
        visible=False,
    )


class _ProfitPageModel:
    """可变的页面状态模型：点击会真的改变选中态。

    真实页面的两个关键行为在这里被复现：

    * 点平台 radio ⇒ 该平台变 ``is-checked``，**且维度被重置**；
    * 点维度 radio ⇒ 该维度变 ``is-active``。
    """

    def __init__(
        self, *, platform: str = "shopee", dimension: str = DIMENSION_ORDER
    ) -> None:
        self.platform = platform
        self.dimension = dimension
        self._platform_nodes: dict[str, FakeLocator] = {}
        self._dimension_nodes: dict[str, FakeLocator] = {}

    # ── 状态变更 ────────────────────────────────────────────
    def _select_platform(self, value: str) -> None:
        self.platform = value
        # 真实页面：切平台 ⇒ 维度被重置成该平台默认维度
        self.dimension = DIMENSION_ORDER
        for key, node in self._platform_nodes.items():
            css = "jx-radio jx-radio--default pro-radio pro-radio--hidden-input"
            if key == value:
                css = "jx-radio is-checked jx-radio--default pro-radio pro-radio--hidden-input"
            node.set_attribute("class", css)
        self._sync_dimension_nodes()

    def _select_dimension(self, value: str) -> None:
        self.dimension = value
        self._sync_dimension_nodes()

    def _sync_dimension_nodes(self) -> None:
        for key, node in self._dimension_nodes.items():
            css = "jx-radio-button jx-radio-button--small pro-radio-button"
            if key == self.dimension:
                css = (
                    "jx-radio-button is-active jx-radio-button--small pro-radio-button"
                )
            node.set_attribute("class", css)

    # ── DOM 构建 ────────────────────────────────────────────
    def build(self) -> FakePage:
        root = FakeLocator(selector="div", attributes={"class": "page"})

        # ── 平台组 ────────────────────────────────────────────
        platform_group = FakeLocator(
            selector="div", attributes={"class": "jx-radio-group"}
        )
        for value in PLATFORM_VALUES:
            css = "jx-radio jx-radio--default pro-radio pro-radio--hidden-input"
            if value == self.platform:
                css = "jx-radio is-checked jx-radio--default pro-radio pro-radio--hidden-input"
            label = FakeLocator(
                selector="label",
                attributes={"class": css},
                text=value.capitalize(),
                on_click=lambda v=value: self._select_platform(v),
            )
            label.add_child(_radio_input(value))
            label.add_child(
                FakeLocator(
                    selector="div",
                    attributes={"class": "platform-item jx-tooltip__trigger"},
                    text=value.capitalize(),
                    on_click=lambda v=value: self._select_platform(v),
                )
            )
            self._platform_nodes[value] = label
            platform_group.add_child(label)
        root.add_child(platform_group)

        # ── 结算状态组（干扰项：同样 label.jx-radio + is-checked）──
        settle_group = FakeLocator(
            selector="div", attributes={"class": "jx-radio-group"}
        )
        for value in ("", "1", "2"):
            css = "jx-radio jx-radio--small pro-radio pro-radio--hidden-input"
            if value == "":
                css = "jx-radio is-checked jx-radio--small pro-radio pro-radio--hidden-input"
            node = FakeLocator(selector="label", attributes={"class": css})
            node.add_child(_radio_input(value))
            settle_group.add_child(node)
        root.add_child(settle_group)

        # ── 维度组 ────────────────────────────────────────────
        dimension_group = FakeLocator(
            selector="div",
            attributes={"class": "jx-radio-group dimension-radio-group"},
        )
        for value, text in DIMENSION_VALUES:
            css = "jx-radio-button jx-radio-button--small pro-radio-button"
            if value == self.dimension:
                css = (
                    "jx-radio-button is-active jx-radio-button--small pro-radio-button"
                )
            label = FakeLocator(
                selector="label",
                attributes={"class": css},
                text=text,
                on_click=lambda v=value: self._select_dimension(v),
            )
            label.add_child(_radio_input(value))
            self._dimension_nodes[value] = label
            dimension_group.add_child(label)
        root.add_child(dimension_group)

        return FakePage(
            root=root,
            url="https://erp.91miaoshou.com/stat/profit_statistics/detail?platform=shopee",
        )


def _build_dead_platform_page() -> FakePage:
    """平台 radio 点了也不改选中态的页面。"""
    root = FakeLocator(selector="div", attributes={"class": "page"})
    group = FakeLocator(selector="div", attributes={"class": "jx-radio-group"})
    for value in PLATFORM_VALUES:
        label = FakeLocator(
            selector="label",
            attributes={"class": "jx-radio jx-radio--default pro-radio"},
            text=value,
        )
        label.add_child(_radio_input(value))
        label.add_child(
            FakeLocator(
                selector="div",
                attributes={"class": "platform-item jx-tooltip__trigger"},
                text=value,
            )
        )
        group.add_child(label)
    root.add_child(group)
    return FakePage(root=root)


def _build_dead_dimension_page() -> FakePage:
    """维度 radio 点了也不改选中态的页面。"""
    root = FakeLocator(selector="div", attributes={"class": "page"})
    group = FakeLocator(
        selector="div", attributes={"class": "jx-radio-group dimension-radio-group"}
    )
    for value, text in DIMENSION_VALUES:
        css = "jx-radio-button jx-radio-button--small pro-radio-button"
        if value == DIMENSION_ORDER:
            css = "jx-radio-button is-active jx-radio-button--small pro-radio-button"
        label = FakeLocator(selector="label", attributes={"class": css}, text=text)
        label.add_child(_radio_input(value))
        group.add_child(label)
    root.add_child(group)
    return FakePage(root=root)


# ── 配置契约 ──────────────────────────────────────────────────


def test_orders_config_declares_dimension_radio_group_selector():
    selectors = OrdersSelectors()

    assert (
        selectors.dimension_radio_group_class == "jx-radio-group.dimension-radio-group"
    )
    # ⚠ 不能是空格分隔（那是后代组合符，匹配不到任何东西）
    assert " " not in selectors.dimension_radio_group_class


def test_orders_config_declares_platform_checked_class_and_item_class():
    selectors = OrdersSelectors()

    assert selectors.platform_checked_class == "is-checked"
    assert selectors.platform_item_class == "platform-item"


# ── 平台切换 ──────────────────────────────────────────────────


def test_ensure_orders_subtype_selected_reads_back_selected_platform():
    component = _component()
    model = _ProfitPageModel(platform="shopee")
    page = model.build()

    assert asyncio.run(component._active_platform_value(page)) == "shopee"


def test_ensure_orders_subtype_selected_ignores_settlement_radio_group():
    """结算状态组也有 ``label.jx-radio.is-checked`` ⇒ 不能被误认成平台。

    真实页面上 ``label.jx-radio.is-checked`` 命中 **2 个**元素
    （平台组 + 结算状态组），取 ``.first`` 会拿到错的那个。
    """
    component = _component()
    model = _ProfitPageModel(platform="tiktok")
    page = model.build()

    # 这个选择器在真实页面上命中 2 个 —— 组件不能依赖它。
    assert asyncio.run(page.locator("label.jx-radio.is-checked").count()) == 2

    assert asyncio.run(component._active_platform_value(page)) == "tiktok"


def test_ensure_orders_subtype_selected_clicks_target_platform():
    component = _component()
    model = _ProfitPageModel(platform="shopee")
    page = model.build()

    asyncio.run(component._ensure_orders_subtype_selected(page, "tiktok"))

    assert model.platform == "tiktok"
    assert asyncio.run(component._active_platform_value(page)) == "tiktok"


def test_ensure_orders_subtype_selected_does_not_click_when_already_selected():
    component = _component()
    model = _ProfitPageModel(platform="tiktok")
    page = model.build()

    asyncio.run(component._ensure_orders_subtype_selected(page, "tiktok"))

    assert model.platform == "tiktok"
    # 未点击 ⇒ 维度没有被重置
    assert model.dimension == DIMENSION_ORDER


def test_ensure_orders_subtype_selected_raises_when_platform_never_settles():
    """平台点击后状态没落定 ⇒ 必须**报错**，不能静默继续。

    否则后续的维度切换会作用在上一个平台的页面上 ⇒ 采到别的平台的数据。
    """
    component = _component()
    page = _build_dead_platform_page()

    try:
        asyncio.run(component._ensure_orders_subtype_selected(page, "tiktok"))
    except RuntimeError as exc:
        assert "platform=tiktok" in str(exc)
    else:
        raise AssertionError("expected RuntimeError when the platform never settles")


# ── 维度切换 ──────────────────────────────────────────────────


def test_ensure_order_and_item_dimension_reads_back_active_dimension():
    component = _component()
    model = _ProfitPageModel(dimension=DIMENSION_ORDER)
    page = model.build()

    assert asyncio.run(component._active_dimension_value(page)) == DIMENSION_ORDER


def test_ensure_order_and_item_dimension_clicks_when_not_already_selected():
    component = _component()
    model = _ProfitPageModel(dimension=DIMENSION_ORDER)
    page = model.build()

    asyncio.run(component._ensure_order_and_item_dimension(page))

    assert model.dimension == DIMENSION_ORDER_AND_ITEM
    assert (
        asyncio.run(component._active_dimension_value(page)) == DIMENSION_ORDER_AND_ITEM
    )


def test_ensure_order_and_item_dimension_skips_click_when_already_selected():
    component = _component()
    model = _ProfitPageModel(dimension=DIMENSION_ORDER_AND_ITEM)
    page = model.build()

    asyncio.run(component._ensure_order_and_item_dimension(page))

    assert model.dimension == DIMENSION_ORDER_AND_ITEM


def test_ensure_order_and_item_dimension_raises_when_dimension_never_settles():
    component = _component()
    page = _build_dead_dimension_page()

    try:
        asyncio.run(component._ensure_order_and_item_dimension(page))
    except RuntimeError as exc:
        assert "dimension=orderAndItem" in str(exc)
    else:
        raise AssertionError("expected RuntimeError when the dimension never settles")


# ── 顺序与联动 ────────────────────────────────────────────────


def test_run_flow_switches_platform_before_dimension():
    """顺序契约：必须「先切平台 → 再切维度」。

    真实页面：切平台会把维度重置 ⇒ 反过来做，维度会在平台切换后被冲掉。
    """
    text = Path(
        "modules/platforms/miaoshou/components/orders_export_base.py"
    ).read_text(encoding="utf-8")
    platform_index = text.index(
        "await self._ensure_orders_subtype_selected(page, subtype)"
    )
    dimension_index = text.index("await self._ensure_order_and_item_dimension(page)")
    assert platform_index < dimension_index


def test_dimension_switch_repairs_state_after_platform_switch():
    """真实场景复现：切平台后维度被重置 ⇒ 维度步骤负责修回「订单&产品」。

    2026-11-30 实测：切到 shopee 后维度落回 ``order``；
    若没有维度步骤，导出的文件就没有 SKU 列。
    """
    component = _component()
    model = _ProfitPageModel(platform="shopee", dimension=DIMENSION_ORDER)
    page = model.build()

    asyncio.run(component._ensure_orders_subtype_selected(page, "tiktok"))
    assert model.platform == "tiktok"
    assert model.dimension == DIMENSION_ORDER  # 切平台后确实被重置

    asyncio.run(component._ensure_order_and_item_dimension(page))
    assert model.dimension == DIMENSION_ORDER_AND_ITEM  # 被维度步骤修回


def test_full_sequence_ends_on_order_and_item_for_both_platforms():
    """两个平台都要落到「订单&产品」—— 这正是采集需要 SKU 列的前提。"""
    component = _component()
    model = _ProfitPageModel(platform="shopee", dimension=DIMENSION_ORDER)
    page = model.build()

    for platform in ("tiktok", "shopee"):
        asyncio.run(component._ensure_orders_subtype_selected(page, platform))
        asyncio.run(component._ensure_order_and_item_dimension(page))

        assert asyncio.run(component._active_platform_value(page)) == platform
        assert (
            asyncio.run(component._active_dimension_value(page))
            == DIMENSION_ORDER_AND_ITEM
        )
