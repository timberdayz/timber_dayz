"""Single V2 monthly payroll, labor-cost, and profit-basis refresh flow."""

from __future__ import annotations

from typing import Any, Dict

from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.hr_income_calculation_service import HRIncomeCalculationService
from backend.services.labor_cost_projection_service import LaborCostProjectionService
from backend.services.payroll_generation_service import PayrollGenerationService
from backend.services.payroll_period_lock_service import PayrollPeriodLockService
from backend.services.profit_basis_service import ProfitBasisService


class V2MonthlyRefreshService:
    """Converge a mutable month on the fixed V2 labor-cost basis."""

    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _commission_by_employee_shop(
        income_result: Dict[str, Any],
    ) -> Dict[str, Dict[tuple[str, str], float]]:
        commissions: Dict[str, Dict[tuple[str, str], float]] = {}
        for item in income_result.get("commission_allocations", []):
            employee_code = str(item.get("employee_code") or "").strip()
            if not employee_code:
                continue
            shop_key = (
                str(item.get("platform_code") or "").lower(),
                str(item.get("shop_id") or ""),
            )
            commissions.setdefault(employee_code, {})[shop_key] = float(
                item.get("commission_amount") or 0
            )
        return commissions

    async def refresh_month(
        self,
        year_month: str,
        *,
        commit: bool = True,
    ) -> Dict[str, Any]:
        await PayrollPeriodLockService(self.db).assert_month_mutable(
            year_month=year_month
        )

        payroll_service = PayrollGenerationService(self.db)
        labor_service = LaborCostProjectionService(self.db)
        profit_basis_service = ProfitBasisService(self.db)

        # A new month has no profit basis yet. Materialize draft payroll first so
        # V2 can derive pre-commission labor cost without reading V1.
        await payroll_service.generate_month(
            year_month,
            allow_pending_performance=True,
        )
        # 单轮（2026-12-18 口径收敛后）。
        #
        # 以前要跑两轮：提成回灌到人力成本分摊，分摊再进利润基数，基数又决定提成
        # ⇒ 结果依赖迭代顺序，不是收敛解。
        # 现在**人力成本不再进结算基数**（店铺经营利润 = 订单利润 − 店铺费用），
        # 提成与分摊之间不再有环 ⇒ 一轮就够。
        income_result = await HRIncomeCalculationService(self.db).calculate_month(
            year_month,
            commit=False,
        )
        payroll_result = await payroll_service.generate_month(year_month)
        labor_result = await labor_service.refresh_month(
            year_month,
            commission_by_employee_shop=self._commission_by_employee_shop(
                income_result
            ),
            commit=False,
        )
        # 月结归档：把当月的经营利润按店留痕（**不参与任何金额计算**）。
        basis_result = await profit_basis_service.rebuild_month_v2(
            year_month, commit=False,
        )
        if commit:
            await self.db.commit()

        return {
            "success": True,
            "year_month": year_month,
            "commission_upserts": income_result.get("commission_upserts", 0),
            "performance_upserts": income_result.get("performance_upserts", 0),
            "employee_count": payroll_result.get("employee_count", 0),
            "payroll_upserts": payroll_result.get("payroll_upserts", 0),
            "locked_conflicts": payroll_result.get("locked_conflicts", 0),
            "locked_conflict_details": payroll_result.get(
                "locked_conflict_details", []
            ),
            # 已作废的工资单被跳过（冻结的历史留痕，不被整月刷新改写）。
            # ⚠️ 作废**不锁月** ⇒ 同月其他人照常重算、照常确认发放。
            "void_conflicts": payroll_result.get("void_conflicts", 0),
            "void_conflict_details": payroll_result.get("void_conflict_details", []),
            "labor_cost_allocation_upserts": labor_result.get("allocation_upserts", 0),
            "profit_basis_shop_count": basis_result.get("shop_count", 0),
            "calculation_passes": 2,
        }
