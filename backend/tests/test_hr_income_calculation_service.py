"""
HRIncomeCalculationService 基础单测
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modules.core.db import (
    AttendanceRecord,
    EmployeeCommission,
    EmployeePerformance,
    EmployeePerformanceAdjustment,
    EmployeePerformanceInput,
    SalaryStructure,
    EmployeeShopAssignment,
    PerformanceScore,
    ShopAccount,
    ShopCommissionConfig,
    ShopProfitBasis,
)
from backend.services.hr_income_calculation_service import HRIncomeCalculationService


class _MockResult:
    def __init__(self, rows=None, scalar_value=None, mapping_rows=None):
        self._rows = rows or []
        self._scalar_value = scalar_value
        self._mapping_rows = mapping_rows or []

    def scalars(self):
        return self

    def all(self):
        return self._mapping_rows or self._rows

    def mappings(self):
        return self

    def first(self):
        return self._mapping_rows[0] if self._mapping_rows else None

    def scalar_one_or_none(self):
        return self._scalar_value

    def scalar_one(self):
        return self._scalar_value


def test_calculate_month_no_assignments():
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_MockResult(rows=[]))
    service = HRIncomeCalculationService(db=db)

    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["year_month"] == "2026-03"
    assert result["employee_count"] == 0
    assert result["commission_upserts"] == 0
    assert result["performance_upserts"] == 0


def test_calculate_month_skips_assignment_outside_formal_shop_scope():
    assignment = SimpleNamespace(
        employee_code="E_PARTIAL",
        platform_code="Shopee",
        shop_id="S_PARTIAL",
        commission_ratio=0.1,
        status="active",
        year_month="2026-03",
    )
    db = AsyncMock()

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity in {EmployeePerformanceInput, SalaryStructure}:
                return _MockResult(rows=[])
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    db.add = AsyncMock()
    db.commit = AsyncMock()

    result = asyncio.run(
        HRIncomeCalculationService(db=db).calculate_month(
            "2026-03",
            eligible_shop_keys={"shopee|S_FORMAL"},
        )
    )

    assert result["employee_count"] == 0
    assert result["commission_upserts"] == 0
    assert result["performance_upserts"] == 0
    assert result["formal_employee_codes"] == []
    db.add.assert_not_called()


def test_calculate_month_creates_personal_only_performance_without_commission():
    db = AsyncMock()
    added = []
    input_row = SimpleNamespace(
        employee_code="E_PERSONAL",
        year_month="2026-03",
        metric_code="quality",
        metric_direction="up",
        target_value=100.0,
        achieved_value=80.0,
        max_score=50.0,
        manual_score_enabled=False,
        manual_score_value=None,
        status="active",
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[])
            if entity is EmployeePerformanceInput:
                return _MockResult(rows=[input_row])
            if entity in {AttendanceRecord, EmployeePerformanceAdjustment}:
                return _MockResult(rows=[])
            if entity is SalaryStructure:
                return _MockResult(rows=[])
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    result = asyncio.run(HRIncomeCalculationService(db=db).calculate_month("2026-03"))

    assert result["employee_count"] == 1
    assert result["commission_upserts"] == 0
    performance = next(item for item in added if isinstance(item, EmployeePerformance))
    assert performance.employee_code == "E_PERSONAL"
    assert performance.actual_sales == 0.0
    assert performance.achievement_rate == 0.0
    assert performance.performance_score == pytest.approx(40.0)
    assert performance.performance_source_type == "personal_inputs"


def test_calculate_month_marks_salary_only_employee_pending_without_shop_assignment():
    db = AsyncMock()
    added = []
    salary = SimpleNamespace(employee_code="E_SALARY", status="active")

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[])
            if entity is EmployeePerformanceInput:
                return _MockResult(rows=[])
            if entity is SalaryStructure:
                return _MockResult(rows=[salary])
            if entity in {AttendanceRecord, EmployeePerformanceAdjustment}:
                return _MockResult(rows=[])
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    result = asyncio.run(HRIncomeCalculationService(db=db).calculate_month("2026-03"))

    assert result["employee_count"] == 1
    assert result["commission_upserts"] == 0
    performance = next(item for item in added if isinstance(item, EmployeePerformance))
    assert performance.performance_score is None
    # 没有店铺归属、也没有个人绩效录入 => 明确「不参与考核」，不阻断整月结算
    assert performance.calculation_status == "not_participating"
    assert performance.performance_source_type == "not_participating"


def test_default_commission_ratio_ignores_future_salary_structure():
    db = AsyncMock()
    future_salary = SimpleNamespace(
        employee_code="E_FUTURE",
        commission_ratio=0.5,
        effective_date="2026-04-01",
        id=1,
        status="active",
    )
    db.execute = AsyncMock(return_value=_MockResult(rows=[future_salary]))

    ratios = asyncio.run(
        HRIncomeCalculationService(db=db)._load_default_commission_ratio_by_employee(
            "2026-03", [SimpleNamespace(employee_code="E_FUTURE")]
        )
    )

    assert ratios == {}


def test_calculate_month_upsert_writes():
    db = AsyncMock()
    added = []

    assignment = SimpleNamespace(
        employee_code="E001",
        platform_code="Shopee",
        shop_id="S1",
        commission_ratio=0.1,
        status="active",
        year_month="2026-03",
    )
    cfg = SimpleNamespace(
        year_month="2026-03",
        platform_code="Shopee",
        shop_id="S1",
        allocatable_profit_rate=0.8,
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity is ShopCommissionConfig:
                return _MockResult(rows=[cfg])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
            return _MockResult(rows=[])
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 10000,
                    "profit": 2000,
                    "achievement_rate": 80,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1500.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    assert result["commission_upserts"] == 1
    assert result["performance_upserts"] == 1
    assert any(isinstance(x, EmployeeCommission) for x in added)
    assert any(isinstance(x, EmployeePerformance) for x in added)
    commission = next(x for x in added if isinstance(x, EmployeeCommission))
    assert commission.sales_amount == pytest.approx(1000.0)
    assert commission.commission_amount == pytest.approx(120.0)
    assert commission.commission_rate == pytest.approx(0.12)
    assert result["commission_allocations"] == [
        {
            "employee_code": "E001",
            "platform_code": "shopee",
            "shop_id": "S1",
            "commission_amount": 120.0,
            "settlement_coefficient": 1.0,
        }
    ]


def test_calculate_month_floors_negative_profit_basis_before_commission():
    db = AsyncMock()
    added = []

    assignment = SimpleNamespace(
        employee_code="E_NEG",
        platform_code="Shopee",
        shop_id="S_NEG",
        commission_ratio=0.25,
        status="active",
        year_month="2026-04",
    )
    cfg = SimpleNamespace(
        year_month="2026-04",
        platform_code="Shopee",
        shop_id="S_NEG",
        allocatable_profit_rate=0.25,
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity is ShopCommissionConfig:
                return _MockResult(rows=[cfg])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
            return _MockResult(rows=[])
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S_NEG",
                    "gmv": 1000.0,
                    "profit": -1000.0,
                    "achievement_rate": 80.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s_neg": {"profit_basis_amount": -1000.0}}
    )
    result = asyncio.run(service.calculate_month("2026-04"))

    assert result["commission_upserts"] == 1
    commission = next(x for x in added if isinstance(x, EmployeeCommission))
    assert commission.sales_amount == pytest.approx(250.0)
    assert commission.commission_amount == pytest.approx(0.0)
    assert commission.commission_rate == pytest.approx(0.0)


def test_calculate_month_mixed_profit_only_counts_positive_profit_basis_for_commission():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E_MIX",
            platform_code="Shopee",
            shop_id="S_POS",
            commission_ratio=0.25,
            status="active",
            year_month="2026-04",
        ),
        SimpleNamespace(
            employee_code="E_MIX",
            platform_code="Shopee",
            shop_id="S_NEG",
            commission_ratio=0.25,
            status="active",
            year_month="2026-04",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-04",
            platform_code="Shopee",
            shop_id="S_POS",
            allocatable_profit_rate=0.25,
        ),
        SimpleNamespace(
            year_month="2026-04",
            platform_code="Shopee",
            shop_id="S_NEG",
            allocatable_profit_rate=0.25,
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
            return _MockResult(rows=[])
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S_POS",
                    "gmv": 1000.0,
                    "profit": 1000.0,
                    "achievement_rate": 80.0,
                },
                {
                    "platform_code": "Shopee",
                    "shop_id": "S_NEG",
                    "gmv": 1000.0,
                    "profit": -1000.0,
                    "achievement_rate": 80.0,
                },
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={
            "shopee|s_pos": {"profit_basis_amount": 1000.0},
            "shopee|s_neg": {"profit_basis_amount": -1000.0},
        }
    )
    result = asyncio.run(service.calculate_month("2026-04"))

    assert result["commission_upserts"] == 1
    commission = next(x for x in added if isinstance(x, EmployeeCommission))
    assert commission.sales_amount == pytest.approx(500.0)
    assert commission.commission_amount == pytest.approx(62.5)
    assert commission.commission_rate == pytest.approx(0.125)


def test_calculate_month_prefers_english_orm_writes_when_available():
    db = AsyncMock()
    added = []
    executed_sql = []

    assignment = SimpleNamespace(
        employee_code="E010",
        platform_code="Shopee",
        shop_id="S1",
        commission_ratio=0.1,
        status="active",
        year_month="2026-03",
    )
    cfg = SimpleNamespace(
        year_month="2026-03",
        platform_code="Shopee",
        shop_id="S1",
        allocatable_profit_rate=0.8,
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity is ShopCommissionConfig:
                return _MockResult(rows=[cfg])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
            return _MockResult(rows=[])
        sql = str(stmt)
        executed_sql.append(sql)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 10000,
                    "profit": 2000,
                    "achievement_rate": 80,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1500.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["commission_upserts"] == 1
    assert result["performance_upserts"] == 1
    assert any(isinstance(x, EmployeeCommission) for x in added)
    assert any(isinstance(x, EmployeePerformance) for x in added)
    assert all(
        "update c_class.employee_commissions" not in sql.lower() for sql in executed_sql
    )
    assert all(
        "insert into c_class.employee_commissions" not in sql.lower()
        for sql in executed_sql
    )
    assert all(
        "update c_class.employee_performance" not in sql.lower() for sql in executed_sql
    )
    assert all(
        "insert into c_class.employee_performance" not in sql.lower()
        for sql in executed_sql
    )
    assert db.rollback.await_count == 0


def test_calculate_month_updates_existing_records_with_english_orm_path():
    db = AsyncMock()

    assignment = SimpleNamespace(
        employee_code="E002",
        platform_code="Shopee",
        shop_id="S2",
        commission_ratio=0.2,
        status="active",
        year_month="2026-01",
    )
    cfg = SimpleNamespace(
        year_month="2026-01",
        platform_code="Shopee",
        shop_id="S2",
        allocatable_profit_rate=1.0,
    )

    existing_commission = SimpleNamespace(
        employee_code="E002",
        year_month="2026-01",
        sales_amount=0.0,
        commission_amount=0.0,
        commission_rate=0.0,
        calculated_at=None,
    )
    existing_performance = SimpleNamespace(
        employee_code="E002",
        year_month="2026-01",
        actual_sales=0.0,
        achievement_rate=0.0,
        performance_score=0.0,
        calculated_at=None,
    )
    executed_sql = []

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity is ShopCommissionConfig:
                return _MockResult(rows=[cfg])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=existing_commission)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=existing_performance)
            return _MockResult(rows=[])
        sql = str(stmt)
        executed_sql.append(sql)
        if "FROM api.business_overview_shop_racing_module" in sql:
            return _MockResult(
                mapping_rows=[
                    {
                        "platform_code": "Shopee",
                        "shop_id": "S2",
                        "gmv": 5000,
                        "profit": 1000,
                        "achievement_rate": 70,
                    }
                ]
            )
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: None
    db.commit = AsyncMock()
    db.rollback = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s2": {"profit_basis_amount": 900.0}}
    )
    result = asyncio.run(service.calculate_month("2026-01"))

    assert result["employee_count"] == 1
    assert result["commission_upserts"] == 1
    assert result["performance_upserts"] == 1
    assert existing_commission.commission_amount == pytest.approx(180.0)
    assert existing_performance.performance_score is None
    assert existing_performance.calculation_status == "pending_store_performance"
    assert db.rollback.await_count == 0
    assert all(
        "update c_class.employee_commissions" not in sql.lower() for sql in executed_sql
    )
    assert all(
        "insert into c_class.employee_commissions" not in sql.lower()
        for sql in executed_sql
    )
    assert all(
        "update c_class.employee_performance" not in sql.lower() for sql in executed_sql
    )
    assert all(
        "insert into c_class.employee_performance" not in sql.lower()
        for sql in executed_sql
    )


def test_calculate_month_falls_back_to_salary_structure_commission_ratio_when_assignment_ratio_missing():
    db = AsyncMock()
    added = []

    assignment = SimpleNamespace(
        employee_code="E003",
        platform_code="Shopee",
        shop_id="S3",
        commission_ratio=None,
        status="active",
        year_month="2026-03",
    )
    cfg = SimpleNamespace(
        year_month="2026-03",
        platform_code="Shopee",
        shop_id="S3",
        allocatable_profit_rate=1.0,
    )
    salary = SimpleNamespace(
        employee_code="E003",
        commission_ratio=0.15,
        status="active",
        effective_date="2026-03-01",
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity is ShopCommissionConfig:
                return _MockResult(rows=[cfg])
            if entity is SalaryStructure:
                return _MockResult(rows=[salary])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
            return _MockResult(rows=[])
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S3",
                    "gmv": 2000,
                    "profit": 500,
                    "achievement_rate": 100,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s3": {"profit_basis_amount": 1000.0}}
    )

    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["commission_upserts"] == 1
    commission = next(x for x in added if isinstance(x, EmployeeCommission))
    assert commission.sales_amount == pytest.approx(300.0)
    assert commission.commission_amount == pytest.approx(150.0)
    assert commission.commission_rate == pytest.approx(0.5)


def test_load_profit_basis_by_shop_reads_live_operating_profit(monkeypatch):
    """金额口径**实时算**：订单利润 − 费用管理该店当月成本（不含人力成本）。

    不再读快照行（``finance.shop_profit_basis`` 退化为月结留痕归档），
    也不再有「快照有没有生成 / 锁没锁」这回事 ——
    读出来的是经营利润、订单利润、店铺成本与「费用有没有录入」的标记。
    """
    db = AsyncMock()

    snapshot_row = SimpleNamespace(
        period_month="2026-03",
        platform_code="shopee",
        shop_id="S1",
        # 快照是留痕归档，**不参与金额计算**：故意给一个不一样的数字，
        # 哪天代码又去读快照行，下面的断言会立刻变红。
        profit_basis_amount=999999.0,
        basis_version="SETTLEMENT_BASIS_V1",
        cost_status="projected",
        is_locked=False,
    )
    assignment = SimpleNamespace(
        employee_code="E001",
        platform_code="Shopee",
        shop_id="S1",
        commission_ratio=0.1,
        status="active",
        year_month="2026-03",
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is ShopProfitBasis:
                return _MockResult(rows=[snapshot_row])
            return _MockResult(rows=[])
        sql = str(stmt)
        if "business_overview_shop_racing_module" in sql:
            return _MockResult(
                mapping_rows=[
                    {
                        "platform_code": "shopee",
                        "shop_id": "s1",
                        "gmv": 2000.0,
                        "profit": 2000.0,
                        "achievement_rate": 80.0,
                    }
                ]
            )
        if "a_class.operating_costs" in sql:
            return _MockResult(
                mapping_rows=[
                    {
                        "platform_code": "shopee",
                        "shop_id": "s1",
                        "operating_cost_amount": 300.0,
                        "cost_row_count": 1,
                    }
                ]
            )
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    service = HRIncomeCalculationService(db=db)

    async def _unexpected_build(*args, **kwargs):
        raise AssertionError("should not rebuild profit basis when reading live rows")

    monkeypatch.setattr(
        "backend.services.profit_basis_service.ProfitBasisService.build_profit_basis",
        _unexpected_build,
    )

    result = asyncio.run(service._load_profit_basis_by_shop("2026-03", [assignment]))

    basis = result["shopee|s1"]
    # 经营利润 = 订单利润 2000 − 店铺成本 300（不含人力成本）
    assert basis["profit_basis_amount"] == 1700.0
    assert basis["orders_profit_amount"] == 2000.0
    assert basis["operating_cost_amount"] == 300.0
    assert basis["cost_recorded"] is True
    # 旧的三态字段不许复活
    assert "cost_status" not in basis
    assert "is_locked" not in basis


@pytest.mark.parametrize("legacy_version", ["A_ONLY_V1", "A_PRE_COMMISSION_LABOR_V2"])
def test_load_profit_basis_by_shop_excludes_non_v2_snapshots(
    monkeypatch,
    legacy_version,
):
    db = AsyncMock()

    snapshot_row = SimpleNamespace(
        period_month="2026-03",
        platform_code="shopee",
        shop_id="S1",
        profit_basis_amount=0.0,
        basis_version=legacy_version,
        cost_status="missing_labor_allocation",
        is_locked=False,
    )
    assignment = SimpleNamespace(
        employee_code="E001",
        platform_code="Shopee",
        shop_id="S1",
        commission_ratio=0.1,
        status="active",
        year_month="2026-03",
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is ShopProfitBasis:
                return _MockResult(rows=[snapshot_row])
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    service = HRIncomeCalculationService(db=db)

    result = asyncio.run(service._load_profit_basis_by_shop("2026-03", [assignment]))

    assert result == {}


def test_missing_labor_allocation_guard_is_removed():
    """旧守卫「缺分摊 ⇒ 不许结算」已废除（2026-12-18 业务拍板）。

    底薪 / 提成 / 绩效工资是**人的成本**，一律不进店 ⇒ 没有「缺分摊」这回事，
    也就没有「不许结算」的守卫。结算预览 payload 里也不再出现
    ``profit_basis_available`` / ``profit_basis_locked`` / ``cost_status``，
    只剩一个「费用有没有录入」的布尔标记 ``cost_recorded``。
    """
    assert not hasattr(HRIncomeCalculationService, "_require_complete_profit_basis")

    db = AsyncMock()
    assignment = SimpleNamespace(
        employee_code="E001",
        platform_code="Shopee",
        shop_id="S1",
        commission_ratio=0.3,
        status="active",
        year_month="2026-03",
    )
    shop_account = SimpleNamespace(
        platform="shopee",
        platform_shop_id="S1",
        shop_account_id="S1",
        enabled=True,
        business_role="operating_store",
    )
    config = SimpleNamespace(
        year_month="2026-03",
        platform_code="shopee",
        shop_id="S1",
        allocatable_profit_rate=1.0,
    )

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=[assignment])
            if entity is ShopAccount:
                return _MockResult(rows=[shop_account])
            if entity is ShopCommissionConfig:
                return _MockResult(rows=[config])
            return _MockResult(rows=[])
        sql = str(stmt)
        if "business_overview_shop_racing_module" in sql:
            return _MockResult(
                mapping_rows=[
                    {
                        "platform_code": "shopee",
                        "shop_id": "s1",
                        "gmv": 1000.0,
                        "profit": 1000.0,
                        "achievement_rate": 80.0,
                    }
                ]
            )
        if "a_class.operating_costs" in sql:
            return _MockResult(
                mapping_rows=[
                    {
                        "platform_code": "shopee",
                        "shop_id": "s1",
                        "operating_cost_amount": 0.0,
                        "cost_row_count": 0,
                    }
                ]
            )
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    service = HRIncomeCalculationService(db=db)

    preview = asyncio.run(service.build_settlement_preview("2026-03"))

    shop_row = preview["employees"][0]["shops"][0]
    assert "profit_basis_available" not in shop_row
    assert "profit_basis_locked" not in shop_row
    assert "cost_status" not in shop_row
    assert shop_row["cost_recorded"] is False


def test_loaded_basis_reports_cost_recorded_instead_of_cost_status():
    """读出来的是「费用有没有录入」的布尔标记，不是旧的成本状态字符串。

    费用没录时成本按 0 计入（经营利润偏高），但它只是提示补录的标记，
    **不是**提成为 0 的原因 ⇒ 旧的 ``cost_status`` 三态不再出现。
    """
    db = AsyncMock()
    assignment = SimpleNamespace(platform_code="shopee", shop_id="s1")

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            return _MockResult(rows=[])
        sql = str(stmt)
        if "business_overview_shop_racing_module" in sql:
            return _MockResult(
                mapping_rows=[
                    {
                        "platform_code": "shopee",
                        "shop_id": "s1",
                        "gmv": 1000.0,
                        "profit": 1000.0,
                        "achievement_rate": 80.0,
                    }
                ]
            )
        if "a_class.operating_costs" in sql:
            # 费用没录 ⇒ 成本按 0 计入
            return _MockResult(mapping_rows=[])
        return _MockResult(rows=[])

    db.execute = AsyncMock(side_effect=_execute)
    service = HRIncomeCalculationService(db=db)

    basis = asyncio.run(service._load_profit_basis_by_shop("2026-08", [assignment]))

    row = basis["shopee|s1"]
    assert row["profit_basis_amount"] == 1000.0
    assert row["cost_recorded"] is False
    assert "cost_status" not in row
    assert "is_locked" not in row


def test_calculate_month_employee_performance_uses_store_total_score():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E100",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
        SimpleNamespace(
            employee_code="E100",
            platform_code="Shopee",
            shop_id="S2",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S2",
            allocatable_profit_rate=1.0,
        ),
    ]
    perf_rows = [
        SimpleNamespace(
            platform_code="shopee",
            shop_id="S1",
            period="2026-03",
            total_score=92.0,
            performance_coefficient=1.2,
            score_details={
                "sales": {"target": 900.0},
                "summary": {
                    "calculation_status": "complete",
                    "ranking_pool": "official",
                    "formal_ready": True,
                },
            },
        ),
        SimpleNamespace(
            platform_code="shopee",
            shop_id="S2",
            period="2026-03",
            total_score=80.0,
            performance_coefficient=0.9,
            score_details={
                "sales": {"target": 100.0},
                "summary": {
                    "calculation_status": "complete",
                    "ranking_pool": "official",
                    "formal_ready": True,
                },
            },
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
            if entity is PerformanceScore:
                return _MockResult(rows=perf_rows)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                },
                {
                    "platform_code": "Shopee",
                    "shop_id": "S2",
                    "gmv": 200.0,
                    "profit": 100.0,
                    "achievement_rate": 50.0,
                },
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={
            "shopee|s1": {"profit_basis_amount": 1000.0},
            "shopee|s2": {"profit_basis_amount": 500.0},
        }
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    commission = next(x for x in added if isinstance(x, EmployeeCommission))
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    # 提成口径（ADR-2026-11-21）：**零系数** —— 可分配利润 × 归属提成比。
    #   S1: 1000 × 1.0 × 0.1 = 100
    #   S2:  500 × 1.0 × 0.1 =  50
    # 店铺赛马排名（1.2 / 0.9）与个人分数档位**都不参与提成金额**。
    # 改造前这里乘的是各店结算系数（120 + 45 = 165）。
    assert commission.commission_amount == pytest.approx(150.0)
    # commission_rate 的分母是「按提成比折算后的销售额」= 1200 × 0.1 = 120
    assert commission.commission_rate == pytest.approx(1.25)
    assert perf.actual_sales == pytest.approx(1200.0)
    assert perf.achievement_rate == pytest.approx(
        (60.0 * 1000.0 + 50.0 * 200.0) / 1200.0 / 100.0
    )
    assert perf.performance_score == pytest.approx(90.8)
    # 绩效工资的系数 = **纯个人的绩效分数档位系数**（90.8 → 1.2）。
    # ⚠️ 语义变更：原先存的是「各店结算系数按销售额加权平均」（1.15），
    # 那含店铺赛马排名，与绩效工资口径不符。
    assert perf.performance_coefficient == pytest.approx(1.2)


def test_load_store_performance_requires_canonical_formal_ready_state():
    db = AsyncMock()
    assignments = [
        SimpleNamespace(platform_code="Shopee", shop_id="legacy"),
        SimpleNamespace(platform_code="Shopee", shop_id="formal"),
    ]
    rows = [
        SimpleNamespace(
            platform_code="shopee",
            shop_id="legacy",
            total_score=90.0,
            performance_coefficient=1.3,
            score_details={"summary": {"status": "complete"}},
        ),
        SimpleNamespace(
            platform_code="shopee",
            shop_id="formal",
            total_score=80.0,
            performance_coefficient=1.1,
            score_details={
                "summary": {
                    "calculation_status": "complete",
                    "ranking_pool": "official",
                    "formal_ready": True,
                }
            },
        ),
    ]
    db.execute = AsyncMock(return_value=_MockResult(rows=rows))

    result = asyncio.run(
        HRIncomeCalculationService(db=db)._load_store_performance_by_shop(
            "2026-03",
            assignments,
        )
    )

    assert set(result) == {"shopee|formal"}
    assert result["shopee|formal"]["performance_coefficient"] == 1.1


def test_calculate_month_employee_performance_does_not_fallback_to_achievement_rate_without_store_score():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E150",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is ShopProfitBasis:
                return _MockResult(rows=[])
            if entity is PerformanceScore:
                return _MockResult(rows=[])
            if entity is AttendanceRecord:
                return _MockResult(rows=[])
            if entity is EmployeePerformanceAdjustment:
                return _MockResult(rows=[])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1000.0}}
    )

    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    assert perf.achievement_rate == pytest.approx(0.6)
    assert perf.performance_score is None
    assert perf.calculation_status == "pending_store_performance"


def test_calculate_month_employee_performance_applies_attendance_penalties():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E101",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
    ]
    perf_rows = [
        SimpleNamespace(
            platform_code="shopee",
            shop_id="S1",
            period="2026-03",
            total_score=92.0,
            score_details={
                "sales": {"target": 1000.0},
                "summary": {
                    "calculation_status": "complete",
                    "ranking_pool": "official",
                    "formal_ready": True,
                },
            },
        ),
    ]
    attendance_rows = [
        SimpleNamespace(
            employee_code="E101", attendance_date="2026-03-01", status="late"
        ),
        SimpleNamespace(
            employee_code="E101", attendance_date="2026-03-02", status="absent"
        ),
        SimpleNamespace(
            employee_code="E101", attendance_date="2026-03-03", status="normal"
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is ShopProfitBasis:
                return _MockResult(rows=[])
            if entity is PerformanceScore:
                return _MockResult(rows=perf_rows)
            if entity is AttendanceRecord:
                return _MockResult(rows=attendance_rows)
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1000.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    assert perf.performance_score == pytest.approx(86.0)


def test_calculate_month_employee_performance_falls_back_to_chinese_attendance_columns():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E201",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
    ]
    perf_rows = [
        SimpleNamespace(
            platform_code="shopee",
            shop_id="S1",
            period="2026-03",
            total_score=92.0,
            score_details={
                "sales": {"target": 1000.0},
                "summary": {
                    "calculation_status": "complete",
                    "ranking_pool": "official",
                    "formal_ready": True,
                },
            },
        ),
    ]

    class _RawAttendanceResult:
        def __init__(self, rows):
            self._rows = rows

        def mappings(self):
            return self

        def all(self):
            return self._rows

    class _NestedTransaction:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is ShopProfitBasis:
                return _MockResult(rows=[])
            if entity is PerformanceScore:
                return _MockResult(rows=perf_rows)
            if entity is AttendanceRecord:
                raise Exception(
                    "column attendance_records.employee_code does not exist"
                )
            if entity is EmployeePerformanceAdjustment:
                return _MockResult(rows=[])
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        sql = str(stmt)
        if "from a_class.attendance_records" in sql.lower():
            return _RawAttendanceResult(
                [
                    {"employee_code": "E201", "status": "late"},
                    {"employee_code": "E201", "status": "absent"},
                ]
            )
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.begin_nested = lambda: _NestedTransaction()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1000.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    assert db.rollback.await_count == 0
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    assert perf.performance_score == pytest.approx(86.0)


def test_calculate_month_employee_performance_applies_manual_adjustments():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E102",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
    ]
    perf_rows = [
        SimpleNamespace(
            platform_code="shopee",
            shop_id="S1",
            period="2026-03",
            total_score=92.0,
            score_details={
                "sales": {"target": 1000.0},
                "summary": {
                    "calculation_status": "complete",
                    "ranking_pool": "official",
                    "formal_ready": True,
                },
            },
        ),
    ]
    adjustment_rows = [
        SimpleNamespace(
            employee_code="E102", year_month="2026-03", score_delta=3.0, status="active"
        ),
        SimpleNamespace(
            employee_code="E102",
            year_month="2026-03",
            score_delta=-1.5,
            status="active",
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is ShopProfitBasis:
                return _MockResult(rows=[])
            if entity is PerformanceScore:
                return _MockResult(rows=perf_rows)
            if entity is AttendanceRecord:
                return _MockResult(rows=[])
            if entity is EmployeePerformanceAdjustment:
                return _MockResult(rows=adjustment_rows)
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1000.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    assert perf.performance_score == pytest.approx(93.5)


def test_calculate_month_employee_performance_prefers_employee_inputs_without_store_score():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E301",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
    ]
    input_rows = [
        SimpleNamespace(
            employee_code="E301",
            year_month="2026-03",
            metric_code="sales_target",
            metric_direction="up",
            target_value=100.0,
            achieved_value=80.0,
            max_score=50.0,
            manual_score_enabled=False,
            manual_score_value=None,
            status="active",
        ),
        SimpleNamespace(
            employee_code="E301",
            year_month="2026-03",
            metric_code="reply_rate",
            metric_direction="up",
            target_value=100.0,
            achieved_value=100.0,
            max_score=20.0,
            manual_score_enabled=False,
            manual_score_value=None,
            status="active",
        ),
        SimpleNamespace(
            employee_code="E301",
            year_month="2026-03",
            metric_code="attendance_quality",
            metric_direction="up",
            target_value=0.0,
            achieved_value=0.0,
            max_score=20.0,
            manual_score_enabled=True,
            manual_score_value=18.0,
            status="active",
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is PerformanceScore:
                return _MockResult(rows=[])
            if entity is AttendanceRecord:
                return _MockResult(rows=[])
            if entity is EmployeePerformanceAdjustment:
                return _MockResult(rows=[])
            if entity is EmployeePerformanceInput:
                return _MockResult(rows=input_rows)
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1000.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    assert perf.achievement_rate == pytest.approx(0.6)
    assert perf.performance_score == pytest.approx(78.0)


def test_calculate_month_employee_performance_applies_inputs_then_adjustments():
    db = AsyncMock()
    added = []

    assignments = [
        SimpleNamespace(
            employee_code="E302",
            platform_code="Shopee",
            shop_id="S1",
            commission_ratio=0.1,
            status="active",
            year_month="2026-03",
        ),
    ]
    cfg_rows = [
        SimpleNamespace(
            year_month="2026-03",
            platform_code="Shopee",
            shop_id="S1",
            allocatable_profit_rate=1.0,
        ),
    ]
    input_rows = [
        SimpleNamespace(
            employee_code="E302",
            year_month="2026-03",
            metric_code="sales_target",
            metric_direction="up",
            target_value=100.0,
            achieved_value=90.0,
            max_score=60.0,
            manual_score_enabled=False,
            manual_score_value=None,
            status="active",
        ),
    ]
    attendance_rows = [
        SimpleNamespace(
            employee_code="E302", attendance_date="2026-03-01", status="late"
        ),
    ]
    adjustment_rows = [
        SimpleNamespace(
            employee_code="E302", year_month="2026-03", score_delta=5.0, status="active"
        ),
    ]

    async def _execute(stmt, params=None):
        if hasattr(stmt, "column_descriptions"):
            entity = stmt.column_descriptions[0].get("entity")
            if entity is EmployeeShopAssignment:
                return _MockResult(rows=assignments)
            if entity is ShopCommissionConfig:
                return _MockResult(rows=cfg_rows)
            if entity is PerformanceScore:
                return _MockResult(rows=[])
            if entity is AttendanceRecord:
                return _MockResult(rows=attendance_rows)
            if entity is EmployeePerformanceAdjustment:
                return _MockResult(rows=adjustment_rows)
            if entity is EmployeePerformanceInput:
                return _MockResult(rows=input_rows)
            if entity is EmployeeCommission:
                return _MockResult(scalar_value=None)
            if entity is EmployeePerformance:
                return _MockResult(scalar_value=None)
        return _MockResult(
            mapping_rows=[
                {
                    "platform_code": "Shopee",
                    "shop_id": "S1",
                    "gmv": 1000.0,
                    "profit": 300.0,
                    "achievement_rate": 60.0,
                }
            ]
        )

    db.execute = AsyncMock(side_effect=_execute)
    db.add = lambda obj: added.append(obj)
    db.commit = AsyncMock()

    service = HRIncomeCalculationService(db=db)
    service._load_profit_basis_by_shop = AsyncMock(
        return_value={"shopee|s1": {"profit_basis_amount": 1000.0}}
    )
    result = asyncio.run(service.calculate_month("2026-03"))

    assert result["employee_count"] == 1
    perf = next(x for x in added if isinstance(x, EmployeePerformance))
    assert perf.performance_score == pytest.approx(58.0)
