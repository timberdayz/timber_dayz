"""档位门槛唯一来源（finance.sku_pricing_policies）的纯函数测试。"""

import pytest


def test_thresholds_from_policies_drops_base_tier():
    from backend.services.inventory.restock_policy_service import (
        thresholds_from_policies,
    )

    policies = [
        {"min_restock_days": 0, "tier_label": "日常"},
        {"min_restock_days": 60, "tier_label": "库龄≥60天"},
        {"min_restock_days": 90, "tier_label": "库龄≥90天"},
        {"min_restock_days": 120, "tier_label": "库龄≥120天"},
    ]
    assert thresholds_from_policies(policies) == (60, 90, 120)


def test_thresholds_count_mismatch_raises():
    """门槛**值**可以跟着档位表变；**数量**必须与档位 key 数量一致。"""
    from backend.services.inventory.restock_policy_service import (
        assert_thresholds_aligned,
    )

    with pytest.raises(ValueError):
        assert_thresholds_aligned((60, 90))  # 业务删了一档，没同步
    assert assert_thresholds_aligned((45, 90, 150)) == (45, 90, 150)


def test_thresholds_from_policies_ignores_none_rows():
    from backend.services.inventory.restock_policy_service import (
        thresholds_from_policies,
    )

    policies = [
        {"min_restock_days": None, "tier_label": "x"},
        {"min_restock_days": 0, "tier_label": "日常"},
        {"min_restock_days": 60, "tier_label": "库龄≥60天"},
        {"min_restock_days": 90, "tier_label": "库龄≥90天"},
        {"min_restock_days": 120, "tier_label": "库龄≥120天"},
    ]
    assert thresholds_from_policies(policies) == (60, 90, 120)
