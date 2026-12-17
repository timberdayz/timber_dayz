"""结算预览的「可见性」守护。

两个曾经让运营查不出原因的坑，现在必须被钉住：

1. **归属行被静默丢掉** —— 以前结算预览用 INNER JOIN 过滤店铺账号，
   店铺停用 / 不是经营店铺时，归属行会直接从结果里消失：
   页面上「人不见了」，没有任何提示。现在这类行仍然出现，
   只是提成为 0，并写明「该店账号已停用或不是经营店铺」。

2. **「提成为 0」说错原因** —— 金额口径**实时算**（订单利润 − 店铺费用，
   不含人力成本），永远有经营利润数：「快照尚未生成 / 尚未锁定」这类原因
   都不存在了。提成为 0 的原因只落在经营利润上（亏损 / 经营利润为 0）。
   「费用未录入」**不是**提成为 0 的原因，它只是页面上的补录标记。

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
    def __init__(self, rows=None, mapping_rows=None):
        self._rows = rows or []
        self._mapping_rows = mapping_rows or []

    def scalars(self):
        return self

    def all(self):
        return self._mapping_rows or self._rows

    def mappings(self):
        return self

    def first(self):
        rows = self.all()
        return rows[0] if rows else None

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


def _metrics_rows(
    platform_code="shopee", shop_id="s1", orders_profit_amount=0.0
):
    """赛马视图：当月订单利润（金额口径的输入之一）。"""
    return [
        {
            "platform_code": platform_code,
            "shop_id": shop_id,
            "gmv": orders_profit_amount,
            "profit": orders_profit_amount,
            "achievement_rate": 80.0,
        }
    ]


def _operating_cost_rows(
    platform_code="shopee", shop_id="s1", operating_cost_amount=0.0
):
    """费用管理：该店当月成本（不含人力成本）。"""
    return [
        {
            "platform_code": platform_code,
            "shop_id": shop_id,
            "operating_cost_amount": operating_cost_amount,
            "cost_row_count": 1,
        }
    ]


def _make_db(*, shop_account_rows, metrics_rows=None, cost_rows=None):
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
                # 月结留痕快照：**不参与任何金额计算**。
                # 故意给一个与经营利润不同的数字 —— 哪天代码又去读快照表，
                # 下面的断言会立刻变红。
                return _MockResult(
                    rows=[
                        SimpleNamespace(
                            period_month="2026-11",
                            platform_code="shopee",
                            shop_id="s1",
                            profit_basis_amount=999999.0,
                            orders_profit_amount=999999.0,
                            basis_version="SETTLEMENT_BASIS_V1",
                            cost_status="recorded",
                            is_locked=True,
                        )
                    ]
                )
            if entity is PerformanceScore:
                return _MockResult(rows=[])
            return _MockResult(rows=[])
        # 实时读的两路原始数据：订单利润（赛马视图） + 店铺费用（费用管理）
        sql = str(stmt)
        if "business_overview_shop_racing_module" in sql:
            return _MockResult(mapping_rows=metrics_rows or [])
        if "a_class.operating_costs" in sql:
            return _MockResult(mapping_rows=cost_rows or [])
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
async def test_preview_zero_reason_is_operating_profit_even_when_cost_not_recorded():
    """费用未录入 ⇒ 成本按 0 计入，但**不是**提成为 0 的原因。

    实时算口径下永远有经营利润数，「快照尚未生成」这类原因已不存在；
    提成为 0 的原因仍然是「本店本月经营利润为 0，暂不产生提成」，
    而不是「费用没录」—— 后者会让运营去补费用，方向就错了。
    """
    db = _make_db(
        shop_account_rows=_shop_account_rows(),
        metrics_rows=_metrics_rows(orders_profit_amount=0.0),
    )
    service = HRIncomeCalculationService(db=db)

    preview = await service.build_settlement_preview("2026-11")

    shops = preview["employees"][0]["shops"]
    assert shops[0]["estimated_commission"] == 0.0
    # 费用没录 ⇒ 显式标记出来提示补录（只是标记，不是提成为 0 的原因）
    assert shops[0]["cost_recorded"] is False
    reason = shops[0]["commission_zero_reason"] or ""
    assert "经营利润为 0" in reason
    assert "费用未录入" not in reason
    assert "快照尚未生成" not in reason


@pytest.mark.asyncio
async def test_preview_uses_live_operating_profit_and_drops_lock_state():
    """预览金额走**实时经营利润**（订单利润 − 店铺费用），且不再报告锁定状态。

    旧的三态（未结算 / 未锁定 / 已锁定）与 ``cost_status`` 全部删除：
    金额实时算 ⇒ 永远有值，也就没有「锁没锁」这回事。
    """
    db = _make_db(
        shop_account_rows=_shop_account_rows(),
        metrics_rows=_metrics_rows(orders_profit_amount=1200.0),
        cost_rows=_operating_cost_rows(operating_cost_amount=200.0),
    )
    service = HRIncomeCalculationService(db=db)

    preview = await service.build_settlement_preview("2026-11")

    shops = preview["employees"][0]["shops"]
    # 经营利润 1200 − 200 = 1000，× 100% 可分配率 × 30% 提成比 = 300
    assert shops[0]["profit_basis_amount"] == 1000.0
    assert shops[0]["estimated_commission"] == 300.0
    assert shops[0]["cost_recorded"] is True
    # 旧字段不许复活
    assert "profit_basis_available" not in shops[0]
    assert "profit_basis_locked" not in shops[0]
    assert "cost_status" not in shops[0]
    # 有提成就不报「提成为 0」
    assert shops[0]["commission_zero_reason"] is None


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
