import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.services.profit_basis_service import ProfitBasisService
from modules.core.db import DimFiscalCalendar


@pytest.fixture(autouse=True)
def default_to_legacy_basis_version(monkeypatch):
    async def resolve_legacy_version(*_args, **_kwargs):
        return "A_ONLY_V1"

    monkeypatch.setattr(
        "backend.services.labor_cost_policy_service.LaborCostPolicyService.get_profit_basis_version",
        resolve_legacy_version,
    )


class _MockMappingsResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    def mappings(self):
        return self

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


@pytest.mark.asyncio
async def test_build_profit_basis_uses_orders_profit_minus_shop_costs(monkeypatch):
    """店铺经营利润 = 订单利润 − 费用管理该店当月成本（不含人力成本）。"""
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(db_arg, year_month):
        assert year_month == "2026-03"
        return {
            "shopee|shop-1": {
                "monthly_sales": 10000,
                "monthly_profit": 4000,
                "achievement_rate": 80,
            }
        }

    async def fake_load_other_cost(*_args, **_kwargs):
        return 1500.0

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_other_a_class_cost_amount", fake_load_other_cost
    )

    basis = await service.build_profit_basis(
        year_month="2026-03",
        platform_code="Shopee",
        shop_id="shop-1",
    )

    assert basis["orders_profit_amount"] == pytest.approx(4000)
    assert basis["a_class_cost_amount"] == pytest.approx(1500)
    assert basis["b_class_cost_amount"] == pytest.approx(0)
    assert basis["profit_basis_amount"] == pytest.approx(2500)
    assert basis["basis_version"] == "A_ONLY_V1"


@pytest.mark.asyncio
async def test_build_profit_basis_never_charges_labor_cost_to_the_shop(monkeypatch):
    """底薪 / 提成是**人的成本**，不进店的成本（2026-12-18 口径）。

    以前提成前人力成本直接扣进店里，把两家薄利店压成亏损、提成归零
    （2026-11 实测：利润 626.25 直接变成 −8,114.93）。
    """
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(_db_arg, _year_month):
        return {"shopee|shop-1": {"monthly_profit": 4000}}

    async def fake_load_other_cost(*_args, **_kwargs):
        return 1500.0

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_other_a_class_cost_amount", fake_load_other_cost
    )

    basis = await service.build_profit_basis(
        year_month="2026-09",
        platform_code="Shopee",
        shop_id="shop-1",
        basis_version="SETTLEMENT_BASIS_V1",
    )

    assert basis["other_a_class_cost_amount"] == pytest.approx(1500)
    assert basis["pre_commission_labor_cost_amount"] == pytest.approx(0)
    assert basis["profit_basis_amount"] == pytest.approx(2500)


@pytest.mark.asyncio
async def test_build_profit_basis_marks_missing_cost_when_no_cost_row(monkeypatch):
    """当月没录费用 ⇒ 成本按 0 计算，但显式标记出来。"""
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(_db_arg, _year_month):
        return {"shopee|shop-1": {"monthly_profit": 4000}}

    async def fake_load_other_cost(*_args, **_kwargs):
        return 0.0

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_other_a_class_cost_amount", fake_load_other_cost
    )

    basis = await service.build_profit_basis(
        year_month="2026-08",
        platform_code="Shopee",
        shop_id="shop-1",
        basis_version="SETTLEMENT_BASIS_V1",
    )

    assert basis["cost_status"] == "missing_cost"
    assert basis["profit_basis_amount"] == pytest.approx(4000)


@pytest.mark.asyncio
async def test_other_a_cost_excludes_legacy_manual_labor_cost(monkeypatch):
    """店铺费用里要扣掉历史遗留的「人力费用」字段。

    人力成本现在走「底薪 / 提成 / 绩效工资」三条独立口径，
    费用表里再留一份会重复计。
    """
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_execute(stmt, params=None):
        sql = str(stmt)
        assert "fact_expenses_allocated_day_shop_sku" not in sql
        assert "labor_amount" in sql
        return _MockMappingsResult([{"a_class_cost_amount": Decimal("1500")}])

    db.execute = AsyncMock(side_effect=fake_execute)

    cost_amount = await service._load_other_a_class_cost_amount(
        "2026-08", "Shopee", "shop-1"
    )

    assert cost_amount == pytest.approx(1500)


