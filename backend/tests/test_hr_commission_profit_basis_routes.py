import asyncio
import importlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.fixture(autouse=True)
def use_v2_profit_basis_policy(monkeypatch):
    async def resolve_v2_version(*_args, **_kwargs):
        return "SETTLEMENT_BASIS_V1"

    monkeypatch.setattr(
        "backend.services.labor_cost_policy_service.LaborCostPolicyService.get_profit_basis_version",
        resolve_v2_version,
    )


class _ScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _TupleResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


def _load_module():
    return importlib.import_module("backend.routers.hr_commission")


def _body(resp):
    return json.loads(resp.body.decode("utf-8"))


def _fake_profit_basis_service(
    *,
    snapshot_rows=None,
    estimate=None,
    estimate_calls=None,
):
    """构造一个 ProfitBasisService 替身。

    ``snapshot_rows``：当月快照行（金额口径）。
    ``estimate``：现场估算（**只做参考值**，不参与金额）。
    """

    class _FakeProfitBasisService:
        def __init__(self, db):
            self.db = db

        async def load_current_basis_rows(self, year_month):
            return dict(snapshot_rows or {})

        async def build_profit_basis(
            self, year_month, platform_code, shop_id, basis_version="A_ONLY_V1"
        ):
            if estimate_calls is not None:
                estimate_calls.append((platform_code, shop_id))
            payload = dict(estimate or {})
            payload.setdefault("period_month", year_month)
            payload.setdefault("platform_code", platform_code)
            payload.setdefault("shop_id", shop_id)
            payload.setdefault("basis_version", basis_version)
            return payload

    return _FakeProfitBasisService


def test_shop_profit_statistics_uses_snapshot_as_single_money_basis():
    """金额口径只认快照行（SSOT）：统计页与结算预览、工资单同源。"""
    module = _load_module()
    domain_module = module.domain_module
    db = AsyncMock()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    current_user = SimpleNamespace(user_id=1)

    shop_row = SimpleNamespace(
        platform="shopee",
        store_name="Shop A",
        platform_shop_id="s1",
        shop_account_id="s1",
        shop_id="s1",
        account_id="s1",
        enabled=True,
    )
    config_row = SimpleNamespace(
        platform_code="shopee", shop_id="s1", allocatable_profit_rate=0.8
    )
    assign_row = SimpleNamespace(
        employee_code="E001",
        platform_code="shopee",
        shop_id="s1",
        commission_ratio=0.1,
        status="active",
        year_month="2026-04",
    )

    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult([shop_row]),
            _ScalarResult([config_row]),
            _ScalarResult([assign_row]),
            _ScalarResult([]),
            # 店铺级考核状态（PerformanceScore）
            _ScalarResult([]),
        ]
    )
    domain_module.load_shop_monthly_metrics = AsyncMock(
        return_value={
            "shopee|s1": {
                "monthly_sales": 10000.0,
                "monthly_profit": 2000.0,
                "achievement_rate": 80.0,
            }
        }
    )

    estimate_calls = []
    domain_module.ProfitBasisService = _fake_profit_basis_service(
        snapshot_rows={
            "shopee|s1": {
                "profit_basis_amount": 1500.0,
                "orders_profit_amount": 2000.0,
                "a_class_cost_amount": 500.0,
                "other_a_class_cost_amount": 350.0,
                "pre_commission_labor_cost_amount": 150.0,
                "basis_version": "SETTLEMENT_BASIS_V1",
                "cost_status": "ready",
                "is_locked": True,
            }
        },
        estimate={
            "orders_profit_amount": 9999.0,
            "a_class_cost_amount": 0.0,
            "other_a_class_cost_amount": 0.0,
            "pre_commission_labor_cost_amount": 0.0,
            "profit_basis_amount": 9999.0,
            "basis_version": "SETTLEMENT_BASIS_V1",
            "cost_status": "projected",
        },
        estimate_calls=estimate_calls,
    )

    class _FakeIncomeCalculationService:
        def __init__(self, db):
            self.db = db

        async def build_settlement_preview(self, year_month):
            return {"year_month": year_month, "employees": []}

    domain_module.HRIncomeCalculationService = _FakeIncomeCalculationService

    resp = asyncio.run(
        domain_module.get_shop_profit_statistics(
            request=request,
            month="2026-04",
            db=db,
            current_user=current_user,
        )
    )

    body = _body(resp)
    row = body["data"][0]
    assert row["monthly_profit"] == 2000.0
    # 金额口径 = 快照行
    assert row["profit_basis_amount"] == 1500.0
    assert row["profit_basis_available"] is True
    assert row["profit_basis_locked"] is True
    assert row["a_class_cost_amount"] == 500.0
    assert row["other_a_class_cost_amount"] == 350.0
    assert row["pre_commission_labor_cost_amount"] == 150.0
    assert row["basis_version"] == "SETTLEMENT_BASIS_V1"
    assert row["allocatable_profit_amount"] == 1200.0
    assert row["estimated_total_commission"] == 120.0
    # 有快照行时不再调用现场估算
    assert estimate_calls == []


