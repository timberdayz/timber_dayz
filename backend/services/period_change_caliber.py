"""环比（本期 vs 上期）口径 —— 唯一实现处（SSOT）。

业务口径（2026-12-06 业务确认）：

1. **上期是盈利（> 0）**：正常给百分比 ``(本期 - 上期) ÷ 上期 × 100``，
   涨用 ``up``、跌用 ``down``。这是绝大多数情形。
2. **上期是亏损（< 0）**：**不给百分比**。因为「亏损收窄 50%」与「利润增长 50%」
   在业务上完全不是一回事，百分比在这里是误导。改为给业务结论：
   ``turnaround``（扭亏为盈）/ ``loss_expanded``（亏损扩大）/
   ``loss_narrowed``（亏损收窄）/ ``loss_flat``（亏损持平）。
3. **上期为 0 或缺失**：不给百分比（``no_baseline``）。
4. **方向永远只看「本期比上期大还是小」**，与百分比符号无关 —— 百分比符号只是
   方向的一个**派生结果**，不是方向的判据。

为什么需要这个模块（2026-12-06 实测缺陷）
------------------------------------------
旧实现是业务概览服务里的一句裸除法 ``(current - previous) * 100 / previous``。
上期为负时除以负数 ⇒ 方向整体反转：上月亏 1,618.63、本月赚 429.30 的店铺，
被显示成「下降 126.52%」。根因不是某一行写错，而是**「环比」从未被定义过**：
指标词典里没有这个词条，代码只是顺手算了一下。

铁律
----
1. **不得**在函数内查库、读配置、取阈值 —— 入参即全部输入（纯函数）；
2. 方向 / 状态 / 封顶阈值的**唯一真源在这里**，调用方与前端都不得复刻判据；
3. 新增任何环比计算，必须调用这里的函数，不得就地复刻公式。
"""

from __future__ import annotations

from typing import Any, MutableMapping

# ── 方向（本期相对上期）────────────────────────────────────────────────
#: 本期 > 上期
DIRECTION_UP = "up"
#: 本期 < 上期
DIRECTION_DOWN = "down"
#: 本期 == 上期
DIRECTION_FLAT = "flat"
#: 本期或上期缺失，方向无从判断
DIRECTION_NONE = "none"

# ── 状态（本期与上期的组合语义）────────────────────────────────────────
#: 上期 > 0：可比，百分比有意义
STATE_NORMAL = "normal"
#: 上期 < 0 且本期 > 0：扭亏为盈
STATE_TURNAROUND = "turnaround"
#: 上期 < 0 且本期 < 0 且本期亏得更多：亏损扩大
STATE_LOSS_EXPANDED = "loss_expanded"
#: 上期 < 0 且本期 < 0 且本期亏得更少：亏损收窄
STATE_LOSS_NARROWED = "loss_narrowed"
#: 上期 < 0 且本期 == 上期：亏损持平
STATE_LOSS_FLAT = "loss_flat"
#: 上期缺失或为 0：没有可比基期，不给百分比
STATE_NO_BASELINE = "no_baseline"

#: 百分比封顶阈值（绝对值）。超过它就不再展示具体数字，由前端显示 ``>999%``。
#:
#: 为什么需要：上期金额极小时百分比会失真到没有意义 —— 实测某店铺上期利润
#: 5.93 元、本期 1,372.86 元，算出 23051.10%。数字本身没错，但它不是任何人
#: 能用的信息。阈值只影响**展示**，真实数值仍然原样下发（``rate``）。
RATE_CAP_PERCENT = 999.0

#: 前端历史契约里的方向词（``change_type``）。保留它是为了让既有渲染逻辑
#: 继续工作；新代码请一律读 ``*_change_direction``。
LEGACY_CHANGE_TYPE_BY_DIRECTION = {
    DIRECTION_UP: "increase",
    DIRECTION_DOWN: "decrease",
    DIRECTION_FLAT: "neutral",
    DIRECTION_NONE: "neutral",
}