@pytest.mark.asyncio
async def test_build_profit_basis_uses_effective_month_policy_when_version_not_explicit(
    monkeypatch,
):
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(db_arg, year_month):
        return {"shopee|shop-1": {"monthly_profit": 4000}}

    async def fake_load_other_cost(*_args, **_kwargs):
        return 1500.0

    async def fake_version(*_args, **_kwargs):
        return "SETTLEMENT_BASIS_V1"

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_other_a_class_cost_amount", fake_load_other_cost
    )
    monkeypatch.setattr(
        "backend.services.labor_cost_policy_service.LaborCostPolicyService.get_profit_basis_version",
        fake_version,
    )

    basis = await service.build_profit_basis(
        year_month="2026-08",
        platform_code="Shopee",
        shop_id="shop-1",
    )

    assert basis["basis_version"] == "SETTLEMENT_BASIS_V1"
    assert basis["profit_basis_amount"] == pytest.approx(2500)


@pytest.mark.asyncio
async def test_rebuild_month_v2_builds_one_unlocked_snapshot_per_assigned_shop(
    monkeypatch,
):
    from backend.services.profit_basis_service import ProfitBasisService

    class _RowsResult:
        def scalars(self):
            return self

        def all(self):
            return [
                SimpleNamespace(platform_code="shopee", shop_id="shop-1"),
                SimpleNamespace(platform_code="Shopee", shop_id="shop-1"),
                SimpleNamespace(platform_code="shopee", shop_id="shop-2"),
            ]

    db = AsyncMock()
    db.execute = AsyncMock(return_value=_RowsResult())
    service = ProfitBasisService(db)
    calls = []

    async def fake_build(year_month, platform_code, shop_id, basis_version=None):
        calls.append((year_month, platform_code, shop_id, basis_version))
        return {
            "period_month": year_month,
            "platform_code": platform_code,
            "shop_id": shop_id,
            "basis_version": basis_version,
            "orders_profit_amount": 100.0,
            "a_class_cost_amount": 20.0,
            "b_class_cost_amount": 0.0,
            "profit_basis_amount": 80.0,
        }

    upserts = []

    async def fake_upsert(payload, *, commit=True):
        upserts.append((payload, commit))
        return payload

    monkeypatch.setattr(service, "build_profit_basis", fake_build)
    monkeypatch.setattr(service, "upsert_profit_basis_snapshot", fake_upsert)

    result = await service.rebuild_month_v2("2026-08", commit=False)

    assert result == {"year_month": "2026-08", "shop_count": 2}
    assert calls == [
        ("2026-08", "shopee", "shop-1", "SETTLEMENT_BASIS_V1"),
        ("2026-08", "shopee", "shop-2", "SETTLEMENT_BASIS_V1"),
    ]
    assert all(commit is False for _, commit in upserts)


@pytest.mark.asyncio
async def test_lock_v2_profit_basis_does_not_lock_labor_allocations():
    """锁定利润基数不再连带锁死人力成本分摊。

    锁定边界已收敛：
    - 锁利润基数 = 冻结「这个月这家店赚多少钱」；
    - 锁人力成本分摊 = 冻结「这个月这些人的钱怎么分」，
      统一由「工资单确认」负责（PayrollConfirmationService）。

    以前两者绑在一起，导致「锁了基数就再也改不了分摊」，重算成本极高。
    """

    class _ScalarRows:
        def __init__(self, rows):
            self._rows = rows

        def scalar_one_or_none(self):
            return self._rows[0] if self._rows else None

        def scalars(self):
            return self

        def all(self):
            return self._rows

        def first(self):
            return self._rows[0] if self._rows else None

    basis = SimpleNamespace(
        period_month="2026-08",
        platform_code="shopee",
        shop_id="shop-1",
        basis_version="SETTLEMENT_BASIS_V1",
        profit_basis_amount=500,
        is_locked=False,
    )
    allocation = SimpleNamespace(pre_commission_locked_at=None)
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[_ScalarRows([basis]), _ScalarRows([allocation])]
    )
    service = ProfitBasisService(db)

    await service.lock_profit_basis_snapshot(
        year_month="2026-08",
        platform_code="shopee",
        shop_id="shop-1",
        basis_version="SETTLEMENT_BASIS_V1",
    )

    assert basis.is_locked is True
    assert allocation.pre_commission_locked_at is None


