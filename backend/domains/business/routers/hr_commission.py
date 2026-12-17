"""
HR - 绩效提成与店铺分配
"""

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, or_, text
from typing import List, Optional, Dict, Any
from datetime import datetime, date, timezone
from decimal import Decimal
from types import SimpleNamespace

from backend.models.database import get_async_db
from backend.dependencies.auth import get_current_user, require_admin
from backend.utils.api_response import error_response
from backend.utils.error_codes import ErrorCode
from modules.core.logger import get_logger
from backend.services.postgresql_shop_metrics_service import load_shop_monthly_metrics
from backend.services.profit_basis_service import ProfitBasisService
from backend.services.hr_income_calculation_service import HRIncomeCalculationService
from backend.services.labor_cost_policy_service import LaborCostPolicyService
from backend.services.commission_reason_service import commission_zero_reason
from backend.services.commission_caliber import (
    calculate_employee_commission,
    calculate_employee_shop_commission,
    calculate_shop_allocatable_profit,
)
from backend.services.payroll_period_lock_service import (
    PayrollPeriodLockedError,
    PayrollPeriodLockService,
)
from backend.services.shop_sync_service import sync_platform_account_to_dim_shop

logger = get_logger(__name__)
from backend.schemas.hr import (
    EmployeePerformanceResponse,
    EmployeeCommissionResponse,
    EmployeePerformanceAdjustmentCreate,
    EmployeePerformanceAdjustmentResponse,
    EmployeePerformanceAdjustmentUpdate,
    EmployeePerformanceInputCreate,
    EmployeePerformanceInputResponse,
    EmployeePerformanceInputUpdate,
    EmployeePerformanceTemplateApplyRequest,
    EmployeePerformanceTemplateMetric,
    EmployeePerformanceTemplateResponse,
    EmployeeShopAssignmentCreate,
    EmployeeShopAssignmentResponse,
    EmployeeShopAssignmentUpdate,
    EmployeeShopAssignmentBatchData,
    EmployeeShopAssignmentBatchFailedItem,
    EmployeeShopAssignmentBatchItem,
    EmployeeShopAssignmentBatchRequest,
    EmployeeShopAssignmentBatchSucceededItem,
    EmployeeShopAssignmentBatchSummary,
    ShopCommissionConfigUpdate,
    CopyFromPrevMonthBody,
    CommissionEstimateRequest,
    CommissionEstimateApiResponse,
)
from backend.schemas.common import SuccessResponse
from modules.core.db import (
    ShopAccount,
    Employee,
    DimShop,
    DimUser,
    Position,
    EmployeePerformance,
    EmployeeCommission,
    EmployeePerformanceAdjustment,
    EmployeePerformanceInput,
    EmployeeShopAssignment,
    ShopCommissionConfig,
    EmployeeTarget,
    PerformanceScore,
    PersonalPerformancePlan,
)

router = APIRouter(prefix="/api/hr", tags=["HR-绩效提成"])

DEFAULT_PERFORMANCE_TEMPLATES = {
    "general_operator": {
        "template_name": "通用运营模板",
        "match_keywords": ["运营", "operator", "操作员"],
        "metrics": [
            {
                "metric_code": "sales_execution",
                "metric_name": "销售执行",
                "metric_direction": "up",
                "target_value": 100.0,
                "achieved_value": 0.0,
                "max_score": 40.0,
                "manual_score_enabled": False,
                "manual_score_value": None,
            },
            {
                "metric_code": "service_timeliness",
                "metric_name": "服务时效",
                "metric_direction": "up",
                "target_value": 100.0,
                "achieved_value": 0.0,
                "max_score": 20.0,
                "manual_score_enabled": False,
                "manual_score_value": None,
            },
            {
                "metric_code": "training_check",
                "metric_name": "培训检核",
                "metric_direction": "up",
                "target_value": 0.0,
                "achieved_value": 0.0,
                "max_score": 20.0,
                "manual_score_enabled": True,
                "manual_score_value": None,
            },
            {
                "metric_code": "attendance_quality",
                "metric_name": "出勤质量",
                "metric_direction": "up",
                "target_value": 0.0,
                "achieved_value": 0.0,
                "max_score": 20.0,
                "manual_score_enabled": True,
                "manual_score_value": None,
            },
        ],
    },
    "general_sales": {
        "template_name": "通用销售模板",
        "match_keywords": ["销售", "sale"],
        "metrics": [
            {
                "metric_code": "personal_sales_execution",
                "metric_name": "个人销售执行",
                "metric_direction": "up",
                "target_value": 100.0,
                "achieved_value": 0.0,
                "max_score": 50.0,
                "manual_score_enabled": False,
                "manual_score_value": None,
            },
            {
                "metric_code": "customer_follow_up",
                "metric_name": "客户跟进",
                "metric_direction": "up",
                "target_value": 100.0,
                "achieved_value": 0.0,
                "max_score": 20.0,
                "manual_score_enabled": False,
                "manual_score_value": None,
            },
            {
                "metric_code": "training_check",
                "metric_name": "培训检核",
                "metric_direction": "up",
                "target_value": 0.0,
                "achieved_value": 0.0,
                "max_score": 15.0,
                "manual_score_enabled": True,
                "manual_score_value": None,
            },
            {
                "metric_code": "attendance_quality",
                "metric_name": "出勤质量",
                "metric_direction": "up",
                "target_value": 0.0,
                "achieved_value": 0.0,
                "max_score": 15.0,
                "manual_score_enabled": True,
                "manual_score_value": None,
            },
        ],
    },
}


def year_month_to_first_day(year_month: str) -> date:
    return datetime.strptime(f"{year_month}-01", "%Y-%m-%d").date()


def _shop_key(platform_code: str | None, shop_id: str | None) -> str:
    return f"{(platform_code or '').lower()}|{str(shop_id or '').lower()}"


async def _load_shop_display_names(db: AsyncSession) -> Dict[tuple[str, str], str]:
    """加载「(平台, 店铺键) → 店名」的映射。

    为什么直接查 ``core.shop_accounts`` 而不是 ``core.dim_shops``
    ----------------------------------------------------------
    ``core.dim_shops`` 是**派生展示维度表**（由 ``core.shop_accounts`` 派生），
    它曾经长期是 0 行 ⇒ 这几个接口的 ``shop_name`` 恒为 ``None``，
    界面上的「来源店铺」是空的。派生表一旦没同步，名称就整片变空。

    ``core.shop_accounts`` 是**权威主数据**，永远有值。
    键派生与语义层保持一致：
    ``COALESCE(platform_shop_id, shop_account_id, id::text)`` ——
    不一致的话 JOIN 会落空，等于没改。
    """
    rows = (
        (
            await db.execute(
                text(
                    """
                    SELECT LOWER(COALESCE(platform, '')) AS platform_code,
                           COALESCE(
                               NULLIF(TRIM(COALESCE(platform_shop_id, '')), ''),
                               NULLIF(TRIM(COALESCE(shop_account_id, '')), ''),
                               id::text
                           ) AS resolved_shop_id,
                           TRIM(COALESCE(store_name, '')) AS store_name
                    FROM core.shop_accounts
                    """
                )
            )
        )
        .mappings()
        .all()
    )
    return {
        (str(row["platform_code"] or ""), str(row["resolved_shop_id"] or "")): str(
            row["store_name"] or ""
        )
        for row in rows
    }


def _validate_shop_assignment_ratio_limit(
    *,
    existing_rows: List[Any],
    employee_code: str,
    commission_ratio: float | None,
    current_assignment_id: int | None,
) -> str | None:
    """校验「一个员工在一个店铺、当月的提成比例总和不超过 100%」。

    NULL 的含义
    -----------
    ``a_class.employee_shop_assignments.commission_ratio`` 是**可空**的：
    NULL = 「这个店不给这个员工算提成」（按 0 计入），
    **不是**「忘了填」。以前一律用 ``or 0`` 抹平，
    于是「忘了填」和「故意设 0」在系统里长得一模一样，
    工资单提成变 0 也看不出原因 ⇒ 现在显式区分，并写进提成的审计字段。

    为什么不能直接信任库里的比例
    ---------------------------
    API 层的 schema 把比例限制在 ``[0, 1]``，但**历史数据或直连写库**
    可能留下负数。负数会让总和变小 ⇒ **绕过 100% 上限**。
    所以这里把负数按 0 计，并明确报出来，而不是悄悄放行。
    """
    if commission_ratio is None:
        next_ratio = 0.0
    else:
        next_ratio = float(commission_ratio)
        if next_ratio < 0:
            return "提成比例不能为负数"
        if next_ratio > 1.0 + 1e-9:
            return "单个店铺的提成比例不能超过 100%"

    active_total = 0.0
    missing_ratio_shops: List[str] = []
    invalid_ratio_shops: List[str] = []
    normalized_employee_code = (employee_code or "").strip()

    for row in existing_rows:
        if getattr(row, "status", "active") != "active":
            continue
        if (
            current_assignment_id is not None
            and getattr(row, "id", None) == current_assignment_id
        ):
            continue
        row_ratio = getattr(row, "commission_ratio", None)
        if row_ratio is None:
            # 「这个店不给这个人算提成」：按 0 计入，但要能被看见
            missing_ratio_shops.append(str(getattr(row, "shop_id", "") or ""))
            continue
        if float(row_ratio) < 0:
            invalid_ratio_shops.append(str(getattr(row, "shop_id", "") or ""))
            continue
        active_total += float(row_ratio)

    if active_total + next_ratio > 1.0 + 1e-9:
        detail = ""
        if missing_ratio_shops:
            detail += (
                f"（另有 {len(missing_ratio_shops)} 个店铺尚未设置提成比例："
                f"{'、'.join(missing_ratio_shops)}）"
            )
        if invalid_ratio_shops:
            detail += (
                f"（另有 {len(invalid_ratio_shops)} 个店铺的提成比例为负数，已按 0 计："
                f"{'、'.join(invalid_ratio_shops)}）"
            )
        return f"该店铺该月份人员提成比例总和不能超过100%{detail}"

    for row in existing_rows:
        if getattr(row, "status", "active") != "active":
            continue
        if (
            current_assignment_id is not None
            and getattr(row, "id", None) == current_assignment_id
        ):
            continue
        if (
            getattr(row, "employee_code", None) or ""
        ).strip() == normalized_employee_code:
            return "该员工在该店铺该月份已存在归属记录"

    return None


async def _ensure_dim_shop_exists(
    db: AsyncSession,
    *,
    platform_code: str,
    shop_id: str,
):
    normalized_platform_code = (platform_code or "").lower()
    normalized_shop_id = str(shop_id or "")
    if not normalized_platform_code or not normalized_shop_id:
        return None

    shop = (
        await db.execute(
            select(DimShop).where(
                DimShop.platform_code == normalized_platform_code,
                DimShop.shop_id == normalized_shop_id,
            )
        )
    ).scalar_one_or_none()
    if shop:
        return shop

    shop_account = (
        await db.execute(
            select(ShopAccount).where(
                func.lower(ShopAccount.platform) == normalized_platform_code,
                ShopAccount.enabled.is_(True),
                ShopAccount.business_role == "operating_store",
                or_(
                    ShopAccount.platform_shop_id == normalized_shop_id,
                    ShopAccount.shop_account_id == normalized_shop_id,
                ),
            )
        )
    ).scalar_one_or_none()
    if not shop_account:
        return None

    return await sync_platform_account_to_dim_shop(
        db,
        SimpleNamespace(
            platform=shop_account.platform,
            shop_id=shop_account.platform_shop_id,
            account_id=shop_account.shop_account_id,
            store_name=shop_account.store_name,
            account_alias=None,
            shop_region=shop_account.shop_region,
            currency="CNY",
        ),
    )