def test_shop_profit_statistics_without_snapshot_keeps_money_at_zero():
    """本月还没生成快照 ⇒ 金额为 0，估算只做参考值，并说清真实原因。"""
    module = _load_module()
    domain_module = module.domain_module
    db = AsyncMock()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    current_user = SimpleNamespace(user_id=1)

    shop_row = SimpleNamespace(
        platform="shopee",
        store_name="Shop A",
        platform_shop_id="s1",
        shop_account_id="s1",
        shop_id="s1",
        account_id="s1",
        enabled=True,
    )
    config_row = SimpleNamespace(
        platform_code="shopee", shop_id="s1", allocatable_profit_rate=0.8
    )
    assign_row = SimpleNamespace(
        employee_code="E001",
        platform_code="shopee",
        shop_id="s1",
        commission_ratio=0.1,
        status="active",
        year_month="2026-04",
    )

    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult([shop_row]),
            _ScalarResult([config_row]),
            _ScalarResult([assign_row]),
            _ScalarResult([]),
            _ScalarResult([]),
        ]
    )
    domain_module.load_shop_monthly_metrics = AsyncMock(
        return_value={
            "shopee|s1": {
                "monthly_sales": 10000.0,
                "monthly_profit": 2000.0,
                "achievement_rate": 80.0,
            }
        }
    )

    estimate_calls = []
    domain_module.ProfitBasisService = _fake_profit_basis_service(
        snapshot_rows={},
        estimate={
            "orders_profit_amount": 2000.0,
            "a_class_cost_amount": 500.0,
            "other_a_class_cost_amount": 350.0,
            "pre_commission_labor_cost_amount": 150.0,
            "profit_basis_amount": 1500.0,
            "basis_version": "SETTLEMENT_BASIS_V1",
            "cost_status": "projected",
        },
        estimate_calls=estimate_calls,
    )

    class _FakeIncomeCalculationService:
        def __init__(self, db):
            self.db = db

        async def build_settlement_preview(self, year_month):
            return {"year_month": year_month, "employees": []}

    domain_module.HRIncomeCalculationService = _FakeIncomeCalculationService

    resp = asyncio.run(
        domain_module.get_shop_profit_statistics(
            request=request,
            month="2026-04",
            db=db,
            current_user=current_user,
        )
    )

    row = _body(resp)["data"][0]
    # 金额口径 = 0（本月没结算），参考值保留估算
    assert row["profit_basis_amount"] == 0.0
    assert row["profit_basis_reference_amount"] == 1500.0
    assert row["profit_basis_available"] is False
    assert row["profit_basis_locked"] is False
    assert row["allocatable_profit_amount"] == 0.0
    assert row["estimated_total_commission"] == 0.0
    assert row["cost_status"] == "missing_snapshot"
    # 原因必须说「快照没生成」，而不是误导性的「结算利润为 0」
    assert "快照尚未生成" in (row["commission_zero_reason"] or "")
    assert estimate_calls == [("shopee", "s1")]


