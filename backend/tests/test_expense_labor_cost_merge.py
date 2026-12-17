"""费用管理模块自己的「人力费用」字段合并规则。

⚠️ 概览「预估费用 = 手工费用 + V2 人力投影」的合并口径已于 2026-12-18 下线
（ADR-2026-12-18）：人力成本不再摊进店，也不再摊进概览的费用，
概览的「当月总成本」由 `MonthlyCostSummaryService` 一次算好。
本文件只保留**费用管理页面自己**的「人力费用」字段合并规则。
"""

from backend.domains.business.routers.expense_management import (
    _merge_labor_cost_for_response,
)
from unittest.mock import AsyncMock

import pytest


def test_system_labor_cost_replaces_legacy_labor_component_in_v2_total():
    merged = _merge_labor_cost_for_response(
        stored_labor_cost=200,
        stored_total_cost=1000,
        system_labor_cost=350,
        use_system_labor_cost=True,
    )

    assert merged == {
        "labor_cost": 350.0,
        "manual_cost_total": 800.0,
        "total_cost": 1150.0,
        "labor_cost_source": "system",
    }


def test_legacy_month_keeps_manually_entered_labor_component():
    merged = _merge_labor_cost_for_response(
        stored_labor_cost=200,
        stored_total_cost=1000,
        system_labor_cost=350,
        use_system_labor_cost=False,
    )

    assert merged == {
        "labor_cost": 200.0,
        "manual_cost_total": 800.0,
        "total_cost": 1000.0,
        "labor_cost_source": "manual_legacy",
    }


@pytest.mark.asyncio
async def test_projected_labor_cost_uses_fixed_v2_basis_for_all_months(monkeypatch):
    from backend.domains.business.routers import expense_management as module

    class _Mappings:
        def all(self):
            return [
                {
                    "period_month": "2026-08",
                    "platform_code": "shopee",
                    "shop_id": "shop-1",
                    "labor_cost": 350,
                }
            ]

    class _Result:
        def mappings(self):
            return _Mappings()

    db = AsyncMock()
    db.execute = AsyncMock(return_value=_Result())

    items = [
        {
            "year_month": "2026-07",
            "platform_code": "shopee",
            "shop_id": "shop-1",
            "labor_cost": 200,
            "total_cost": 1000,
        },
        {
            "year_month": "2026-08",
            "platform_code": "shopee",
            "shop_id": "shop-1",
            "labor_cost": 200,
            "total_cost": 1000,
        },
    ]

    await module._apply_projected_labor_costs(db, items)

    assert items[0]["labor_cost"] == 0
    assert items[0]["total_cost"] == 800
    assert items[0]["labor_cost_source"] == "system"
    assert items[1]["labor_cost"] == 350
    assert items[1]["total_cost"] == 1150
    assert items[1]["labor_cost_source"] == "system"
