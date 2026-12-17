"""
HR employee income C-class write service.

Sources:
- a_class.employee_shop_assignments
- a_class.shop_commission_config
- finance.shop_profit_basis
- c_class.performance_scores
- PostgreSQL monthly shop metrics fallback
"""

from __future__ import annotations

import inspect
from calendar import monthrange
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import and_, delete, or_, select, text, func
from sqlalchemy.ext.asyncio import AsyncSession

from modules.core.db import (
    AttendanceRecord,
    EmployeeCommission,
    EmployeePerformance,
    EmployeePerformanceAdjustment,
    EmployeePerformanceInput,
    EmployeeShopAssignment,
    PersonalPerformanceAssignmentSnapshot,
    PersonalPerformanceEmployeeScope,
    PersonalPerformanceEntry,
    PersonalPerformancePlan,
    PerformanceScore,
    PayrollRecord,
    SalaryStructure,
    ShopCommissionConfig,
    ShopAccount,
)
from modules.core.logger import get_logger
from backend.services.postgresql_shop_metrics_service import load_shop_monthly_metrics
from backend.services.labor_cost_policy_service import LaborCostPolicyService
from backend.services.profit_basis_service import ProfitBasisService
from backend.services.payroll_period_lock_service import PayrollPeriodLockService
from backend.services.payroll_generation_service import PayrollGenerationService
from backend.services.commission_reason_service import commission_zero_reason
from backend.services.performance_coefficient import (
    calculate_score_coefficient,
    describe_settlement_coefficient,
)
from backend.services.commission_caliber import (
    calculate_employee_commission,
    calculate_employee_performance_salary,
    calculate_employee_shop_commission,
    calculate_shop_allocatable_profit,
)

logger = get_logger(__name__)


def _absorb_commission_rounding_residue(
    shop_coefficients: list[dict[str, Any]],
    total_amount: float,
) -> None:
    """把逐店舍入产生的尾差并到金额最大的那家店。

    提成总额的口径是「各店未舍入金额累加后统一舍入一次」，
    而逐店明细各自舍入后再相加可能差 1 分。这笔尾差必须有归属，
    否则运营在页面上按店加起来永远对不上工资单。

    这里**只调整逐店明细的展示值**，不碰总额、不碰工资单。
    """
    if not shop_coefficients:
        return
    total_rounded = round(float(total_amount or 0.0), 2)
    displayed_sum = round(
        sum(float(item.get("commission_amount") or 0.0) for item in shop_coefficients),
        2,
    )
    residue = round(total_rounded - displayed_sum, 2)
    if abs(residue) < 0.005:
        return
    target = max(
        shop_coefficients,
        key=lambda item: float(item.get("commission_amount") or 0.0),
    )
    target["commission_amount"] = round(
        float(target.get("commission_amount") or 0.0) + residue, 2
    )


