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


def _fake_profit_basis_service(*, operating_rows=None):
    """构造一个 ProfitBasisService 替身。

    ``operating_rows``：当月每家店的**经营利润**（订单利润 − 店铺费用，
    不含人力成本）。这是金额口径的唯一读法（实时算，没有快照、没有锁定）。
    """

    class _FakeProfitBasisService:
        def __init__(self, db):
            self.db = db

        async def load_shop_operating_profit_rows(self, year_month):
            return dict(operating_rows or {})

    return _FakeProfitBasisService


def test_shop_profit_statistics_uses_realtime_operating_profit():
    """金额口径 = 店铺经营利润（实时算），统计页与结算预览、工资单同源。"""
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

    domain_module.ProfitBasisService = _fake_profit_basis_service(
        operating_rows={
            "shopee|s1": {
                "orders_profit_amount": 2000.0,
                "operating_cost_amount": 500.0,
                "operating_profit_amount": 1500.0,
                "cost_recorded": True,
            }
        },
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
    # 金额口径 = 店铺经营利润（订单利润 − 店铺费用，不含人力成本）
    assert row["profit_basis_amount"] == 1500.0
    assert row["orders_profit_amount"] == 2000.0
    assert row["operating_cost_amount"] == 500.0
    assert row["cost_recorded"] is True
    assert row["allocatable_profit_amount"] == 1200.0
    assert row["estimated_total_commission"] == 120.0
    # 旧口径的字段不得再出现（快照 / 参考值 / 锁定状态）
    for legacy_field in (
        "profit_basis_available",
        "profit_basis_locked",
        "profit_basis_reference_amount",
        "cost_status",
        "basis_version",
        "pre_commission_labor_cost_amount",
        "other_a_class_cost_amount",
        "a_class_cost_amount",
    ):
        assert legacy_field not in row, f"旧口径字段仍然下发：{legacy_field}"


def test_shop_profit_statistics_marks_missing_cost_instead_of_reporting_zero_profit():
    """该店当月没有费用行 ⇒ 成本按 0 计算，并标记「费用未录入」。

    「费用未录入」**不是**提成为 0 的原因：订单利润为正时提成照样有。
    """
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

    domain_module.ProfitBasisService = _fake_profit_basis_service(operating_rows={})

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
    assert row["profit_basis_amount"] == 0.0
    assert row["cost_recorded"] is False
    assert row["allocatable_profit_amount"] == 0.0
    assert row["estimated_total_commission"] == 0.0
    # 原因说的是「经营利润为 0」，不是「快照没生成」
    assert "经营利润为 0" in (row["commission_zero_reason"] or "")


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

        async def load_shop_operating_profit_rows(self, year_month):
            return {
                "shopee|s_neg": {
                    "orders_profit_amount": -1000.0,
                    "operating_cost_amount": 0.0,
                    "operating_profit_amount": -1000.0,
                    "cost_recorded": True,
                }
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


def test_load_profit_basis_map_returns_operating_profit_per_shop():
    """金额口径 = 店铺经营利润（实时算）：订单利润 − 店铺费用（不含人力成本）。

    没有数据的店也要出现（金额 0、``cost_recorded=False``）——
    页面永远有数，运营不用等月结跑批。
    """
    module = _load_module()
    domain_module = module.domain_module
    db = AsyncMock()

    domain_module.ProfitBasisService = _fake_profit_basis_service(
        operating_rows={
            "shopee|s1": {
                "orders_profit_amount": 2000.0,
                "operating_cost_amount": 500.0,
                "operating_profit_amount": 1500.0,
                "cost_recorded": True,
            }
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

    shop = result["shopee|s1"]
    assert shop["profit_basis_amount"] == 1500.0
    assert shop["orders_profit_amount"] == 2000.0
    assert shop["operating_cost_amount"] == 500.0
    assert shop["cost_recorded"] is True

    missing_shop = result["shopee|s2"]
    assert missing_shop["profit_basis_amount"] == 0.0
    assert missing_shop["cost_recorded"] is False
    for legacy_field in (
        "profit_basis_reference_amount",
        "profit_basis_available",
        "cost_status",
        "basis_version",
        "pre_commission_labor_cost_amount",
    ):
        assert legacy_field not in missing_shop, f"旧口径字段仍然下发：{legacy_field}"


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
