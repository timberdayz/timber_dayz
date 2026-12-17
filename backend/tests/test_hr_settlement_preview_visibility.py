"""结算预览的「可见性」守护。

两个曾经让运营查不出原因的坑，现在必须被钉住：

1. **归属行被静默丢掉** —— 以前结算预览用 INNER JOIN 过滤店铺账号，
   店铺停用 / 不是经营店铺时，归属行会直接从结果里消失：
   页面上「人不见了」，没有任何提示。现在这类行仍然出现，
   只是提成为 0，并写明「该店账号已停用或不是经营店铺」。

2. **「提成为 0」说错原因** —— 本月还没生成利润基数快照时，
   利润基数就是 0。以前提示是「本店本月结算利润为 0」，
   运营会照着「利润为 0」去查，永远查不出问题。
   现在必须先说「快照尚未生成」。

另附：保存可分配率之后，统计缓存必须立刻失效，
否则页面上的「可分配利润」还是旧值，看起来像「配了没用」。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.services.hr_income_calculation_service import HRIncomeCalculationService
from modules.core.db import (
    EmployeeShopAssignment,
    PerformanceScore,
    ShopAccount,
    ShopCommissionConfig,
    ShopProfitBasis,
)


class _MockResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def mappings(self):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


def _assignment_rows(shop_id="s1", platform_code="shopee"):
    return [
        SimpleNamespace(
            id=1,
            employee_code="EMP001",
            platform_code=platform_code,
            shop_id=shop_id,
            commission_ratio=0.3,
            status="active",
            year_month="2026-11",
        )
    ]


def _shop_account_rows(shop_id="s1", platform_code="shopee", enabled=True):
    return [
        SimpleNamespace(
            platform=platform_code,
            platform_shop_id=shop_id,
            shop_account_id=shop_id,
            enabled=enabled,
            business_role="operating_store",
        )
    ]


def _make_db(*, shop_account_rows, basis_rows=None):
    db = AsyncMock()

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=_assignment_rows())
            if entity is ShopAccount:
                return _MockResult(rows=shop_account_rows)
            if entity is ShopCommissionConfig:
                return _MockResult(
                    rows=[
                        SimpleNamespace(
                            year_month="2026-11",
                            platform_code="shopee",
                            shop_id="s1",
                            allocatable_profit_rate=1.0,
                        )
                    ]
                )
            if entity is ShopProfitBasis:
                return _MockResult(rows=basis_rows or [])
            if entity is PerformanceScore:
                return _MockResult(rows=[])
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    return db


@pytest.mark.asyncio
async def test_preview_keeps_assignment_of_ineligible_shop_with_explicit_reason():
    """店铺停用 / 非经营店铺 ⇒ 行仍在，但提成 0 且说清原因。"""
    db = _make_db(shop_account_rows=_shop_account_rows(enabled=False))
    service = HRIncomeCalculationService(db=db)

    preview = await service.build_settlement_preview("2026-11")

    assert len(preview["employees"]) == 1
    shops = preview["employees"][0]["shops"]
    assert len(shops) == 1
    assert shops[0]["estimated_commission"] == 0.0
    assert shops[0]["shop_eligible"] is False
    assert "该店账号已停用或不是经营店铺" in (shops[0]["commission_zero_reason"] or "")


@pytest.mark.asyncio
async def test_preview_reports_missing_snapshot_before_zero_profit():
    """本月还没结算 ⇒ 先说「快照尚未生成」，而不是「利润为 0」。"""
    db = _make_db(shop_account_rows=_shop_account_rows())
    service = HRIncomeCalculationService(db=db)

    preview = await service.build_settlement_preview("2026-11")

    shops = preview["employees"][0]["shops"]
    assert shops[0]["estimated_commission"] == 0.0
    assert shops[0]["profit_basis_available"] is False
    assert shops[0]["profit_basis_locked"] is False
    reason = shops[0]["commission_zero_reason"] or ""
    assert "快照尚未生成" in reason
    assert "结算利润为 0" not in reason


@pytest.mark.asyncio
async def test_preview_uses_snapshot_amount_and_reports_lock_state():
    """有快照 ⇒ 金额按快照算，并带出锁定状态。"""
    db = _make_db(
        shop_account_rows=_shop_account_rows(),
        basis_rows=[
            SimpleNamespace(
                period_month="2026-11",
                platform_code="shopee",
                shop_id="s1",
                profit_basis_amount=1000.0,
                orders_profit_amount=1200.0,
                a_class_cost_amount=100.0,
                other_a_class_cost_amount=50.0,
                pre_commission_labor_cost_amount=50.0,
                basis_version="SETTLEMENT_BASIS_V1",
                cost_status="ready",
                is_locked=False,
            )
        ],
    )
    service = HRIncomeCalculationService(db=db)

    preview = await service.build_settlement_preview("2026-11")

    shops = preview["employees"][0]["shops"]
    # 1000 × 100% × 30%
    assert shops[0]["estimated_commission"] == 300.0
    assert shops[0]["profit_basis_available"] is True
    assert shops[0]["profit_basis_locked"] is False
    # 有钱就不报「提成为 0」；只提醒快照还没锁
    reason = shops[0]["commission_zero_reason"] or ""
    assert "尚未锁定" in reason


def test_saving_allocatable_rate_invalidates_statistics_cache(monkeypatch):
    """保存可分配率后，统计缓存必须立刻失效（否则页面显示旧金额）。"""
    import backend.domains.business.routers.hr_commission as domain_module

    db = AsyncMock()
    db.add = lambda obj: None
    db.commit = AsyncMock()

    class _FakeLockService:
        def __init__(self, db):
            self.db = db

        async def assert_shop_month_mutable(self, **_kwargs):
            return None

    async def _execute(stmt, params=None):
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)

    monkeypatch.setattr(
        domain_module, "_ensure_dim_shop_exists", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(domain_module, "PayrollPeriodLockService", _FakeLockService)

    cache_service = SimpleNamespace(delete=AsyncMock(return_value=True))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(cache_service=cache_service)))

    result = asyncio.run(
        domain_module.put_shop_commission_config(
            platform_code="shopee",
            shop_id="s1",
            body=SimpleNamespace(year_month="2026-11", allocatable_profit_rate=1.0),
            db=db,
            current_user=SimpleNamespace(user_id=1),
            http_request=request,
        )
    )

    assert result["success"] is True
    deleted = [call.args for call in cache_service.delete.await_args_list]
    assert ("hr_shop_profit_statistics",) in deleted
    assert any(
        args[0] == "hr_shop_profit_statistics" and kwargs.get("month") == "2026-11"
        for args, kwargs in cache_service.delete.await_args_list
    )
