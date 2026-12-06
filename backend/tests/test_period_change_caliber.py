"""环比口径纯函数守护 —— ``backend/services/period_change_caliber.py``。

覆盖三类必须锁死的行为：

1. **负基期不给百分比**，只给业务结论（扭亏为盈 / 亏损扩大 / 亏损收窄 / 亏损持平）；
2. **方向只看本期与上期的大小关系**，与百分比符号无关；
3. **上期为 0 或缺失**时不编造百分比。

2026-12-06 实测缺陷（回归用例的来源）：上月亏 1,618.63、本月赚 429.30 的店铺，
旧实现 ``(current - previous) * 100 / previous`` 算出 -126.52 ⇒ 页面显示
「下降 126.52%」。方向完全反了。

⚠️ 本文件**全是同步用例**（不碰数据库、不起容器），可以安全进 CI 根契约清单。
"""

from __future__ import annotations

import pytest

from backend.services.period_change_caliber import (
    DIRECTION_DOWN,
    DIRECTION_FLAT,
    DIRECTION_NONE,
    DIRECTION_UP,
    RATE_CAP_PERCENT,
    STATE_LOSS_EXPANDED,
    STATE_LOSS_FLAT,
    STATE_LOSS_NARROWED,
    STATE_NO_BASELINE,
    STATE_NORMAL,
    STATE_TURNAROUND,
    attach_period_change_fields,
    attach_point_change_fields,
    compute_direction,
    compute_period_change,
    compute_point_change,
    legacy_change_type,
)


# ── 方向：只看大小关系 ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("current", "previous", "expected"),
    [
        (120, 100, DIRECTION_UP),
        (80, 100, DIRECTION_DOWN),
        (100, 100, DIRECTION_FLAT),
        # 负基期：方向必须跟「谁大谁小」一致，而不是跟百分比符号一致
        (429.30, -1618.63, DIRECTION_UP),
        (-500, -100, DIRECTION_DOWN),
        (-50, -100, DIRECTION_UP),
        (-100, -100, DIRECTION_FLAT),
        # 上期为 0：方向仍可判
        (500, 0, DIRECTION_UP),
        (-500, 0, DIRECTION_DOWN),
        # 缺失：无从判断
        (500, None, DIRECTION_NONE),
        (None, 100, DIRECTION_NONE),
        (None, None, DIRECTION_NONE),
    ],
)
def test_direction_follows_magnitude_not_rate_sign(current, previous, expected):
    assert compute_direction(current, previous) == expected


# ── 正基期：正常给百分比 ──────────────────────────────────────────────


def test_positive_baseline_gives_rate_and_normal_state():
    change = compute_period_change(120, 100)
    assert change["rate"] == 20.0
    assert change["direction"] == DIRECTION_UP
    assert change["state"] == STATE_NORMAL
    assert change["amount"] == 20.0
    assert change["rate_capped"] is False


def test_positive_baseline_decrease_is_negative_rate_and_down():
    change = compute_period_change(80, 100)
    assert change["rate"] == -20.0
    assert change["direction"] == DIRECTION_DOWN
    assert change["state"] == STATE_NORMAL


def test_rate_sign_always_matches_direction_for_positive_baseline():
    """正基期下，百分比符号必须与方向同号 —— 这是「箭头与数字同源」的前提。"""
    for current, previous in [(150, 100), (50, 100), (100, 100), (0, 100)]:
        change = compute_period_change(current, previous)
        if change["rate"] is None:
            continue
        if change["direction"] == DIRECTION_UP:
            assert change["rate"] > 0
        elif change["direction"] == DIRECTION_DOWN:
            assert change["rate"] < 0
        else:
            assert change["rate"] == 0


# ── 负基期：不给百分比，只给业务结论 ──────────────────────────────────


def test_turnaround_never_reports_a_percentage():
    """截图里的真实案例：上月亏 1,618.63，本月赚 429.30。

    旧实现给出 -126.52（下降 126.52%）。新口径必须：不给百分比、方向为 up、
    状态为扭亏为盈、绝对额为 +2,047.93。
    """
    change = compute_period_change(429.30, -1618.63)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_UP
    assert change["state"] == STATE_TURNAROUND
    assert change["amount"] == 2047.93
    assert change["rate_capped"] is False


def test_loss_expanded_is_down_without_percentage():
    change = compute_period_change(-500, -100)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_DOWN
    assert change["state"] == STATE_LOSS_EXPANDED
    assert change["amount"] == -400.0


def test_loss_narrowed_is_up_without_percentage():
    change = compute_period_change(-50, -100)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_UP
    assert change["state"] == STATE_LOSS_NARROWED
    assert change["amount"] == 50.0


def test_loss_flat_is_flat_without_percentage():
    change = compute_period_change(-100, -100)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_FLAT
    assert change["state"] == STATE_LOSS_FLAT
    assert change["amount"] == 0.0


def test_breaking_even_from_loss_counts_as_narrowed():
    """上期亏、本期打平（0）：不是扭亏为盈，但方向是向好的。"""
    change = compute_period_change(0, -100)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_UP
    assert change["state"] == STATE_LOSS_NARROWED