@pytest.mark.asyncio
async def test_lock_profit_basis_snapshots_for_assignments_builds_then_locks_each_shop_once(
    monkeypatch,
):
    service = ProfitBasisService(AsyncMock())
    built = []
    upserted = []
    locked = []

    async def fake_build(year_month, platform_code, shop_id, basis_version=None):
        built.append((year_month, platform_code, shop_id, basis_version))
        return {
            "period_month": year_month,
            "platform_code": platform_code.lower(),
            "shop_id": shop_id,
            "basis_version": basis_version or "SETTLEMENT_BASIS_V1",
        }

    async def fake_upsert(payload, *, commit=True):
        upserted.append((payload, commit))
        return payload

    async def fake_lock(
        *, year_month, platform_code, shop_id, basis_version=None, commit=True
    ):
        locked.append((year_month, platform_code, shop_id, basis_version, commit))
        return {"shop_id": shop_id, "is_locked": True}

    monkeypatch.setattr(service, "build_profit_basis", fake_build)
    monkeypatch.setattr(service, "upsert_profit_basis_snapshot", fake_upsert)
    monkeypatch.setattr(service, "lock_profit_basis_snapshot", fake_lock)

    result = await service.lock_profit_basis_snapshots_for_assignments(
        year_month="2025-07",
        assignments=[
            SimpleNamespace(platform_code="Shopee", shop_id="shop-1"),
            SimpleNamespace(platform_code="shopee", shop_id="shop-1"),
            SimpleNamespace(platform_code="TikTok", shop_id="shop-2"),
        ],
        basis_version="SETTLEMENT_BASIS_V1",
        commit=False,
    )

    assert built == [
        ("2025-07", "shopee", "shop-1", "SETTLEMENT_BASIS_V1"),
        ("2025-07", "tiktok", "shop-2", "SETTLEMENT_BASIS_V1"),
    ]
    assert [item[1] for item in upserted] == [False, False]
    assert locked == [
        ("2025-07", "shopee", "shop-1", "SETTLEMENT_BASIS_V1", False),
        ("2025-07", "tiktok", "shop-2", "SETTLEMENT_BASIS_V1", False),
    ]
    assert result == [
        {"shop_id": "shop-1", "is_locked": True},
        {"shop_id": "shop-2", "is_locked": True},
    ]


@pytest.mark.asyncio
async def test_build_profit_basis_reads_operating_costs_without_soft_deleted_rows(
    monkeypatch,
):
    """店铺费用取自费用管理的经营成本表，已删除的行不计入。"""
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(db_arg, year_month):
        return {
            "shopee|shop-1": {
                "monthly_sales": 10000,
                "monthly_profit": 4000,
                "achievement_rate": 80,
            }
        }

    async def fake_execute(stmt, params=None):
        sql = str(stmt)
        assert "a_class.operating_costs" in sql
        assert "deleted_at IS NULL" in sql
        assert params["year_month"] == "2026-04"
        assert params["platform_code"] == "Shopee"
        assert params["shop_id"] == "shop-1"
        return _MockMappingsResult([{"a_class_cost_amount": Decimal("24023")}])

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    db.execute = AsyncMock(side_effect=fake_execute)

    basis = await service.build_profit_basis(
        year_month="2026-04",
        platform_code="Shopee",
        shop_id="shop-1",
    )

    assert basis["orders_profit_amount"] == pytest.approx(4000)
    assert basis["a_class_cost_amount"] == pytest.approx(24023)
    assert basis["profit_basis_amount"] == pytest.approx(-20023)


