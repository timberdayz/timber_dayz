from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.postgresql_shop_metrics_service import load_shop_monthly_metrics
from backend.services.labor_cost_policy_service import LaborCostPolicyService
from backend.services.labor_cost_projection_service import (
    LABOR_COST_CALCULATION_VERSION,
)
from modules.core.db import (
    DimFiscalCalendar,
    EmployeeLaborCostAllocation,
    EmployeeShopAssignment,
    ShopProfitBasis,
)


def _shop_key(platform_code: Any, shop_id: Any) -> str:
    return f"{(platform_code or '').lower()}|{str(shop_id or '').lower()}"


def _to_float(value: Any) -> float:
    if value is None:
        return 0.0
    return float(value)


def _month_bounds(year_month: str) -> tuple[date, date]:
    period_start = datetime.strptime(f"{year_month}-01", "%Y-%m-%d").date()
    next_month = (period_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return period_start, next_month


class ProfitBasisService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def load_shop_operating_profit_rows(
        self, year_month: str
    ) -> Dict[str, Dict[str, Any]]:
        """实时算「店铺经营利润」—— **金额口径的唯一读法**。

        口径（2026-12-18 业务拍板）
        ------------------------
            店铺经营利润 = 当月订单利润 − 费用管理该店当月成本（**不含人力成本**）

        为什么不再读快照行
        ------------------
        以前「这家店当月赚了多少」有三层：快照行（金额口径）、现场估算（参考值）、
        底薪摊入（提成前人力成本）。三套读法带来两个后果：

        1. **只有挂了人的店才有快照** ⇒ 其余店永远显示「未结算」，
           财务没有全店权威利润数，运营只能看估算；
        2. **底薪摊进店里** ⇒ 底薪薄、利润薄的店被压成亏损，提成归零；
           而底薪是「人的成本」，不是「店的成本」。

        现在收成一条：**店铺赚多少只由经营决定（订单利润 − 该店费用）**，
        人的成本（底薪、提成）一律不在这里算。

        「费用未录入」按 0 计入，但由 ``cost_recorded`` 显式标记，
        页面据此提示运营补录 —— 不用「没录费用就整店不算」那种防御。

        返回
        ----
        ``{"平台|店铺": {orders_profit_amount, operating_cost_amount,
        operating_profit_amount, cost_recorded}}``
        """
        metrics_by_shop = await load_shop_monthly_metrics(self.db, year_month)
        costs_by_shop = await self._load_operating_costs_by_shop(year_month)

        rows: Dict[str, Dict[str, Any]] = {}
        for key, metric in metrics_by_shop.items():
            orders_profit = _to_float(metric.get("monthly_profit"))
            cost_info = costs_by_shop.get(key) or {"amount": 0.0, "recorded": False}
            rows[key] = {
                "orders_profit_amount": orders_profit,
                "operating_cost_amount": cost_info["amount"],
                "operating_profit_amount": orders_profit - cost_info["amount"],
                "cost_recorded": cost_info["recorded"],
            }

        # 有费用但当月没订单的店也要出现：费用是真实发生的。
        for key, cost_info in costs_by_shop.items():
            if key in rows:
                continue
            rows[key] = {
                "orders_profit_amount": 0.0,
                "operating_cost_amount": cost_info["amount"],
                "operating_profit_amount": -cost_info["amount"],
                "cost_recorded": cost_info["recorded"],
            }
        return rows

    async def _load_operating_costs_by_shop(
        self, year_month: str
    ) -> Dict[str, Dict[str, Any]]:
        """费用管理模块当月**每家店**的成本合计（不含人力成本字段）。

        口径与 :meth:`_load_other_a_class_cost_amount` 完全一致
        （``total_amount`` 减掉历史遗留的 ``labor_amount``），
        只是改成一次查询取回所有店，避免按店循环查库。
        """
        result = await self.db.execute(
            text(
                """
                SELECT LOWER(COALESCE(platform_code, '')) AS platform_code,
                       shop_id,
                       COALESCE(SUM(
                           COALESCE(
                               total_amount,
                               COALESCE(rent_amount, 0)
                               + COALESCE(marketing_amount, 0)
                               + COALESCE(utility_amount, 0)
                               + COALESCE(ai_token_amount, 0)
                               + COALESCE(labor_amount, 0)
                               + COALESCE(other_amount, 0)
                           ) - COALESCE(labor_amount, 0)
                       ), 0) AS operating_cost_amount,
                       COUNT(*) AS cost_row_count
                FROM a_class.operating_costs
                WHERE year_month = :year_month
                  AND deleted_at IS NULL
                GROUP BY 1, 2
                """
            ),
            {"year_month": year_month},
        )
        costs_by_shop: Dict[str, Dict[str, Any]] = {}
        for row in result.mappings().all():
            key = _shop_key(row.get("platform_code"), row.get("shop_id"))
            costs_by_shop[key] = {
                "amount": _to_float(row.get("operating_cost_amount")),
                "recorded": int(row.get("cost_row_count") or 0) > 0,
            }
        return costs_by_shop

    async def ensure_fiscal_period_exists(
        self, year_month: str, *, commit: bool = True
    ) -> None:
        existing_period = (
            await self.db.execute(
                select(DimFiscalCalendar).where(
                    DimFiscalCalendar.period_code == year_month
                )
            )
        ).scalar_one_or_none()
        if existing_period is not None:
            return

        period_start, next_month = _month_bounds(year_month)
        period = DimFiscalCalendar(
            period_year=period_start.year,
            period_month=period_start.month,
            period_code=year_month,
            start_date=period_start,
            end_date=next_month - timedelta(days=1),
            status="open",
        )
        self.db.add(period)
        if commit:
            await self.db.commit()

    async def _load_orders_profit_amount(
        self,
        year_month: str,
        platform_code: str,
        shop_id: str,
    ) -> float:
        metrics_by_shop = await load_shop_monthly_metrics(self.db, year_month)
        metric = metrics_by_shop.get(_shop_key(platform_code, shop_id), {})
        return _to_float(metric.get("monthly_profit"))

    async def _load_other_a_class_cost_amount(
        self,
        year_month: str,
        platform_code: str,
        shop_id: str,
    ) -> float:
        """V2 uses stored operating cost minus legacy manual labor only."""
        result = await self.db.execute(
            text(
                """
                SELECT COALESCE(SUM(
                    COALESCE(
                        total_amount,
                        COALESCE(rent_amount, 0)
                        + COALESCE(marketing_amount, 0)
                        + COALESCE(utility_amount, 0)
                        + COALESCE(ai_token_amount, 0)
                        + COALESCE(labor_amount, 0)
                        + COALESCE(other_amount, 0)
                    ) - COALESCE(labor_amount, 0)
                ), 0) AS a_class_cost_amount
                FROM a_class.operating_costs
                WHERE year_month = :year_month
                  AND deleted_at IS NULL
                  AND LOWER(COALESCE(platform_code, '')) = LOWER(:platform_code)
                  AND shop_id = :shop_id
                """
            ),
            {
                "year_month": year_month,
                "platform_code": platform_code,
                "shop_id": shop_id,
            },
        )
        row = result.mappings().first()
        return _to_float(row.get("a_class_cost_amount") if row else 0.0)

    async def build_profit_basis(
        self,
        year_month: str,
        platform_code: str,
        shop_id: str,
        basis_version: str | None = None,
    ) -> dict[str, Any]:
        """按**现行口径**算这家店当月的经营利润（供月结归档写快照行用）。

        口径（2026-12-18 业务拍板）::

            店铺经营利润 = 当月订单利润 − 费用管理该店当月成本（**不含人力成本**）

        ⚠️ 这里**不再**扣提成前人力成本（底薪）：
        底薪是「人的成本」，不是「店的成本」。以前把它连同「无归属成本二次分摊」
        一起扣进店里，直接把底薪薄的店压成亏损、提成归零
        （2026-11 实测：直接人力 2,000 对公司池 14,507，两家薄利店各背 7,253.50，
        利润 626.25 直接变成 −8,114.93）。
        人力成本现在只在公司层算：底薪 + 提成 + 绩效工资（见业务概览「当月总成本」）。
        """
        basis_version = basis_version or await LaborCostPolicyService(
            self.db
        ).get_profit_basis_version(year_month)
        orders_profit_amount = await self._load_orders_profit_amount(
            year_month, platform_code, shop_id
        )
        other_a_class_cost_amount = await self._load_other_a_class_cost_amount(
            year_month, platform_code, shop_id
        )
        pre_commission_labor_cost_amount = 0.0
        a_class_cost_amount = other_a_class_cost_amount
        b_class_cost_amount = 0.0
        profit_basis_amount = orders_profit_amount - a_class_cost_amount
        cost_status = "recorded" if other_a_class_cost_amount else "missing_cost"

        return {
            "period_month": year_month,
            "platform_code": (platform_code or "").lower(),
            "shop_id": shop_id,
            "orders_profit_amount": orders_profit_amount,
            "a_class_cost_amount": a_class_cost_amount,
            "other_a_class_cost_amount": other_a_class_cost_amount,
            "pre_commission_labor_cost_amount": pre_commission_labor_cost_amount,
            "b_class_cost_amount": b_class_cost_amount,
            "profit_basis_amount": profit_basis_amount,
            "basis_version": basis_version,
            "cost_status": cost_status,
        }

    async def upsert_profit_basis_snapshot(
        self,
        payload: dict[str, Any],
        *,
        commit: bool = True,
    ) -> dict[str, Any]:
        await self.ensure_fiscal_period_exists(payload["period_month"], commit=commit)

        # 一个「月份 + 店铺」只有**一条**利润基数快照。
        # 以前唯一键是 (月份, 店, 版本)，口径切换后同一家店会多出一条行，
        # 同一个事实存了两份 —— 读的时候靠「挑一条」来糊弄，正是 SSOT 要消灭的。
        # 版本是这条快照的**属性**，重算时更新，不用来区分行。
        record = (
            (
                await self.db.execute(
                    select(ShopProfitBasis)
                    .where(
                        ShopProfitBasis.period_month == payload["period_month"],
                        ShopProfitBasis.platform_code == payload["platform_code"],
                        ShopProfitBasis.shop_id == payload["shop_id"],
                    )
                    .order_by(ShopProfitBasis.id.desc())
                )
            )
            .scalars()
            .first()
        )

        if record is None:
            record = ShopProfitBasis(**payload)
            self.db.add(record)
        else:
            if bool(getattr(record, "is_locked", False)):
                locked_values = (
                    record.orders_profit_amount,
                    record.a_class_cost_amount,
                    getattr(record, "other_a_class_cost_amount", 0.0),
                    getattr(record, "pre_commission_labor_cost_amount", 0.0),
                    record.b_class_cost_amount,
                    record.profit_basis_amount,
                )
                requested_values = (
                    payload["orders_profit_amount"],
                    payload["a_class_cost_amount"],
                    payload.get("other_a_class_cost_amount", 0.0),
                    payload.get("pre_commission_labor_cost_amount", 0.0),
                    payload["b_class_cost_amount"],
                    payload["profit_basis_amount"],
                )
                if any(
                    round(_to_float(locked), 2) != round(_to_float(requested), 2)
                    for locked, requested in zip(locked_values, requested_values)
                ):
                    raise ValueError(
                        "profit basis is locked; reopen settlement before rebuild"
                    )
                return payload
            record.orders_profit_amount = payload["orders_profit_amount"]
            record.a_class_cost_amount = payload["a_class_cost_amount"]
            record.other_a_class_cost_amount = payload.get(
                "other_a_class_cost_amount", 0.0
            )
            record.pre_commission_labor_cost_amount = payload.get(
                "pre_commission_labor_cost_amount", 0.0
            )
            record.b_class_cost_amount = payload["b_class_cost_amount"]
            record.profit_basis_amount = payload["profit_basis_amount"]
            record.cost_status = payload.get("cost_status", "projected")
            record.basis_version = payload["basis_version"]

        if commit:
            await self.db.commit()
        return payload

    async def rebuild_month_v2(
        self,
        year_month: str,
        *,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Rebuild one V2 snapshot for every active assigned shop in a month."""
        assignments = (
            (
                await self.db.execute(
                    select(EmployeeShopAssignment).where(
                        EmployeeShopAssignment.year_month == year_month,
                        EmployeeShopAssignment.status == "active",
                    )
                )
            )
            .scalars()
            .all()
        )
        shops = sorted(
            {
                (
                    str(getattr(row, "platform_code", "") or "").lower(),
                    str(getattr(row, "shop_id", "") or ""),
                )
                for row in assignments
                if str(getattr(row, "platform_code", "") or "").strip()
                and str(getattr(row, "shop_id", "") or "").strip()
            }
        )
        for platform_code, shop_id in shops:
            payload = await self.build_profit_basis(
                year_month,
                platform_code,
                shop_id,
                basis_version=LaborCostPolicyService.CURRENT_BASIS_VERSION,
            )
            await self.upsert_profit_basis_snapshot(payload, commit=False)
        if commit:
            await self.db.commit()
        return {"year_month": year_month, "shop_count": len(shops)}

    async def lock_profit_basis_snapshot(
        self,
        *,
        year_month: str,
        platform_code: str,
        shop_id: str,
        basis_version: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        basis_version = basis_version or await LaborCostPolicyService(
            self.db
        ).get_profit_basis_version(year_month)
        record = (
            (
                await self.db.execute(
                    select(ShopProfitBasis)
                    .where(
                        ShopProfitBasis.period_month == year_month,
                        ShopProfitBasis.platform_code == (platform_code or "").lower(),
                        ShopProfitBasis.shop_id == shop_id,
                    )
                    .order_by(ShopProfitBasis.id.desc())
                )
            )
            .scalars()
            .first()
        )
        if record is None:
            raise ValueError("profit basis snapshot not found; rebuild before locking")
        if not LaborCostPolicyService.is_settlement_basis_version(
            getattr(record, "basis_version", "")
        ):
            raise ValueError(
                "profit basis snapshot uses an unknown basis version; rebuild before locking"
            )
        record.is_locked = True
        # 注意：这里**不再**连带把人力成本分摊标记为 locked。
        # 锁定基数时，人力成本金额已经快照进 ``pre_commission_labor_cost_amount``，
        # 基数自带成本快照，不依赖分摊行的锁状态。
        # 旧实现会让「财务锁一次基数」变成「整月人力成本不可再改」，
        # 归属填错或薪资调整后没有任何干净的修正路径。
        # 人力成本分摊的锁定时机统一由「工资单确认」负责。
        if commit:
            await self.db.commit()
        return {
            "period_month": record.period_month,
            "platform_code": record.platform_code,
            "shop_id": record.shop_id,
            "basis_version": record.basis_version,
            "profit_basis_amount": _to_float(record.profit_basis_amount),
            "is_locked": True,
        }

    async def reopen_profit_basis_snapshot(
        self,
        *,
        year_month: str,
        platform_code: str,
        shop_id: str,
        basis_version: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """重开（解锁）已锁定的利润基数，允许修正后重算。

        这是「锁定有明确边界和撤回路径」的落点：发现归属或成本填错时，
        显式重开，而不是被隐式锁死。
        """
        basis_version = basis_version or await LaborCostPolicyService(
            self.db
        ).get_profit_basis_version(year_month)
        record = (
            await self.db.execute(
                select(ShopProfitBasis).where(
                    ShopProfitBasis.period_month == year_month,
                    ShopProfitBasis.platform_code == (platform_code or "").lower(),
                    ShopProfitBasis.shop_id == shop_id,
                    ShopProfitBasis.basis_version == basis_version,
                )
            )
        ).scalar_one_or_none()
        if record is None:
            raise ValueError("profit basis snapshot not found")
        record.is_locked = False
        if commit:
            await self.db.commit()
        return {
            "period_month": record.period_month,
            "platform_code": record.platform_code,
            "shop_id": record.shop_id,
            "basis_version": record.basis_version,
            "profit_basis_amount": _to_float(record.profit_basis_amount),
            "is_locked": False,
        }

    async def lock_profit_basis_snapshots_for_assignments(
        self,
        *,
        year_month: str,
        assignments: list[Any],
        basis_version: str,
        commit: bool = True,
    ) -> list[dict[str, Any]]:
        """Persist and lock one profit-basis snapshot per assigned operating shop."""
        unique_shops: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for assignment in assignments:
            platform_code = str(getattr(assignment, "platform_code", "") or "").lower()
            shop_id = str(getattr(assignment, "shop_id", "") or "")
            if not platform_code or not shop_id or (platform_code, shop_id) in seen:
                continue
            seen.add((platform_code, shop_id))
            unique_shops.append((platform_code, shop_id))

        locked_snapshots: list[dict[str, Any]] = []
        for platform_code, shop_id in unique_shops:
            payload = await self.build_profit_basis(
                year_month,
                platform_code,
                shop_id,
                basis_version=basis_version,
            )
            await self.upsert_profit_basis_snapshot(payload, commit=False)
            locked_snapshots.append(
                await self.lock_profit_basis_snapshot(
                    year_month=year_month,
                    platform_code=platform_code,
                    shop_id=shop_id,
                    basis_version=basis_version,
                    commit=False,
                )
            )
        if commit:
            await self.db.commit()
        return locked_snapshots

    @staticmethod
    def calculate_distributable_amount(
        profit_basis_amount: float,
        distribution_ratio: float,
    ) -> float:
        if profit_basis_amount <= 0:
            return 0.0
        return round(profit_basis_amount * distribution_ratio, 2)
