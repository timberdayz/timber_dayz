"""提成试算预览接口的守护（批次 5 · 页面收敛）。

背景（ADR-2026-11-21）：提成口径已归一为
``提成 = max(可分配利润, 0) × 归属提成比``（**零系数**），
真源在 :mod:`backend.services.commission_caliber`。

金额口径（2026-12-18 业务拍板）::

    店铺经营利润 = 当月订单利润 − 费用管理该店当月成本（不含人力成本）

**实时算**，没有快照、没有锁定状态。

前端以前自己乘一遍「利润基数 × 可分配率 × 提成比 × 系数」来显示
「改了还没保存」的试算值 —— 那是**第二套口径**，页面上的钱会和工资单对不上。
现在前端只把待保存的**输入**交给本接口，由后端按唯一口径算钱。

本守护验证：

1. 试算金额与唯一真源一致（且**不乘任何系数**）；
2. 亏损（负经营利润）按 0 处理；
3. 接口存在、要求管理员权限、只读不写库。
"""

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.services.hr_income_calculation_service import HRIncomeCalculationService


class _ScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _MappingsResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


def _make_db(cost_rows=None, config_rows=None):
    """构造一个只会返回店铺费用 / 可分配率配置的假 DB。"""

    db = AsyncMock()

    async def _execute(statement, *args, **kwargs):
        text = str(statement)
        if "operating_costs" in text:
            return _MappingsResult(cost_rows or [])
        if "shop_commission_config" in text:
            return _ScalarResult(config_rows or [])
        return _ScalarResult([])

    db.execute = AsyncMock(side_effect=_execute)
    return db


def _patch_operating_profit(monkeypatch, *, orders_profit=480.0, cost=0.0, recorded=True):
    """把「订单利润」与「店铺费用」喂给金额口径的唯一读取器。"""

    async def _fake_load_shop_metrics(_db, _year_month):
        return {
            "shopee|s1": {
                "monthly_sales": 1000.0,
                "monthly_profit": orders_profit,
                "achievement_rate": 80.0,
            }
        }

    monkeypatch.setattr(
        "backend.services.profit_basis_service.load_shop_monthly_metrics",
        _fake_load_shop_metrics,
    )
    rows = []
    if cost or recorded:
        rows.append(
            {
                "platform_code": "shopee",
                "shop_id": "s1",
                "operating_cost_amount": cost,
                "cost_row_count": 1 if recorded else 0,
            }
        )
    return rows


def _config_row(platform_code="shopee", shop_id="s1", rate=0.25):
    return SimpleNamespace(
        year_month="2026-10",
        platform_code=platform_code,
        shop_id=shop_id,
        allocatable_profit_rate=rate,
    )


def _override(
    employee_code="E001",
    platform_code="shopee",
    shop_id="s1",
    commission_ratio=0.5,
    allocatable_profit_rate=0.25,
):
    return {
        "employee_code": employee_code,
        "platform_code": platform_code,
        "shop_id": shop_id,
        "commission_ratio": commission_ratio,
        "allocatable_profit_rate": allocatable_profit_rate,
    }


def test_estimate_matches_single_source_caliber(monkeypatch):
    """试算金额 = 可分配利润 × 归属提成比（零系数）。"""
    cost_rows = _patch_operating_profit(monkeypatch, orders_profit=480.0)
    db = _make_db(cost_rows=cost_rows, config_rows=[_config_row(rate=0.25)])
    service = HRIncomeCalculationService(db=db)

    result = asyncio.run(service.build_commission_estimate("2026-10", [_override()]))

    assert result["year_month"] == "2026-10"
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    # 480 × 0.25 = 120；120 × 0.5 = 60
    assert row["profit_basis_amount"] == 480.0
    assert row["allocatable_profit_amount"] == 120.0
    assert row["estimated_commission"] == 60.0
    assert row["cost_recorded"] is True


def test_estimate_does_not_multiply_any_coefficient(monkeypatch):
    """提成零系数：提成比翻倍，金额必须恰好翻倍（无系数介入）。"""
    cost_rows = _patch_operating_profit(monkeypatch, orders_profit=1000.0)
    db = _make_db(cost_rows=cost_rows, config_rows=[_config_row(rate=0.25)])
    service = HRIncomeCalculationService(db=db)

    rows = asyncio.run(
        service.build_commission_estimate(
            "2026-10",
            [
                _override(commission_ratio=0.2, allocatable_profit_rate=0.25),
                _override(commission_ratio=0.4, allocatable_profit_rate=0.25),
            ],
        )
    )["rows"]

    # 1000 × 0.25 = 250 可分配利润；提成比翻倍 ⇒ 金额恰好翻倍
    assert rows[0]["allocatable_profit_amount"] == 250.0
    assert rows[0]["estimated_commission"] == 50.0
    assert rows[1]["estimated_commission"] == 100.0


def test_estimate_floors_negative_profit_basis_at_zero(monkeypatch):
    """亏损店不产生负提成。"""
    cost_rows = _patch_operating_profit(monkeypatch, orders_profit=-480.0)
    db = _make_db(cost_rows=cost_rows, config_rows=[_config_row(rate=0.25)])
    service = HRIncomeCalculationService(db=db)

    row = asyncio.run(service.build_commission_estimate("2026-10", [_override()]))[
        "rows"
    ][0]

    assert row["allocatable_profit_amount"] == 0.0
    assert row["estimated_commission"] == 0.0
    assert row["commission_zero_reason"]