def test_negative_baseline_never_produces_a_rate():
    """负基期下，任何输入组合都不得出现百分比。"""
    for current in [-1000, -500, -100, -0.01, 0, 0.01, 100, 5000]:
        change = compute_period_change(current, -100)
        assert change["rate"] is None, f"current={current} 不应给出百分比"
        assert change["state"] in {
            STATE_TURNAROUND,
            STATE_LOSS_EXPANDED,
            STATE_LOSS_NARROWED,
            STATE_LOSS_FLAT,
        }


# ── 无基期 ────────────────────────────────────────────────────────────


def test_zero_baseline_gives_no_rate_but_keeps_direction():
    change = compute_period_change(500, 0)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_UP
    assert change["state"] == STATE_NO_BASELINE
    assert change["amount"] == 500.0


def test_missing_baseline_gives_nothing():
    change = compute_period_change(500, None)
    assert change == {
        "rate": None,
        "direction": DIRECTION_NONE,
        "state": STATE_NO_BASELINE,
        "amount": None,
        "rate_capped": False,
    }


def test_missing_current_gives_nothing():
    change = compute_period_change(None, 100)
    assert change["rate"] is None
    assert change["direction"] == DIRECTION_NONE
    assert change["state"] == STATE_NO_BASELINE
    assert change["amount"] is None


def test_dirty_payload_does_not_raise():
    """脏值（缓存快照 / 降级兜底可能带进来）不得让整个看板 500。"""
    for current, previous in [("abc", 100), (100, "abc"), (True, 100), (100, {})]:
        change = compute_period_change(current, previous)
        assert change["rate"] is None
        assert change["state"] == STATE_NO_BASELINE


# ── 封顶 ──────────────────────────────────────────────────────────────


def test_tiny_baseline_is_flagged_as_capped_but_rate_is_untouched():
    """上期 5.93、本期 1,372.86 ⇒ 23051.10%。数字照给，但必须标记为封顶。"""
    change = compute_period_change(1372.86, 5.93)
    assert change["rate"] == 23051.1
    assert change["rate_capped"] is True
    assert change["direction"] == DIRECTION_UP
    assert change["state"] == STATE_NORMAL


def test_rate_at_or_below_cap_is_not_flagged():
    assert compute_period_change(200, 100)["rate_capped"] is False
    assert compute_period_change(1000, 100)["rate_capped"] is False  # 900%
    assert compute_period_change(0, 100)["rate_capped"] is False  # -100%


def test_cap_threshold_is_999_percent():
    """阈值本身被锁死：改它必须改这里，而不是在某个页面里悄悄调。"""
    assert RATE_CAP_PERCENT == 999.0
    assert compute_period_change(100 + 999.0, 100)["rate_capped"] is False
    assert compute_period_change(100 + 999.01, 100)["rate_capped"] is True


# ── 百分点变化 ────────────────────────────────────────────────────────


def test_point_change_keeps_working_on_negative_baseline():
    """利润率上期 -24.95%、本期 5.91% ⇒ +30.86 个百分点，方向 up。"""
    change = compute_point_change(5.91, -24.95)
    assert change["value"] == 30.86
    assert change["direction"] == DIRECTION_UP


def test_point_change_missing_values():
    assert compute_point_change(None, 5) == {"value": None, "direction": DIRECTION_NONE}
    assert compute_point_change(5, None) == {"value": None, "direction": DIRECTION_NONE}


# ── 写入辅助 ──────────────────────────────────────────────────────────


def test_attach_period_change_fields_uses_default_rate_key():
    target: dict = {}
    attach_period_change_fields(target, "profit", 429.30, -1618.63)
    assert target["profit_change_rate"] is None
    assert target["profit_change_direction"] == DIRECTION_UP
    assert target["profit_change_state"] == STATE_TURNAROUND
    assert target["profit_change_amount"] == 2047.93
    assert target["profit_change_rate_capped"] is False


def test_attach_period_change_fields_honours_legacy_rate_key():
    """KPI 卡片的历史键名是 ``{field}_change``。"""
    target: dict = {}
    attach_period_change_fields(target, "gmv", 120, 100, rate_key="gmv_change")
    assert target["gmv_change"] == 20.0
    assert target["gmv_change_direction"] == DIRECTION_UP
    assert target["gmv_change_state"] == STATE_NORMAL


def test_attach_point_change_fields():
    target: dict = {}
    attach_point_change_fields(target, "profit_margin", 5.91, -24.95)
    assert target["profit_margin_change_value"] == 30.86
    assert target["profit_margin_change_direction"] == DIRECTION_UP


# ── 前端历史契约 ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("direction", "expected"),
    [
        (DIRECTION_UP, "increase"),
        (DIRECTION_DOWN, "decrease"),
        (DIRECTION_FLAT, "neutral"),
        (DIRECTION_NONE, "neutral"),
    ],
)
def test_legacy_change_type_mapping(direction, expected):
    assert legacy_change_type(direction) == expected