@pytest.mark.asyncio
async def test_build_profit_basis_clamps_negative_basis_to_zero_distributable(
    monkeypatch,
):
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(db_arg, year_month):
        return {
            "shopee|shop-1": {
                "monthly_sales": 8000,
                "monthly_profit": 500,
                "achievement_rate": 75,
            }
        }

    async def fake_load_other_cost(*_args, **_kwargs):
        return 1200.0

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_other_a_class_cost_amount", fake_load_other_cost
    )

    basis = await service.build_profit_basis(
        year_month="2026-03",
        platform_code="Shopee",
        shop_id="shop-1",
    )

    assert basis["profit_basis_amount"] == pytest.approx(-700)
    assert service.calculate_distributable_amount(
        profit_basis_amount=basis["profit_basis_amount"],
        distribution_ratio=0.4,
    ) == pytest.approx(0)


@pytest.mark.asyncio
async def test_build_profit_basis_returns_zero_when_shop_metrics_missing(monkeypatch):
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(db_arg, year_month):
        return {}

    async def fake_load_other_cost(*_args, **_kwargs):
        return 0.0

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_other_a_class_cost_amount", fake_load_other_cost
    )

    basis = await service.build_profit_basis(
        year_month="2026-03",
        platform_code="Shopee",
        shop_id="shop-missing",
    )

    assert basis["orders_profit_amount"] == pytest.approx(0)
    assert basis["a_class_cost_amount"] == pytest.approx(0)
    assert basis["profit_basis_amount"] == pytest.approx(0)


@pytest.mark.asyncio
async def test_load_shop_operating_profit_rows_is_the_single_money_reader(monkeypatch):
    """金额口径的唯一读法：订单利润 − 费用管理该店当月成本（不含人力）。

    三件事必须同时成立：
    1. 经营利润 = 订单利润 − 店铺费用；
    2. 费用没录时按 0 计算，但 ``cost_recorded`` 显式标出来；
    3. 有费用、当月没订单的店也要出现（费用是真实发生的）。
    """
    db = AsyncMock()
    service = ProfitBasisService(db)

    async def fake_load_shop_metrics(_db_arg, _year_month):
        return {
            "shopee|shop-1": {"monthly_profit": 4000},
            "tiktok|shop-2": {"monthly_profit": 100},
        }

    async def fake_load_operating_costs(*_args, **_kwargs):
        return {
            "shopee|shop-1": {"amount": 1500.0, "recorded": True},
            "tiktok|shop-3": {"amount": 300.0, "recorded": True},
        }

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        fake_load_shop_metrics,
    )
    monkeypatch.setattr(
        service, "_load_operating_costs_by_shop", fake_load_operating_costs
    )

    rows = await service.load_shop_operating_profit_rows("2026-11")

    assert rows["shopee|shop-1"]["operating_profit_amount"] == pytest.approx(2500)
    assert rows["shopee|shop-1"]["operating_cost_amount"] == pytest.approx(1500)
    assert rows["shopee|shop-1"]["cost_recorded"] is True
    # 费用没录 ⇒ 成本按 0，经营利润偏高，但显式标记出来提示补录
    assert rows["tiktok|shop-2"]["operating_cost_amount"] == pytest.approx(0)
    assert rows["tiktok|shop-2"]["cost_recorded"] is False
    # 有费用、当月没订单的店也要出现
    assert rows["tiktok|shop-3"]["orders_profit_amount"] == pytest.approx(0)
    assert rows["tiktok|shop-3"]["operating_profit_amount"] == pytest.approx(-300)
    assert rows["tiktok|shop-3"]["cost_recorded"] is True


