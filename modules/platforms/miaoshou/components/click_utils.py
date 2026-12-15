"""妙手采集组件的点击辅助。

2026-12-14 真实页面取证
------------------------
妙手利润明细页上，Playwright 的 actionability 检查（visible / enabled /
stable）经常**超过 1500ms**：

* 「搜索」按钮：``timeout=1500`` **必超时**，``timeout=5000`` 成功；
* 行内日期框 ``input.jx-range-input``：``click()`` 同样会因「元素不稳定」
  超时，但 ``fill()`` 只要求 visible + editable ⇒ 可用。

⇒ 统一成「**先正常点（放宽超时）→ 失败再 force 穿透**」的点击策略
（与 ``filters.py`` / ``warehouse_filters.py`` 既有做法一致）。
"""

from __future__ import annotations

from typing import Any

#: 妙手页面上的默认点击超时（毫秒）——1500ms 在真实页面上是随机失败源。
DEFAULT_CLICK_TIMEOUT_MS: int = 5000


async def click_with_force_fallback(
    locator: Any, *, timeout: int = DEFAULT_CLICK_TIMEOUT_MS
) -> None:
    """点击元素：先正常点（带 actionability 检查），失败后 ``force=True`` 兜底。

    ``force=True`` 会跳过 actionability 检查直接派发点击 —— 用来对付
    「元素其实可点，但 Playwright 判定它不稳定」的页面。

    ⚠ 调用方要确保定位足够准确（role + 可访问名 / 结构选择器），
    否则 force 会点到遮挡层上。
    """
    try:
        await locator.click(timeout=timeout)
        return
    except Exception:
        pass
    await locator.click(timeout=timeout, force=True)