def test_shop_profit_statistics_uses_active_operating_stores_and_preserves_month_assignments():
    from pathlib import Path

    source = Path("backend/domains/business/routers/hr_commission.py").read_text(
        encoding="utf-8"
    )
    start = source.index("async def get_shop_profit_statistics")
    end = source.index("async def get_annual_profit_statistics", start)
    section = source[start:end]

    assert 'ShopAccount.business_role == "operating_store"' in section
    assert "assigned_shop_keys" in section


def test_shop_profit_statistics_floors_negative_profit_basis_for_estimated_commission():
    module = _load_module()
    domain_module = module.domain_module
    db = AsyncMock()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    current_user = SimpleNamespace(user_id=1)

    shop_row = SimpleNamespace(
        platform="shopee",
        store_name="Shop Negative",
        platform_shop_id="s_neg",
        shop_account_id="s_neg",
        shop_id="s_neg",
        account_id="s_neg",
        enabled=True,
    )
    config_row = SimpleNamespace(
        platform_code="shopee", shop_id="s_neg", allocatable_profit_rate=0.25
    )
    assign_row = SimpleNamespace(
        employee_code="E_NEG",
        platform_code="shopee",
        shop_id="s_neg",
        commission_ratio=0.25,
        status="active",
        year_month="2026-04",
    )

    db.execute = AsyncMock(
        side_effect=[
            _ScalarResult([shop_row]),
            _ScalarResult([config_row]),
            _ScalarResult([assign_row]),
            _ScalarResult([]),
            # 店铺级考核状态（PerformanceScore）
            _ScalarResult([]),
        ]
    )
    domain_module.load_shop_monthly_metrics = AsyncMock(
        return_value={
            "shopee|s_neg": {
                "monthly_sales": 1000.0,
                "monthly_profit": -1000.0,
                "achievement_rate": 80.0,
            }
        }
    )

    class _FakeProfitBasisService:
        def __init__(self, db):
            self.db = db

        async def load_current_basis_rows(self, year_month):
            return {
                "shopee|s_neg": {
                    "profit_basis_amount": -1000.0,
                    "orders_profit_amount": -1000.0,
                    "a_class_cost_amount": 0.0,
                    "other_a_class_cost_amount": 0.0,
                    "pre_commission_labor_cost_amount": 0.0,
                    "basis_version": "SETTLEMENT_BASIS_V1",
                    "cost_status": "ready",
                    "is_locked": True,
                }
            }

        async def build_profit_basis(
            self, year_month, platform_code, shop_id, basis_version="A_ONLY_V1"
        ):
            return {
                "period_month": year_month,
                "platform_code": platform_code,
                "shop_id": shop_id,
                "orders_profit_amount": -1000.0,
                "a_class_cost_amount": 0.0,
                "profit_basis_amount": -1000.0,
                "basis_version": basis_version,
            }

    domain_module.ProfitBasisService = _FakeProfitBasisService

    class _FakeIncomeCalculationService:
        def __init__(self, db):
            self.db = db

        async def build_settlement_preview(self, year_month):
            return {"year_month": year_month, "employees": []}

    domain_module.HRIncomeCalculationService = _FakeIncomeCalculationService

    resp = asyncio.run(
        domain_module.get_shop_profit_statistics(
            request=request,
            month="2026-04",
            db=db,
            current_user=current_user,
        )
    )

    row = _body(resp)["data"][0]
    assert row["profit_basis_amount"] == -1000.0
    assert row["allocatable_profit_amount"] == 0.0
    assert row["estimated_total_commission"] == 0.0