class HRIncomeCalculationService:
    """Calculate and persist employee commission and performance rows."""

    ATTENDANCE_PENALTY_BY_STATUS = {
        "late": -1.0,
        "early_leave": -1.0,
        "absent": -5.0,
    }

    def __init__(self, db: AsyncSession, metabase_service: Optional[Any] = None):
        self.db = db
        self.metabase_service = metabase_service

    @staticmethod
    def _require_complete_profit_basis(shop_key: str, basis: Dict[str, Any]) -> None:
        if str(basis.get("cost_status") or "").lower() in {
            "missing_labor_allocation",
            "pending_labor_allocation",
            "data_incomplete",
        }:
            raise ValueError(
                f"missing labor allocation for V2 profit basis: {shop_key}"
            )

    @staticmethod
    def _field(record: Any, name: str, default: Any = None) -> Any:
        if isinstance(record, dict):
            return record.get(name, default)
        return getattr(record, name, default)

    @classmethod
    def build_controlled_personal_results(
        cls,
        *,
        scopes: list[Any],
        assignments_by_employee: dict[str, list[Any]],
        metrics: list[dict[str, Any]],
        entry_scores_by_employee: dict[str, dict[str, int | None]],
        entry_details_by_employee: dict[str, dict[str, dict[str, Any]]] | None = None,
        shop_scores: dict[str, float],
    ) -> dict[str, dict[str, Any]]:
        """Return final personal rows from confirmed controlled-workbench snapshots."""
        metric_codes = [str(metric["metric_code"]) for metric in metrics]
        results: dict[str, dict[str, Any]] = {}
        entry_details_by_employee = entry_details_by_employee or {}
        for scope in scopes:
            employee_code = str(cls._field(scope, "employee_code", "")).strip()
            if not employee_code:
                continue
            if not bool(cls._field(scope, "is_included", False)):
                results[employee_code] = {
                    "performance_score": None,
                    "calculation_status": "not_participating",
                    "performance_source_type": "controlled_targets_v1",
                    "calculation_details": {
                        "source": "controlled_targets_v1",
                        "status": "not_participating",
                    },
                }
                continue

            assignments = assignments_by_employee.get(employee_code, [])
            weighted_score_numerator = 0.0
            target_weight_total = 0.0
            missing_shops: list[str] = []
            for assignment in assignments:
                platform = str(cls._field(assignment, "platform_code", "")).lower()
                shop_id = str(cls._field(assignment, "shop_id", ""))
                target = cls._to_float(
                    cls._field(assignment, "sales_target_amount_snapshot", 0), 0.0
                )
                score = shop_scores.get(cls._shop_key(platform, shop_id))
                if target <= 0 or score is None:
                    missing_shops.append(f"{platform}|{shop_id}")
                    continue
                target_weight_total += target
                weighted_score_numerator += cls._to_float(score) * target

            entry_scores = entry_scores_by_employee.get(employee_code, {})
            entry_details = entry_details_by_employee.get(employee_code, {})
            personal_target_entries = [
                {
                    "metric_code": metric_code,
                    "metric_name": metric.get("metric_name"),
                    "metric_direction": metric.get("metric_direction"),
                    "target_value": metric.get("default_target_value"),
                    "input_payload": dict(
                        (entry_details.get(metric_code) or {}).get("input_payload")
                        or {}
                    ),
                    "max_score": metric.get("max_score"),
                    "auto_score": entry_scores.get(metric_code),
                    "formula": metric.get("guidance"),
                    "completion_status": (entry_details.get(metric_code) or {}).get(
                        "completion_status",
                        (
                            "completed"
                            if entry_scores.get(metric_code) is not None
                            else "pending"
                        ),
                    ),
                }
                for metric, metric_code in zip(metrics, metric_codes)
            ]
            missing_metrics = [
                metric_code
                for metric_code in metric_codes
                if entry_scores.get(metric_code) is None
            ]
            if missing_shops or target_weight_total <= 0 or missing_metrics:
                results[employee_code] = {
                    "performance_score": None,
                    "calculation_status": "partial",
                    "performance_source_type": "controlled_targets_v1",
                    "calculation_details": {
                        "source": "controlled_targets_v1",
                        "status": "partial",
                        "missing_shop_scores": missing_shops,
                        "missing_personal_metrics": missing_metrics,
                        "personal_target_entries": personal_target_entries,
                    },
                }
                continue

            store_base_score = weighted_score_numerator / target_weight_total
            personal_target_score = sum(
                int(entry_scores[code]) for code in metric_codes
            )
            final_score = min(
                max(store_base_score * 0.8 + personal_target_score, 0.0), 100.0
            )
            results[employee_code] = {
                "performance_score": final_score,
                "calculation_status": "complete",
                "performance_source_type": "controlled_targets_v1",
                "calculation_details": {
                    "source": "controlled_targets_v1",
                    "status": "complete",
                    "store_base_score": store_base_score,
                    "store_weighted_contribution": store_base_score * 0.8,
                    "personal_target_score": personal_target_score,
                    "personal_metric_scores": {
                        code: int(entry_scores[code]) for code in metric_codes
                    },
                    "personal_target_entries": personal_target_entries,
                    "final_score": final_score,
                },
            }
        return results

    @staticmethod
    def partition_controlled_commission_codes(
        results: dict[str, dict[str, Any]],
    ) -> tuple[set[str], set[str]]:
        """Personal partial rows block commission; excluded rows retain independent commission."""
        blocked = {
            employee_code
            for employee_code, result in results.items()
            if result.get("calculation_status") in {"partial", "pending_scope"}
        }
        return set(results) - blocked, blocked

    async def _refresh_draft_payroll_variable_income(
        self, *, year_month: str, employee_codes: set[str]
    ) -> dict[str, Any]:
        """Remove stale controlled variable pay before applicable commission is rebuilt."""
        if not employee_codes:
            return {}
        records = (
            (
                await self.db.execute(
                    select(PayrollRecord).where(
                        PayrollRecord.year_month == year_month,
                        PayrollRecord.status == "draft",
                        PayrollRecord.employee_code.in_(employee_codes),
                    )
                )
            )
            .scalars()
            .all()
        )
        for record in records:
            record.performance_salary = 0
            record.commission = 0
            PayrollGenerationService.recalculate_record_totals(record)
        return {
            str(record.employee_code).strip(): record
            for record in records
            if str(getattr(record, "employee_code", "") or "").strip()
        }

    @staticmethod
    def _to_float(value: Any, default: float = 0.0) -> float:
        try:
            return float(value) if value is not None else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _normalize_achievement_rate(raw_rate: Any) -> float:
        rate = HRIncomeCalculationService._to_float(raw_rate, 0.0)
        if rate > 1:
            rate = rate / 100.0
        if rate < 0:
            return 0.0
        return rate

    @staticmethod
    def _shop_key(platform_code: Any, shop_id: Any) -> str:
        return f"{(platform_code or '').lower()}|{str(shop_id or '').lower()}"

    async def _load_eligible_shop_keys(self) -> set[str]:
        """有效经营店铺的键集合（账号启用 + 角色是经营店铺）。

        归属页、统计页、结算预览、工资单**共用这一份判定**，
        避免「同一批归属在不同页面数量不一样、也没人说得清为什么」。
        """
        rows = (
            (
                await self.db.execute(
                    select(ShopAccount).where(
                        ShopAccount.enabled.is_(True),
                        ShopAccount.business_role == "operating_store",
                    )
                )
            )
            .scalars()
            .all()
        )
        keys: set[str] = set()
        for row in rows:
            # 判定条件在 SQL 与 Python 两边各写一次：
            # 只靠 SQL 的 WHERE 的话，任何绕过过滤的数据来源
            # （直连写库、测试替身、未来的同步任务）都会被当成有效店铺。
            if not bool(getattr(row, "enabled", False)):
                continue
            if str(getattr(row, "business_role", "") or "") != "operating_store":
                continue
            platform_code = str(getattr(row, "platform", "") or "").lower()
            for candidate in (
                getattr(row, "platform_shop_id", None),
                getattr(row, "shop_account_id", None),
                getattr(row, "shop_id", None),
                getattr(row, "account_id", None),
            ):
                if candidate:
                    keys.add(self._shop_key(platform_code, str(candidate)))
        return keys

    @staticmethod
    def _year_month_last_day(year_month: str):
        period_start = datetime.strptime(f"{year_month}-01", "%Y-%m-%d").date()
        return period_start.replace(
            day=monthrange(period_start.year, period_start.month)[1]
        )

    @staticmethod
    def _coerce_date(value: Any):
        if value is None:
            return None
        if isinstance(value, str):
            return datetime.strptime(value, "%Y-%m-%d").date()
        if isinstance(value, datetime):
            return value.date()
        return value

    @staticmethod
    def _score_details_field(details: Dict[str, Any] | None, *keys: str) -> Any:
        current: Any = details or {}
        for key in keys:
            if not isinstance(current, dict):
                return None
            current = current.get(key)
            if current is None:
                return None
        return current

    @classmethod
    def _is_formal_store_performance(cls, details: Dict[str, Any] | None) -> bool:
        """Only canonical formal results may feed employee income calculations."""
        summary = cls._score_details_field(details, "summary")
        return bool(
            isinstance(summary, dict)
            and summary.get("calculation_status") == "complete"
            and summary.get("ranking_pool") == "official"
            and summary.get("formal_ready") is True
        )

    async def _load_controlled_personal_context(
        self, year_month: str
    ) -> dict[str, Any] | None:
        plan = (
            await self.db.execute(
                select(PersonalPerformancePlan).where(
                    PersonalPerformancePlan.year_month == year_month
                )
            )
        ).scalar_one_or_none()
        if (
            plan is None
            or getattr(plan, "calculation_mode", None) != "controlled_targets_v1"
        ):
            return None

        scopes = (
            (
                await self.db.execute(
                    select(PersonalPerformanceEmployeeScope).where(
                        PersonalPerformanceEmployeeScope.plan_id == plan.id
                    )
                )
            )
            .scalars()
            .all()
        )
        scope_by_id = {row.id: row for row in scopes}
        assignments = (
            (
                await self.db.execute(
                    select(PersonalPerformanceAssignmentSnapshot).where(
                        PersonalPerformanceAssignmentSnapshot.scope_id.in_(scope_by_id)
                    )
                )
            )
            .scalars()
            .all()
            if scope_by_id
            else []
        )
        assignments_by_employee: dict[str, list[Any]] = {}
        for assignment in assignments:
            scope = scope_by_id.get(assignment.scope_id)
            if scope is not None:
                assignments_by_employee.setdefault(scope.employee_code, []).append(
                    assignment
                )

        entries = (
            (
                await self.db.execute(
                    select(PersonalPerformanceEntry).where(
                        PersonalPerformanceEntry.scope_id.in_(scope_by_id)
                    )
                )
            )
            .scalars()
            .all()
            if scope_by_id
            else []
        )
        entry_scores_by_employee: dict[str, dict[str, int | None]] = {}
        entry_details_by_employee: dict[str, dict[str, dict[str, Any]]] = {}
        for entry in entries:
            scope = scope_by_id.get(entry.scope_id)
            if scope is not None:
                entry_scores_by_employee.setdefault(scope.employee_code, {})[
                    entry.metric_code
                ] = entry.auto_score
                entry_details_by_employee.setdefault(scope.employee_code, {})[
                    entry.metric_code
                ] = {
                    "input_payload": getattr(entry, "input_payload", None) or {},
                    "completion_status": getattr(entry, "completion_status", None),
                }

        score_rows = (
            (
                await self.db.execute(
                    select(PerformanceScore).where(
                        PerformanceScore.period == year_month
                    )
                )
            )
            .scalars()
            .all()
        )
        shop_scores = {
            self._shop_key(row.platform_code, row.shop_id): self._to_float(
                row.total_score
            )
            for row in score_rows
            if self._is_formal_store_performance(getattr(row, "score_details", None))
        }
        return {
            "scope_confirmed": getattr(plan, "scope_confirmed_at", None) is not None,
            "scopes": scopes,
            "assignments_by_employee": assignments_by_employee,
            "metrics": list(
                (getattr(plan, "rule_snapshot", {}) or {}).get("metrics", [])
            ),
            "entry_scores_by_employee": entry_scores_by_employee,
            "entry_details_by_employee": entry_details_by_employee,
            "shop_scores": shop_scores,
        }

    @staticmethod
    def _normalize_metric_direction(direction: Any) -> str:
        normalized = str(direction or "").strip().lower()
        if normalized in {"up", "higher", "higher_better", "gte", "maximize", "max"}:
            return "up"
        if normalized in {"down", "lower", "lower_better", "lte", "minimize", "min"}:
            return "down"
        return "up"

    @classmethod
    def _calculate_input_metric_score(cls, row: Any) -> float | None:
        max_score = cls._to_float(getattr(row, "max_score", None), 0.0)
        if max_score <= 0:
            return None

        manual_enabled = bool(getattr(row, "manual_score_enabled", False))
        manual_score_value = getattr(row, "manual_score_value", None)
        if manual_enabled or getattr(row, "metric_direction", None) == "manual_score":
            if manual_score_value is None:
                return None
            return min(max(cls._to_float(manual_score_value, 0.0), 0.0), max_score)

        if getattr(row, "achieved_value", None) is None:
            return None

        target_value = cls._to_float(getattr(row, "target_value", None), 0.0)
        achieved_value = cls._to_float(getattr(row, "achieved_value", None), 0.0)
        direction = cls._normalize_metric_direction(
            getattr(row, "metric_direction", None)
        )

        if direction == "down":
            if achieved_value <= 0:
                return max_score
            if target_value <= 0:
                return 0.0
            ratio = min(target_value / achieved_value, 1.0)
            return max(ratio * max_score, 0.0)

        if target_value <= 0:
            return None
        ratio = min(achieved_value / target_value, 1.0)
        return max(ratio * max_score, 0.0)

    async def _load_shop_metrics(self, year_month: str) -> Dict[str, Dict[str, float]]:
        metrics_by_shop = await load_shop_monthly_metrics(self.db, year_month)
        return {
            key: {
                "monthly_sales": self._to_float(value.get("monthly_sales"), 0.0),
                "monthly_profit": self._to_float(value.get("monthly_profit"), 0.0),
                "achievement_rate": self._normalize_achievement_rate(
                    value.get("achievement_rate")
                ),
            }
            for key, value in metrics_by_shop.items()
        }

    async def _load_profit_basis_by_shop(
        self,
        year_month: str,
        assignments: list[Any],
    ) -> Dict[str, Dict[str, float]]:
        """读取这些店当月的利润基数快照行 —— **金额口径的唯一读法**。

        读取规则集中在 :meth:`ProfitBasisService.load_current_basis_rows`：
        店铺利润统计、结算预览、工资单计算三处共用同一份实现，
        避免「这家店赚多少」被抄成三套口径后各自漂移。

        现场估算（参考值）不参与这里的金额 —— 统计页只把它当参考单独展示。
        """
        shop_keys = {
            self._shop_key(row.platform_code, row.shop_id): (
                (row.platform_code or "").lower(),
                row.shop_id,
            )
            for row in assignments
        }
        if not shop_keys:
            return {}

        rows_by_shop = await ProfitBasisService(self.db).load_current_basis_rows(
            year_month
        )
        return {
            key: dict(values)
            for key, values in rows_by_shop.items()
            if key in shop_keys
        }

    async def _load_store_performance_by_shop(
        self,
        year_month: str,
        assignments: list[Any],
    ) -> Dict[str, Dict[str, float]]:
        shop_keys = {
            self._shop_key(row.platform_code, row.shop_id): (
                (row.platform_code or "").lower(),
                row.shop_id,
            )
            for row in assignments
        }
        if not shop_keys:
            return {}

        platform_codes = sorted(
            {platform_code for platform_code, _ in shop_keys.values()}
        )
        shop_ids = sorted({shop_id for _, shop_id in shop_keys.values()})
        rows = (
            (
                await self.db.execute(
                    select(PerformanceScore).where(
                        PerformanceScore.period == year_month,
                        PerformanceScore.platform_code.in_(platform_codes),
                        PerformanceScore.shop_id.in_(shop_ids),
                    )
                )
            )
            .scalars()
            .all()
        )

        performance_by_shop: Dict[str, Dict[str, float]] = {}
        for row in rows:
            details = getattr(row, "score_details", None) or {}
            total_score = getattr(row, "total_score", None)
            if total_score is None:
                continue
            if not self._is_formal_store_performance(details):
                continue
            sales_target = self._to_float(
                self._score_details_field(details, "sales", "target"),
                0.0,
            )
            performance_by_shop[self._shop_key(row.platform_code, row.shop_id)] = {
                "total_score": self._to_float(total_score, 0.0),
                "performance_coefficient": self._to_float(
                    getattr(row, "performance_coefficient", None),
                    1.0,
                ),
                "sales_target": sales_target,
            }
        return performance_by_shop

    async def _load_attendance_adjustment_by_employee(
        self,
        year_month: str,
        assignments: list[Any],
    ) -> tuple[Dict[str, float], set[str]]:
        employee_codes = sorted(
            {
                (row.employee_code or "").strip()
                for row in assignments
                if (row.employee_code or "").strip()
            }
        )
        if not employee_codes:
            return {}, set()

        period_start = datetime.strptime(f"{year_month}-01", "%Y-%m-%d").date()
        if period_start.month == 12:
            next_month = period_start.replace(
                year=period_start.year + 1, month=1, day=1
            )
        else:
            next_month = period_start.replace(month=period_start.month + 1, day=1)

        try:
            # A failed ORM probe must not roll back pending shop-performance rows
            # held by the outer monthly settlement transaction.
            nested_transaction = self.db.begin_nested()
            if inspect.isawaitable(nested_transaction):
                # AsyncSession.begin_nested() is synchronous.  This branch keeps
                # lightweight session doubles usable without changing production
                # transaction semantics.
                nested_transaction.close()
                rows = (
                    (
                        await self.db.execute(
                            select(AttendanceRecord).where(
                                AttendanceRecord.employee_code.in_(employee_codes),
                                AttendanceRecord.attendance_date >= period_start,
                                AttendanceRecord.attendance_date < next_month,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            else:
                async with nested_transaction:
                    rows = (
                        (
                            await self.db.execute(
                                select(AttendanceRecord).where(
                                    AttendanceRecord.employee_code.in_(employee_codes),
                                    AttendanceRecord.attendance_date >= period_start,
                                    AttendanceRecord.attendance_date < next_month,
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
        except Exception:
            # ⚠️ 兜底查询必须与 ORM 用**同一套列名**。
            # 历史版本这里写的是中文列名（"员工编号" / "状态" / "考勤日期"），
            # 而 ``a_class.attendance_records`` 的真实列名是英文
            # （employee_code / status / attendance_date）⇒ 兜底自己也会报错，
            # 把一个「拿不到考勤」的软失败升级成**打断整条提成链路**的硬失败。
            #
            # 2026-11-21 实测：SAVEPOINT 在外层事务已处于失败态时会抛异常，
            # 于是每次重算都走这里、每次都在这里炸 —— 历史重算根本跑不动。
            try:
                rows = (
                    (
                        await self.db.execute(
                            text(
                                """
                        select
                          employee_code,
                          status
                        from a_class.attendance_records
                        where employee_code = any(:employee_codes)
                          and attendance_date >= :period_start
                          and attendance_date < :next_month
                        """
                            ),
                            {
                                "employee_codes": employee_codes,
                                "period_start": period_start,
                                "next_month": next_month,
                            },
                        )
                    )
                    .mappings()
                    .all()
                )
            except Exception:  # noqa: BLE001
                # 考勤只是**扣减项**（缺勤按状态扣钱），拿不到就按「无扣减」处理，
                # 不能因此让整条提成/绩效链路失败。
                logger.warning(
                    "考勤数据读取失败，按无考勤扣减处理：month=%s",
                    year_month,
                    exc_info=True,
                )
                rows = []

        adjustment_by_employee: Dict[str, float] = {}
        for row in rows:
            employee_code = (
                row.get("employee_code", "")
                if isinstance(row, dict)
                else (getattr(row, "employee_code", None) or "")
            ).strip()
            if not employee_code:
                continue
            raw_status = (
                row.get("status", "")
                if isinstance(row, dict)
                else (getattr(row, "status", None) or "")
            )
            status = str(raw_status).strip().lower()
            delta = self.ATTENDANCE_PENALTY_BY_STATUS.get(status, 0.0)
            adjustment_by_employee[employee_code] = (
                adjustment_by_employee.get(employee_code, 0.0) + delta
            )
        return adjustment_by_employee

    async def _load_manual_adjustment_by_employee(
        self,
        year_month: str,
        assignments: list[Any],
    ) -> Dict[str, float]:
        employee_codes = sorted(
            {
                (row.employee_code or "").strip()
                for row in assignments
                if (row.employee_code or "").strip()
            }
        )
        if not employee_codes:
            return {}

        rows = (
            (
                await self.db.execute(
                    select(EmployeePerformanceAdjustment).where(
                        EmployeePerformanceAdjustment.year_month == year_month,
                        EmployeePerformanceAdjustment.status == "active",
                        EmployeePerformanceAdjustment.employee_code.in_(employee_codes),
                    )
                )
            )
            .scalars()
            .all()
        )

        adjustment_by_employee: Dict[str, float] = {}
        for row in rows:
            employee_code = (getattr(row, "employee_code", None) or "").strip()
            if not employee_code:
                continue
            delta = self._to_float(getattr(row, "score_delta", None), 0.0)
            adjustment_by_employee[employee_code] = (
                adjustment_by_employee.get(employee_code, 0.0) + delta
            )
        return adjustment_by_employee

    async def _load_employee_performance_input_score_by_employee(
        self,
        year_month: str,
        assignments: list[Any],
    ) -> Dict[str, float]:
        employee_codes = sorted(
            {
                (row.employee_code or "").strip()
                for row in assignments
                if (row.employee_code or "").strip()
            }
        )
        if not employee_codes:
            return {}

        rows = (
            (
                await self.db.execute(
                    select(EmployeePerformanceInput).where(
                        EmployeePerformanceInput.year_month == year_month,
                        EmployeePerformanceInput.status == "active",
                        EmployeePerformanceInput.employee_code.in_(employee_codes),
                    )
                )
            )
            .scalars()
            .all()
        )

        score_by_employee: Dict[str, float] = {}
        pending_employee_codes: set[str] = set()
        for row in rows:
            employee_code = (getattr(row, "employee_code", None) or "").strip()
            if not employee_code:
                continue
            metric_score = self._calculate_input_metric_score(row)
            if metric_score is None:
                pending_employee_codes.add(employee_code)
                continue
            score_by_employee[employee_code] = (
                score_by_employee.get(employee_code, 0.0) + metric_score
            )
        return {
            employee_code: min(max(score, 0.0), 100.0)
            for employee_code, score in score_by_employee.items()
            if employee_code not in pending_employee_codes
        }, pending_employee_codes

    async def _load_default_commission_ratio_by_employee(
        self,
        year_month: str,
        assignments: list[Any],
    ) -> Dict[str, float]:
        employee_codes = sorted(
            {
                (row.employee_code or "").strip()
                for row in assignments
                if (row.employee_code or "").strip()
            }
        )
        if not employee_codes:
            return {}

        effective_cutoff = self._year_month_last_day(year_month)
        rows = (
            (
                await self.db.execute(
                    select(SalaryStructure)
                    .where(
                        SalaryStructure.status == "active",
                        SalaryStructure.employee_code.in_(employee_codes),
                        SalaryStructure.effective_date <= effective_cutoff,
                    )
                    .order_by(
                        SalaryStructure.employee_code,
                        SalaryStructure.effective_date.desc(),
                        SalaryStructure.id.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )

        ratio_by_employee: Dict[str, float] = {}
        for row in rows:
            employee_code = (getattr(row, "employee_code", None) or "").strip()
            if not employee_code:
                continue
            ratio = self._to_float(getattr(row, "commission_ratio", None), 0.0)
            if employee_code in ratio_by_employee:
                continue
            effective_date = self._coerce_date(getattr(row, "effective_date", None))
            if effective_date is not None and effective_date <= effective_cutoff:
                ratio_by_employee[employee_code] = ratio
        return ratio_by_employee

    def _resolve_commission_ratio(
        self,
        row: Any,
        *,
        employee_code: str,
        default_commission_ratio_by_employee: Mapping[str, float],
    ) -> tuple[float, str]:
        """解析「这个员工在这个店铺」的提成比例，返回 ``(比例, 来源)``。

        比例有**两个来源**，权威性不同：

        1. ``a_class.employee_shop_assignments.commission_ratio`` —— **权威来源**。
           它是「谁负责哪个店、这个店给他多少提成比例」的正式定义（可为空）。
        2. ``a_class.salary_structures.commission_ratio`` —— **员工级兜底**。
           归属行没填比例时用它；它是薪资结构上的默认值（NOT NULL DEFAULT 0）。

        以前这段「先取归属行、取不到再取薪资结构」的逻辑被**抄了三遍**
        （金额聚合 / 系数加权 / 店铺分摊），改一处必漏两处 ⇒ 现在收敛成一个方法。

        来源标记会写进 ``calculation_details``，让「这个人的提成比例到底哪来的」
        可审计 —— 之前完全看不出来，只能靠猜。
        """
        ratio = self._to_float(getattr(row, "commission_ratio", None), 0.0)
        if ratio > 0:
            return ratio, "shop_assignment"
        fallback = self._to_float(
            default_commission_ratio_by_employee.get(employee_code), 0.0
        )
        if fallback > 0:
            return fallback, "salary_structure_fallback"
        return 0.0, "missing"

    def _resolve_employee_performance_profile(
        self,
        employee_code: str,
        *,
        agg: Dict[str, Any],
        input_score_by_employee: Mapping[str, float],
        pending_input_employee_codes: set[str],
        assigned_codes: set[str],
        controlled_mode: bool,
        controlled_result: Optional[Dict[str, Any]] = None,
        attendance_adjustment_by_employee: Optional[Mapping[str, float]] = None,
        manual_adjustment_by_employee: Optional[Mapping[str, float]] = None,
    ) -> Dict[str, Any]:
        """解析一个人当月的绩效画像：分数 / 状态 / 来源 / 分数档位系数。

        提成和绩效工资必须用**同一个**分数档位系数，所以这里只解析一次，
        两个口子共用同一份画像 —— 否则就会出现「提成按 A 系数、绩效工资按 B 系数」。

        返回::

            {
                "performance_score": float | None,
                "calculation_status": str,
                "performance_source_type": str,
                "score_coefficient": float | None,   # 个人分数档位系数
            }
        """
        attendance_adjustment_by_employee = attendance_adjustment_by_employee or {}
        manual_adjustment_by_employee = manual_adjustment_by_employee or {}

        performance_score: Optional[float]
        if controlled_mode:
            if controlled_result is None:
                # 受控月份里不在个人考核范围内的人：不参与考核，
                # 没有个人分数，也就没有「个人分数档位系数」这一层约束。
                performance_score = None
                calculation_status = "not_participating"
                performance_source_type = "controlled_targets_v1"
            else:
                performance_score = controlled_result.get("performance_score")
                calculation_status = str(
                    controlled_result.get("calculation_status") or "pending_scope"
                )
                performance_source_type = str(
                    controlled_result.get("performance_source_type")
                    or "controlled_targets_v1"
                )
        else:
            calculation_status = "complete"
            performance_source_type = "shop_inherited"
            if employee_code in input_score_by_employee:
                performance_score = input_score_by_employee[employee_code]
                performance_source_type = "personal_inputs"
            elif self._to_float(agg.get("weighted_score_den"), 0.0) > 0:
                performance_score = self._to_float(
                    agg.get("weighted_score_num"), 0.0
                ) / self._to_float(agg.get("weighted_score_den"), 0.0)
            elif employee_code in pending_input_employee_codes:
                performance_score = None
                calculation_status = "pending_personal_input"
            else:
                performance_score = None
                if employee_code in assigned_codes:
                    calculation_status = "pending_store_performance"
                    performance_source_type = "pending"
                else:
                    # 既没有店铺归属，也没有个人绩效录入：明确记为「不参与考核」。
                    # 这类人（如总部、仓库、客服）不阻断整月结算，工资照常确认。
                    calculation_status = "not_participating"
                    performance_source_type = "not_participating"

        if performance_score is not None:
            performance_score += self._to_float(
                attendance_adjustment_by_employee.get(employee_code), 0.0
            )
            performance_score += self._to_float(
                manual_adjustment_by_employee.get(employee_code), 0.0
            )
            performance_score = min(max(performance_score, 0.0), 100.0)

        score_coefficient = (
            calculate_score_coefficient(performance_score)
            if performance_score is not None
            else None
        )
        return {
            "performance_score": performance_score,
            "calculation_status": calculation_status,
            "performance_source_type": performance_source_type,
            "score_coefficient": score_coefficient,
        }

    async def build_settlement_preview(self, year_month: str) -> Dict[str, Any]:
        """结算预览：谁在哪家店、预计拿到多少钱。

        **只读，不写库。** 页面上的钱一律以这里为准 ——
        前端不再自己算「可分配利润 × 提成比例」。

        口径（ADR-2026-11-21）：

        * **提成 = max(可分配利润, 0) × 归属提成比** —— **零系数**。
          店铺赛马排名与个人分数档位**都不参与提成金额**。
        * 页面里的 ``shop_coefficient`` / ``settlement_coefficient`` /
          ``score_coefficient`` 现在是**纯考核展示**（赛马评级 + 个人档位），
          **不参与任何金额**，前端须显式标注这一点。

        数据来源与 :meth:`calculate_month` 完全一致：

        * 已算好的个人绩效（``c_class.employee_performance``）→ 个人分数档位系数
        * 已算好的店铺绩效（``c_class.performance_scores``）→ 店铺赛马评级（仅展示）
        * 利润基数（``finance.shop_profit_basis``）+ 可分配率配置 → 可分配利润
        * 归属关系（``a_class.employee_shop_assignments``）→ 归属提成比

        返回结构::

            {
              "year_month": "2026-10",
              "employees": [
                {
                  "employee_code": "EMP260001",
                  "performance_score": 85.0,
                  "score_coefficient": 1.0,
                  "settlement_coefficient": 1.0,
                  "calculation_status": "complete",
                  "expected_commission": 279.15,
                  "shops": [
                    {
                      "platform_code": "shopee",
                      "shop_id": "1407964586",
                      "commission_ratio": 0.5,
                      "allocatable_profit_rate": 0.25,
                      "allocatable_profit_amount": 120.0,
                      "profit_basis_amount": 480.0,
                      "shop_coefficient": 1.0,
                      "settlement_coefficient": 1.0,
                      "estimated_commission": 60.0,
                      "commission_zero_reason": null
                    }
                  ]
                }
              ]
            }
        """
        assignment_rows = (
            (
                await self.db.execute(
                    select(EmployeeShopAssignment)
                    .where(EmployeeShopAssignment.status == "active")
                    .where(EmployeeShopAssignment.year_month == year_month)
                )
            )
            .scalars()
            .all()
        )
        if not assignment_rows:
            return {"year_month": year_month, "employees": []}

        # 哪些店算「有效经营店铺」（账号启用 + 角色是经营店铺）。
        # ⚠️ 这里**不再用 INNER JOIN 把归属行筛掉** ——
        # 以前 JOIN 不上的归属行会被静默丢弃，页面表现是「人还在、钱没了」，
        # 而且没有任何提示，运营根本查不出原因。
        # 现在改成显式标记，由零提成原因把话说明白。
        eligible_shop_keys = await self._load_eligible_shop_keys()
        assignments = [
            SimpleNamespace(
                employee_code=getattr(row, "employee_code", None),
                platform_code=getattr(row, "platform_code", None),
                shop_id=getattr(row, "shop_id", None),
                commission_ratio=getattr(row, "commission_ratio", None),
                is_eligible_shop=(
                    self._shop_key(
                        getattr(row, "platform_code", None),
                        getattr(row, "shop_id", None),
                    )
                    in eligible_shop_keys
                ),
            )
            for row in assignment_rows
        ]

        cfg_rows = (
            (
                await self.db.execute(
                    select(ShopCommissionConfig).where(
                        ShopCommissionConfig.year_month == year_month
                    )
                )
            )
            .scalars()
            .all()
        )
        allocatable_by_shop = {
            self._shop_key(row.platform_code, row.shop_id): self._to_float(
                row.allocatable_profit_rate, 0.0
            )
            for row in cfg_rows
        }
        profit_basis_by_shop = await self._load_profit_basis_by_shop(
            year_month, assignments
        )
        performance_by_shop = await self._load_store_performance_by_shop(
            year_month, assignments
        )
        # 店铺级考核状态（「本月不参与考核」「亏损」「待补数据」）——
        # 前端要靠它区分「这家店没参与考核」和「这家店参与考核但没分钱」。
        shop_status_by_key: Dict[str, Dict[str, Any]] = {}
        for score_row in (
            (
                await self.db.execute(
                    select(PerformanceScore).where(
                        PerformanceScore.period == year_month
                    )
                )
            )
            .scalars()
            .all()
        ):
            details = getattr(score_row, "score_details", None) or {}
            summary = details.get("summary", {}) if isinstance(details, dict) else {}
            profit_detail = (
                details.get("profit", {}) if isinstance(details, dict) else {}
            )
            shop_status_by_key[
                self._shop_key(score_row.platform_code, score_row.shop_id)
            ] = {
                "calculation_status": str(summary.get("calculation_status") or ""),
                "profit_status": str((profit_detail or {}).get("status") or ""),
                "ranking_pool": str(summary.get("ranking_pool") or ""),
                "message": str(summary.get("message") or ""),
                "total_score": self._to_float(
                    getattr(score_row, "total_score", None), 0.0
                ),
                "rank": getattr(score_row, "rank", None),
                "shop_coefficient": (
                    self._to_float(
                        getattr(score_row, "performance_coefficient", None), 1.0
                    )
                    if getattr(score_row, "performance_coefficient", None) is not None
                    else None
                ),
            }
        default_commission_ratio_by_employee = (
            await self._load_default_commission_ratio_by_employee(
                year_month, assignments
            )
        )

        employee_codes = sorted(
            {
                str(row.employee_code or "").strip()
                for row in assignments
                if str(row.employee_code or "").strip()
            }
        )
        performance_rows = (
            (
                await self.db.execute(
                    select(EmployeePerformance).where(
                        EmployeePerformance.year_month == year_month,
                        EmployeePerformance.employee_code.in_(employee_codes),
                    )
                )
            )
            .scalars()
            .all()
        )
        performance_by_employee = {
            str(row.employee_code or "").strip(): row for row in performance_rows
        }

        by_employee: Dict[str, Dict[str, Any]] = {}
        for row in assignments:
            employee_code = str(row.employee_code or "").strip()
            if not employee_code:
                continue
            ratio, ratio_source = self._resolve_commission_ratio(
                row,
                employee_code=employee_code,
                default_commission_ratio_by_employee=default_commission_ratio_by_employee,
            )
            shop_key = self._shop_key(row.platform_code, row.shop_id)
            basis_info = profit_basis_by_shop.get(shop_key, {})
            # 「这家店本月有没有结算快照」是提成为什么是 0 的第一个答案：
            # 没有快照 = 月度结算还没做，金额无从谈起（不能报成「利润为 0」）。
            profit_basis_available = shop_key in profit_basis_by_shop
            profit_basis_locked = bool(basis_info.get("is_locked"))
            profit_basis_amount = self._to_float(
                basis_info.get("profit_basis_amount"),
                0.0,
            )
            is_eligible_shop = bool(getattr(row, "is_eligible_shop", True))
            alloc_rate = self._to_float(allocatable_by_shop.get(shop_key, 0.0), 0.0)
            # 「可分配利润」展示值保留 2 位小数，但**计算提成用未舍入的值** ——
            # 后端算提成时中间步骤不舍入，只在最后对合计舍入。
            # 中间多舍一次，页面就会比工资单多 1 分钱。
            allocatable_profit_exact = (
                0.0
                if not is_eligible_shop
                else float(
                    calculate_shop_allocatable_profit(
                        profit_basis_amount=profit_basis_amount,
                        allocatable_profit_rate=alloc_rate,
                    )
                )
            )
            allocatable_profit_amount = round(allocatable_profit_exact, 2)
            shop_coefficient = self._to_float(
                performance_by_shop.get(shop_key, {}).get("performance_coefficient"),
                1.0,
            )

            employee_perf = performance_by_employee.get(employee_code)
            performance_score = getattr(employee_perf, "performance_score", None)
            score_coefficient = (
                calculate_score_coefficient(performance_score)
                if performance_score is not None
                else None
            )
            settlement = describe_settlement_coefficient(
                shop_coefficient=shop_coefficient,
                score_coefficient=score_coefficient,
            )
            settlement_coefficient = settlement["settlement_coefficient"]
            # ⚠️ 提成公式的唯一实现处是 backend/services/commission_caliber.py。
            # 提成**零系数**：店铺赛马排名与个人分数档位都不参与提成金额。
            estimated_commission = (
                0.0
                if not is_eligible_shop
                else round(
                    float(
                        calculate_employee_commission(
                            profit_basis_amount=profit_basis_amount,
                            allocatable_profit_rate=alloc_rate,
                            commission_ratio=ratio,
                        )
                    ),
                    2,
                )
            )

            entry = by_employee.setdefault(
                employee_code,
                {
                    "employee_code": employee_code,
                    "performance_score": performance_score,
                    "score_coefficient": score_coefficient,
                    "settlement_coefficient": settlement_coefficient,
                    "calculation_status": str(
                        getattr(employee_perf, "calculation_status", "") or ""
                    ),
                    "performance_source_type": str(
                        getattr(employee_perf, "performance_source_type", "") or ""
                    ),
                    "expected_commission": 0.0,
                    "shops": [],
                },
            )
            entry["shops"].append(
                {
                    "platform_code": str(row.platform_code or "").lower(),
                    "shop_id": row.shop_id,
                    "commission_ratio": round(ratio, 6),
                    "commission_ratio_source": ratio_source,
                    "allocatable_profit_rate": round(alloc_rate, 6),
                    "allocatable_profit_amount": allocatable_profit_amount,
                    "profit_basis_amount": round(profit_basis_amount, 2),
                    "profit_basis_available": profit_basis_available,
                    "profit_basis_locked": profit_basis_locked,
                    "cost_status": str(basis_info.get("cost_status") or ""),
                    "shop_eligible": is_eligible_shop,
                    "shop_coefficient": shop_coefficient,
                    "settlement_coefficient": settlement_coefficient,
                    "estimated_commission": estimated_commission,
                    "calculation_status": (
                        shop_status_by_key.get(shop_key, {}).get("calculation_status")
                        or ""
                    ),
                    "profit_status": (
                        shop_status_by_key.get(shop_key, {}).get("profit_status") or ""
                    ),
                    "ranking_pool": (
                        shop_status_by_key.get(shop_key, {}).get("ranking_pool") or ""
                    ),
                    "shop_total_score": shop_status_by_key.get(shop_key, {}).get(
                        "total_score"
                    ),
                    "shop_rank": shop_status_by_key.get(shop_key, {}).get("rank"),
                    "commission_zero_reason": (
                        "该店账号已停用或不是经营店铺，本月暂不参与提成"
                        if not is_eligible_shop
                        else commission_zero_reason(
                            is_rate_configured=shop_key in allocatable_by_shop,
                            allocatable_rate=alloc_rate,
                            profit_basis_amount=profit_basis_amount,
                            # 必须把实际算出来的预计提成传进去：有提成时不能报「提成为 0」
                            estimated_total_commission=estimated_commission,
                            has_assignment=True,
                            cost_status=str(basis_info.get("cost_status") or ""),
                            commission_ratio=ratio,
                            # 快照有没有生成/锁定 —— 这是「为什么是 0」的第一答案
                            profit_basis_available=profit_basis_available,
                            profit_basis_locked=(
                                profit_basis_locked if profit_basis_available else None
                            ),
                        )
                    )
                    or (
                        "本店本月结算利润为 0，暂不产生提成"
                        if estimated_commission <= 0
                        else None
                    ),
                }
            )
            # 合计要「先累加未舍入值、最后舍入一次」，与后端一致。
            # 每家店都 round 一次再累加，会和工资单差 1 分钱。
            # ⚠️ 提成零系数 —— 累加的也是「可分配利润 × 归属提成比」，
            # 通过真源模块计算，避免在别处复刻公式。
            entry["expected_commission_raw"] = self._to_float(
                entry.get("expected_commission_raw"), 0.0
            ) + float(
                calculate_employee_shop_commission(
                    allocatable_profit=allocatable_profit_exact,
                    commission_ratio=ratio,
                )
            )

        employees = sorted(by_employee.values(), key=lambda item: item["employee_code"])
        for entry in employees:
            entry["expected_commission"] = round(
                self._to_float(entry.pop("expected_commission_raw", 0.0), 0.0), 2
            )
        return {
            "year_month": year_month,
            "employees": employees,
            # 口径说明：前端直接渲染，避免运营以为系数会影响提成。
            "caliber_note": (
                "预计提成 = 可分配利润 × 归属提成比（零系数）；"
                "赛马评级与绩效分数仅用于考核展示，不参与提成金额"
            ),
            "coefficient_display_only": True,
        }

    async def build_commission_estimate(
        self,
        year_month: str,
        overrides: list[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """试算预览：把「改了还没保存」的归属配置交给后端算一遍。

        **只读，不写库。**

        为什么需要这个接口
        ----------------
        页面上的可分配率与归属提成比是人工配置，运营改了但还没保存时，
        库里读不到新值。以前前端会自己乘一遍「利润基数 × 可分配率 × 提成比 × 系数」
        来显示试算值 —— 这就是**第二套口径**，页面上的数和工资单上的数会对不上。

        现在前端只把**待保存的输入**（可分配率、归属提成比）传上来，
        金额一律由 :mod:`backend.services.commission_caliber` 算 ——
        提成公式在系统里只有一份实现。

        参数
        ----
        year_month:
            目标月份 ``YYYY-MM``。
        overrides:
            待试算的配置行，每项含 ``employee_code`` / ``platform_code`` /
            ``shop_id`` / ``commission_ratio`` / ``allocatable_profit_rate``。

        返回
        ----
        ``{"year_month": ..., "rows": [...]}``，每行含利润基数、可分配利润、
        预计提成与零提成原因。
        """
        rows: list[Dict[str, Any]] = []
        if not overrides:
            return {"year_month": year_month, "rows": rows}

        # 只取与试算相关的店铺，去重后一次性读利润基数。
        shop_keys: Dict[str, tuple[str, str]] = {}
        for item in overrides:
            platform_code = str(item.get("platform_code") or "").lower()
            shop_id = str(item.get("shop_id") or "")
            if not platform_code or not shop_id:
                continue
            shop_keys[self._shop_key(platform_code, shop_id)] = (platform_code, shop_id)

        basis_by_shop = await self._load_profit_basis_by_shop(
            year_month,
            [
                SimpleNamespace(platform_code=platform_code, shop_id=shop_id)
                for platform_code, shop_id in shop_keys.values()
            ],
        )

        # 哪些店配过可分配率（区分「忘了配」与「决定本月不分」）。
        configured_shop_keys = {
            self._shop_key(row.platform_code, row.shop_id)
            for row in (
                (
                    await self.db.execute(
                        select(ShopCommissionConfig).where(
                            ShopCommissionConfig.year_month == year_month
                        )
                    )
                )
                .scalars()
                .all()
            )
        }

        for item in overrides:
            employee_code = str(item.get("employee_code") or "").strip()
            platform_code = str(item.get("platform_code") or "").lower()
            shop_id = str(item.get("shop_id") or "")
            if not employee_code or not platform_code or not shop_id:
                continue
            shop_key = self._shop_key(platform_code, shop_id)
            basis = basis_by_shop.get(shop_key, {})
            # 试算与结算预览**同源**：同一套读数、同一套原因文案。
            profit_basis_available = shop_key in basis_by_shop
            profit_basis_locked = bool(basis.get("is_locked"))
            profit_basis_amount = self._to_float(basis.get("profit_basis_amount"), 0.0)
            cost_status = str(basis.get("cost_status") or "missing_labor_allocation")
            alloc_rate = self._to_float(item.get("allocatable_profit_rate"), 0.0)
            ratio = self._to_float(item.get("commission_ratio"), 0.0)

            # ⚠️ 提成公式的唯一实现处是 backend/services/commission_caliber.py。
            allocatable_profit = calculate_shop_allocatable_profit(
                profit_basis_amount=profit_basis_amount,
                allocatable_profit_rate=alloc_rate,
            )
            estimated_commission = calculate_employee_commission(
                profit_basis_amount=profit_basis_amount,
                allocatable_profit_rate=alloc_rate,
                commission_ratio=ratio,
            )
            rows.append(
                {
                    "employee_code": employee_code,
                    "platform_code": platform_code,
                    "shop_id": shop_id,
                    "profit_basis_amount": round(profit_basis_amount, 2),
                    "allocatable_profit_rate": round(alloc_rate, 6),
                    "commission_ratio": round(ratio, 6),
                    "allocatable_profit_amount": round(float(allocatable_profit), 2),
                    "estimated_commission": round(float(estimated_commission), 2),
                    "cost_status": cost_status,
                    "profit_basis_available": profit_basis_available,
                    "profit_basis_locked": profit_basis_locked,
                    "commission_zero_reason": commission_zero_reason(
                        is_rate_configured=shop_key in configured_shop_keys,
                        allocatable_rate=alloc_rate,
                        profit_basis_amount=profit_basis_amount,
                        estimated_total_commission=float(estimated_commission),
                        has_assignment=True,
                        cost_status=cost_status,
                        commission_ratio=ratio,
                        # 与结算预览同源：快照没生成就说快照没生成。
                        profit_basis_available=profit_basis_available,
                        profit_basis_locked=(
                            profit_basis_locked if profit_basis_available else None
                        ),
                    ),
                }
            )

        return {"year_month": year_month, "rows": rows}

    async def calculate_month(
        self,
        year_month: str,
        commit: bool = True,
        eligible_shop_keys: set[str] | None = None,
    ) -> Dict[str, Any]:
        try:
            datetime.strptime(year_month, "%Y-%m")
        except ValueError as exc:
            raise ValueError("year_month format must be YYYY-MM") from exc

        period_lock = PayrollPeriodLockService(self.db)
        await period_lock.acquire_month_transaction_lock(year_month=year_month)
        await period_lock.assert_month_mutable(year_month=year_month)
        controlled_context = await self._load_controlled_personal_context(year_month)

        assignment_rows = (
            (
                await self.db.execute(
                    select(EmployeeShopAssignment)
                    .join(
                        ShopAccount,
                        and_(
                            func.lower(ShopAccount.platform)
                            == func.lower(EmployeeShopAssignment.platform_code),
                            ShopAccount.enabled.is_(True),
                            ShopAccount.business_role == "operating_store",
                            or_(
                                ShopAccount.platform_shop_id
                                == EmployeeShopAssignment.shop_id,
                                ShopAccount.shop_account_id
                                == EmployeeShopAssignment.shop_id,
                            ),
                        ),
                    )
                    .where(EmployeeShopAssignment.status == "active")
                    .where(EmployeeShopAssignment.year_month == year_month)
                )
            )
            .scalars()
            .all()
        )
        if eligible_shop_keys is not None:
            normalized_eligible_shop_keys = {
                str(key).strip().lower() for key in eligible_shop_keys
            }
            assignment_rows = [
                row
                for row in assignment_rows
                if self._shop_key(
                    getattr(row, "platform_code", None),
                    getattr(row, "shop_id", None),
                )
                in normalized_eligible_shop_keys
            ]
        input_population_rows = (
            (
                await self.db.execute(
                    select(EmployeePerformanceInput).where(
                        EmployeePerformanceInput.year_month == year_month,
                        EmployeePerformanceInput.status == "active",
                    )
                )
            )
            .scalars()
            .all()
        )
        salary_population_rows = (
            (
                await self.db.execute(
                    select(SalaryStructure).where(
                        SalaryStructure.status == "active",
                        SalaryStructure.effective_date
                        <= self._year_month_last_day(year_month),
                    )
                )
            )
            .scalars()
            .all()
        )
        population_codes = {
            str(getattr(row, "employee_code", "") or "").strip()
            for row in [
                *assignment_rows,
                *input_population_rows,
                *salary_population_rows,
            ]
            if str(getattr(row, "employee_code", "") or "").strip()
        }
        if controlled_context is not None:
            population_codes.update(
                str(getattr(scope, "employee_code", "") or "").strip()
                for scope in controlled_context["scopes"]
                if str(getattr(scope, "employee_code", "") or "").strip()
            )
        if not population_codes:
            return {
                "year_month": year_month,
                "employee_count": 0,
                "commission_upserts": 0,
                "performance_upserts": 0,
                "formal_employee_codes": [],
                "source": "employee_shop_assignments + shop_commission_config + profit_basis_amount",
            }
        assignments = [
            SimpleNamespace(
                employee_code=getattr(row, "employee_code", None),
                platform_code=getattr(row, "platform_code", None),
                shop_id=getattr(row, "shop_id", None),
                commission_ratio=getattr(row, "commission_ratio", None),
                status=getattr(row, "status", None),
                year_month=getattr(row, "year_month", None),
            )
            for row in assignment_rows
        ]
        assigned_codes = {
            str(row.employee_code or "").strip()
            for row in assignments
            if str(row.employee_code or "").strip()
        }
        employee_rows = [
            *assignments,
            *[
                SimpleNamespace(employee_code=employee_code)
                for employee_code in sorted(population_codes - assigned_codes)
            ],
        ]

        cfg_rows = (
            (
                await self.db.execute(
                    select(ShopCommissionConfig).where(
                        ShopCommissionConfig.year_month == year_month
                    )
                )
            )
            .scalars()
            .all()
        )
        # 可分配率缺省口径：某店当月**没有配置行** = 该店本月不参与提成分配（0）。
        # 必须与前端「店铺归属与提成比」页面、统计接口的缺省值保持一致，
        # 否则会出现「页面显示 0、实发却按 100% 给」的钱差。
        allocatable_by_shop = {
            self._shop_key(row.platform_code, row.shop_id): self._to_float(
                row.allocatable_profit_rate, 0.0
            )
            for row in cfg_rows
        }

        metrics_by_shop = await self._load_shop_metrics(year_month)
        profit_basis_by_shop = await self._load_profit_basis_by_shop(
            year_month, assignments
        )
        performance_by_shop = await self._load_store_performance_by_shop(
            year_month, assignments
        )
        attendance_adjustment_by_employee = (
            await self._load_attendance_adjustment_by_employee(
                year_month, employee_rows
            )
        )
        manual_adjustment_by_employee = await self._load_manual_adjustment_by_employee(
            year_month, employee_rows
        )
        input_score_by_employee, pending_input_employee_codes = (
            await self._load_employee_performance_input_score_by_employee(
                year_month, employee_rows
            )
        )
        default_commission_ratio_by_employee = (
            await self._load_default_commission_ratio_by_employee(
                year_month, employee_rows
            )
        )

        commission_agg: Dict[str, Dict[str, Any]] = {}
        performance_agg: Dict[str, Dict[str, float]] = {}
        for row in assignments:
            employee_code = (row.employee_code or "").strip()
            if not employee_code:
                continue

            shop_key = self._shop_key(row.platform_code, row.shop_id)
            metric = metrics_by_shop.get(shop_key, {})
            basis = profit_basis_by_shop.get(shop_key, {})
            self._require_complete_profit_basis(shop_key, basis)
            score = performance_by_shop.get(shop_key, {})

            monthly_sales = self._to_float(metric.get("monthly_sales"), 0.0)
            achievement_rate = self._normalize_achievement_rate(
                metric.get("achievement_rate")
            )
            profit_basis_amount = self._to_float(basis.get("profit_basis_amount"), 0.0)
            alloc_rate = self._to_float(allocatable_by_shop.get(shop_key, 0.0), 0.0)
            # ⚠️ 可分配利润的唯一实现处是 backend/services/commission_caliber.py。
            alloc_profit = float(
                calculate_shop_allocatable_profit(
                    profit_basis_amount=profit_basis_amount,
                    allocatable_profit_rate=alloc_rate,
                )
            )

            # Performance aggregation: assignment means full responsibility for the shop.
            perf_rec = performance_agg.setdefault(
                employee_code,
                {
                    "sales_amount": 0.0,
                    "weighted_rate_num": 0.0,
                    "weighted_rate_den": 0.0,
                    "weighted_score_num": 0.0,
                    "weighted_score_den": 0.0,
                },
            )
            perf_rec["sales_amount"] += monthly_sales
            perf_rec["weighted_rate_num"] += achievement_rate * monthly_sales
            perf_rec["weighted_rate_den"] += monthly_sales

            if score:
                store_weight = self._to_float(score.get("sales_target"), 0.0)
                if store_weight <= 0:
                    store_weight = monthly_sales if monthly_sales > 0 else 1.0
                store_score = self._to_float(score.get("total_score"), 0.0)
                perf_rec["weighted_score_num"] += store_score * store_weight
                perf_rec["weighted_score_den"] += store_weight

            # Commission aggregation: still based on commission ratio.
            ratio, ratio_source = self._resolve_commission_ratio(
                row,
                employee_code=employee_code,
                default_commission_ratio_by_employee=default_commission_ratio_by_employee,
            )
            comm_rec = commission_agg.setdefault(
                employee_code,
                {
                    "sales_amount": 0.0,
                    "commission_amount": 0.0,
                    "weighted_rate_num": 0.0,
                    "weighted_rate_den": 0.0,
                    "ratio_sources": set(),
                    "has_positive_ratio": False,
                },
            )
            if ratio > 0:
                comm_rec["has_positive_ratio"] = True
                comm_rec["ratio_sources"].add(ratio_source)
            sales_share = monthly_sales * ratio
            comm_rec["sales_amount"] += sales_share
            # ⚠️ 提成公式的唯一实现处是 backend/services/commission_caliber.py。
            comm_rec["commission_amount"] += float(
                calculate_employee_shop_commission(
                    allocatable_profit=alloc_profit,
                    commission_ratio=ratio,
                )
            )
            comm_rec["weighted_rate_num"] += achievement_rate * sales_share
            comm_rec["weighted_rate_den"] += sales_share

        for employee_code in population_codes:
            performance_agg.setdefault(
                employee_code,
                {
                    "sales_amount": 0.0,
                    "weighted_rate_num": 0.0,
                    "weighted_rate_den": 0.0,
                    "weighted_score_num": 0.0,
                    "weighted_score_den": 0.0,
                },
            )

        commission_upserts = 0
        performance_upserts = 0
        commission_allocations: list[dict[str, Any]] = []
        formal_employee_codes: set[str] = set()
        controlled_results: dict[str, dict[str, Any]] = {}
        blocked_commission_codes: set[str] = set()
        refreshed_draft_payrolls: dict[str, Any] = {}
        if controlled_context is not None:
            if controlled_context["scope_confirmed"]:
                controlled_results = self.build_controlled_personal_results(
                    scopes=controlled_context["scopes"],
                    assignments_by_employee=controlled_context[
                        "assignments_by_employee"
                    ],
                    metrics=controlled_context["metrics"],
                    entry_scores_by_employee=controlled_context[
                        "entry_scores_by_employee"
                    ],
                    entry_details_by_employee=controlled_context[
                        "entry_details_by_employee"
                    ],
                    shop_scores=controlled_context["shop_scores"],
                )
            else:
                controlled_results = {
                    employee_code: {
                        "performance_score": None,
                        "calculation_status": "pending_scope",
                        "performance_source_type": "controlled_targets_v1",
                        "calculation_details": {
                            "source": "controlled_targets_v1",
                            "status": "pending_scope",
                            "message": "personal performance scope is not confirmed",
                        },
                    }
                    for employee_code in assigned_codes
                }
            _, blocked_commission_codes = self.partition_controlled_commission_codes(
                controlled_results
            )
            refreshed_draft_payrolls = (
                await self._refresh_draft_payroll_variable_income(
                    year_month=year_month,
                    employee_codes={
                        employee_code
                        for employee_code, result in controlled_results.items()
                        if result.get("calculation_status")
                        in {"partial", "pending_scope", "not_participating"}
                    },
                )
            )
            if blocked_commission_codes:
                await self.db.execute(
                    delete(EmployeeCommission).where(
                        EmployeeCommission.year_month == year_month,
                        EmployeeCommission.employee_code.in_(blocked_commission_codes),
                    )
                )

        # ------------------------------------------------------------------
        # 绩效画像：先解析每个人当月的分数与分数档位系数，
        # 提成和绩效工资共用这一份，避免同一个人出现两套系数。
        # ------------------------------------------------------------------
        controlled_mode = controlled_context is not None
        employee_profiles: Dict[str, Dict[str, Any]] = {}
        for employee_code in population_codes:
            employee_profiles[employee_code] = (
                self._resolve_employee_performance_profile(
                    employee_code,
                    agg=performance_agg.get(employee_code, {}),
                    input_score_by_employee=input_score_by_employee,
                    pending_input_employee_codes=pending_input_employee_codes,
                    assigned_codes=assigned_codes,
                    controlled_mode=controlled_mode,
                    controlled_result=controlled_results.get(employee_code),
                    attendance_adjustment_by_employee=attendance_adjustment_by_employee,
                    manual_adjustment_by_employee=manual_adjustment_by_employee,
                )
            )

        # 员工的**纯个人**绩效分数档位系数 + 每店系数拆解，供审计与页面复用。
        # ⚠️ 不再有「按店取 min 后加权」的结算系数 —— 提成已零系数，
        # 绩效工资只用纯个人档位系数（ADR-2026-11-21）。
        employee_settlement_coefficient: Dict[str, float] = {}
        employee_settlement_details: Dict[str, Dict[str, Any]] = {}

        for employee_code, rec in commission_agg.items():
            if employee_code in blocked_commission_codes:
                continue
            sales_amount = rec["sales_amount"]
            profile = employee_profiles.get(employee_code, {})
            employee_score_coefficient = profile.get("score_coefficient")
            commission_amount = 0.0
            shop_coefficients: list[Dict[str, Any]] = []
            for row in assignments:
                if (row.employee_code or "").strip() != employee_code:
                    continue
                ratio, _ratio_source = self._resolve_commission_ratio(
                    row,
                    employee_code=employee_code,
                    default_commission_ratio_by_employee=default_commission_ratio_by_employee,
                )
                if ratio <= 0:
                    continue
                shop_key = self._shop_key(row.platform_code, row.shop_id)

                # 结算系数 = min(店铺结算系数, 个人分数档位系数)
                # 店铺结算系数 = min(该店排名档位, 该店分数档位)，由店铺绩效模块写入。
                # ⚠️ 仅用于**审计与展示**：提成已零系数，不再乘它。
                shop_coefficient = self._to_float(
                    performance_by_shop.get(shop_key, {}).get(
                        "performance_coefficient"
                    ),
                    1.0,
                )
                settlement = describe_settlement_coefficient(
                    shop_coefficient=shop_coefficient,
                    score_coefficient=employee_score_coefficient,
                )
                settlement_coefficient = settlement["settlement_coefficient"]

                profit_basis_amount = self._to_float(
                    profit_basis_by_shop.get(shop_key, {}).get("profit_basis_amount"),
                    0.0,
                )
                # 可分配率缺省口径必须与聚合段、统计接口、前端一致：未配置 = 0。
                alloc_rate = self._to_float(
                    allocatable_by_shop.get(shop_key, 0.0),
                    0.0,
                )
                # ⚠️ 提成公式的唯一实现处是 backend/services/commission_caliber.py。
                # 这里**不再乘任何系数** —— 店铺赛马排名与个人分数档位都不参与提成金额。
                # 口径：某员工从某店分到的提成 = max(可分配利润, 0) × 归属提成比。
                allocation_amount = float(
                    calculate_employee_commission(
                        profit_basis_amount=profit_basis_amount,
                        allocatable_profit_rate=alloc_rate,
                        commission_ratio=ratio,
                    )
                )
                commission_amount += allocation_amount
                # 系数拆解仍然保留：它是**审计与展示**用的（谁把系数压下来了），
                # 但**不再参与提成金额**（提成已零系数）。
                shop_coefficients.append(
                    {
                        "shop_key": shop_key,
                        "commission_ratio": round(ratio, 6),
                        "allocatable_profit_rate": round(alloc_rate, 6),
                        "profit_basis_amount": round(profit_basis_amount, 2),
                        "commission_amount": round(allocation_amount, 2),
                        **settlement,
                    }
                )
                commission_allocations.append(
                    {
                        "employee_code": employee_code,
                        "platform_code": str(row.platform_code or "").lower(),
                        "shop_id": row.shop_id,
                        "commission_amount": allocation_amount,
                        "settlement_coefficient": round(settlement_coefficient, 6),
                    }
                )

            if sales_amount > 0:
                commission_rate = commission_amount / sales_amount
            else:
                commission_rate = 0.0

            # 尾差吸收：提成**总额**是「各店未舍入金额累加后统一舍入一次」，
            # 而逐店明细各自舍入后再相加，可能差 1 分
            # （例：黄嘉矩 9.22 + 144.67 = 153.89，但实发总额是 153.88）。
            # 把这笔尾差并到金额最大的那家店，保证
            # 「页面上的逐店明细加起来 == 页面上的提成总额 == 工资单实发」。
            _absorb_commission_rounding_residue(shop_coefficients, commission_amount)

            # 员工级系数 = **纯个人的绩效分数档位系数**（不再是逐店加权平均）。
            employee_settlement_coefficient[employee_code] = (
                float(employee_score_coefficient)
                if employee_score_coefficient is not None
                else 1.0
            )
            employee_settlement_details[employee_code] = {
                "settlement_coefficient": round(
                    employee_settlement_coefficient[employee_code], 6
                ),
                "score_coefficient": employee_score_coefficient,
                "shops": shop_coefficients,
            }

            refreshed_payroll = refreshed_draft_payrolls.get(employee_code)
            if refreshed_payroll is not None:
                refreshed_payroll.commission = commission_amount
                PayrollGenerationService.recalculate_record_totals(refreshed_payroll)

            ratio_sources = sorted(
                str(item) for item in (rec.get("ratio_sources") or ())
            )
            has_ratio = bool(rec.get("has_positive_ratio"))
            calculation_status = "calculated" if has_ratio else "no_ratio"
            calculation_details: Dict[str, Any] = {
                "ratio_sources": ratio_sources,
                "commission_rate": round(commission_rate, 6),
                "sales_amount": round(sales_amount, 2),
                "inherited_coefficient": round(
                    employee_settlement_coefficient[employee_code], 6
                ),
                "settlement_coefficient": round(
                    employee_settlement_coefficient[employee_code], 6
                ),
                "score_coefficient": employee_score_coefficient,
                "shop_coefficients": shop_coefficients,
                "allocation_count": len(shop_coefficients),
            }
            if not has_ratio:
                # 以前这里会直接跳过 ⇒ 连一行记录都不留，
                # 工资单提成恒 0，界面上却看不出「他压根没配提成比例」。
                # 现在照样落一行（金额 0）+ 明确状态，并把原因写进审计字段。
                calculation_details["reason"] = (
                    "no commission ratio configured; set "
                    "employee_shop_assignments.commission_ratio or "
                    "salary_structures.commission_ratio"
                )

            comm = (
                await self.db.execute(
                    select(EmployeeCommission).where(
                        EmployeeCommission.employee_code == employee_code,
                        EmployeeCommission.year_month == year_month,
                    )
                )
            ).scalar_one_or_none()
            if comm:
                comm.sales_amount = sales_amount
                comm.commission_amount = commission_amount
                comm.commission_rate = commission_rate
                comm.calculation_status = calculation_status
                comm.calculation_details = calculation_details
                comm.calculated_at = datetime.now(timezone.utc)
            else:
                self.db.add(
                    EmployeeCommission(
                        employee_code=employee_code,
                        year_month=year_month,
                        sales_amount=sales_amount,
                        commission_amount=commission_amount,
                        commission_rate=commission_rate,
                        calculation_status=calculation_status,
                        calculation_details=calculation_details,
                        calculated_at=datetime.now(timezone.utc),
                    )
                )
            commission_upserts += 1

        if controlled_context is not None:
            # A controlled month has one authoritative personal population: its scope.
            # Live assignments may still feed independent commission, never personal scores.
            controlled_scope_codes = {
                str(getattr(scope, "employee_code", "") or "").strip()
                for scope in controlled_context["scopes"]
                if str(getattr(scope, "employee_code", "") or "").strip()
            }
            performance_agg = {
                employee_code: aggregate
                for employee_code, aggregate in performance_agg.items()
                if employee_code in controlled_scope_codes
            }

        for employee_code, rec in (
            performance_agg.items() if controlled_context is None else ()
        ):
            sales_amount = rec["sales_amount"]
            if rec["weighted_rate_den"] > 0:
                achievement_rate = rec["weighted_rate_num"] / rec["weighted_rate_den"]
            else:
                achievement_rate = 0.0
            # 绩效画像已经在提成循环之前解析好了，这里直接复用，
            # 保证「绩效工资」和「提成」用的是同一个系数口径。
            profile = employee_profiles.get(employee_code, {})
            performance_score = profile.get("performance_score")
            calculation_status = str(
                profile.get("calculation_status") or "pending_store_performance"
            )
            performance_source_type = str(
                profile.get("performance_source_type") or "shop_inherited"
            )
            if performance_score is not None and calculation_status == "complete":
                formal_employee_codes.add(employee_code)

            # 绩效工资的系数 = **纯个人的绩效分数档位系数**（不含店铺排名）。
            # ⚠️ 语义变更（ADR-2026-11-21）：本字段原先存的是「逐店结算系数的
            # 销售额加权平均」，含店铺赛马排名 ⇒ 与绩效工资口径不符，已废弃。
            # 提成已零系数，不再需要「按店取 min 后加权」。
            settlement_coefficient = None
            if calculation_status == "complete" and performance_score is not None:
                settlement_coefficient = profile.get("score_coefficient")

            perf = (
                await self.db.execute(
                    select(EmployeePerformance).where(
                        EmployeePerformance.employee_code == employee_code,
                        EmployeePerformance.year_month == year_month,
                    )
                )
            ).scalar_one_or_none()
            if perf:
                perf.actual_sales = sales_amount
                perf.achievement_rate = achievement_rate
                perf.performance_score = performance_score
                perf.performance_coefficient = settlement_coefficient
                perf.calculation_status = calculation_status
                perf.performance_source_type = performance_source_type
                perf.calculated_at = datetime.now(timezone.utc)
            else:
                self.db.add(
                    EmployeePerformance(
                        employee_code=employee_code,
                        year_month=year_month,
                        actual_sales=sales_amount,
                        achievement_rate=achievement_rate,
                        performance_score=performance_score,
                        performance_coefficient=settlement_coefficient,
                        calculation_status=calculation_status,
                        performance_source_type=performance_source_type,
                        calculated_at=datetime.now(timezone.utc),
                    )
                )
            performance_upserts += 1

        if controlled_context is not None:
            formal_employee_codes.clear()
            if controlled_context["scope_confirmed"]:
                scope_codes = {
                    str(getattr(scope, "employee_code", "") or "").strip()
                    for scope in controlled_context["scopes"]
                    if str(getattr(scope, "employee_code", "") or "").strip()
                }
                await self.db.execute(
                    delete(EmployeePerformance).where(
                        EmployeePerformance.year_month == year_month,
                        EmployeePerformance.employee_code.not_in(scope_codes),
                    )
                )
            for employee_code, result in controlled_results.items():
                inherited = performance_agg.get(employee_code, {})
                sales_amount = self._to_float(inherited.get("sales_amount"), 0.0)
                rate_den = self._to_float(inherited.get("weighted_rate_den"), 0.0)
                achievement_rate = (
                    self._to_float(inherited.get("weighted_rate_num"), 0.0) / rate_den
                    if rate_den > 0
                    else 0.0
                )
                controlled_settlement_coefficient = None
                if (
                    result.get("calculation_status") == "complete"
                    and result.get("performance_score") is not None
                ):
                    # 同样是**纯个人**的绩效分数档位系数（见上方语义变更说明）。
                    controlled_settlement_coefficient = calculate_score_coefficient(
                        result.get("performance_score")
                    )
                perf = (
                    await self.db.execute(
                        select(EmployeePerformance).where(
                            EmployeePerformance.employee_code == employee_code,
                            EmployeePerformance.year_month == year_month,
                        )
                    )
                ).scalar_one_or_none()
                if perf is None:
                    perf = EmployeePerformance(
                        employee_code=employee_code,
                        year_month=year_month,
                        actual_sales=sales_amount,
                        achievement_rate=achievement_rate,
                        performance_score=result["performance_score"],
                        performance_coefficient=controlled_settlement_coefficient,
                        calculation_status=result["calculation_status"],
                        performance_source_type=result["performance_source_type"],
                        calculation_details=result["calculation_details"],
                        calculated_at=datetime.now(timezone.utc),
                    )
                    self.db.add(perf)
                else:
                    perf.actual_sales = sales_amount
                    perf.achievement_rate = achievement_rate
                    perf.performance_score = result["performance_score"]
                    perf.performance_coefficient = controlled_settlement_coefficient
                    perf.calculation_status = result["calculation_status"]
                    perf.performance_source_type = result["performance_source_type"]
                    perf.calculation_details = result["calculation_details"]
                    perf.calculated_at = datetime.now(timezone.utc)
                if result["calculation_status"] == "complete":
                    formal_employee_codes.add(employee_code)
                performance_upserts += 1

        if commit:
            await period_lock.assert_month_mutable(year_month=year_month)
            await self.db.commit()
        return {
            "year_month": year_month,
            "employee_count": len(performance_agg),
            "commission_upserts": commission_upserts,
            "performance_upserts": performance_upserts,
            "formal_employee_codes": sorted(formal_employee_codes),
            "payroll_refresh_employee_codes": sorted(
                set(formal_employee_codes)
                | {
                    employee_code
                    for employee_code, result in controlled_results.items()
                    if result.get("calculation_status") == "not_participating"
                }
            ),
            "commission_allocations": commission_allocations,
            "settlement_coefficients": employee_settlement_details,
            "source": (
                "controlled_targets_v1"
                if controlled_context is not None
                else "employee_shop_assignments + employee_performance_inputs + performance_scores + shop_profit_basis"
            ),
        }