async def _list_employee_performance_adjustments(
    *,
    year_month: Optional[str],
    employee_code: Optional[str],
    status: Optional[str],
    page: int,
    page_size: int,
    db: AsyncSession,
) -> Dict[str, Any]:
    query = select(EmployeePerformanceAdjustment)
    conditions = []
    if year_month:
        conditions.append(EmployeePerformanceAdjustment.year_month == year_month)
    if employee_code:
        conditions.append(EmployeePerformanceAdjustment.employee_code == employee_code)
    if status:
        conditions.append(EmployeePerformanceAdjustment.status == status)
    if conditions:
        query = query.where(and_(*conditions))

    total = (
        await db.execute(select(func.count()).select_from(query.subquery()))
    ).scalar() or 0
    rows = (
        (
            await db.execute(
                query.order_by(
                    EmployeePerformanceAdjustment.year_month.desc(),
                    EmployeePerformanceAdjustment.employee_code,
                    EmployeePerformanceAdjustment.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    employee_codes = sorted(
        {row.employee_code for row in rows if getattr(row, "employee_code", None)}
    )
    name_map: Dict[str, str] = {}
    if employee_codes:
        name_rows = (
            await db.execute(
                select(Employee.employee_code, Employee.name).where(
                    Employee.employee_code.in_(employee_codes)
                )
            )
        ).all()
        name_map = {row[0]: row[1] or row[0] for row in name_rows}

    items = []
    for row in rows:
        payload = EmployeePerformanceAdjustmentResponse.model_validate(row)
        payload.employee_name = name_map.get(row.employee_code, row.employee_code)
        items.append(payload)
    return {"success": True, "data": {"items": items, "total": total}}


async def _employee_month_lock_conflict(
    *,
    db: AsyncSession,
    employee_code: str,
    year_month: str,
):
    try:
        await PayrollPeriodLockService(db).acquire_month_transaction_lock(
            year_month=year_month
        )
        await PayrollPeriodLockService(db).assert_employee_month_mutable(
            employee_code=employee_code,
            year_month=year_month,
        )
    except PayrollPeriodLockedError as exc:
        return error_response(ErrorCode.PARAMETER_INVALID, str(exc), status_code=409)
    return None


async def _controlled_personal_target_write_conflict(
    *, db: AsyncSession, year_month: str
):
    """Retire legacy personal writes under the workbench month lock."""
    await PayrollPeriodLockService(db).acquire_month_transaction_lock(
        year_month=year_month
    )
    plan = (
        await db.execute(
            select(PersonalPerformancePlan).where(
                PersonalPerformancePlan.year_month == year_month
            )
        )
    ).scalar_one_or_none()
    if (
        plan is not None
        and getattr(plan, "calculation_mode", None) == "controlled_targets_v1"
    ):
        return error_response(
            ErrorCode.PARAMETER_INVALID,
            "This month uses controlled personal performance targets; legacy inputs are read-only.",
            status_code=409,
        )
    return error_response(
        ErrorCode.PARAMETER_INVALID,
        "Legacy personal performance inputs are read-only; use the personal target workbench.",
        status_code=409,
    )


async def _create_employee_performance_adjustment(
    *,
    body: EmployeePerformanceAdjustmentCreate,
    db: AsyncSession,
    current_user,
) -> Dict[str, Any]:
    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=body.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    employee = (
        await db.execute(
            select(Employee).where(Employee.employee_code == body.employee_code)
        )
    ).scalar_one_or_none()
    if not employee:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"员工不存在: {body.employee_code}",
            status_code=400,
        )

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=body.employee_code,
        year_month=body.year_month,
    )
    if conflict:
        return conflict

    record = EmployeePerformanceAdjustment(
        employee_code=body.employee_code,
        year_month=body.year_month,
        adjustment_type=body.adjustment_type,
        score_delta=body.score_delta,
        source=body.source,
        reason=body.reason,
        status="active",
        created_by=str(
            getattr(current_user, "username", None)
            or getattr(current_user, "user_id", None)
            or "system"
        ),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    payload = EmployeePerformanceAdjustmentResponse.model_validate(record)
    payload.employee_name = getattr(employee, "name", None) or record.employee_code
    return {"success": True, "data": payload}


async def _update_employee_performance_adjustment(
    *,
    adjustment_id: int,
    body: EmployeePerformanceAdjustmentUpdate,
    db: AsyncSession,
) -> Dict[str, Any]:
    record = (
        await db.execute(
            select(EmployeePerformanceAdjustment).where(
                EmployeePerformanceAdjustment.id == adjustment_id
            )
        )
    ).scalar_one_or_none()
    if not record:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"绩效调整项不存在: {adjustment_id}",
            status_code=404,
        )

    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=record.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=record.employee_code,
        year_month=record.year_month,
    )
    if conflict:
        return conflict

    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(record, key, value)
    record.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(record)
    employee_name = (
        await db.execute(
            select(Employee.name).where(Employee.employee_code == record.employee_code)
        )
    ).scalar_one_or_none()
    payload = EmployeePerformanceAdjustmentResponse.model_validate(record)
    payload.employee_name = employee_name or record.employee_code
    return {"success": True, "data": payload}


async def _delete_employee_performance_adjustment(
    *,
    adjustment_id: int,
    db: AsyncSession,
) -> Dict[str, Any]:
    record = (
        await db.execute(
            select(EmployeePerformanceAdjustment).where(
                EmployeePerformanceAdjustment.id == adjustment_id
            )
        )
    ).scalar_one_or_none()
    if not record:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"绩效调整项不存在: {adjustment_id}",
            status_code=404,
        )

    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=record.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=record.employee_code,
        year_month=record.year_month,
    )
    if conflict:
        return conflict

    record.status = "inactive"
    record.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"success": True, "data": {"id": adjustment_id, "status": "inactive"}}


async def _list_employee_performance_inputs(
    *,
    year_month: Optional[str],
    employee_code: Optional[str],
    status: Optional[str],
    page: int,
    page_size: int,
    db: AsyncSession,
) -> Dict[str, Any]:
    query = select(EmployeePerformanceInput)
    conditions = []
    if year_month:
        conditions.append(EmployeePerformanceInput.year_month == year_month)
    if employee_code:
        conditions.append(EmployeePerformanceInput.employee_code == employee_code)
    if status:
        conditions.append(EmployeePerformanceInput.status == status)
    if conditions:
        query = query.where(and_(*conditions))

    total = (
        await db.execute(select(func.count()).select_from(query.subquery()))
    ).scalar() or 0

    rows = (
        (
            await db.execute(
                query.order_by(
                    EmployeePerformanceInput.year_month.desc(),
                    EmployeePerformanceInput.employee_code,
                    EmployeePerformanceInput.metric_code,
                    EmployeePerformanceInput.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    employee_codes = sorted(
        {row.employee_code for row in rows if getattr(row, "employee_code", None)}
    )
    name_map: Dict[str, str] = {}
    if employee_codes:
        name_rows = (
            await db.execute(
                select(Employee.employee_code, Employee.name).where(
                    Employee.employee_code.in_(employee_codes)
                )
            )
        ).all()
        name_map = {row[0]: row[1] or row[0] for row in name_rows}

    items = []
    for row in rows:
        payload = EmployeePerformanceInputResponse.model_validate(row)
        payload.employee_name = name_map.get(row.employee_code, row.employee_code)
        items.append(payload)
    return {"success": True, "data": {"items": items, "total": total}}


async def _create_employee_performance_input(
    *,
    body: EmployeePerformanceInputCreate,
    db: AsyncSession,
    current_user,
) -> Dict[str, Any]:
    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=body.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    employee = (
        await db.execute(
            select(Employee).where(Employee.employee_code == body.employee_code)
        )
    ).scalar_one_or_none()
    if not employee:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"员工不存在: {body.employee_code}",
            status_code=400,
        )

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=body.employee_code,
        year_month=body.year_month,
    )
    if conflict:
        return conflict

    existing = (
        await db.execute(
            select(EmployeePerformanceInput).where(
                EmployeePerformanceInput.employee_code == body.employee_code,
                EmployeePerformanceInput.year_month == body.year_month,
                EmployeePerformanceInput.metric_code == body.metric_code,
            )
        )
    ).scalar_one_or_none()
    if existing:
        return error_response(
            ErrorCode.DATA_ALREADY_EXISTS,
            f"个人绩效输入项已存在: {body.employee_code} - {body.year_month} - {body.metric_code}",
            status_code=400,
        )

    record = EmployeePerformanceInput(
        employee_code=body.employee_code,
        year_month=body.year_month,
        metric_code=body.metric_code,
        metric_name=body.metric_name,
        metric_direction=body.metric_direction,
        target_value=body.target_value,
        achieved_value=body.achieved_value,
        max_score=body.max_score,
        manual_score_enabled=body.manual_score_enabled,
        manual_score_value=body.manual_score_value,
        source=body.source,
        reason=body.reason,
        status="active",
        created_by=str(
            getattr(current_user, "username", None)
            or getattr(current_user, "user_id", None)
            or "system"
        ),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    payload = EmployeePerformanceInputResponse.model_validate(record)
    payload.employee_name = getattr(employee, "name", None) or record.employee_code
    return {"success": True, "data": payload}


async def _update_employee_performance_input(
    *,
    input_id: int,
    body: EmployeePerformanceInputUpdate,
    db: AsyncSession,
) -> Dict[str, Any]:
    record = (
        await db.execute(
            select(EmployeePerformanceInput).where(
                EmployeePerformanceInput.id == input_id
            )
        )
    ).scalar_one_or_none()
    if not record:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"个人绩效输入项不存在: {input_id}",
            status_code=404,
        )

    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=record.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=record.employee_code,
        year_month=record.year_month,
    )
    if conflict:
        return conflict

    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(record, key, value)
    record.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(record)
    employee_name = (
        await db.execute(
            select(Employee.name).where(Employee.employee_code == record.employee_code)
        )
    ).scalar_one_or_none()
    payload = EmployeePerformanceInputResponse.model_validate(record)
    payload.employee_name = employee_name or record.employee_code
    return {"success": True, "data": payload}


async def _delete_employee_performance_input(
    *,
    input_id: int,
    db: AsyncSession,
) -> Dict[str, Any]:
    record = (
        await db.execute(
            select(EmployeePerformanceInput).where(
                EmployeePerformanceInput.id == input_id
            )
        )
    ).scalar_one_or_none()
    if not record:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"个人绩效输入项不存在: {input_id}",
            status_code=404,
        )

    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=record.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=record.employee_code,
        year_month=record.year_month,
    )
    if conflict:
        return conflict

    record.status = "inactive"
    record.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"success": True, "data": {"id": input_id, "status": "inactive"}}


def _select_performance_template_code(position_name: Optional[str]) -> str:
    normalized = (position_name or "").strip().lower()
    for template_code, config in DEFAULT_PERFORMANCE_TEMPLATES.items():
        keywords = config.get("match_keywords") or []
        if any(keyword.lower() in normalized for keyword in keywords):
            return template_code
    return "general_operator"


async def _build_employee_performance_templates(
    *,
    db: AsyncSession,
    employee_code: Optional[str],
) -> Dict[str, Any]:
    position_name = None
    recommended_code = "general_operator"
    if employee_code:
        employee = (
            await db.execute(
                select(Employee).where(Employee.employee_code == employee_code)
            )
        ).scalar_one_or_none()
        if employee and getattr(employee, "position_id", None):
            position_name = (
                await db.execute(
                    select(Position.position_name).where(
                        Position.id == employee.position_id
                    )
                )
            ).scalar_one_or_none()
        recommended_code = _select_performance_template_code(position_name)

    items = []
    for template_code, config in DEFAULT_PERFORMANCE_TEMPLATES.items():
        items.append(
            EmployeePerformanceTemplateResponse(
                template_code=template_code,
                template_name=config["template_name"],
                position_name=(
                    position_name if template_code == recommended_code else None
                ),
                recommended=(template_code == recommended_code),
                metrics=[
                    EmployeePerformanceTemplateMetric(**metric)
                    for metric in config["metrics"]
                ],
            )
        )
    return {
        "success": True,
        "data": {
            "recommended_template_code": recommended_code,
            "items": items,
        },
    }