def test_load_profit_basis_map_separates_money_basis_from_reference_value():
    """金额口径 = 快照行；没有快照行时金额为 0，估算只作为参考值。"""
    module = _load_module()
    domain_module = module.domain_module
    db = AsyncMock()

    domain_module.ProfitBasisService = _fake_profit_basis_service(
        snapshot_rows={
            "shopee|s1": {
                "profit_basis_amount": 1500.0,
                "orders_profit_amount": 2000.0,
                "a_class_cost_amount": 500.0,
                "other_a_class_cost_amount": 350.0,
                "pre_commission_labor_cost_amount": 150.0,
                "basis_version": "SETTLEMENT_BASIS_V1",
                "cost_status": "ready",
                "is_locked": False,
            }
        },
        estimate={
            "orders_profit_amount": 2000.0,
            "a_class_cost_amount": 500.0,
            "other_a_class_cost_amount": 350.0,
            "pre_commission_labor_cost_amount": 150.0,
            "profit_basis_amount": 1500.0,
            "basis_version": "SETTLEMENT_BASIS_V1",
            "cost_status": "projected",
        },
    )

    result = asyncio.run(
        domain_module._load_profit_basis_map(
            db,
            "2026-04",
            [
                {"platform_code": "shopee", "shop_id": "s1"},
                {"platform_code": "shopee", "shop_id": "s2"},
            ],
        )
    )

    # 有快照的店：金额口径 = 快照金额，未锁定只影响状态
    locked_shop = result["shopee|s1"]
    assert locked_shop["profit_basis_amount"] == 1500.0
    assert locked_shop["profit_basis_reference_amount"] == 1500.0
    assert locked_shop["profit_basis_available"] is True
    assert locked_shop["is_locked"] is False
    assert locked_shop["orders_profit_amount"] == 2000.0
    assert locked_shop["a_class_cost_amount"] == 500.0
    assert locked_shop["other_a_class_cost_amount"] == 350.0
    assert locked_shop["pre_commission_labor_cost_amount"] == 150.0
    assert locked_shop["cost_status"] == "ready"

    # 没有快照的店：金额口径 = 0，估算只做参考值
    missing_shop = result["shopee|s2"]
    assert missing_shop["profit_basis_amount"] == 0.0
    assert missing_shop["profit_basis_reference_amount"] == 1500.0
    assert missing_shop["profit_basis_available"] is False
    assert missing_shop["cost_status"] == "missing_snapshot"


def test_list_employee_performance_reads_english_columns():
    module = _load_module()
    db = AsyncMock()
    perf = SimpleNamespace(
        id=1,
        employee_code="EMP001",
        year_month="2025-01",
        actual_sales=1000.0,
        achievement_rate=0.8,
        performance_score=88.0,
        calculated_at="2025-01-31T00:00:00",
    )

    async def _execute(stmt, params=None):
        return _ScalarResult([perf])

    db.execute = AsyncMock(side_effect=_execute)

    resp = asyncio.run(
        module.list_employee_performance(
            employee_code=None,
            year_month="2025-01",
            page=1,
            page_size=20,
            db=db,
        )
    )

    assert len(resp) == 1
    assert resp[0].employee_code == "EMP001"
    assert float(resp[0].actual_sales) == 1000.0
    assert float(resp[0].performance_score) == 88.0


def test_list_employee_commissions_reads_english_columns():
    module = _load_module()
    db = AsyncMock()
    comm = SimpleNamespace(
        id=2,
        employee_code="EMP002",
        year_month="2025-01",
        sales_amount=2000.0,
        commission_amount=300.0,
        commission_rate=0.15,
        calculated_at="2025-01-31T00:00:00",
    )

    async def _execute(stmt, params=None):
        return _ScalarResult([comm])

    db.execute = AsyncMock(side_effect=_execute)

    resp = asyncio.run(
        module.list_employee_commissions(
            employee_code=None,
            year_month="2025-01",
            page=1,
            page_size=20,
            db=db,
        )
    )

    assert len(resp) == 1
    assert resp[0].employee_code == "EMP002"
    assert float(resp[0].sales_amount) == 2000.0
    assert float(resp[0].commission_amount) == 300.0