@pytest.mark.asyncio
async def test_upsert_profit_basis_snapshot_creates_new_snapshot():
    db = AsyncMock()
    added = []
    db.add = lambda row: added.append(row)
    service = ProfitBasisService(db)

    db.execute = AsyncMock(return_value=_MockMappingsResult([]))

    payload = {
        "period_month": "2026-03",
        "platform_code": "shopee",
        "shop_id": "shop-1",
        "orders_profit_amount": 4000.0,
        "a_class_cost_amount": 1500.0,
        "b_class_cost_amount": 0.0,
        "profit_basis_amount": 2500.0,
        "basis_version": "A_ONLY_V1",
    }

    result = await service.upsert_profit_basis_snapshot(payload)

    assert result == payload
    assert len(added) == 2
    assert isinstance(added[0], DimFiscalCalendar)
    assert added[0].period_code == "2026-03"
    assert getattr(added[1], "period_month") == "2026-03"
    assert getattr(added[1], "shop_id") == "shop-1"
    assert db.commit.await_count == 2


@pytest.mark.asyncio
async def test_upsert_profit_basis_snapshot_updates_existing_snapshot():
    db = AsyncMock()
    db.add = lambda row: None
    service = ProfitBasisService(db)

    existing = SimpleNamespace(
        period_month="2026-03",
        platform_code="shopee",
        shop_id="shop-1",
        orders_profit_amount=100.0,
        a_class_cost_amount=50.0,
        b_class_cost_amount=0.0,
        profit_basis_amount=50.0,
        basis_version="A_ONLY_V1",
    )
    db.execute = AsyncMock(return_value=_MockMappingsResult([existing]))

    payload = {
        "period_month": "2026-03",
        "platform_code": "shopee",
        "shop_id": "shop-1",
        "orders_profit_amount": 4000.0,
        "a_class_cost_amount": 1500.0,
        "b_class_cost_amount": 0.0,
        "profit_basis_amount": 2500.0,
        "basis_version": "A_ONLY_V1",
    }

    result = await service.upsert_profit_basis_snapshot(payload)

    assert result == payload
    assert existing.orders_profit_amount == pytest.approx(4000.0)
    assert existing.a_class_cost_amount == pytest.approx(1500.0)
    assert existing.profit_basis_amount == pytest.approx(2500.0)
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_upsert_profit_basis_snapshot_rejects_locked_snapshot_overwrite():
    db = AsyncMock()
    service = ProfitBasisService(db)
    existing = SimpleNamespace(
        period_month="2026-03",
        platform_code="shopee",
        shop_id="shop-1",
        orders_profit_amount=100.0,
        a_class_cost_amount=50.0,
        b_class_cost_amount=0.0,
        profit_basis_amount=50.0,
        basis_version="A_ONLY_V1",
        is_locked=True,
    )
    db.execute = AsyncMock(return_value=_MockMappingsResult([existing]))
    payload = {
        "period_month": "2026-03",
        "platform_code": "shopee",
        "shop_id": "shop-1",
        "orders_profit_amount": 4000.0,
        "a_class_cost_amount": 1500.0,
        "b_class_cost_amount": 0.0,
        "profit_basis_amount": 2500.0,
        "basis_version": "A_ONLY_V1",
    }

    with pytest.raises(ValueError, match="locked"):
        await service.upsert_profit_basis_snapshot(payload)

    assert existing.profit_basis_amount == pytest.approx(50.0)
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_locked_profit_basis_accepts_equivalent_decimal_money_values():
    db = AsyncMock()
    service = ProfitBasisService(db)
    existing = SimpleNamespace(
        period_month="2026-03",
        platform_code="shopee",
        shop_id="shop-1",
        orders_profit_amount=Decimal("4000.10"),
        a_class_cost_amount=Decimal("1500.20"),
        b_class_cost_amount=Decimal("0.00"),
        profit_basis_amount=Decimal("2499.90"),
        basis_version="SETTLEMENT_BASIS_V1",
        is_locked=True,
    )
    db.execute = AsyncMock(return_value=_MockMappingsResult([existing]))

    payload = {
        "period_month": "2026-03",
        "platform_code": "shopee",
        "shop_id": "shop-1",
        "orders_profit_amount": 4000.10,
        "a_class_cost_amount": 1500.20,
        "b_class_cost_amount": 0.0,
        "profit_basis_amount": 2499.90,
        "basis_version": "SETTLEMENT_BASIS_V1",
    }

    result = await service.upsert_profit_basis_snapshot(payload)

    assert result == payload
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_lock_profit_basis_snapshot_marks_existing_basis_locked():
    db = AsyncMock()
    db.commit = AsyncMock()
    existing = SimpleNamespace(
        period_month="2026-03",
        platform_code="shopee",
        shop_id="shop-1",
        basis_version="A_ONLY_V1",
        profit_basis_amount=2500.0,
        is_locked=False,
    )
    db.execute = AsyncMock(return_value=_MockMappingsResult([existing]))

    result = await ProfitBasisService(db).lock_profit_basis_snapshot(
        year_month="2026-03",
        platform_code="shopee",
        shop_id="shop-1",
    )

    assert existing.is_locked is True
    assert result["is_locked"] is True
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_ensure_fiscal_period_exists_creates_missing_period():
    db = AsyncMock()
    added = []
    db.add = lambda row: added.append(row)
    service = ProfitBasisService(db)

    db.execute = AsyncMock(return_value=_MockMappingsResult([]))

    await service.ensure_fiscal_period_exists("2026-04")

    assert len(added) == 1
    assert isinstance(added[0], DimFiscalCalendar)
    assert added[0].period_code == "2026-04"
    assert added[0].period_year == 2026
    assert added[0].period_month == 4
    assert added[0].start_date.isoformat() == "2026-04-01"
    assert added[0].end_date.isoformat() == "2026-04-30"
    assert added[0].status == "open"
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_upsert_profit_basis_snapshot_ensures_period_before_insert():
    db = AsyncMock()
    added = []
    db.add = lambda row: added.append(row)
    service = ProfitBasisService(db)

    def _execute_side_effect(stmt, *args, **kwargs):
        sql = str(stmt)
        if "FROM core.dim_fiscal_calendar" in sql:
            return _MockMappingsResult([])
        if "FROM finance.shop_profit_basis" in sql:
            return _MockMappingsResult([])
        raise AssertionError(f"unexpected SQL: {sql}")

    db.execute = AsyncMock(side_effect=_execute_side_effect)

    payload = {
        "period_month": "2026-04",
        "platform_code": "shopee",
        "shop_id": "shop-1",
        "orders_profit_amount": 0.0,
        "a_class_cost_amount": 0.0,
        "b_class_cost_amount": 0.0,
        "profit_basis_amount": 0.0,
        "basis_version": "A_ONLY_V1",
    }

    await service.upsert_profit_basis_snapshot(payload)

    assert len(added) == 2
    assert isinstance(added[0], DimFiscalCalendar)
    assert added[0].period_code == "2026-04"
    assert getattr(added[1], "period_month") == "2026-04"
    assert getattr(added[1], "shop_id") == "shop-1"
    assert db.commit.await_count == 2


@pytest.mark.asyncio
async def test_upsert_profit_basis_snapshot_can_join_outer_settlement_transaction():
    db = AsyncMock()
    db.add = lambda _row: None
    service = ProfitBasisService(db)
    db.execute = AsyncMock(return_value=_MockMappingsResult([]))
    payload = {
        "period_month": "2026-04",
        "platform_code": "shopee",
        "shop_id": "shop-1",
        "orders_profit_amount": 0.0,
        "a_class_cost_amount": 0.0,
        "b_class_cost_amount": 0.0,
        "profit_basis_amount": 0.0,
        "basis_version": "A_ONLY_V1",
    }

    await service.upsert_profit_basis_snapshot(payload, commit=False)

    assert db.commit.await_count == 0
