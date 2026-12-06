"""环比口径的**接线**守护 —— 业务概览服务确实把口径模块的输出下发。

与两个兄弟文件的分工：

- ``test_period_change_caliber.py``      —— 口径模块本身（纯函数）
- ``test_period_change_single_source.py`` —— 真源之外不许复刻（源码扫描）
- 本文件                                  —— 调用点确实用了真源，且字段名与前端契约一致

⚠️ 全是同步用例（不碰数据库、不起容器），可安全进 CI 根契约清单。
"""

from __future__ import annotations

from backend.services.period_change_caliber import (
    DIRECTION_DOWN,
    DIRECTION_NONE,
    DIRECTION_UP,
    STATE_LOSS_EXPANDED,
    STATE_NO_BASELINE,
    STATE_NORMAL,
    STATE_TURNAROUND,
)
from backend.services.postgresql_dashboard_service import (
    PostgresqlDashboardService,
    _attach_shop_racing_change_fields,
    _attach_traffic_change_fields,
    reduce_business_overview_comparison_rows,
)


def test_shop_racing_turnaround_row_matches_the_reported_defect():
    """2026-12-06 的真实缺陷行：上月亏 1,618.63，本月赚 429.30。

    改造前这一行下发 ``profit_change_rate = -126.52``（页面显示「下降 126.52%」）。
    """
    row = _attach_shop_racing_change_fields(
        {
            "gmv": 7267.91,
            "profit": 429.30,
            "order_count": 96,
            "avg_order_value": 75.71,
            "achievement_rate": 34,
        },
        {
            "gmv": 6488.07,
            "profit": -1618.63,
            "order_count": 101,
            "avg_order_value": 64.24,
            "achievement_rate": 31,
        },
    )

    assert row["profit_change_rate"] is None
    assert row["profit_change_direction"] == DIRECTION_UP
    assert row["profit_change_state"] == STATE_TURNAROUND
    assert row["profit_change_amount"] == 2047.93
    assert row["profit_change_rate_capped"] is False

    # 同行的正基期指标不受影响：仍然是百分比 + 同号方向
    assert row["gmv_change_rate"] == 12.02
    assert row["gmv_change_direction"] == DIRECTION_UP
    assert row["gmv_change_state"] == STATE_NORMAL

    # 订单数是下降：方向与百分比同号
    assert row["order_count_change_direction"] == DIRECTION_DOWN
    assert row["order_count_change_rate"] < 0

    # 百分点变化（利润率 / 达成率）方向由口径模块给出
    assert row["profit_margin_change_direction"] == DIRECTION_UP
    assert row["achievement_rate_change_direction"] == DIRECTION_UP


def test_shop_racing_loss_expanded_row():
    row = _attach_shop_racing_change_fields(
        {"profit": -500, "gmv": 100},
        {"profit": -100, "gmv": 100},
    )
    assert row["profit_change_rate"] is None
    assert row["profit_change_direction"] == DIRECTION_DOWN
    assert row["profit_change_state"] == STATE_LOSS_EXPANDED
    assert row["profit_change_amount"] == -400.0


def test_shop_racing_missing_previous_row_is_no_baseline():
    row = _attach_shop_racing_change_fields({"profit": 100, "gmv": 100}, None)
    assert row["profit_change_rate"] is None
    assert row["profit_change_direction"] == DIRECTION_NONE
    assert row["profit_change_state"] == STATE_NO_BASELINE
    assert row["profit_change_amount"] is None


def test_traffic_ranking_emits_caliber_fields():
    row = _attach_traffic_change_fields(
        {
            "visitor_count": 120,
            "page_views": 300,
            "uv_conversion_rate": 5.0,
            "pv_conversion_rate": 2.0,
        },
        {
            "visitor_count": 100,
            "page_views": 250,
            "uv_conversion_rate": 4.0,
            "pv_conversion_rate": 2.5,
        },
    )
    assert row["visitor_count_change_rate"] == 20.0
    assert row["visitor_count_change_direction"] == DIRECTION_UP
    assert row["visitor_count_change_state"] == STATE_NORMAL
    assert row["visitor_count_change_amount"] == 20.0
    assert row["uv_conversion_rate_change_value"] == 1.0
    assert row["uv_conversion_rate_change_direction"] == DIRECTION_UP
    assert row["pv_conversion_rate_change_direction"] == DIRECTION_DOWN


def test_comparison_module_emits_legacy_change_type_for_frontend():
    """前端历史契约读 ``change_type`` —— 它原先从未被下发，箭头与红绿一直失效。"""
    result = reduce_business_overview_comparison_rows(
        current_row={
            "sales_amount": 300,
            "sales_quantity": 30,
            "traffic": 480,
            "conversion_rate": 5,
            "avg_order_value": 10,
            "attach_rate": 1.2,
            "profit": 90,
        },
        previous_row={
            "sales_amount": 240,
            "sales_quantity": 24,
            "traffic": 480,
            "conversion_rate": 5,
            "avg_order_value": 10,
            "attach_rate": 1.1,
            "profit": -40,
        },
        average_row={},
    )

    sales = result["metrics"]["sales_amount"]
    assert sales["change"] == 25.0
    assert sales["change_type"] == "increase"
    assert sales["sales_amount_change_direction"] == DIRECTION_UP
    assert sales["sales_amount_change_state"] == STATE_NORMAL

    profit = result["metrics"]["profit"]
    assert profit["change"] is None  # 负基期不给百分比
    assert profit["change_type"] == "increase"  # 但方向仍然是「变好」
    assert profit["profit_change_state"] == STATE_TURNAROUND
    assert profit["profit_change_amount"] == 130.0

    # 上期与本期相同 ⇒ 中性
    traffic = result["metrics"]["traffic"]
    assert traffic["change"] == 0.0
    assert traffic["change_type"] == "neutral"


def test_kpi_cards_keep_legacy_change_key_and_gain_caliber_fields():
    service = PostgresqlDashboardService()
    result = service._attach_business_overview_kpi_changes(
        {"gmv": 120, "order_count": 12},
        {"gmv": 100, "order_count": 10},
    )
    # 历史键名保持不变（前端 KPI 卡片读 ``{field}_change``）
    assert result["gmv_change"] == 20.0
    assert result["gmv_change_direction"] == DIRECTION_UP
    assert result["gmv_change_state"] == STATE_NORMAL
    assert result["gmv_change_amount"] == 20.0
    assert result["gmv_change_rate_capped"] is False