async def _apply_employee_performance_template(
    *,
    body: EmployeePerformanceTemplateApplyRequest,
    db: AsyncSession,
    current_user,
) -> Dict[str, Any]:
    controlled_conflict = await _controlled_personal_target_write_conflict(
        db=db, year_month=body.year_month
    )
    if controlled_conflict:
        return controlled_conflict

    employee = (
        await db.execute(
            select(Employee).where(Employee.employee_code == body.employee_code)
        )
    ).scalar_one_or_none()
    if not employee:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"员工不存在: {body.employee_code}",
            status_code=400,
        )

    conflict = await _employee_month_lock_conflict(
        db=db,
        employee_code=body.employee_code,
        year_month=body.year_month,
    )
    if conflict:
        return conflict

    position_name = None
    if employee and getattr(employee, "position_id", None):
        position_name = (
            await db.execute(
                select(Position.position_name).where(
                    Position.id == employee.position_id
                )
            )
        ).scalar_one_or_none()

    template_code = body.template_code or _select_performance_template_code(
        position_name
    )
    template = DEFAULT_PERFORMANCE_TEMPLATES.get(template_code)
    if not template:
        return error_response(
            ErrorCode.DATA_NOT_FOUND,
            f"绩效模板不存在: {template_code}",
            status_code=404,
        )

    existing_rows = (
        (
            await db.execute(
                select(EmployeePerformanceInput).where(
                    EmployeePerformanceInput.employee_code == body.employee_code,
                    EmployeePerformanceInput.year_month == body.year_month,
                    EmployeePerformanceInput.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    existing_by_metric = {row.metric_code: row for row in existing_rows}

    created_count = 0
    updated_count = 0
    skipped_count = 0
    created_by = str(
        getattr(current_user, "username", None)
        or getattr(current_user, "user_id", None)
        or "system"
    )

    for metric in template["metrics"]:
        existing = existing_by_metric.get(metric["metric_code"])
        if existing and not body.overwrite:
            skipped_count += 1
            continue
        if existing:
            existing.metric_name = metric["metric_name"]
            existing.metric_direction = metric["metric_direction"]
            existing.target_value = metric["target_value"]
            existing.achieved_value = metric["achieved_value"]
            existing.max_score = metric["max_score"]
            existing.manual_score_enabled = metric["manual_score_enabled"]
            existing.manual_score_value = metric["manual_score_value"]
            existing.source = "default_template"
            existing.reason = f"模板套用: {template_code}"
            existing.updated_at = datetime.now(timezone.utc)
            updated_count += 1
        else:
            db.add(
                EmployeePerformanceInput(
                    employee_code=body.employee_code,
                    year_month=body.year_month,
                    metric_code=metric["metric_code"],
                    metric_name=metric["metric_name"],
                    metric_direction=metric["metric_direction"],
                    target_value=metric["target_value"],
                    achieved_value=metric["achieved_value"],
                    max_score=metric["max_score"],
                    manual_score_enabled=metric["manual_score_enabled"],
                    manual_score_value=metric["manual_score_value"],
                    source="default_template",
                    reason=f"模板套用: {template_code}",
                    status="active",
                    created_by=created_by,
                )
            )
            created_count += 1

    await db.commit()
    return {
        "success": True,
        "data": {
            "employee_code": body.employee_code,
            "year_month": body.year_month,
            "template_code": template_code,
            "created_count": created_count,
            "updated_count": updated_count,
            "skipped_count": skipped_count,
        },
    }


@router.get("/performance-input-templates")
async def list_employee_performance_templates(
    employee_code: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(get_current_user),
):
    try:
        return await _build_employee_performance_templates(
            db=db,
            employee_code=employee_code,
        )
    except Exception as e:
        logger.error(f"获取个人绩效模板失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取个人绩效模板失败: {str(e)}",
            status_code=500,
        )


@router.post("/performance-input-templates/apply")
async def apply_employee_performance_template(
    body: EmployeePerformanceTemplateApplyRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _apply_employee_performance_template(
            body=body,
            db=db,
            current_user=current_user,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"套用个人绩效模板失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"套用个人绩效模板失败: {str(e)}",
            status_code=500,
        )


async def _invalidate_hr_statistics_cache(
    http_request: Optional[Request],
    year_month: str,
) -> None:
    """配置写完之后立刻失效统计缓存。

    为什么必须失效
    --------------
    店铺利润统计接口（可分配利润、店铺提成合计）是带缓存的。运营刚把某店的
    可分配率从 0 改成 100%，如果缓存不失效，页面上的「可分配利润」仍是旧值 ⇒
    看起来像「配了没用」，白白再改一遍。

    缓存是**同一口径的旧副本**；不同步失效 = 同一个口径同时存在两个版本，
    这正是 SSOT 最忌讳的事。
    """
    if http_request is None:
        return
    cache_service = getattr(
        getattr(http_request.app, "state", None), "cache_service", None
    )
    if cache_service is None:
        return
    try:
        await cache_service.delete("hr_shop_profit_statistics", month=year_month)
        await cache_service.delete(
            "hr_annual_profit_statistics", year=str(year_month[:4])
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[Cache] 失效 HR 统计缓存失败: {exc}")


async def _load_profit_basis_map(
    db: AsyncSession,
    year_month: str,
    shop_list: List[Dict[str, Any]],
    basis_version: str | None = None,
) -> Dict[str, Dict[str, Any]]:
    """读每家店当月的利润基数：**金额口径（快照）+ 参考值（现场估算）**。

    口径（SSOT）
    ------------
    * ``profit_basis_amount`` —— **金额口径**，只来自
      :meth:`ProfitBasisService.load_current_basis_rows`（当月现行口径快照行）。
      统计页的可分配利润、店铺提成合计、结算预览、工资单全部用这一个值，
      不会再出现「统计页有数、预览页是 0」的两套口径。
    * ``profit_basis_reference_amount`` —— **参考值**。没有快照行时用现场估算
      补一个，仅用于解释「为什么这家店提成为 0」，**不参与任何金额**。
    * ``profit_basis_available`` / ``profit_basis_locked`` —— 快照有没有生成 / 锁没锁。

    ⚠️ 以前这里只取 ``is_locked`` 的行，取不到就用现场估算顶替金额；
    页面于是出现「结算基数（参考）有数、可分配利润也是那个数、但预计提成是 0」
    的自相矛盾。现在估算只做参考，金额口径唯一。
    """
    basis_version = basis_version or await LaborCostPolicyService(
        db
    ).get_profit_basis_version(year_month)
    snapshot_rows = await ProfitBasisService(db).load_current_basis_rows(year_month)

    basis_by_shop: Dict[str, Dict[str, Any]] = {}
    for key, values in snapshot_rows.items():
        basis_by_shop[key] = {
            **values,
            # 金额口径 = 快照金额；参考值暂时与它相同（没有更好的参考）。
            "profit_basis_reference_amount": float(
                values.get("profit_basis_amount") or 0
            ),
            "profit_basis_available": True,
        }

    service = ProfitBasisService(db)
    for shop in shop_list:
        key = _shop_key(shop.get("platform_code"), shop.get("shop_id"))
        if key in basis_by_shop:
            continue
        # 没有快照行 ⇒ 金额口径为 0（本月还没结算），
        # 只估一个**参考值**给页面解释用，不进任何金额计算。
        basis = await service.build_profit_basis(
            year_month=year_month,
            platform_code=shop["platform_code"],
            shop_id=shop["shop_id"],
            basis_version=basis_version,
        )
        basis_by_shop[key] = {
            "profit_basis_amount": 0.0,
            "profit_basis_reference_amount": float(
                basis.get("profit_basis_amount") or 0
            ),
            "orders_profit_amount": float(basis.get("orders_profit_amount") or 0),
            "a_class_cost_amount": float(basis.get("a_class_cost_amount") or 0),
            "other_a_class_cost_amount": float(
                basis.get("other_a_class_cost_amount") or 0
            ),
            "pre_commission_labor_cost_amount": float(
                basis.get("pre_commission_labor_cost_amount") or 0
            ),
            "basis_version": str(basis.get("basis_version") or "SETTLEMENT_BASIS_V1"),
            # 没有快照 ⇒ 成本状态是「本月未结算」，不是估算里的「缺分摊」——
            # 否则页面会挂一个误导性的红色标签，运营以为问题出在人力分摊。
            "cost_status": "missing_snapshot",
            "is_locked": False,
            "profit_basis_available": False,
        }
    return basis_by_shop


@router.get("/performance", response_model=List[EmployeePerformanceResponse])
async def list_employee_performance(
    employee_code: Optional[str] = Query(None, description="员工编号筛选"),
    year_month: Optional[str] = Query(None, description="目标月份筛选(YYYY-MM)"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取员工绩效列表(从 employee_performance 表读取)"""
    try:
        query = select(EmployeePerformance)
        conditions = []

        if employee_code:
            conditions.append(EmployeePerformance.employee_code == employee_code)
        if year_month:
            conditions.append(EmployeePerformance.year_month == year_month)

        if conditions:
            query = query.where(and_(*conditions))

        offset = (page - 1) * page_size
        query = (
            query.order_by(
                EmployeePerformance.year_month.desc(), EmployeePerformance.employee_code
            )
            .offset(offset)
            .limit(page_size)
        )

        result = await db.execute(query)
        performances = result.scalars().all()

        return [
            EmployeePerformanceResponse.model_validate(perf) for perf in performances
        ]
    except Exception as e:
        logger.error(f"获取员工绩效列表失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取员工绩效列表失败: {str(e)}",
            status_code=500,
        )


# ============================================================================
# 提成查询API（只读）
# ============================================================================


@router.get("/performance-adjustments")
async def list_employee_performance_adjustments(
    year_month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"),
    employee_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _list_employee_performance_adjustments(
            year_month=year_month,
            employee_code=employee_code,
            status=status,
            page=page,
            page_size=page_size,
            db=db,
        )
    except Exception as e:
        logger.error(f"获取个人绩效调整项列表失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取个人绩效调整项列表失败: {str(e)}",
            status_code=500,
        )


@router.post("/performance-adjustments")
async def create_employee_performance_adjustment(
    body: EmployeePerformanceAdjustmentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _create_employee_performance_adjustment(
            body=body,
            db=db,
            current_user=current_user,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"创建个人绩效调整项失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"创建个人绩效调整项失败: {str(e)}",
            status_code=500,
        )


@router.put("/performance-adjustments/{adjustment_id}")
async def update_employee_performance_adjustment(
    adjustment_id: int,
    body: EmployeePerformanceAdjustmentUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _update_employee_performance_adjustment(
            adjustment_id=adjustment_id,
            body=body,
            db=db,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"更新个人绩效调整项失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"更新个人绩效调整项失败: {str(e)}",
            status_code=500,
        )


@router.delete("/performance-adjustments/{adjustment_id}")
async def delete_employee_performance_adjustment(
    adjustment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _delete_employee_performance_adjustment(
            adjustment_id=adjustment_id,
            db=db,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"停用个人绩效调整项失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"停用个人绩效调整项失败: {str(e)}",
            status_code=500,
        )


@router.get("/performance-inputs")
async def list_employee_performance_inputs(
    year_month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"),
    employee_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _list_employee_performance_inputs(
            year_month=year_month,
            employee_code=employee_code,
            status=status,
            page=page,
            page_size=page_size,
            db=db,
        )
    except Exception as e:
        logger.error(f"获取个人绩效输入项列表失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取个人绩效输入项列表失败: {str(e)}",
            status_code=500,
        )


@router.post("/performance-inputs")
async def create_employee_performance_input(
    body: EmployeePerformanceInputCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _create_employee_performance_input(
            body=body,
            db=db,
            current_user=current_user,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"创建个人绩效输入项失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"创建个人绩效输入项失败: {str(e)}",
            status_code=500,
        )


@router.put("/performance-inputs/{input_id}")
async def update_employee_performance_input(
    input_id: int,
    body: EmployeePerformanceInputUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _update_employee_performance_input(
            input_id=input_id,
            body=body,
            db=db,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"更新个人绩效输入项失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"更新个人绩效输入项失败: {str(e)}",
            status_code=500,
        )


@router.delete("/performance-inputs/{input_id}")
async def delete_employee_performance_input(
    input_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(require_admin),
):
    try:
        return await _delete_employee_performance_input(
            input_id=input_id,
            db=db,
        )
    except Exception as e:
        await db.rollback()
        logger.error(f"停用个人绩效输入项失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"停用个人绩效输入项失败: {str(e)}",
            status_code=500,
        )


@router.get("/commissions/employee", response_model=List[EmployeeCommissionResponse])
async def list_employee_commissions(
    employee_code: Optional[str] = Query(None, description="员工编号筛选"),
    year_month: Optional[str] = Query(None, description="目标月份筛选(YYYY-MM)"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取员工提成列表(从 employee_commissions 表读取)"""
    try:
        query = select(EmployeeCommission)
        conditions = []

        if employee_code:
            conditions.append(EmployeeCommission.employee_code == employee_code)
        if year_month:
            conditions.append(EmployeeCommission.year_month == year_month)

        if conditions:
            query = query.where(and_(*conditions))

        offset = (page - 1) * page_size
        query = (
            query.order_by(
                EmployeeCommission.year_month.desc(), EmployeeCommission.employee_code
            )
            .offset(offset)
            .limit(page_size)
        )

        result = await db.execute(query)
        commissions = result.scalars().all()

        return [EmployeeCommissionResponse.model_validate(comm) for comm in commissions]
    except Exception as e:
        logger.error(f"获取员工提成列表失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取员工提成列表失败: {str(e)}",
            status_code=500,
        )


@router.get("/commissions/settlement-preview")
async def get_commission_settlement_preview(
    year_month: str = Query(
        ..., pattern=r"^\d{4}-\d{2}$", description="目标月份(YYYY-MM)"
    ),
    db: AsyncSession = Depends(get_async_db),
):
    """结算预览：谁在哪家店、系数多少、预计拿到多少钱。

    **页面的钱一律以这里为准。**
    以前前端自己算「可分配利润 × 提成比例 × 系数」，
    和后端的算法（含结算系数）并不同源，导致「页面看到 ≠ 工资单拿到」。
    现在系数、可分配利润、预计提成全部由后端给出。

    只读，不写库。
    """
    try:
        try:
            year_month_to_first_day(year_month)
        except (ValueError, IndexError):
            return error_response(
                ErrorCode.PARAMETER_INVALID, "月份格式应为 YYYY-MM", status_code=400
            )

        preview = await HRIncomeCalculationService(db).build_settlement_preview(
            year_month
        )
        employees = preview.get("employees") or []
        employee_codes = [item["employee_code"] for item in employees]
        name_by_code: Dict[str, str] = {}
        if employee_codes:
            name_rows = (
                (
                    await db.execute(
                        select(Employee.employee_code, Employee.name).where(
                            Employee.employee_code.in_(employee_codes)
                        )
                    )
                )
                .tuples()
                .all()
            )
            name_by_code = {
                str(code): str(name) for code, name in name_rows if code and name
            }
        for item in employees:
            item["employee_name"] = name_by_code.get(
                item["employee_code"], item["employee_code"]
            )
        return {"success": True, "data": preview}
    except Exception as e:
        logger.error(f"获取结算预览失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取结算预览失败: {str(e)}",
            status_code=500,
        )


@router.post(
    "/commissions/settlement-preview/estimate",
    response_model=CommissionEstimateApiResponse,
)
async def post_commission_settlement_estimate(
    payload: CommissionEstimateRequest,
    _current_user: DimUser = Depends(require_admin),
    db: AsyncSession = Depends(get_async_db),
):
    """试算预览：把「改了还没保存」的归属配置交给后端算一遍。

    **只读，不写库。**

    页面上的可分配率与归属提成比是人工配置，运营改了还没保存时，库里读不到新值。
    以前前端自己乘一遍来显示试算值 —— 那是**第二套口径**，
    页面上的数会和工资单上的数对不上。

    现在前端只传**待保存的输入**（可分配率、归属提成比），
    金额由后端按唯一口径算（:mod:`backend.services.commission_caliber`）。
    """
    try:
        try:
            year_month_to_first_day(payload.year_month)
        except (ValueError, IndexError):
            return error_response(
                ErrorCode.PARAMETER_INVALID, "月份格式应为 YYYY-MM", status_code=400
            )

        result = await HRIncomeCalculationService(db).build_commission_estimate(
            payload.year_month,
            [item.model_dump() for item in payload.overrides],
        )
        return {"success": True, "data": result}
    except Exception as e:
        logger.error(f"计算提成试算失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"计算提成试算失败: {str(e)}",
            status_code=500,
        )


@router.get("/employee-shop-assignments")
async def list_employee_shop_assignments(
    year_month: Optional[str] = Query(
        None, pattern=r"^\d{4}-\d{2}$", description="适用月份 YYYY-MM"
    ),
    employee_code: Optional[str] = Query(None),
    shop_id: Optional[str] = Query(None),
    platform_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=1000),
    db: AsyncSession = Depends(get_async_db),
):
    """获取归属列表（分页、筛选），按 year_month 过滤，LEFT JOIN 补全姓名和店铺名"""
    try:
        base_query = select(EmployeeShopAssignment)
        conditions = []
        if year_month:
            conditions.append(EmployeeShopAssignment.year_month == year_month)
        if employee_code:
            conditions.append(EmployeeShopAssignment.employee_code == employee_code)
        if shop_id:
            conditions.append(EmployeeShopAssignment.shop_id == shop_id)
        if platform_code:
            conditions.append(EmployeeShopAssignment.platform_code == platform_code)
        if status:
            conditions.append(EmployeeShopAssignment.status == status)
        if conditions:
            base_query = base_query.where(and_(*conditions))

        count_query = select(func.count()).select_from(base_query.subquery())
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        offset = (page - 1) * page_size
        query = (
            base_query.order_by(
                EmployeeShopAssignment.employee_code,
                EmployeeShopAssignment.platform_code,
                EmployeeShopAssignment.shop_id,
            )
            .offset(offset)
            .limit(page_size)
        )
        result = await db.execute(query)
        rows = result.scalars().all()

        items = []
        shop_display_names = await _load_shop_display_names(db)
        for r in rows:
            emp_name = None
            shop_name = None
            emp_res = await db.execute(
                select(Employee.name).where(Employee.employee_code == r.employee_code)
            )
            if emp_row := emp_res.scalar_one_or_none():
                emp_name = emp_row
            shop_res = shop_display_names.get(
                (str(r.platform_code or "").lower(), str(r.shop_id or ""))
            )
            if shop_res:
                shop_name = shop_res
            items.append(
                EmployeeShopAssignmentResponse(
                    id=r.id,
                    year_month=r.year_month,
                    employee_code=r.employee_code,
                    employee_name=emp_name,
                    platform_code=r.platform_code,
                    shop_id=r.shop_id,
                    shop_name=shop_name,
                    commission_ratio=r.commission_ratio,
                    target_allocation_ratio=r.target_allocation_ratio,
                    target_allocation_ratio_source=r.target_allocation_ratio_source,
                    effective_from=r.effective_from,
                    effective_to=r.effective_to,
                    status=r.status,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
            )
        return {"success": True, "data": {"items": items, "total": total}}
    except Exception as e:
        logger.error(f"获取归属列表失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取归属列表失败: {str(e)}",
            status_code=500,
        )


@router.post("/employee-shop-assignments", status_code=201)
async def create_employee_shop_assignment(
    body: EmployeeShopAssignmentCreate,
    db: AsyncSession = Depends(get_async_db),
    _current_user: DimUser = Depends(require_admin),
    http_request: Request = None,
):
    """新增归属"""
    try:
        await PayrollPeriodLockService(db).acquire_month_transaction_lock(
            year_month=body.year_month
        )
        await PayrollPeriodLockService(db).assert_employee_month_mutable(
            employee_code=body.employee_code,
            year_month=body.year_month,
        )
        emp_res = await db.execute(
            select(Employee).where(Employee.employee_code == body.employee_code)
        )
        if not emp_res.scalar_one_or_none():
            return error_response(
                ErrorCode.DATA_NOT_FOUND,
                f"员工不存在: {body.employee_code}",
                status_code=400,
            )
        shop = await _ensure_dim_shop_exists(
            db,
            platform_code=body.platform_code,
            shop_id=body.shop_id,
        )
        if not shop:
            return error_response(
                ErrorCode.DATA_NOT_FOUND,
                "该店铺尚未同步至系统，请先在账号管理中同步",
                status_code=400,
            )

        dup = await db.execute(
            select(EmployeeShopAssignment).where(
                EmployeeShopAssignment.employee_code == body.employee_code,
                EmployeeShopAssignment.platform_code == body.platform_code,
                EmployeeShopAssignment.shop_id == body.shop_id,
                EmployeeShopAssignment.year_month == body.year_month,
            )
        )
        if dup.scalar_one_or_none():
            return error_response(
                ErrorCode.DATA_ALREADY_EXISTS,
                "该员工在该月已关联该店铺",
                status_code=409,
            )
        same_shop_rows = (
            (
                await db.execute(
                    select(EmployeeShopAssignment).where(
                        EmployeeShopAssignment.year_month == body.year_month,
                        EmployeeShopAssignment.platform_code == body.platform_code,
                        EmployeeShopAssignment.shop_id == body.shop_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        validation_error = _validate_shop_assignment_ratio_limit(
            existing_rows=same_shop_rows,
            employee_code=body.employee_code,
            commission_ratio=body.commission_ratio,
            current_assignment_id=None,
        )
        if validation_error:
            return error_response(
                ErrorCode.DATA_VALIDATION_FAILED, validation_error, status_code=400
            )

        rec = EmployeeShopAssignment(
            year_month=body.year_month,
            employee_code=body.employee_code,
            platform_code=body.platform_code.lower(),
            shop_id=body.shop_id,
            commission_ratio=body.commission_ratio,
            target_allocation_ratio=1.0,
            target_allocation_ratio_source="manual",
            effective_from=body.effective_from,
            effective_to=body.effective_to,
        )
        db.add(rec)
        await db.commit()
        await db.refresh(rec)
        # 配置变了 ⇒ 统计缓存里的旧金额作废（否则页面显示的还是改之前的数）
        await _invalidate_hr_statistics_cache(http_request, body.year_month)
        emp = (
            await db.execute(
                select(Employee.name).where(Employee.employee_code == rec.employee_code)
            )
        ).scalar_one_or_none()
        shop_display_names = await _load_shop_display_names(db)
        shop = shop_display_names.get(
            (str(rec.platform_code or "").lower(), str(rec.shop_id or ""))
        )
        resp = EmployeeShopAssignmentResponse.model_validate(rec)
        resp.employee_name = emp
        resp.shop_name = shop
        return {"success": True, "data": resp}
    except PayrollPeriodLockedError as exc:
        return error_response(ErrorCode.PARAMETER_INVALID, str(exc), status_code=409)
    except Exception as e:
        await db.rollback()
        logger.error(f"新增归属失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR, f"新增归属失败: {str(e)}", status_code=500
        )


@router.put("/employee-shop-assignments/{id}")
async def update_employee_shop_assignment(
    id: int,
    body: EmployeeShopAssignmentUpdate,
    db: AsyncSession = Depends(get_async_db),
    _current_user: DimUser = Depends(require_admin),
    http_request: Request = None,
):
    """更新归属"""
    try:
        result = await db.execute(
            select(EmployeeShopAssignment).where(EmployeeShopAssignment.id == id)
        )
        rec = result.scalar_one_or_none()
        if not rec:
            return error_response(
                ErrorCode.DATA_NOT_FOUND, "归属记录不存在", status_code=404
            )
        await PayrollPeriodLockService(db).acquire_month_transaction_lock(
            year_month=rec.year_month
        )
        await PayrollPeriodLockService(db).assert_employee_month_mutable(
            employee_code=rec.employee_code,
            year_month=rec.year_month,
        )
        same_shop_rows = (
            (
                await db.execute(
                    select(EmployeeShopAssignment).where(
                        EmployeeShopAssignment.year_month == rec.year_month,
                        EmployeeShopAssignment.platform_code == rec.platform_code,
                        EmployeeShopAssignment.shop_id == rec.shop_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        next_commission_ratio = (
            body.commission_ratio
            if body.commission_ratio is not None
            else rec.commission_ratio
        )
        validation_error = _validate_shop_assignment_ratio_limit(
            existing_rows=same_shop_rows,
            employee_code=rec.employee_code,
            commission_ratio=next_commission_ratio,
            current_assignment_id=id,
        )
        if validation_error:
            return error_response(
                ErrorCode.DATA_VALIDATION_FAILED, validation_error, status_code=400
            )
        update_data = body.model_dump(exclude_unset=True)
        for k, v in update_data.items():
            setattr(rec, k, v)
        await db.commit()
        await db.refresh(rec)
        await _invalidate_hr_statistics_cache(http_request, rec.year_month)
        emp = (
            await db.execute(
                select(Employee.name).where(Employee.employee_code == rec.employee_code)
            )
        ).scalar_one_or_none()
        shop_display_names = await _load_shop_display_names(db)
        shop = shop_display_names.get(
            (str(rec.platform_code or "").lower(), str(rec.shop_id or ""))
        )
        resp = EmployeeShopAssignmentResponse.model_validate(rec)
        resp.employee_name = emp
        resp.shop_name = shop
        return {"success": True, "data": resp}
    except PayrollPeriodLockedError as exc:
        return error_response(ErrorCode.PARAMETER_INVALID, str(exc), status_code=409)
    except Exception as e:
        await db.rollback()
        logger.error(f"更新归属失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR, f"更新归属失败: {str(e)}", status_code=500
        )


@router.delete("/employee-shop-assignments/{id}", status_code=204)
async def delete_employee_shop_assignment(
    id: int,
    db: AsyncSession = Depends(get_async_db),
    _current_user: DimUser = Depends(require_admin),
    http_request: Request = None,
):
    """删除归属"""
    try:
        result = await db.execute(
            select(EmployeeShopAssignment).where(EmployeeShopAssignment.id == id)
        )
        rec = result.scalar_one_or_none()
        if not rec:
            return error_response(
                ErrorCode.DATA_NOT_FOUND, "归属记录不存在", status_code=404
            )
        await PayrollPeriodLockService(db).acquire_month_transaction_lock(
            year_month=rec.year_month
        )
        await PayrollPeriodLockService(db).assert_employee_month_mutable(
            employee_code=rec.employee_code,
            year_month=rec.year_month,
        )
        await db.delete(rec)
        await db.commit()
        await _invalidate_hr_statistics_cache(http_request, rec.year_month)
        return None
    except PayrollPeriodLockedError as exc:
        return error_response(ErrorCode.PARAMETER_INVALID, str(exc), status_code=409)
    except Exception as e:
        await db.rollback()
        logger.error(f"删除归属失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR, f"删除归属失败: {str(e)}", status_code=500
        )


# ================================================================
# 员工店铺归属 · 批量操作
# ================================================================
#
# 批量只是「同一个动作重复多次」的加速器，**不改变业务模型**：
# 一行仍然是人 × 平台 × 店 × 月 × 提成比，仍然没有「角色」。


class _BatchItemError(ValueError):
    """批量单项失败：只跳过该项并写进 ``failed``，**不回滚整批**。"""

    def __init__(self, reason: str, *, target: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.target = target


def _batch_target_label(
    *, employee_code: str | None, platform_code: str | None, shop_id: str | None
) -> str:
    """批量结果里的「可读标识」：平台/店铺 + 员工。"""
    shop_part = "/".join(
        part
        for part in (str(platform_code or "").strip(), str(shop_id or "").strip())
        if part
    )
    employee_part = str(employee_code or "").strip()
    if shop_part and employee_part:
        return f"{shop_part} · {employee_part}"
    return shop_part or employee_part or "未知归属"


async def _batch_create_assignment(
    db: AsyncSession,
    *,
    body: EmployeeShopAssignmentBatchRequest,
    item: EmployeeShopAssignmentBatchItem,
) -> EmployeeShopAssignmentBatchSucceededItem:
    """批量新建归属：校验口径与单条 create **完全一致**。"""
    employee_code = (item.employee_code or "").strip()
    platform_code = (item.platform_code or "").strip().lower()
    shop_id = (item.shop_id or "").strip()
    if not employee_code or not platform_code or not shop_id:
        raise _BatchItemError("员工 / 平台 / 店铺不能为空")

    employee = (
        await db.execute(
            select(Employee).where(Employee.employee_code == employee_code)
        )
    ).scalar_one_or_none()
    if not employee:
        raise _BatchItemError(f"员工不存在: {employee_code}")

    await PayrollPeriodLockService(db).assert_employee_month_mutable(
        employee_code=employee_code,
        year_month=body.year_month,
    )

    shop = await _ensure_dim_shop_exists(
        db,
        platform_code=platform_code,
        shop_id=shop_id,
    )
    if not shop:
        raise _BatchItemError("该店铺尚未同步至系统，请先在账号管理中同步")

    dup = (
        await db.execute(
            select(EmployeeShopAssignment.id).where(
                EmployeeShopAssignment.employee_code == employee_code,
                EmployeeShopAssignment.platform_code == platform_code,
                EmployeeShopAssignment.shop_id == shop_id,
                EmployeeShopAssignment.year_month == body.year_month,
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise _BatchItemError("该员工在该月已关联该店铺")

    same_shop_rows = (
        (
            await db.execute(
                select(EmployeeShopAssignment).where(
                    EmployeeShopAssignment.year_month == body.year_month,
                    EmployeeShopAssignment.platform_code == platform_code,
                    EmployeeShopAssignment.shop_id == shop_id,
                )
            )
        )
        .scalars()
        .all()
    )
    validation_error = _validate_shop_assignment_ratio_limit(
        existing_rows=same_shop_rows,
        employee_code=employee_code,
        commission_ratio=item.commission_ratio,
        current_assignment_id=None,
    )
    if validation_error:
        raise _BatchItemError(validation_error)

    rec = EmployeeShopAssignment(
        year_month=body.year_month,
        employee_code=employee_code,
        platform_code=platform_code,
        shop_id=shop_id,
        commission_ratio=item.commission_ratio,
        target_allocation_ratio=1.0,
        target_allocation_ratio_source="manual",
    )
    db.add(rec)
    await db.flush()
    await db.refresh(rec)
    return EmployeeShopAssignmentBatchSucceededItem(
        id=rec.id,
        action="create",
        year_month=rec.year_month,
        employee_code=rec.employee_code,
        employee_name=getattr(employee, "name", None),
        platform_code=rec.platform_code,
        shop_id=rec.shop_id,
        shop_name=getattr(shop, "shop_name", None),
        commission_ratio=rec.commission_ratio,
        status=rec.status,
    )


def _match_batch_update_item(
    *,
    items: List[EmployeeShopAssignmentBatchItem],
    index: int,
    assignment_count: int,
    record: EmployeeShopAssignment,
) -> EmployeeShopAssignmentBatchItem | None:
    """挑出与第 ``index`` 条归属记录对应的更新内容。

    * ``items`` 与 ``assignment_ids`` **等长** ⇒ 按下标一一对应
      （前端多选后按选中顺序提交的场景）；
    * 不等长 ⇒ 按「员工 + 平台 + 店铺」匹配
      （前端把整张表都传上来、只勾了一部分）。

    匹配不上就返回 ``None`` ⇒ 该项按「缺少更新内容」失败，**不会改错人**。
    """
    if len(items) == assignment_count:
        return items[index] if index < len(items) else None
    matched = [
        item
        for item in items
        if (item.employee_code or "").strip() == (record.employee_code or "").strip()
        and (item.platform_code or "").strip().lower()
        == (record.platform_code or "").lower()
        and (item.shop_id or "").strip() == (record.shop_id or "")
    ]
    return matched[0] if len(matched) == 1 else None


async def _batch_update_assignment(
    db: AsyncSession,
    *,
    body: EmployeeShopAssignmentBatchRequest,
    assignment_id: int,
    index: int,
) -> EmployeeShopAssignmentBatchSucceededItem:
    """批量改提成比例：校验口径与单条 update **完全一致**。"""
    rec = (
        await db.execute(
            select(EmployeeShopAssignment).where(
                EmployeeShopAssignment.id == assignment_id
            )
        )
    ).scalar_one_or_none()
    if not rec:
        raise _BatchItemError(f"归属记录不存在: {assignment_id}")

    target = _batch_target_label(
        employee_code=rec.employee_code,
        platform_code=rec.platform_code,
        shop_id=rec.shop_id,
    )
    if rec.year_month != body.year_month:
        raise _BatchItemError(
            f"归属记录不属于 {body.year_month}（记录月份 {rec.year_month}）",
            target=target,
        )

    item = _match_batch_update_item(
        items=body.items,
        index=index,
        assignment_count=len(body.assignment_ids),
        record=rec,
    )
    if item is None:
        raise _BatchItemError("未找到与该归属记录唯一对应的更新内容", target=target)

    employee_code = (item.employee_code or "").strip()
    platform_code = (item.platform_code or "").strip().lower()
    shop_id = (item.shop_id or "").strip()
    if (
        employee_code != (rec.employee_code or "").strip()
        or platform_code != (rec.platform_code or "").lower()
        or shop_id != (rec.shop_id or "")
    ):
        raise _BatchItemError(
            "更新内容与归属记录不匹配（员工 / 平台 / 店铺不一致）", target=target
        )

    await PayrollPeriodLockService(db).assert_employee_month_mutable(
        employee_code=rec.employee_code,
        year_month=rec.year_month,
    )

    next_commission_ratio = (
        item.commission_ratio
        if item.commission_ratio is not None
        else rec.commission_ratio
    )
    same_shop_rows = (
        (
            await db.execute(
                select(EmployeeShopAssignment).where(
                    EmployeeShopAssignment.year_month == rec.year_month,
                    EmployeeShopAssignment.platform_code == rec.platform_code,
                    EmployeeShopAssignment.shop_id == rec.shop_id,
                )
            )
        )
        .scalars()
        .all()
    )
    validation_error = _validate_shop_assignment_ratio_limit(
        existing_rows=same_shop_rows,
        employee_code=rec.employee_code,
        commission_ratio=next_commission_ratio,
        current_assignment_id=rec.id,
    )
    if validation_error:
        raise _BatchItemError(validation_error, target=target)

    rec.commission_ratio = next_commission_ratio
    await db.flush()
    await db.refresh(rec)
    employee = (
        await db.execute(
            select(Employee.name).where(Employee.employee_code == rec.employee_code)
        )
    ).scalar_one_or_none()
    return EmployeeShopAssignmentBatchSucceededItem(
        id=rec.id,
        action="update",
        year_month=rec.year_month,
        employee_code=rec.employee_code,
        employee_name=employee,
        platform_code=rec.platform_code,
        shop_id=rec.shop_id,
        commission_ratio=rec.commission_ratio,
        status=rec.status,
    )


async def _batch_delete_assignment(
    db: AsyncSession,
    *,
    body: EmployeeShopAssignmentBatchRequest,
    assignment_id: int,
) -> EmployeeShopAssignmentBatchSucceededItem:
    """批量删归属：语义与单条 delete 一致（沿用现有的物理删除）。"""
    rec = (
        await db.execute(
            select(EmployeeShopAssignment).where(
                EmployeeShopAssignment.id == assignment_id
            )
        )
    ).scalar_one_or_none()
    if not rec:
        raise _BatchItemError(f"归属记录不存在: {assignment_id}")

    target = _batch_target_label(
        employee_code=rec.employee_code,
        platform_code=rec.platform_code,
        shop_id=rec.shop_id,
    )
    if rec.year_month != body.year_month:
        raise _BatchItemError(
            f"归属记录不属于 {body.year_month}（记录月份 {rec.year_month}）",
            target=target,
        )

    await PayrollPeriodLockService(db).assert_employee_month_mutable(
        employee_code=rec.employee_code,
        year_month=rec.year_month,
    )
    employee = (
        await db.execute(
            select(Employee.name).where(Employee.employee_code == rec.employee_code)
        )
    ).scalar_one_or_none()
    payload = EmployeeShopAssignmentBatchSucceededItem(
        id=rec.id,
        action="delete",
        year_month=rec.year_month,
        employee_code=rec.employee_code,
        employee_name=employee,
        platform_code=rec.platform_code,
        shop_id=rec.shop_id,
        commission_ratio=rec.commission_ratio,
        status=rec.status,
    )
    await db.delete(rec)
    await db.flush()
    return payload


async def _run_batch_item(
    db: AsyncSession,
    *,
    succeeded: List[EmployeeShopAssignmentBatchSucceededItem],
    failed: List[EmployeeShopAssignmentBatchFailedItem],
    target: str,
    handler,
) -> None:
    """跑一个批量单元。

    每项跑在**保存点（SAVEPOINT）**里：该项失败只回滚它自己，
    **不会把整批拖下水** —— 其余项照常成功。
    """
    try:
        async with db.begin_nested():
            payload = await handler()
        succeeded.append(payload)
    except _BatchItemError as exc:
        failed.append(
            EmployeeShopAssignmentBatchFailedItem(
                target=exc.target or target, reason=exc.reason
            )
        )
    except PayrollPeriodLockedError as exc:
        failed.append(
            EmployeeShopAssignmentBatchFailedItem(target=target, reason=str(exc))
        )
    except Exception as exc:  # noqa: BLE001 —— 单项异常不得拖垮整批
        logger.warning(f"批量归属单项失败({target}): {exc}", exc_info=True)
        failed.append(
            EmployeeShopAssignmentBatchFailedItem(
                target=target, reason=f"写入失败: {exc}"
            )
        )


@router.post(
    "/employee-shop-assignments/batch",
    response_model=SuccessResponse[EmployeeShopAssignmentBatchData],
)
async def batch_employee_shop_assignments(
    body: EmployeeShopAssignmentBatchRequest,
    db: AsyncSession = Depends(get_async_db),
    _current_user: DimUser = Depends(require_admin),
    http_request: Request = None,
):
    """批量挂靠 / 批量改提成比例 / 批量删归属。

    事务口径
    --------
    * 整批**一个事务**：所有成功项一起提交；
    * **单项失败只跳过该项**（保存点回滚该子事务），写进 ``failed`` 并说明原因，
      其余项照常成功；
    * 校验口径与单条接口完全一致：员工存在 / 店铺已在 ``core.dim_shops`` /
      不重复挂靠 / 店铺当月人员提成比例合计 ≤ 100% / 工资月锁。
    """
    try:
        if body.mode == "create" and not body.items:
            return error_response(
                ErrorCode.PARAMETER_INVALID,
                "批量新建归属需要至少一条 items",
                status_code=400,
            )
        if body.mode in {"update", "delete"} and not body.assignment_ids:
            return error_response(
                ErrorCode.PARAMETER_INVALID,
                "批量操作需要至少一个 assignment_ids",
                status_code=400,
            )

        # 月锁是**事务级**的：拿一次就覆盖整批（同月同锁）。
        await PayrollPeriodLockService(db).acquire_month_transaction_lock(
            year_month=body.year_month
        )

        succeeded: List[EmployeeShopAssignmentBatchSucceededItem] = []
        failed: List[EmployeeShopAssignmentBatchFailedItem] = []

        if body.mode == "create":
            for item in body.items:
                await _run_batch_item(
                    db,
                    succeeded=succeeded,
                    failed=failed,
                    target=_batch_target_label(
                        employee_code=item.employee_code,
                        platform_code=item.platform_code,
                        shop_id=item.shop_id,
                    ),
                    handler=_make_batch_create_handler(db=db, body=body, item=item),
                )
        elif body.mode == "update":
            for index, assignment_id in enumerate(body.assignment_ids):
                await _run_batch_item(
                    db,
                    succeeded=succeeded,
                    failed=failed,
                    target=f"归属记录 {assignment_id}",
                    handler=_make_batch_update_handler(
                        db=db,
                        body=body,
                        assignment_id=assignment_id,
                        index=index,
                    ),
                )
        else:  # delete
            for assignment_id in body.assignment_ids:
                await _run_batch_item(
                    db,
                    succeeded=succeeded,
                    failed=failed,
                    target=f"归属记录 {assignment_id}",
                    handler=_make_batch_delete_handler(
                        db=db, body=body, assignment_id=assignment_id
                    ),
                )

        await db.commit()
        await _invalidate_hr_statistics_cache(http_request, body.year_month)
        return {
            "success": True,
            "data": EmployeeShopAssignmentBatchData(
                succeeded=succeeded,
                failed=failed,
                summary=EmployeeShopAssignmentBatchSummary(
                    total=len(succeeded) + len(failed),
                    succeeded=len(succeeded),
                    failed=len(failed),
                ),
            ),
        }
    except Exception as e:
        await db.rollback()
        logger.error(f"批量归属操作失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"批量归属操作失败: {str(e)}",
            status_code=500,
        )


def _make_batch_create_handler(*, db, body, item):
    async def _handler():
        return await _batch_create_assignment(db, body=body, item=item)

    return _handler


def _make_batch_update_handler(*, db, body, assignment_id, index):
    async def _handler():
        return await _batch_update_assignment(
            db, body=body, assignment_id=assignment_id, index=index
        )

    return _handler


def _make_batch_delete_handler(*, db, body, assignment_id):
    async def _handler():
        return await _batch_delete_assignment(
            db, body=body, assignment_id=assignment_id
        )

    return _handler


@router.get("/shop-commission-config")
async def get_shop_commission_config(
    year_month: str = Query(..., pattern=r"^\d{4}-\d{2}$", description="月份 YYYY-MM"),
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(get_current_user),
):
    """获取店铺可分配利润率配置（按月份+店铺维度，用于配置页加载）"""
    try:
        shop_query = (
            select(ShopAccount)
            .where(
                ShopAccount.enabled.is_(True),
                ShopAccount.business_role == "operating_store",
            )
            .order_by(ShopAccount.platform, ShopAccount.store_name)
        )
        shop_rows = (await db.execute(shop_query)).scalars().all()
        config_query = select(ShopCommissionConfig).where(
            ShopCommissionConfig.year_month == year_month
        )
        config_rows = (await db.execute(config_query)).scalars().all()
        config_by_key = {
            _shop_key(c.platform_code, c.shop_id): float(c.allocatable_profit_rate or 0)
            for c in config_rows
        }
        items = []
        for r in shop_rows:
            pc = (r.platform or "").lower()
            sid = (
                getattr(r, "platform_shop_id", None)
                or getattr(r, "shop_account_id", None)
                or getattr(r, "shop_id", None)
                or getattr(r, "account_id", None)
                or str(r.id)
            )
            key = _shop_key(pc, sid)
            items.append(
                {
                    "platform_code": pc,
                    "shop_id": sid,
                    "allocatable_profit_rate": config_by_key.get(key, 0),
                    # 区分「没配」与「配成 0」：两者在提成金额上都是 0，
                    # 但业务含义完全不同，页面必须能分开显示。
                    "is_allocatable_rate_configured": key in config_by_key,
                }
            )
        return {"success": True, "data": items}
    except Exception as e:
        logger.error(f"获取店铺可分配利润率配置失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR, f"获取配置失败: {str(e)}", status_code=500
        )


@router.put("/shop-commission-config/{platform_code}/{shop_id}")
async def put_shop_commission_config(
    platform_code: str,
    shop_id: str,
    body: ShopCommissionConfigUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(get_current_user),
    http_request: Request = None,
):
    """保存店铺可分配利润率（行内保存）"""
    try:
        pc = (platform_code or "").lower()
        sid = str(shop_id or "")
        shop = await _ensure_dim_shop_exists(
            db,
            platform_code=pc,
            shop_id=sid,
        )
        if not shop:
            return error_response(
                ErrorCode.DATA_NOT_FOUND,
                "该店铺尚未同步至系统，请先在账号管理中同步",
                status_code=400,
            )
        await PayrollPeriodLockService(db).assert_shop_month_mutable(
            platform_code=pc,
            shop_id=sid,
            year_month=body.year_month,
        )
        existing = await db.execute(
            select(ShopCommissionConfig).where(
                ShopCommissionConfig.year_month == body.year_month,
                ShopCommissionConfig.platform_code == pc,
                ShopCommissionConfig.shop_id == sid,
            )
        )
        rec = existing.scalar_one_or_none()
        rate = float(body.allocatable_profit_rate)
        if rec:
            rec.allocatable_profit_rate = rate
            rec.updated_at = datetime.now(timezone.utc)
        else:
            rec = ShopCommissionConfig(
                year_month=body.year_month,
                platform_code=pc,
                shop_id=sid,
                allocatable_profit_rate=rate,
            )
            db.add(rec)
        await db.commit()
        # 可分配率改了 ⇒ 统计缓存里的旧金额作废（页面要立刻看到新口径）
        await _invalidate_hr_statistics_cache(http_request, body.year_month)
        return {
            "success": True,
            "data": {
                "year_month": body.year_month,
                "platform_code": pc,
                "shop_id": sid,
                "allocatable_profit_rate": rate,
            },
        }
    except PayrollPeriodLockedError as exc:
        return error_response(ErrorCode.PARAMETER_INVALID, str(exc), status_code=409)
    except Exception as e:
        await db.rollback()
        logger.error(f"保存店铺可分配利润率失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR, f"保存失败: {str(e)}", status_code=500
        )


@router.post("/employee-shop-assignments/copy-from-prev-month")
async def copy_employee_shop_assignments_from_prev_month(
    body: CopyFromPrevMonthBody,
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(get_current_user),
    http_request: Request = None,
):
    """将上一月的人员归属、提成比例和店铺利润率复制到指定月份。"""
    try:
        parts = body.year_month.split("-")
        y, m = int(parts[0]), int(parts[1])
        if m == 1:
            prev_month = f"{y - 1}-12"
        else:
            prev_month = f"{y}-{m - 1:02d}"
        # 查上月所有归属
        prev_query = (
            select(EmployeeShopAssignment)
            .where(EmployeeShopAssignment.year_month == prev_month)
            .where(EmployeeShopAssignment.status == "active")
        )
        prev_rows = (await db.execute(prev_query)).scalars().all()
        prev_config_rows = (
            (
                await db.execute(
                    select(ShopCommissionConfig).where(
                        ShopCommissionConfig.year_month == prev_month
                    )
                )
            )
            .scalars()
            .all()
        )
        # 查目标月已有人员归属和店铺利润率
        target_query = select(EmployeeShopAssignment).where(
            EmployeeShopAssignment.year_month == body.year_month
        )
        target_rows = (await db.execute(target_query)).scalars().all()
        target_by_key = {
            (r.employee_code, r.platform_code, r.shop_id): r for r in target_rows
        }
        target_config_rows = (
            (
                await db.execute(
                    select(ShopCommissionConfig).where(
                        ShopCommissionConfig.year_month == body.year_month
                    )
                )
            )
            .scalars()
            .all()
        )
        target_config_by_key = {
            (r.platform_code, r.shop_id): r for r in target_config_rows
        }
        copied = 0
        updated = 0
        for r in prev_rows:
            key = (r.employee_code, r.platform_code, r.shop_id)
            existing = target_by_key.get(key)
            await PayrollPeriodLockService(db).assert_shop_month_mutable(
                platform_code=r.platform_code,
                shop_id=r.shop_id,
                year_month=body.year_month,
            )
            if existing is None:
                existing = EmployeeShopAssignment(
                    year_month=body.year_month,
                    employee_code=r.employee_code,
                    platform_code=r.platform_code,
                    shop_id=r.shop_id,
                    target_allocation_ratio=1.0,
                    target_allocation_ratio_source="manual",
                    status="active",
                )
                db.add(existing)
                target_by_key[key] = existing
                copied += 1
            else:
                updated += 1
            existing.commission_ratio = r.commission_ratio
            existing.effective_from = r.effective_from
            existing.effective_to = r.effective_to

        for prev_config in prev_config_rows:
            await PayrollPeriodLockService(db).assert_shop_month_mutable(
                platform_code=prev_config.platform_code,
                shop_id=prev_config.shop_id,
                year_month=body.year_month,
            )
            key = (prev_config.platform_code, prev_config.shop_id)
            target_config = target_config_by_key.get(key)
            if target_config is None:
                target_config = ShopCommissionConfig(
                    year_month=body.year_month,
                    platform_code=prev_config.platform_code,
                    shop_id=prev_config.shop_id,
                )
                db.add(target_config)
                target_config_by_key[key] = target_config
            target_config.allocatable_profit_rate = prev_config.allocatable_profit_rate
            updated += 1
        await db.commit()
        await _invalidate_hr_statistics_cache(http_request, body.year_month)
        return {
            "success": True,
            "data": {
                "copied": copied,
                "updated": updated,
                "from_month": prev_month,
                "to_month": body.year_month,
            },
        }
    except Exception as e:
        await db.rollback()
        logger.error(f"复制上月配置失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"复制上月配置失败: {str(e)}",
            status_code=500,
        )


@router.get("/shop-profit-statistics")
async def get_shop_profit_statistics(
    request: Request,
    month: str = Query(..., description="月份 YYYY-MM"),
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(get_current_user),
):
    """获取店铺月度销售额与利润统计（用于人员店铺归属统计页）"""
    try:
        # 解析月份为月初日期（这里只用它的**校验**作用：格式不对直接 400）
        try:
            year_month_to_first_day(month)
        except (ValueError, IndexError):
            return error_response(
                ErrorCode.PARAMETER_INVALID, "月份格式应为 YYYY-MM", status_code=400
            )

        cache_params = {"month": month}
        cache_status = "BYPASS"
        if request and hasattr(request.app.state, "cache_service"):
            cache_service = request.app.state.cache_service
            cached = await cache_service.get(
                "hr_shop_profit_statistics", **cache_params
            )
            if cached is not None:
                return JSONResponse(content=cached, headers={"X-Cache": "HIT"})
            cache_status = "MISS"

        # 1. 获取店铺列表（platform_accounts）
        shop_query = (
            select(ShopAccount)
            .where(
                ShopAccount.enabled.is_(True),
                ShopAccount.business_role == "operating_store",
            )
            .order_by(ShopAccount.platform, ShopAccount.store_name)
        )
        shop_rows = (await db.execute(shop_query)).scalars().all()
        shop_list = [
            {
                "platform_code": (r.platform or "").lower(),
                "shop_id": getattr(r, "platform_shop_id", None)
                or getattr(r, "shop_account_id", None)
                or getattr(r, "shop_id", None)
                or getattr(r, "account_id", None)
                or str(r.id),
                "shop_name": getattr(r, "store_name", None)
                or getattr(r, "shop_account_id", None)
                or getattr(r, "account_id", None)
                or "",
            }
            for r in shop_rows
        ]

        # 2. 通过 PostgreSQL 月度店铺赛马模块获取销售额/利润/达成率
        metrics_by_shop: Dict[str, Dict] = await load_shop_monthly_metrics(db, month)

        # 3. 获取店铺可分配利润率配置
        config_query = select(ShopCommissionConfig).where(
            ShopCommissionConfig.year_month == month
        )
        config_rows = (await db.execute(config_query)).scalars().all()
        allocatable_by_shop: Dict[str, float] = {
            f"{(c.platform_code or '').lower()}|{str(c.shop_id or '').lower()}": float(
                c.allocatable_profit_rate or 0
            )
            for c in config_rows
        }
        # 4. 获取归属配置（用于计算店铺/人员的提成分摊）：仅取该月的配置
        assign_query = (
            select(EmployeeShopAssignment)
            .where(EmployeeShopAssignment.status == "active")
            .where(EmployeeShopAssignment.year_month == month)
        )
        assign_rows = (await db.execute(assign_query)).scalars().all()

        active_shop_keys = {
            f"{shop['platform_code']}|{str(shop['shop_id']).lower()}"
            for shop in shop_list
        }
        assigned_shop_keys = set()
        for assignment in assign_rows:
            platform_code = str(assignment.platform_code or "").lower()
            shop_id = str(assignment.shop_id or "")
            key = f"{platform_code}|{shop_id.lower()}"
            assigned_shop_keys.add(key)
            if key not in active_shop_keys:
                shop_list.append(
                    {
                        "platform_code": platform_code,
                        "shop_id": shop_id,
                        "shop_name": shop_id,
                    }
                )
                active_shop_keys.add(key)
        basis_by_shop = await _load_profit_basis_map(db, month, shop_list)

        # 店铺维度的**实发口径**提成合计。
        # 提成已零系数（ADR-2026-11-21）：店铺赛马排名与个人分数档位
        # **不再参与任何金额** ⇒ 「可分配利润 × 归属提成比」就是最终口径，
        # 页面不再需要并列展示两个口径。
        settlement_commission_by_shop: Dict[str, float] = {}
        try:
            preview = await HRIncomeCalculationService(db).build_settlement_preview(
                month
            )
        except Exception:  # noqa: BLE001
            preview = {"employees": []}
        for employee in preview.get("employees") or []:
            for shop in employee.get("shops") or []:
                shop_key = _shop_key(shop.get("platform_code"), shop.get("shop_id"))
                settlement_commission_by_shop[shop_key] = round(
                    settlement_commission_by_shop.get(shop_key, 0.0)
                    + float(shop.get("estimated_commission", 0) or 0),
                    2,
                )

        # 店铺级考核状态（本月不参与考核 / 亏损 / 待补数据）
        shop_score_rows = (
            (
                await db.execute(
                    select(PerformanceScore).where(PerformanceScore.period == month)
                )
            )
            .scalars()
            .all()
        )
        shop_status_by_key: Dict[str, Dict[str, Any]] = {}
        for score_row in shop_score_rows:
            details = getattr(score_row, "score_details", None) or {}
            summary = details.get("summary", {}) if isinstance(details, dict) else {}
            profit_detail = (
                details.get("profit", {}) if isinstance(details, dict) else {}
            )
            shop_status_by_key[
                _shop_key(score_row.platform_code, score_row.shop_id)
            ] = {
                "calculation_status": str(summary.get("calculation_status") or ""),
                "profit_status": str((profit_detail or {}).get("status") or ""),
                "ranking_pool": str(summary.get("ranking_pool") or ""),
                "message": str(summary.get("message") or ""),
            }

        # 按店铺聚合归属提成比。
        # 归属**不再有「角色」**：一行只回答「谁在这家店分多少提成」，
        # 所以这里只统计「该店当月归属提成比合计」与「有几行归属」。
        assign_ratio_by_shop: Dict[str, float] = {}
        assign_count_by_shop: Dict[str, int] = {}
        for a in assign_rows:
            key = f"{(a.platform_code or '').lower()}|{str(a.shop_id or '').lower()}"
            assign_ratio_by_shop[key] = assign_ratio_by_shop.get(key, 0.0) + float(
                a.commission_ratio or 0
            )
            assign_count_by_shop[key] = assign_count_by_shop.get(key, 0) + 1

        # 5. 合并：店铺列表 + 销售/利润 + 归属提成比合计
        items = []
        for s in shop_list:
            key = _shop_key(s["platform_code"], s["shop_id"])
            m = (
                metrics_by_shop.get(key)
                or metrics_by_shop.get(f"{s['platform_code']}|{s['shop_id']}")
                or {}
            )
            monthly_sales = float(m.get("monthly_sales", 0))
            monthly_profit = float(m.get("monthly_profit", 0))
            basis = basis_by_shop.get(key, {})
            profit_basis_amount = float(basis.get("profit_basis_amount", 0))
            a_class_cost_amount = float(basis.get("a_class_cost_amount", 0))
            orders_profit_amount = float(
                basis.get("orders_profit_amount", monthly_profit)
            )
            other_a_class_cost_amount = float(basis.get("other_a_class_cost_amount", 0))
            pre_commission_labor_cost_amount = float(
                basis.get("pre_commission_labor_cost_amount", 0)
            )
            achievement_rate = m.get("achievement_rate")
            # 可分配率缺省口径：没有配置行 = 该店本月不参与提成分配（0）。
            # 必须与实发提成（HRIncomeCalculationService）和前端页面完全一致。
            is_rate_configured = key in allocatable_by_shop
            allocatable_rate = allocatable_by_shop.get(key, 0.0)
            # ⚠️ 提成公式的唯一实现处是 backend/services/commission_caliber.py。
            allocatable_profit = float(
                calculate_shop_allocatable_profit(
                    profit_basis_amount=profit_basis_amount,
                    allocatable_profit_rate=allocatable_rate,
                )
            )
            ass_ratio_sum = assign_ratio_by_shop.get(key, 0.0)
            ass_count = assign_count_by_shop.get(key, 0)
            # 店铺的**归属提成合计** = 可分配利润 × 该店当月归属提成比合计。
            # 这与员工维度合计恒等（Σ分摊 == 店铺提成），金额口径不变。
            # ⚠️ 提成公式的唯一实现处是 backend/services/commission_caliber.py，
            #    这里只搬运输入（可分配利润 × 合计提成比），不得就地复刻公式。
            estimated_total_commission = float(
                calculate_employee_shop_commission(
                    allocatable_profit=allocatable_profit,
                    commission_ratio=ass_ratio_sum,
                )
            )
            items.append(
                {
                    "platform_code": s["platform_code"],
                    "shop_id": s["shop_id"],
                    "shop_name": s["shop_name"],
                    "monthly_sales": monthly_sales,
                    "monthly_profit": monthly_profit,
                    "orders_profit_amount": orders_profit_amount,
                    "a_class_cost_amount": a_class_cost_amount,
                    "other_a_class_cost_amount": other_a_class_cost_amount,
                    "pre_commission_labor_cost_amount": pre_commission_labor_cost_amount,
                    "basis_version": basis.get("basis_version")
                    or "SETTLEMENT_BASIS_V1",
                    "cost_status": basis.get("cost_status")
                    or "missing_labor_allocation",
                    "profit_basis_amount": profit_basis_amount,
                    # 参考值：有快照时等于快照金额；没有快照时是现场估算，
                    # **只用来解释「为什么提成为 0」，不参与任何金额计算**。
                    "profit_basis_reference_amount": float(
                        basis.get("profit_basis_reference_amount", 0)
                    ),
                    "profit_basis_available": bool(
                        basis.get("profit_basis_available")
                    ),
                    "profit_basis_locked": bool(basis.get("is_locked")),
                    "allocatable_profit_rate": allocatable_rate,
                    "is_allocatable_rate_configured": is_rate_configured,
                    "allocatable_profit_amount": allocatable_profit,
                    "achievement_rate": achievement_rate,
                    "estimated_total_commission": estimated_total_commission,
                    "settlement_commission_amount": settlement_commission_by_shop.get(
                        key, 0.0
                    ),
                    "settlement_commission_note": (
                        "实发口径：可分配利润 × 归属提成比（零系数）。"
                        "店铺赛马排名与绩效分数均不参与提成金额；"
                        "上面的店铺提成合计与之恒等"
                    ),
                    "shop_calculation_status": shop_status_by_key.get(key, {}).get(
                        "calculation_status", ""
                    ),
                    "shop_profit_status": shop_status_by_key.get(key, {}).get(
                        "profit_status", ""
                    ),
                    "shop_ranking_pool": shop_status_by_key.get(key, {}).get(
                        "ranking_pool", ""
                    ),
                    "shop_status_message": shop_status_by_key.get(key, {}).get(
                        "message", ""
                    ),
                    "commission_zero_reason": commission_zero_reason(
                        is_rate_configured=is_rate_configured,
                        allocatable_rate=allocatable_rate,
                        profit_basis_amount=profit_basis_amount,
                        # 有提成就不报「提成为 0」：传实际算出来的金额，
                        # 并用「归属提成比合计」区分「没配比例」和「利润为 0」。
                        estimated_total_commission=estimated_total_commission,
                        has_assignment=ass_count > 0,
                        commission_ratio_sum=ass_ratio_sum,
                        cost_status=basis.get("cost_status")
                        or "missing_labor_allocation",
                        # 快照没生成 = 本月还没结算，必须先说这个，
                        # 否则运营会照着「利润为 0」去查，永远查不出问题。
                        profit_basis_available=bool(
                            basis.get("profit_basis_available")
                        ),
                        profit_basis_locked=(
                            bool(basis.get("is_locked"))
                            if basis.get("profit_basis_available")
                            else None
                        ),
                    ),
                }
            )
        result = {"success": True, "data": items}
        if request and hasattr(request.app.state, "cache_service"):
            await request.app.state.cache_service.set(
                "hr_shop_profit_statistics", result, **cache_params
            )
        return JSONResponse(content=result, headers={"X-Cache": cache_status})
    except Exception as e:
        logger.error(f"获取店铺利润统计失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取店铺利润统计失败: {str(e)}",
            status_code=500,
        )


@router.get("/annual-profit-statistics")
async def get_annual_profit_statistics(
    request: Request,
    year: int = Query(..., ge=2000, le=2100, description="年份，如 2025"),
    db: AsyncSession = Depends(get_async_db),
    current_user: DimUser = Depends(get_current_user),
):
    """获取年度店铺/人员利润统计：按人员展示各月利润收入，按店铺展示各月销售额/利润/达成率。"""
    try:
        cache_params = {"year": str(year)}
        cache_status = "BYPASS"
        if request and hasattr(request.app.state, "cache_service"):
            cache_service = request.app.state.cache_service
            cached = await cache_service.get(
                "hr_annual_profit_statistics", **cache_params
            )
            if cached is not None:
                return JSONResponse(content=cached, headers={"X-Cache": "HIT"})
            cache_status = "MISS"

        # 1. 店铺列表（全年共用）
        shop_query = (
            select(ShopAccount)
            .where(ShopAccount.enabled.is_(True))
            .order_by(ShopAccount.platform, ShopAccount.store_name)
        )
        shop_rows = (await db.execute(shop_query)).scalars().all()
        shop_list = [
            {
                "platform_code": (r.platform or "").lower(),
                "shop_id": getattr(r, "platform_shop_id", None)
                or getattr(r, "shop_account_id", None)
                or getattr(r, "shop_id", None)
                or getattr(r, "account_id", None)
                or str(r.id),
                "shop_name": getattr(r, "store_name", None)
                or getattr(r, "shop_account_id", None)
                or getattr(r, "account_id", None)
                or "",
            }
            for r in shop_rows
        ]

        by_employee: Dict[str, Dict[str, Any]] = (
            {}
        )  # employee_code -> { months: {"01": profit}, year_total_profit }
        by_shop: Dict[str, Dict[str, Any]] = (
            {}
        )  # key -> { platform_code, shop_id, shop_name, months: {"01": {...}}, year_total_sales, year_total_profit }
        for s in shop_list:
            key = f"{s['platform_code']}|{str(s['shop_id']).lower()}"
            by_shop[key] = {
                "platform_code": s["platform_code"],
                "shop_id": s["shop_id"],
                "shop_name": s["shop_name"],
                "months": {},
                "year_total_sales": 0.0,
                "year_total_profit": 0.0,
                "year_total_profit_basis": 0.0,
            }

        # 加载店铺可分配利润率配置（年度统计共用）
        for month_num in range(1, 13):
            month_str = f"{year}-{month_num:02d}"
            try:
                # 只用它的**校验**作用（year 越界时 ValueError）
                date(year, month_num, 1)
            except (ValueError, TypeError):
                continue

            config_rows = (
                (
                    await db.execute(
                        select(ShopCommissionConfig).where(
                            ShopCommissionConfig.year_month == month_str
                        )
                    )
                )
                .scalars()
                .all()
            )
            allocatable_by_shop: Dict[str, float] = {
                _shop_key(c.platform_code, c.shop_id): float(
                    c.allocatable_profit_rate or 0
                )
                for c in config_rows
            }

            try:
                metrics_by_shop: Dict[str, Dict] = await load_shop_monthly_metrics(
                    db, month_str
                )
            except Exception as e:
                logger.warning(f"PostgreSQL 月度 {month_str} 查询失败: {e}")
                metrics_by_shop = {}
            basis_by_shop = await _load_profit_basis_map(db, month_str, shop_list)

            assign_query = (
                select(EmployeeShopAssignment)
                .where(EmployeeShopAssignment.status == "active")
                .where(EmployeeShopAssignment.year_month == month_str)
            )
            assign_result = (await db.execute(assign_query)).all()
            # 兼容 Row/ORM：每行可能是 (entity,) 或 entity
            assign_rows = [
                (r[0] if hasattr(r, "__getitem__") and len(r) == 1 else r)
                for r in assign_result
            ]

            # 按店铺：归属人员 (employee_code, ratio) 列表，用于计算每人利润。
            # 归属**不再有「角色」**，所以这里只按店铺聚合，不再分主管/操作员。
            assign_by_shop: Dict[str, List[tuple]] = {}
            for a in assign_rows:
                _platform = getattr(a, "platform_code", None) or ""
                _shop_id = getattr(a, "shop_id", None) or ""
                _emp_code = (getattr(a, "employee_code", None) or "").strip()
                _cr = float(getattr(a, "commission_ratio", None) or 0)
                key = f"{(_platform or '').lower()}|{_shop_id}"
                assign_by_shop.setdefault(key, []).append((_emp_code, _cr))

            month_key = f"{month_num:02d}"

            for s in shop_list:
                key = _shop_key(s["platform_code"], s["shop_id"])
                m = (
                    metrics_by_shop.get(key)
                    or metrics_by_shop.get(f"{s['platform_code']}|{s['shop_id']}")
                    or {}
                )
                monthly_sales = float(m.get("monthly_sales", 0))
                monthly_profit = float(m.get("monthly_profit", 0))
                profit_basis_amount = float(
                    basis_by_shop.get(key, {}).get("profit_basis_amount", 0)
                )
                achievement_rate = m.get("achievement_rate")
                allocatable_rate = allocatable_by_shop.get(key, 0.0)
                # ⚠️ 可分配利润的唯一实现处是 backend/services/commission_caliber.py。
                allocatable_profit = float(
                    calculate_shop_allocatable_profit(
                        profit_basis_amount=profit_basis_amount,
                        allocatable_profit_rate=allocatable_rate,
                    )
                )
                emp_assignments = assign_by_shop.get(key, [])
                ratio_sum = sum(r for _, r in emp_assignments)
                estimated_total_commission = float(
                    calculate_employee_shop_commission(
                        allocatable_profit=allocatable_profit,
                        commission_ratio=ratio_sum,
                    )
                )

                by_shop[key]["months"][month_key] = {
                    "monthly_sales": monthly_sales,
                    "monthly_profit": monthly_profit,
                    "profit_basis_amount": profit_basis_amount,
                    "achievement_rate": achievement_rate,
                    "estimated_total_commission": estimated_total_commission,
                }
                by_shop[key]["year_total_sales"] += monthly_sales
                by_shop[key]["year_total_profit"] += monthly_profit
                by_shop[key]["year_total_profit_basis"] = (
                    by_shop[key].get("year_total_profit_basis", 0.0)
                    + profit_basis_amount
                )

                for emp_code, ratio in emp_assignments:
                    if not emp_code:
                        continue
                    if emp_code not in by_employee:
                        by_employee[emp_code] = {"months": {}, "year_total_profit": 0.0}
                    profit_this_month = float(
                        calculate_employee_shop_commission(
                            allocatable_profit=allocatable_profit,
                            commission_ratio=ratio,
                        )
                    )
                    by_employee[emp_code]["months"][month_key] = (
                        by_employee[emp_code]["months"].get(month_key, 0.0)
                        + profit_this_month
                    )
                    by_employee[emp_code]["year_total_profit"] = (
                        by_employee[emp_code].get("year_total_profit", 0.0)
                        + profit_this_month
                    )

        # 补全 by_employee 各月键（无数据月份为 0）
        for emp_code, rec in by_employee.items():
            for m in range(1, 13):
                mk = f"{m:02d}"
                if mk not in rec["months"]:
                    rec["months"][mk] = 0.0

        # 员工姓名
        employee_codes = list(by_employee.keys())
        name_map: Dict[str, str] = {}
        if employee_codes:
            emp_name_query = select(Employee.employee_code, Employee.name).where(
                Employee.employee_code.in_(employee_codes)
            )
            emp_name_rows = (await db.execute(emp_name_query)).all()
            # 兼容 Row/tuple：用索引访问，避免 .employee_code 在 Row 上报错
            name_map = {}
            for r in emp_name_rows:
                if hasattr(r, "__getitem__") and len(r) >= 2:
                    name_map[r[0]] = r[1] or r[0]
                elif hasattr(r, "__getitem__") and len(r) == 1:
                    name_map[r[0]] = r[0]
                else:
                    code = getattr(r, "employee_code", "")
                    name_map[code] = getattr(r, "name", None) or code

        by_employee_list = [
            {
                "employee_code": ec,
                "employee_name": name_map.get(ec, ec),
                "months": {k: round(float(v), 2) for k, v in data["months"].items()},
                "year_total_profit": round(data["year_total_profit"], 2),
            }
            for ec, data in sorted(by_employee.items())
        ]
        by_shop_list = [
            {
                "platform_code": row["platform_code"],
                "shop_id": row["shop_id"],
                "shop_name": row["shop_name"],
                "months": row["months"],
                "year_total_sales": round(row["year_total_sales"], 2),
                "year_total_profit": round(row["year_total_profit"], 2),
                "year_total_profit_basis": round(row["year_total_profit_basis"], 2),
            }
            for row in sorted(
                by_shop.values(), key=lambda x: (x["platform_code"], x["shop_id"])
            )
        ]

        result = {
            "success": True,
            "data": {
                "year": year,
                "by_employee": by_employee_list,
                "by_shop": by_shop_list,
            },
        }
        if request and hasattr(request.app.state, "cache_service"):
            await request.app.state.cache_service.set(
                "hr_annual_profit_statistics", result, **cache_params
            )
        return JSONResponse(content=result, headers={"X-Cache": cache_status})
    except Exception as e:
        logger.error(f"获取年度利润统计失败: {e}", exc_info=True)
        return error_response(
            ErrorCode.INTERNAL_SERVER_ERROR,
            f"获取年度利润统计失败: {str(e)}",
            status_code=500,
        )