def _to_optional_float(value: Any) -> float | None:
    """把任意输入转成 ``float``；无法解析的一律按缺失处理。

    这里**故意**比调用方的 ``float(value)`` 更宽容：这个模块会被喂进来自
    聚合层、缓存快照、降级兜底的任意 payload，一个脏值不应该让整个看板 500。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compute_direction(current: Any, previous: Any) -> str:
    """方向：**只看本期与上期的大小关系**，与百分比无关。"""
    current_value = _to_optional_float(current)
    previous_value = _to_optional_float(previous)
    if current_value is None or previous_value is None:
        return DIRECTION_NONE
    if current_value > previous_value:
        return DIRECTION_UP
    if current_value < previous_value:
        return DIRECTION_DOWN
    return DIRECTION_FLAT


def compute_period_change(current: Any, previous: Any) -> dict[str, Any]:
    """本期相对上期的变化：百分比 + 方向 + 状态 + 绝对额。

    返回
    ----
    ``dict``，固定五个键：

    ``rate``
        百分比（``(本期 - 上期) ÷ 上期 × 100``，保留 2 位）。
        **上期 ≤ 0 时恒为 ``None``** —— 见模块文档第 2、3 条。
    ``direction``
        ``up`` / ``down`` / ``flat`` / ``none``。永远给出（上期缺失时为 ``none``）。
    ``state``
        ``normal`` / ``turnaround`` / ``loss_expanded`` / ``loss_narrowed`` /
        ``loss_flat`` / ``no_baseline``。
    ``amount``
        ``本期 - 上期`` 的绝对额（保留 2 位）。上期或本期缺失时为 ``None``。
        负基期时业务上真正能用的就是它。
    ``rate_capped``
        ``True`` 表示 ``|rate| > RATE_CAP_PERCENT``，前端应显示 ``>999%``
        而不是具体数字。``rate`` 本身**不被截断**。
    """
    current_value = _to_optional_float(current)
    previous_value = _to_optional_float(previous)

    direction = compute_direction(current_value, previous_value)
    if current_value is None or previous_value is None:
        return {
            "rate": None,
            "direction": DIRECTION_NONE,
            "state": STATE_NO_BASELINE,
            "amount": None,
            "rate_capped": False,
        }

    amount = round(current_value - previous_value, 2)

    if previous_value == 0:
        # 除数为 0：方向仍然可判（本期比 0 大还是小），但百分比无从谈起。
        return {
            "rate": None,
            "direction": direction,
            "state": STATE_NO_BASELINE,
            "amount": amount,
            "rate_capped": False,
        }

    if previous_value > 0:
        rate = round((current_value - previous_value) * 100.0 / previous_value, 2)
        return {
            "rate": rate,
            "direction": direction,
            "state": STATE_NORMAL,
            "amount": amount,
            "rate_capped": abs(rate) > RATE_CAP_PERCENT,
        }

    # previous_value < 0 —— 负基期：不给百分比，只给业务结论。
    if current_value > 0:
        state = STATE_TURNAROUND
    elif current_value < previous_value:
        state = STATE_LOSS_EXPANDED
    elif current_value > previous_value:
        state = STATE_LOSS_NARROWED
    else:
        state = STATE_LOSS_FLAT
    return {
        "rate": None,
        "direction": direction,
        "state": state,
        "amount": amount,
        "rate_capped": False,
    }


def compute_point_change(current: Any, previous: Any) -> dict[str, Any]:
    """百分点变化（本期 - 上期），用于本身已是比率的指标。

    与 :func:`compute_period_change` 的区别：比率型指标（利润率、达成率、
    转化率）再算百分比会二次失真，业务上只认「差了多少个百分点」。

    返回 ``{"value": float | None, "direction": str}``。差值本身**不需要**
    负基期特殊处理 —— 上期 -24.95%、本期 5.91% 就是「+30.86 个百分点」，
    这个说法在任何基期下都成立。
    """
    current_value = _to_optional_float(current)
    previous_value = _to_optional_float(previous)
    direction = compute_direction(current_value, previous_value)
    if current_value is None or previous_value is None:
        return {"value": None, "direction": DIRECTION_NONE}
    return {"value": round(current_value - previous_value, 2), "direction": direction}


def legacy_change_type(direction: str) -> str:
    """把方向翻译成前端历史契约里的 ``change_type`` 词。"""
    return LEGACY_CHANGE_TYPE_BY_DIRECTION.get(direction, "neutral")


def attach_period_change_fields(
    target: MutableMapping[str, Any],
    field: str,
    current: Any,
    previous: Any,
    *,
    rate_key: str | None = None,
) -> MutableMapping[str, Any]:
    """把环比的五个字段写进 ``target``，键名沿用 ``{field}_change_*``。

    ``rate_key`` 用于兼容既有键名（KPI 卡片历史上叫 ``{field}_change``）。
    """
    change = compute_period_change(current, previous)
    target[rate_key or f"{field}_change_rate"] = change["rate"]
    target[f"{field}_change_direction"] = change["direction"]
    target[f"{field}_change_state"] = change["state"]
    target[f"{field}_change_amount"] = change["amount"]
    target[f"{field}_change_rate_capped"] = change["rate_capped"]
    return target


def attach_point_change_fields(
    target: MutableMapping[str, Any],
    field: str,
    current: Any,
    previous: Any,
    *,
    value_key: str | None = None,
) -> MutableMapping[str, Any]:
    """把百分点变化的两个字段写进 ``target``，键名沿用 ``{field}_change_value``。"""
    change = compute_point_change(current, previous)
    target[value_key or f"{field}_change_value"] = change["value"]
    target[f"{field}_change_direction"] = change["direction"]
    return target