def test_estimate_marks_missing_cost_without_blaming_it_for_zero_commission(monkeypatch):
    """费用未录入 ⇒ 标记出来，但它**不是**提成为 0 的原因。

    订单利润为正时提成照样有；提成为 0 的原因仍然是「经营利润为 0」。
    """
    cost_rows = _patch_operating_profit(
        monkeypatch, orders_profit=480.0, cost=0.0, recorded=False
    )
    db = _make_db(cost_rows=cost_rows, config_rows=[_config_row(rate=0.25)])
    service = HRIncomeCalculationService(db=db)

    row = asyncio.run(service.build_commission_estimate("2026-10", [_override()]))[
        "rows"
    ][0]

    assert row["cost_recorded"] is False
    assert row["estimated_commission"] == 60.0
    assert row["commission_zero_reason"] is None


def test_estimate_returns_empty_rows_when_nothing_to_estimate():
    db = _make_db()
    service = HRIncomeCalculationService(db=db)

    result = asyncio.run(service.build_commission_estimate("2026-10", []))

    assert result == {"year_month": "2026-10", "rows": []}


def test_estimate_is_read_only():
    """试算只读：不得写库。"""
    source = inspect.getsource(HRIncomeCalculationService.build_commission_estimate)
    for forbidden in ("add(", "delete(", "flush(", "commit("):
        assert forbidden not in source, f"试算接口不允许写库：出现了 {forbidden}"


def test_estimate_endpoint_exists_and_requires_admin():
    """接口存在，且必须走管理员鉴权。"""
    from backend.domains.business.routers import hr_commission as module

    routes = {
        getattr(route, "path", ""): route
        for route in module.router.routes
        if getattr(route, "path", "").startswith("/api/hr/commissions")
    }
    path = "/api/hr/commissions/settlement-preview/estimate"
    assert path in routes, f"缺少试算接口：{path}"

    route = routes[path]
    assert "POST" in getattr(route, "methods", set())

    source = inspect.getsource(module.post_commission_settlement_estimate)
    assert "require_admin" in source
    # 只读：不得出现写库方法
    for forbidden in ("db.add", "db.delete", "db.commit", "db.flush"):
        assert forbidden not in source


def test_estimate_request_schema_rejects_invalid_ratio():
    """试算入参必须有界（比例 0-1）。"""
    from backend.schemas.hr import CommissionEstimateRequest

    with pytest.raises(Exception):
        CommissionEstimateRequest(
            year_month="2026-10",
            overrides=[
                {
                    "employee_code": "E001",
                    "platform_code": "shopee",
                    "shop_id": "s1",
                    "commission_ratio": 1.5,
                    "allocatable_profit_rate": 0.25,
                }
            ],
        )


def test_estimate_response_contract_is_declared_and_visible():
    """试算接口必须有**生效**的响应契约，不许留悬空 schema。

    背景：``CommissionEstimateRowResponse`` / ``CommissionEstimateResponse``
    一度只存在于 ``backend/schemas/hr.py`` 与导出列表里，**没有任何路由引用**它们
    ⇒ OpenAPI 里查不到这个接口返回什么，前端与后端没有一份可对照的契约
    ⇒ 等于「schema 声称描述响应，实际不生效」。

    这里锁住三件事：
    1. 路由挂了 ``response_model``；
    2. 响应模型描述的是**统一响应格式**（``success`` + ``data``），
       与路由实际返回的键一致 —— 否则加了 ``response_model`` 就会校验失败变 500；
    3. 该响应模型能在 OpenAPI 的 ``components.schemas`` 里查到。
    """
    from backend.domains.business.routers import hr_commission as module
    from backend.schemas.hr import (
        CommissionEstimateApiResponse,
        CommissionEstimateResponse,
    )

    routes = {
        getattr(route, "path", ""): route
        for route in module.router.routes
        if getattr(route, "path", "").startswith("/api/hr/commissions")
    }
    route = routes["/api/hr/commissions/settlement-preview/estimate"]

    response_model = getattr(route, "response_model", None)
    assert (
        response_model is not None
    ), "试算接口必须挂 response_model，否则响应契约无从对照"
    assert response_model is CommissionEstimateApiResponse

    # 外壳字段：success + data
    outer = CommissionEstimateApiResponse.model_fields
    assert set(outer) == {"success", "data"}, f"响应外壳字段不对：{sorted(outer)}"
    assert outer["data"].annotation is CommissionEstimateResponse

    # data 里的行字段必须与 service 实际产出的字段完全一致
    # （多一个字段会被 response_model 静默丢弃，少一个则校验失败）
    row_fields = set(
        CommissionEstimateResponse.model_fields["rows"]
        .annotation.__args__[0]
        .model_fields
    )
    service_row_fields = {
        "employee_code",
        "platform_code",
        "shop_id",
        "profit_basis_amount",
        "allocatable_profit_rate",
        "commission_ratio",
        "allocatable_profit_amount",
        "estimated_commission",
        "cost_recorded",
        "commission_zero_reason",
    }
    assert row_fields == service_row_fields, (
        "试算行的 schema 字段与后端实际产出不一致："
        f"缺 {sorted(service_row_fields - row_fields)}，多 {sorted(row_fields - service_row_fields)}"
    )

    # OpenAPI 里必须能查到这份契约
    from backend.main import app

    schemas = app.openapi()["components"]["schemas"]
    assert "CommissionEstimateApiResponse" in schemas
    assert "CommissionEstimateResponse" in schemas
    assert "CommissionEstimateRowResponse" in schemas
