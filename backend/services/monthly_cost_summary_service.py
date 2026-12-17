"""「当月总成本」与公司利润 —— **唯一实现处**（SSOT）。

业务口径（2026-12-18 业务拍板）
==============================

::

    店铺经营利润 = 当月订单利润 − 费用管理该店当月成本（**不含人力成本**）
    当月总成本   = 费用合计 + 底薪合计 + 提成合计 + 绩效工资合计
    公司利润     = Σ店铺经营利润 − 底薪合计 − 提成合计 − 绩效工资合计

恒等式
------

::

    Σ订单利润 − 当月总成本 == 公司利润

这条恒等式是本模块存在的理由：**总成本里少算一笔、或公司利润里多扣一笔，
都会在这里当场暴露**，而不是等到月底看报表才发现对不上。

三个「人」的数不进店
--------------------

底薪、提成、绩效工资都是**人的成本**，不是**店的成本**：

* 底薪归谁、在哪家店干，是人的事；
* 提成是「挂店的人」拿走的；
* 绩效工资按个人绩效分数算。

所以它们一律是**公司级**数字 —— 不按店分摊、不进任何一家店的经营利润。
以前把它们摊进店里，直接把两家薄利店压成亏损、提成归零
（2026-11 实测：直接人力 2,000 + 公司池 14,507，两家薄利店各背 7,253.50，
利润 626.25 变成 −8,114.93）。

筛选语义
--------

``platform`` / ``shop_id`` 只影响**随店走**的部分：订单利润、店铺费用、店铺经营利润。
底薪 / 提成 / 绩效工资是公司级的，筛选时**不变** —— 否则同一个数在
「全部店铺」和「单个平台」下会是两套口径，恒等式也就没法守了。

各数字的真源
------------

=====================  ==========================================  ==========================
数字                   真源                                        备注
=====================  ==========================================  ==========================
费用合计               ``a_class.operating_costs``                 店铺口径（不含人力成本）
底薪合计               ``a_class.salary_structures``               基本 + 岗位 + 5 项补贴
提成合计               ``c_class.employee_commissions``            当月提成结果
绩效工资合计           ``a_class.payroll_records.performance_salary``  已生成工资单（排除作废）
订单利润               订单口径月度指标                             见 ProfitBasisService
=====================  ==========================================  ==========================
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.hr_employee_lifecycle import PAYROLL_VOIDED_STATUSES
from backend.services.payroll_generation_service import PayrollGenerationService
from backend.services.profit_basis_service import ProfitBasisService
from modules.core.db import (
    Employee,
    EmployeeCommission,
    PayrollRecord,
    SalaryStructure,
)

#: 恒等式容差（元）。金额都是两位小数，逐项舍入后最差差 0.01。
IDENTITY_TOLERANCE = 0.01


def _to_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class MonthlyCostSummaryService:
    """算「当月总成本」与「公司利润」，并自检恒等式。"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def build(
        self,
        year_month: str,
        *,
        platform: Optional[str] = None,
        shop_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """返回当月总成本、公司利润与恒等式自检结果。"""
        operating_rows = await ProfitBasisService(
            self.db
        ).load_shop_operating_profit_rows(year_month)

        selected = {
            key: values
            for key, values in operating_rows.items()
            if self._match_shop(key, platform, shop_id)
        }

        orders_profit_amount = round(
            sum(_to_float(v.get("orders_profit_amount")) for v in selected.values()),
            2,
        )
        expense_amount = round(
            sum(_to_float(v.get("operating_cost_amount")) for v in selected.values()),
            2,
        )
        operating_profit_amount = round(
            sum(_to_float(v.get("operating_profit_amount")) for v in selected.values()),
            2,
        )

        base_salary_amount = await self._load_base_salary_total(year_month)
        commission_amount = await self._load_commission_total(year_month)
        performance_salary_amount = await self._load_performance_salary_total(year_month)

        labor_amount = round(
            base_salary_amount + commission_amount + performance_salary_amount, 2
        )
        total_cost_amount = round(expense_amount + labor_amount, 2)
        company_profit_amount = round(operating_profit_amount - labor_amount, 2)

        # 恒等式：Σ订单利润 − 当月总成本 == 公司利润
        identity_delta = round(
            (orders_profit_amount - total_cost_amount) - company_profit_amount, 2
        )

        return {
            "year_month": year_month,
            "platform": (platform or "").lower(),
            "shop_id": shop_id or "",
            "orders_profit_amount": orders_profit_amount,
            "expense_amount": expense_amount,
            "operating_profit_amount": operating_profit_amount,
            "base_salary_amount": base_salary_amount,
            "commission_amount": commission_amount,
            "performance_salary_amount": performance_salary_amount,
            "labor_amount": labor_amount,
            "total_cost_amount": total_cost_amount,
            "company_profit_amount": company_profit_amount,
            "identity_delta": identity_delta,
            "identity_ok": abs(identity_delta) <= IDENTITY_TOLERANCE,
            # 费用未录入的店铺：成本按 0 计算 ⇒ 经营利润偏高，需要补录。
            "shops_missing_cost": sorted(
                key for key, values in selected.items() if not values.get("cost_recorded")
            ),
        }

    @staticmethod
    def _match_shop(
        key: str, platform: Optional[str], shop_id: Optional[str]
    ) -> bool:
        """店铺键（``平台|店铺``）是否落在筛选范围内。"""
        if not platform and not shop_id:
            return True
        raw_platform, _, raw_shop_id = key.partition("|")
        if platform and raw_platform.lower() != platform.lower():
            return False
        if shop_id and raw_shop_id.lower() != shop_id.lower():
            return False
        return True

    async def _load_base_salary_total(self, year_month: str) -> float:
        """底薪合计 = 基本工资 + 岗位工资 + 5 项补贴（**不含**绩效包 / 社保公积金）。

        选取规则直接复用工资单的：``status='active'``，
        每个员工取当月**已生效**（``effective_date`` ≤ 当月月末）的那一条。
        工资单怎么选，这里就怎么选 —— 不另造一套。
        """
        rows = (
            (
                await self.db.execute(
                    select(SalaryStructure)
                    .where(SalaryStructure.status == "active")
                    .order_by(
                        desc(SalaryStructure.effective_date), desc(SalaryStructure.id)
                    )
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return 0.0

        grouped: Dict[str, List[Any]] = {}
        for row in rows:
            grouped.setdefault(str(row.employee_code or "").strip(), []).append(row)

        eligible_codes = await self._load_salary_eligible_employee_codes()
        total = 0.0
        for employee_code, group in grouped.items():
            if not employee_code:
                continue
            if employee_code not in eligible_codes:
                continue
            structure = PayrollGenerationService._pick_salary_structure_for_month(
                group, year_month
            )
            if structure is None:
                continue
            total += (
                _to_float(getattr(structure, "base_salary", 0))
                + _to_float(getattr(structure, "position_salary", 0))
                + _to_float(getattr(structure, "housing_allowance", 0))
                + _to_float(getattr(structure, "transport_allowance", 0))
                + _to_float(getattr(structure, "meal_allowance", 0))
                + _to_float(getattr(structure, "communication_allowance", 0))
                + _to_float(getattr(structure, "other_allowance", 0))
            )
        return round(total, 2)

    async def _load_salary_eligible_employee_codes(self) -> set[str]:
        """能进薪资链路的员工（正式身份 + 在职）—— 与工资单同一条判定。"""
        rows = (
            (
                await self.db.execute(
                    select(Employee.employee_code).where(
                        Employee.status == "active",
                        Employee.employee_identity_type == "employee",
                    )
                )
            )
            .scalars()
            .all()
        )
        return {str(code or "").strip() for code in rows if str(code or "").strip()}

    async def _load_commission_total(self, year_month: str) -> float:
        """提成合计 = 当月提成结果表 ``commission_amount`` 之和。"""
        rows = (
            (
                await self.db.execute(
                    select(EmployeeCommission.commission_amount).where(
                        EmployeeCommission.year_month == year_month
                    )
                )
            )
            .scalars()
            .all()
        )
        return round(sum(_to_float(value) for value in rows), 2)

    async def _load_performance_salary_total(self, year_month: str) -> float:
        """绩效工资合计 = 当月工资单 ``performance_salary`` 之和（排除作废单）。"""
        rows = (
            (
                await self.db.execute(
                    select(PayrollRecord.performance_salary).where(
                        PayrollRecord.year_month == year_month,
                        PayrollRecord.status.not_in(PAYROLL_VOIDED_STATUSES),
                    )
                )
            )
            .scalars()
            .all()
        )
        return round(sum(_to_float(value) for value in rows), 2)
