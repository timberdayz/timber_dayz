"""
数据采集模块 - 任务管理 API

拆分自 collection.py，包含任务 CRUD、重试、恢复、日志、截图、历史统计端点，
以及后台执行、步骤回调等辅助函数。
"""

import os
import uuid
import asyncio
import inspect
from datetime import datetime, date, timedelta, timezone
from typing import List, Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Path
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import desc, select

from backend.dependencies.auth import require_admin
from backend.models.database import get_async_db
from modules.core.db import (
    CatalogFile,
    CollectionConfig,
    CollectionConfigRun,
    CollectionTask,
    CollectionTaskLog,
    TaskCenterTask,
)
from modules.core.logger import get_logger
from backend.schemas.collection import (
    CollectionConfigRunResponse,
    TaskCreateRequest,
    ResumeTaskRequest,
    TaskResponse,
    CollectionVerificationItem,
    TaskLogResponse,
    TaskHistoryResponse,
    TaskStatsResponse,
    DailyStats,
)
from backend.schemas.common import SuccessResponse
from backend.services.collection_contracts import (
    build_date_range_from_time_selection,
    build_execution_time_selection,
    count_collection_targets,
    derive_granularity_from_time_selection,
    normalize_collection_date_range,
    normalize_domain_subtypes,
    normalize_time_selection,
)
from backend.services.task_center_service import TaskCenterService
from backend.services.verification_protocol import (
    extract_resume_submission,
    verification_input_mode,
)
from backend.services.collection_account_runtime_service import (
    CollectionAccountRuntimeError,
    load_collection_account_runtime,
)
from backend.services.account_proxy_config import resolve_account_proxy

# [*] 2026-11-10: 派发 Celery 任务时把发布动作移出 asyncio 事件循环。
from backend.utils.celery_dispatch import dispatch_task
from backend.services.websocket_manager import connection_manager
from backend.services.collection_task_status import (
    STATUS as TASK_STATUS,
    TERMINAL_STATUSES,
    ACTIVE_STATUSES,
    to_task_center_status,
)

logger = get_logger(__name__)

router = APIRouter(tags=["数据采集-任务"], dependencies=[Depends(require_admin)])

CAPTCHA_REDIS_KEY_PREFIX = "collection:captcha:"

VERIFICATION_WAIT_TIMEOUT = int(os.getenv("VERIFICATION_TIMEOUT", "300"))
VERIFICATION_POLL_INTERVAL = 1.5


def _resolve_collection_redis_client(app: Any = None):
    redis_client = (
        getattr(app, "state", None) and getattr(app.state, "redis", None)
        if app
        else None
    )
    if redis_client is not None:
        return redis_client

    try:
        from backend.services.cache_service import get_cache_service

        return getattr(get_cache_service(), "redis_client", None)
    except Exception:
        return None


def _build_config_run_response_payload(run: Any) -> dict:
    return {
        "id": run.id,
        "run_id": run.run_id,
        "config_id": run.config_id,
        "platform": run.platform,
        "main_account_id": run.main_account_id,
        "trigger_type": run.trigger_type,
        "status": run.status,
        "priority": getattr(run, "priority", 5),
        "scheduled_for": getattr(run, "scheduled_for", None),
        "started_at": getattr(run, "started_at", None),
        "completed_at": getattr(run, "completed_at", None),
        "error_message": getattr(run, "error_message", None),
        # 2026-12-28：没跑的数据域 + 原因（界面直接回显「勾了没跑」）
        "skipped_targets": getattr(run, "skipped_targets", None),
        "created_at": getattr(run, "created_at", None),
        "updated_at": getattr(run, "updated_at", None),
    }


@router.post("/configs/{config_id}/run", response_model=CollectionConfigRunResponse)
async def run_config_tasks(
    config_id: int,
    fastapi_request: Request,
    expected_granularity: Optional[str] = Query(
        None,
        pattern="^(daily|weekly|monthly)$",
    ),
    db: AsyncSession = Depends(get_async_db),
):
    from backend.services.collection_config_run_service import (
        CollectionConfigRunService,
    )

    result = await db.execute(
        select(CollectionConfig).where(
            CollectionConfig.id == config_id,
            CollectionConfig.is_active.is_(True),
        )
    )
    config = result.scalar_one_or_none()
    if config is None:
        raise HTTPException(status_code=404, detail="config not found")
    expected_granularity_value = (
        str(expected_granularity).strip().lower()
        if isinstance(expected_granularity, str) and str(expected_granularity).strip()
        else None
    )
    if (
        expected_granularity_value
        and str(config.granularity or "").strip().lower() != expected_granularity_value
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "requested config granularity does not match current page granularity: "
                f"expected={expected_granularity_value}, actual={config.granularity}"
            ),
        )

    run_service = CollectionConfigRunService(db)
    run, _ = await run_service.enqueue_config_run(config, trigger_type="manual")
    return _build_config_run_response_payload(run)


def _collection_task_details_payload(task: CollectionTask) -> dict:
    return {
        "collection": {
            "raw_status": getattr(task, "status", None),
            "config_id": getattr(task, "config_id", None),
            "trigger_type": getattr(task, "trigger_type", None),
            "data_domains": getattr(task, "data_domains", None),
            "sub_domains": getattr(task, "sub_domains", None),
            "granularity": getattr(task, "granularity", None),
            "date_range": getattr(task, "date_range", None),
            "total_domains": getattr(task, "total_domains", 0),
            "completed_domains": getattr(task, "completed_domains", None),
            "failed_domains": getattr(task, "failed_domains", None),
            "current_domain": getattr(task, "current_domain", None),
            "debug_mode": getattr(task, "debug_mode", False),
            "verification_type": getattr(task, "verification_type", None),
            "verification_screenshot": getattr(task, "verification_screenshot", None),
        }
    }


def _extract_collected_paths(result: Any | None) -> list[str]:
    if result is None:
        return []
    paths = []
    for item in getattr(result, "collected_files", None) or []:
        if isinstance(item, str) and item.strip():
            paths.append(item.strip())
        elif isinstance(item, dict):
            value = item.get("file_path") or item.get("path") or item.get("target_path")
            if value:
                paths.append(str(value).strip())
    return paths


async def _find_post_collection_catalog_files(
    db: AsyncSession,
    task: CollectionTask,
    result: Any | None = None,
) -> list[CatalogFile]:
    collected_paths = _extract_collected_paths(result)
    candidates: list[CatalogFile] = []
    if collected_paths:
        rows = await db.execute(
            select(CatalogFile).where(CatalogFile.file_path.in_(collected_paths))
        )
        candidates.extend(rows.scalars().all())

    if not candidates:
        data_domains = getattr(task, "data_domains", None) or []
        stmt = select(CatalogFile).where(CatalogFile.status == "pending")
        if getattr(task, "account", None):
            stmt = stmt.where(CatalogFile.account == task.account)
        if data_domains:
            stmt = stmt.where(CatalogFile.data_domain.in_(data_domains))
        if getattr(task, "granularity", None):
            stmt = stmt.where(CatalogFile.granularity == task.granularity)
        rows = await db.execute(
            stmt.order_by(CatalogFile.id.asc()).limit(
                max(getattr(task, "files_collected", 0) or 1, 1) * 5
            )
        )
        for file_row in rows.scalars().all():
            metadata = (
                file_row.file_metadata
                if isinstance(file_row.file_metadata, dict)
                else {}
            )
            if (
                metadata.get("collection_task_id") == task.task_id
                or metadata.get("task_id") == task.task_id
            ):
                candidates.append(file_row)

    seen: set[int] = set()
    unique: list[CatalogFile] = []
    for file_row in candidates:
        if file_row.id in seen:
            continue
        seen.add(file_row.id)
        unique.append(file_row)
    return unique


async def _enqueue_post_collection_ingest_tasks(
    db: AsyncSession,
    task_id: str,
    result: Any | None = None,
) -> dict[str, Any]:
    task_row = (
        await db.execute(
            select(CollectionTask).where(CollectionTask.task_id == task_id)
        )
    ).scalar_one_or_none()
    if task_row is None:
        return {"ingest_status": "skipped", "reason": "collection_task_not_found"}

    files = await _find_post_collection_catalog_files(db, task_row, result=result)
    collected_file_ids = [int(file_row.id) for file_row in files]
    if not collected_file_ids:
        status_payload = {
            "status": "not_required",
            "collected_file_ids": [],
            "ingest_task_ids": [],
        }
        await _update_collection_ingest_projection(db, task_row, status_payload)
        return {"ingest_status": "not_required", **status_payload}

    ingest_task_ids: list[str] = []
    try:
        task_module = globals().get("sync_single_file_task")
        if task_module is None:
            from backend.tasks.data_sync_tasks import (
                sync_single_file_task as task_module,
            )

        task_center = TaskCenterService(db)
        for file_row in files:
            existing = (
                (
                    await db.execute(
                        select(TaskCenterTask)
                        .where(
                            TaskCenterTask.task_type == "single_file",
                            TaskCenterTask.source_file_id == file_row.id,
                            TaskCenterTask.status.in_(["pending", "queued", "running"]),
                        )
                        .order_by(TaskCenterTask.id.desc())
                    )
                )
                .scalars()
                .first()
            )
            single_task_id = (
                existing.task_id
                if existing
                else f"single_file_{file_row.id}_{uuid.uuid4().hex[:8]}"
            )
            if existing is None:
                await task_center.create_task(
                    task_id=single_task_id,
                    task_family="data_sync",
                    task_type="single_file",
                    status="queued",
                    trigger_source="post_collection",
                    platform_code=file_row.platform_code,
                    account_id=file_row.account,
                    source_file_id=file_row.id,
                    current_step="queued",
                    total_items=1,
                    details_json={
                        "ingest": {
                            "source": "post_collection",
                            "collection_task_id": task_id,
                        }
                    },
                )
                await task_center.add_link(
                    single_task_id,
                    subject_type="catalog_file",
                    subject_id=str(file_row.id),
                )
            # [*] 2026-11-10: 走 dispatch_task 发布, 不阻塞事件循环
            await dispatch_task(
                task_module,
                kwargs={
                    "file_id": file_row.id,
                    "task_id": single_task_id,
                    "only_with_template": True,
                    "allow_quarantine": True,
                    "use_template_header_row": True,
                },
            )
            ingest_task_ids.append(single_task_id)

        status_payload = {
            "status": "queued",
            "collected_file_ids": collected_file_ids,
            "ingest_task_ids": ingest_task_ids,
        }
        await _update_collection_ingest_projection(db, task_row, status_payload)
        return {"ingest_status": "queued", **status_payload}
    except Exception as exc:
        status_payload = {
            "status": "enqueue_failed",
            "collected_file_ids": collected_file_ids,
            "ingest_task_ids": ingest_task_ids,
            "error": str(exc),
        }
        await _update_collection_ingest_projection(db, task_row, status_payload)
        try:
            await _mirror_collection_task_log(
                db,
                task_id,
                level="warning",
                event_type="post_collection_ingest",
                message="post collection ingest enqueue failed",
                details=status_payload,
            )
        except Exception:
            logger.warning(
                "Failed to mirror post collection ingest warning", exc_info=True
            )
        return {"ingest_status": "enqueue_failed", **status_payload}


async def _update_collection_ingest_projection(
    db: AsyncSession,
    task: CollectionTask,
    status_payload: dict[str, Any],
) -> None:
    task_center = TaskCenterService(db)
    existing = await task_center.get_task(task.task_id)
    if existing is None:
        await _mirror_collection_task(db, task)
    await task_center.update_task(
        task.task_id,
        details_json={
            "ingest": {
                "status": status_payload.get("status"),
                "collected_file_ids": status_payload.get("collected_file_ids", []),
                "ingest_task_ids": status_payload.get("ingest_task_ids", []),
                "error": status_payload.get("error"),
            }
        },
    )


def _collection_status_to_task_center(status: Optional[str]) -> Optional[str]:
    """采集状态 → 任务中心状态。

    [*] 2026-11-11: 映射规则**从真源派生**, 不再在这里手抄。

    原先这里是手抄的 dict ⇒ 与真源
    ``backend.services.collection_task_status`` 漂移过一次
    (DB 约束漏了三个状态, 把采集的真实失败原因盖成了事务回滚噪音)。
    ⇒ 现在引用真源的 :func:`to_task_center_status`。
    """
    return to_task_center_status(status)


async def _mirror_collection_task(
    db: AsyncSession,
    task: CollectionTask,
) -> dict:
    from backend.services.task_center_service import TaskCenterService

    try:
        service = TaskCenterService(db)
        payload = {
            "task_family": "collection",
            "task_type": getattr(task, "trigger_type", None) or "manual",
            "status": _collection_status_to_task_center(getattr(task, "status", None))
            or "pending",
            "trigger_source": getattr(task, "trigger_type", None),
            "platform_code": getattr(task, "platform", None),
            "account_id": getattr(task, "account", None),
            "current_step": getattr(task, "current_step", None),
            "progress_percent": float(getattr(task, "progress", 0) or 0),
            "success_items": len(getattr(task, "completed_domains", None) or []),
            "failed_items": len(getattr(task, "failed_domains", None) or []),
            "details_json": _collection_task_details_payload(task),
            "started_at": getattr(task, "started_at", None),
            "finished_at": getattr(task, "completed_at", None),
            "error_summary": getattr(task, "error_message", None),
        }

        existing = await service.get_task(task.task_id)
        if existing:
            return await service.update_task(task.task_id, **payload)
        return await service.create_task(task_id=task.task_id, **payload)
    except Exception as exc:
        logger.debug(
            "Collection task mirror skipped for %s: %s",
            getattr(task, "task_id", "unknown"),
            exc,
        )
        return {}


async def _mirror_collection_task_log(
    db: AsyncSession,
    task_id: str,
    *,
    level: str,
    event_type: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    from backend.services.task_center_service import TaskCenterService

    try:
        service = TaskCenterService(db)
        task = await service.get_task(task_id)
        if task is None:
            return
        await service.append_log(
            task_id,
            level=level,
            event_type=event_type,
            message=message,
            details_json=details,
        )
    except Exception as exc:
        logger.debug("Collection task log mirror skipped for %s: %s", task_id, exc)


# ============================================================
# 任务 API
# ============================================================


def _build_task_response_payload(task: CollectionTask) -> dict:
    return _build_task_response_payload_with_runtime_metadata(
        task, runtime_metadata=None
    )


def _extract_runtime_metadata_from_logs(logs: List[Any]) -> Optional[dict]:
    for log in logs or []:
        details = getattr(log, "details", None) or {}
        if not isinstance(details, dict):
            continue
        if (
            "actual_execution_mode" not in details
            and "runtime_session_mode" not in details
            and "login_gate_ready" not in details
        ):
            continue
        return {
            "actual_execution_mode": details.get("actual_execution_mode"),
            "runtime_session_mode": details.get("runtime_session_mode"),
            "login_gate_ready": details.get("login_gate_ready"),
            "login_gate_reason": details.get("login_gate_reason"),
            "login_gate_url": details.get("login_gate_url"),
            "session_owner_id": details.get("session_owner_id"),
            "shop_account_id": details.get("shop_account_id"),
            # [Task 8] 会话诊断收敛为 profile 载体语义：路径 / 是否复用 / 来源 / 出口代理。
            "session_profile_path": details.get("session_profile_path"),
            "session_reused": details.get("session_reused"),
            "runtime_strategy_reason": details.get("runtime_strategy_reason"),
            "session_source": details.get("session_source"),
            "session_proxy": details.get("session_proxy"),
            "user_agent": details.get("user_agent"),
            "runtime_locale": details.get("runtime_locale"),
            "runtime_timezone": details.get("runtime_timezone"),
            "runtime_accept_language": details.get("runtime_accept_language"),
            "probe_urls": details.get("probe_urls"),
        }
    return None


def _build_task_response_payload_with_runtime_metadata(
    task: CollectionTask,
    *,
    runtime_metadata: Optional[Dict[str, Any]],
) -> dict:
    normalized_date_range = normalize_collection_date_range(
        getattr(task, "date_range", None)
    )
    time_selection = None
    if "time_selection" in normalized_date_range:
        time_selection = normalized_date_range.pop("time_selection")
    elif isinstance(getattr(task, "date_range", None), dict):
        time_selection = task.date_range.get("time_selection")
    if time_selection is None:
        time_selection = getattr(task, "time_selection", None)

    verification_type = getattr(task, "verification_type", None)
    verification_message = None
    if verification_type:
        verification_message = getattr(task, "current_step", None) or getattr(
            task, "error_message", None
        )

    return {
        "id": task.id,
        "task_id": task.task_id,
        "platform": task.platform,
        "account": task.account,
        "status": task.status,
        "progress": getattr(task, "progress", 0) or 0,
        "current_step": getattr(task, "current_step", None),
        "files_collected": getattr(task, "files_collected", 0) or 0,
        "trigger_type": task.trigger_type,
        "config_id": getattr(task, "config_id", None),
        "data_domains": getattr(task, "data_domains", None),
        "sub_domains": getattr(task, "sub_domains", None),
        "granularity": getattr(task, "granularity", None),
        "date_range": normalized_date_range,
        "time_selection": time_selection,
        "total_domains": getattr(task, "total_domains", 0) or 0,
        "completed_domains": getattr(task, "completed_domains", None),
        "failed_domains": getattr(task, "failed_domains", None),
        "current_domain": getattr(task, "current_domain", None),
        "debug_mode": getattr(task, "debug_mode", False) or False,
        "execution_mode": (
            "headed" if getattr(task, "debug_mode", False) else "headless"
        ),
        "error_message": getattr(task, "error_message", None),
        "duration_seconds": getattr(task, "duration_seconds", None),
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "started_at": getattr(task, "started_at", None),
        "completed_at": getattr(task, "completed_at", None),
        "verification_type": verification_type,
        "verification_screenshot": getattr(task, "verification_screenshot", None),
        "verification_id": task.task_id if verification_type else None,
        "verification_message": verification_message,
        "verification_expires_at": None,
        "verification_attempt_count": 0,
        "verification_input_mode": (
            verification_input_mode(verification_type) if verification_type else None
        ),
        "actual_execution_mode": (
            runtime_metadata.get("actual_execution_mode") if runtime_metadata else None
        ),
        "runtime_session_mode": (
            runtime_metadata.get("runtime_session_mode") if runtime_metadata else None
        ),
        "login_gate_ready": (
            runtime_metadata.get("login_gate_ready") if runtime_metadata else None
        ),
        "login_gate_reason": (
            runtime_metadata.get("login_gate_reason") if runtime_metadata else None
        ),
        "login_gate_url": (
            runtime_metadata.get("login_gate_url") if runtime_metadata else None
        ),
        "runtime_strategy_reason": (
            runtime_metadata.get("runtime_strategy_reason")
            if runtime_metadata
            else None
        ),
        "session_source": (
            runtime_metadata.get("session_source") if runtime_metadata else None
        ),
        # [Task 8] 新字段必须提升到**顶层** —— 前端读的是顶层字段，
        # 只留在 runtime_metadata 嵌套里等于没做。
        "session_profile_path": (
            runtime_metadata.get("session_profile_path") if runtime_metadata else None
        ),
        "session_reused": (
            runtime_metadata.get("session_reused") if runtime_metadata else None
        ),
        "session_proxy": (
            runtime_metadata.get("session_proxy") if runtime_metadata else None
        ),
        "runtime_metadata": runtime_metadata,
    }


async def _load_task_runtime_metadata(
    db: AsyncSession,
    task: CollectionTask,
) -> Optional[dict]:
    result = await db.execute(
        select(CollectionTaskLog)
        .where(CollectionTaskLog.task_id == task.id)
        .order_by(desc(CollectionTaskLog.timestamp), desc(CollectionTaskLog.id))
        .limit(50)
    )
    logs = result.scalars().all()
    return _extract_runtime_metadata_from_logs(logs)


def _build_task_verification_item(task: CollectionTask) -> Optional[dict]:
    if getattr(task, "status", None) not in (
        TASK_STATUS.VERIFICATION_REQUIRED,
        TASK_STATUS.PAUSED,  # legacy
        TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
    ) or not getattr(task, "verification_type", None):
        return None

    return {
        "task_id": task.task_id,
        "account_id": task.account,
        "verification_id": task.task_id,
        "platform": task.platform,
        "status": task.status,
        "verification_type": task.verification_type,
        "verification_message": getattr(task, "current_step", None)
        or getattr(task, "error_message", None),
        "verification_screenshot": getattr(task, "verification_screenshot", None),
        "verification_expires_at": None,
        "verification_attempt_count": 0,
        "verification_input_mode": verification_input_mode(
            getattr(task, "verification_type", None)
        ),
        "created_at": getattr(task, "created_at", None),
    }


@router.post("/tasks", response_model=TaskResponse)
async def create_task(
    request: TaskCreateRequest,
    fastapi_request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """
    创建采集任务(v4.7.0)

    v4.7.0 更新:
    - 支持子域数组(sub_domains)
    - 支持调试模式(debug_mode)
    - 支持任务粒度优化(一账号一任务,循环采集所有域)
    - 支持账号能力过滤(capabilities)
    """
    task_uuid = str(uuid.uuid4())

    from backend.services.task_service import TaskService
    from backend.services.component_runtime_resolver import (
        ComponentRuntimeResolver,
        ComponentRuntimeResolverError,
    )

    active_config_run = (
        await db.execute(
            select(CollectionConfigRun).where(CollectionConfigRun.status == "running")
        )
    ).scalar_one_or_none()
    if active_config_run is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                "collection config queue is busy; wait for the active config run "
                "to finish before starting quick collection"
            ),
        )

    try:
        account_info = await load_collection_account_runtime(
            request.account_id,
            db=db,
        )
    except CollectionAccountRuntimeError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail=exc.user_message,
        ) from exc

    if not account_info:
        raise HTTPException(
            status_code=404,
            detail=f"账号 {request.account_id} 不存在或未启用，请先在账号管理中维护",
        )

    task_service = TaskService(db)
    filtered_domains, unsupported_domains = (
        task_service.filter_domains_by_account_capability(
            account_info, request.data_domains
        )
    )

    if not filtered_domains:
        raise HTTPException(
            status_code=400,
            detail=f"账号 {request.account_id} 不支持任何请求的数据域: {', '.join(unsupported_domains)}",
        )

    if unsupported_domains:
        logger.warning(
            f"Filtered out unsupported domains for {request.account_id}: {unsupported_domains}"
        )

    normalized_sub_domains = normalize_domain_subtypes(
        data_domains=filtered_domains,
        sub_domains=request.sub_domains,
    )
    time_selection = normalize_time_selection(
        time_selection=(
            request.time_selection.model_dump(exclude_none=True)
            if request.time_selection
            else None
        ),
        date_range=request.date_range,
    )
    effective_granularity = derive_granularity_from_time_selection(
        time_selection,
        request.granularity,
    )
    normalized_date_range = build_date_range_from_time_selection(time_selection)
    normalized_date_range["time_selection"] = time_selection
    normalized_date_range["execution_time_selection"] = build_execution_time_selection(
        time_selection,
        normalized_date_range,
        granularity=effective_granularity,
    )

    try:
        resolver = ComponentRuntimeResolver.from_async_session(db)
        runtime_manifests = await resolver.resolve_task_manifests(
            platform=request.platform,
            data_domains=filtered_domains,
            sub_domains=normalized_sub_domains,
        )
    except ComponentRuntimeResolverError as e:
        raise HTTPException(
            status_code=400,
            detail=f"Stable component not ready: {e}",
        ) from e

    total_domains_count = count_collection_targets(
        filtered_domains, normalized_sub_domains
    )

    task = CollectionTask(
        task_id=task_uuid,
        platform=request.platform,
        account=request.account_id,
        status="pending",
        config_id=request.config_id,
        trigger_type="config" if request.config_id is not None else "manual",
        data_domains=filtered_domains,
        sub_domains=normalized_sub_domains or None,
        granularity=effective_granularity,
        date_range=normalized_date_range,
        total_domains=total_domains_count,
        completed_domains=[],
        failed_domains=[],
        current_domain=None,
        debug_mode=request.debug_mode,
    )

    db.add(task)
    await db.commit()
    await db.refresh(task)

    log = CollectionTaskLog(
        task_id=task.id,
        level="info",
        message="任务已创建",
        details={
            "trigger": "manual",
            "account": request.account_id,
            "total_domains": total_domains_count,
            "debug_mode": request.debug_mode,
        },
    )
    db.add(log)
    await db.commit()

    await _mirror_collection_task(db, task)
    await _mirror_collection_task_log(
        db,
        task.task_id,
        level="info",
        event_type="state_change",
        message=log.message,
        details=log.details,
    )

    logger.info(
        f"Created collection task: {task_uuid} ({request.platform}/{request.account_id}) - {total_domains_count} domains, debug_mode={request.debug_mode}"
    )

    app = getattr(fastapi_request, "app", None)
    asyncio.create_task(
        _execute_collection_task_background(
            task_id=task_uuid,
            platform=request.platform,
            account_id=request.account_id,
            data_domains=filtered_domains,
            sub_domains=normalized_sub_domains,
            date_range=normalized_date_range,
            granularity=effective_granularity,
            debug_mode=request.debug_mode,
            execution_mode="headed" if request.debug_mode else "headless",
            parallel_mode=request.parallel_mode,
            max_parallel=request.max_parallel,
            runtime_manifests=runtime_manifests,
            app=app,
        )
    )

    return _build_task_response_payload(task)


@router.get("/tasks", response_model=List[TaskResponse])
async def list_tasks(
    platform: Optional[str] = Query(None, description="按平台筛选"),
    status: Optional[str] = Query(None, description="按状态筛选"),
    config_id: Optional[int] = Query(None, description="按配置筛选"),
    limit: int = Query(50, ge=1, le=100, description="返回数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取任务列表"""
    stmt = select(CollectionTask)

    if platform:
        stmt = stmt.where(CollectionTask.platform == platform)

    if status:
        stmt = stmt.where(CollectionTask.status == status)
    if config_id is not None:
        stmt = stmt.where(CollectionTask.config_id == config_id)

    stmt = stmt.order_by(desc(CollectionTask.created_at)).offset(offset).limit(limit)
    result = await db.execute(stmt)
    tasks = result.scalars().all()
    return [_build_task_response_payload(task) for task in tasks]


@router.get(
    "/tasks/verification-items", response_model=List[CollectionVerificationItem]
)
async def list_verification_items(
    platform: Optional[str] = Query(None, description="按平台筛选"),
    verification_type: Optional[str] = Query(None, description="按验证码类型筛选"),
    account_id: Optional[str] = Query(None, description="按账号筛选"),
    status: Optional[str] = Query(
        TASK_STATUS.VERIFICATION_REQUIRED, description="按状态筛选"
    ),
    db: AsyncSession = Depends(get_async_db),
):
    stmt = select(CollectionTask)

    if platform:
        stmt = stmt.where(CollectionTask.platform == platform)
    if account_id:
        stmt = stmt.where(CollectionTask.account == account_id)
    if status == TASK_STATUS.VERIFICATION_REQUIRED:
        stmt = stmt.where(
            CollectionTask.status.in_(
                [
                    TASK_STATUS.VERIFICATION_REQUIRED,
                    TASK_STATUS.PAUSED,  # legacy
                    TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
                ]
            )
        )
    elif status:
        stmt = stmt.where(CollectionTask.status == status)

    stmt = stmt.order_by(desc(CollectionTask.created_at))
    result = await db.execute(stmt)
    tasks = result.scalars().all()

    items = []
    for task in tasks:
        item = _build_task_verification_item(task)
        if not item:
            continue
        if verification_type and item["verification_type"] != verification_type:
            continue
        items.append(item)
    return items


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: str = Path(..., description="任务ID"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取任务详情"""
    result = await db.execute(
        select(CollectionTask).where(CollectionTask.task_id == task_id)
    )
    task = result.scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    runtime_metadata = await _load_task_runtime_metadata(db, task)
    return _build_task_response_payload_with_runtime_metadata(
        task,
        runtime_metadata=runtime_metadata,
    )


@router.delete("/tasks/{task_id}", response_model=SuccessResponse[None])
async def cancel_or_delete_task(
    task_id: str = Path(..., description="任务ID"),
    db: AsyncSession = Depends(get_async_db),
):
    """
    取消或删除任务：
    - 终态任务(已完成/失败/已取消/部分成功)：物理删除记录
    - 非终态任务(pending/queued/running/paused/verification_required/manual_intervention_required)：仅取消(置为 cancelled)，保留记录
    """
    result = await db.execute(
        select(CollectionTask).where(CollectionTask.task_id == task_id)
    )
    task = result.scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task.status in TERMINAL_STATUSES:
        await _mirror_collection_task(db, task)
        await db.delete(task)
        await db.commit()
        await TaskCenterService(db).delete_task(task.task_id)
        logger.info("Deleted terminal task: %s (status=%s)", task_id, task.status)
        return SuccessResponse(success=True, message="任务已删除", data=None)
    else:
        if task.status not in ACTIVE_STATUSES:
            raise HTTPException(
                status_code=400, detail=f"无法取消{task.status}状态的任务"
            )
        prev_status = task.status
        task.status = TASK_STATUS.CANCELLED
        task.error_message = "用户取消"
        log = CollectionTaskLog(
            task_id=task.id,
            level="info",
            message="任务已取消",
            details={"previous_status": prev_status},
        )
        db.add(log)
        await db.commit()
        await _mirror_collection_task(db, task)
        await _mirror_collection_task_log(
            db,
            task.task_id,
            level="info",
            event_type="state_change",
            message=log.message,
            details=log.details,
        )
        logger.info("Cancelled task: %s", task_id)
        return SuccessResponse(success=True, message="任务已取消", data=None)


@router.post("/tasks/{task_id}/retry", response_model=TaskResponse)
async def retry_task(
    task_id: str = Path(..., description="任务ID"),
    request: Request = None,
    db: AsyncSession = Depends(get_async_db),
):
    """
    重试任务

    创建新任务,重新开始整个流程
    """
    result = await db.execute(
        select(CollectionTask).where(CollectionTask.task_id == task_id)
    )
    original_task = result.scalar_one_or_none()

    if not original_task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if original_task.status not in [TASK_STATUS.FAILED, TASK_STATUS.CANCELLED]:
        raise HTTPException(
            status_code=400, detail=f"无法重试{original_task.status}状态的任务"
        )

    new_task = CollectionTask(
        task_id=str(uuid.uuid4()),
        platform=original_task.platform,
        account=original_task.account,
        status="pending",
        config_id=getattr(original_task, "config_id", None),
        trigger_type="retry",
        data_domains=original_task.data_domains,
        sub_domains=original_task.sub_domains,
        granularity=original_task.granularity,
        date_range=original_task.date_range,
        retry_count=original_task.retry_count + 1,
        parent_task_id=original_task.id,
    )

    db.add(new_task)
    await db.commit()
    await db.refresh(new_task)

    log = CollectionTaskLog(
        task_id=new_task.id,
        level="info",
        message="重试任务已创建",
        details={"original_task_id": task_id},
    )
    db.add(log)
    await db.commit()
    await _mirror_collection_task(db, new_task)
    await _mirror_collection_task_log(
        db,
        new_task.task_id,
        level="info",
        event_type="state_change",
        message=log.message,
        details=log.details,
    )

    try:
        from backend.services.component_runtime_resolver import (
            ComponentRuntimeResolver,
            ComponentRuntimeResolverError,
        )

        resolver = ComponentRuntimeResolver.from_async_session(db)
        runtime_manifests = await resolver.resolve_task_manifests(
            platform=original_task.platform,
            data_domains=original_task.data_domains or [],
            sub_domains=original_task.sub_domains or {},
        )
    except ComponentRuntimeResolverError as e:
        logger.warning(
            "Retry task %s created without runtime manifests: %s",
            getattr(new_task, "task_id", "unknown"),
            e,
        )
        runtime_manifests = {"login": {}, "exports": [], "exports_by_domain": {}}

    app = getattr(request, "app", None) if request else None
    asyncio.create_task(
        _execute_collection_task_background(
            task_id=new_task.task_id,
            platform=original_task.platform,
            account_id=original_task.account,
            data_domains=original_task.data_domains or [],
            sub_domains=original_task.sub_domains,
            date_range=original_task.date_range or {},
            granularity=original_task.granularity or "daily",
            debug_mode=getattr(original_task, "debug_mode", False) or False,
            execution_mode=(
                "headed" if getattr(original_task, "debug_mode", False) else "headless"
            ),
            parallel_mode=False,
            max_parallel=1,
            runtime_manifests=runtime_manifests,
            app=app,
        )
    )

    logger.info(f"Created retry task: {new_task.task_id} (original: {task_id})")
    return _build_task_response_payload(new_task)


@router.post("/tasks/{task_id}/resume", response_model=TaskResponse)
async def resume_task(
    task_id: str = Path(..., description="任务ID"),
    body: Optional[ResumeTaskRequest] = None,
    request: Request = None,
    db: AsyncSession = Depends(get_async_db),
):
    """
    继续任务(验证码恢复)。
    仅当任务处于 verification_required/paused 且为「等待验证」时接受请求体中的 captcha_code 或 otp，
    写入 Redis 供执行器在同一 page 内填入后继续；否则返回 4xx。
    """
    result = await db.execute(
        select(CollectionTask).where(CollectionTask.task_id == task_id)
    )
    task = result.scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task.status not in (
        TASK_STATUS.VERIFICATION_REQUIRED,
        TASK_STATUS.PAUSED,  # legacy
        TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
    ):
        raise HTTPException(
            status_code=400,
            detail="验证已超时或任务已结束，请重新发起采集",
        )

    payload = body or ResumeTaskRequest()
    value, response_payload = extract_resume_submission(
        captcha_code=payload.captcha_code,
        otp=payload.otp,
        manual_completed=payload.manual_completed,
    )
    if not response_payload:
        raise HTTPException(
            status_code=400, detail="请提供 captcha_code、otp 或 manual_completed"
        )

    redis_client = None
    if request and getattr(request, "app", None):
        redis_client = getattr(request.app.state, "redis", None)
    if not redis_client:
        raise HTTPException(
            status_code=503,
            detail="验证码恢复需要 Redis，当前未配置或不可用",
        )

    key = f"{CAPTCHA_REDIS_KEY_PREFIX}{task_id}"
    try:
        await redis_client.set(key, value, ex=600)
    except Exception as e:
        logger.error(f"Resume task {task_id}: Redis set failed: {e}")
        raise HTTPException(status_code=503, detail="写入验证码失败，请稍后重试")

    log = CollectionTaskLog(
        task_id=task.id,
        level="info",
        message="用户已提交验证码，等待执行器继续",
        details={"previous_status": task.status},
    )
    task.status = TASK_STATUS.VERIFICATION_SUBMITTED
    db.add(log)
    await db.commit()
    refresh_result = getattr(db, "refresh", None)
    if refresh_result is not None:
        maybe_refresh = refresh_result(task)
        if inspect.isawaitable(maybe_refresh):
            await maybe_refresh
    await _mirror_collection_task(db, task)
    await _mirror_collection_task_log(
        db,
        task.task_id,
        level="info",
        event_type="verification",
        message=log.message,
        details=log.details,
    )

    logger.info(f"Resumed task: {task_id} (verification submitted)")
    return _build_task_response_payload(task)


@router.get("/tasks/{task_id}/logs", response_model=List[TaskLogResponse])
async def get_task_logs(
    task_id: str = Path(..., description="任务ID"),
    level: Optional[str] = Query(None, description="按日志级别筛选"),
    limit: int = Query(100, ge=1, le=500, description="返回数量"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取任务日志"""
    result = await db.execute(
        select(CollectionTask).where(CollectionTask.task_id == task_id)
    )
    task = result.scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    stmt = select(CollectionTaskLog).where(CollectionTaskLog.task_id == task.id)

    if level:
        stmt = stmt.where(CollectionTaskLog.level == level)

    stmt = stmt.order_by(CollectionTaskLog.timestamp).limit(limit)
    result = await db.execute(stmt)
    logs = result.scalars().all()
    return logs


@router.get("/tasks/{task_id}/screenshot")
async def get_task_screenshot(
    task_id: str = Path(..., description="任务ID"),
    db: AsyncSession = Depends(get_async_db),
):
    """
    获取任务截图(验证码截图)

    返回任务的验证码截图文件(如果存在)
    """
    from pathlib import Path as PathLib

    result = await db.execute(
        select(CollectionTask).where(CollectionTask.task_id == task_id)
    )
    task = result.scalar_one_or_none()

    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    screenshot_path = task.verification_screenshot

    if not screenshot_path:
        raise HTTPException(status_code=404, detail="任务没有截图")

    if not PathLib(screenshot_path).is_absolute():
        project_root = PathLib(__file__).resolve().parents[4]
        screenshot_path = str(project_root / screenshot_path)

    if not os.path.exists(screenshot_path):
        raise HTTPException(
            status_code=404, detail=f"截图文件不存在: {screenshot_path}"
        )

    return FileResponse(
        path=screenshot_path,
        media_type="image/png",
        filename=f"task_{task_id}_screenshot.png",
    )


# ============================================================
# 历史和统计 API
# ============================================================


@router.get("/history", response_model=TaskHistoryResponse)
async def get_history(
    platform: Optional[str] = Query(None, description="按平台筛选"),
    status: Optional[str] = Query(None, description="按状态筛选"),
    start_date: Optional[date] = Query(None, description="开始日期"),
    end_date: Optional[date] = Query(None, description="结束日期"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=100, description="每页数量"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取采集历史记录(分页)"""
    from sqlalchemy import func

    conditions = []

    if platform:
        conditions.append(CollectionTask.platform == platform)

    if status:
        conditions.append(CollectionTask.status == status)

    if start_date:
        conditions.append(
            CollectionTask.created_at
            >= datetime.combine(start_date, datetime.min.time())
        )

    if end_date:
        conditions.append(
            CollectionTask.created_at <= datetime.combine(end_date, datetime.max.time())
        )

    count_stmt = select(func.count(CollectionTask.id))
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    count_result = await db.execute(count_stmt)
    total = count_result.scalar() or 0

    stmt = select(CollectionTask)
    if conditions:
        stmt = stmt.where(*conditions)
    stmt = (
        stmt.order_by(desc(CollectionTask.created_at))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    result = await db.execute(stmt)
    tasks = result.scalars().all()

    return TaskHistoryResponse(
        data=[_build_task_response_payload(task) for task in tasks],
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/history/stats", response_model=TaskStatsResponse)
async def get_history_stats(
    days: int = Query(7, ge=1, le=30, description="统计天数"),
    db: AsyncSession = Depends(get_async_db),
):
    """获取采集统计数据"""
    from sqlalchemy import func

    start_date = datetime.now() - timedelta(days=days)

    status_stmt = (
        select(CollectionTask.status, func.count(CollectionTask.id).label("count"))
        .where(CollectionTask.created_at >= start_date)
        .group_by(CollectionTask.status)
    )
    status_result = await db.execute(status_stmt)
    status_stats = status_result.all()

    # [*] 2026-11-10 清理: 下面这段「按平台分组」的查询算完之后**从未被使用**
    # (TaskStatsResponse 里没有 platform 字段), 属于每次请求多打一次库的残留。
    # 确认过响应结构没有平台维度 => 整段移除, 不改变任何对外行为。

    status_dict = {s[0]: s[1] for s in status_stats}
    total = sum(status_dict.values()) or 1
    completed_count = status_dict.get("completed", 0)
    failed_count = status_dict.get("failed", 0)
    running_count = status_dict.get("running", 0)
    queued_count = status_dict.get("queued", 0)
    success_rate = round(completed_count / total * 100, 2)

    daily_stats = []
    for i in range(days):
        day = (datetime.now() - timedelta(days=i)).date()
        day_stmt = select(CollectionTask).where(
            func.date(CollectionTask.created_at) == day
        )
        day_result = await db.execute(day_stmt)
        day_tasks = day_result.scalars().all()

        day_total = len(day_tasks)
        day_completed = sum(1 for t in day_tasks if t.status == TASK_STATUS.COMPLETED)
        day_failed = sum(1 for t in day_tasks if t.status == TASK_STATUS.FAILED)
        day_rate = round(day_completed / day_total * 100, 2) if day_total > 0 else 0

        daily_stats.append(
            DailyStats(
                date=day,
                total=day_total,
                completed=day_completed,
                failed=day_failed,
                success_rate=day_rate,
            )
        )

    return TaskStatsResponse(
        total_tasks=total,
        completed=completed_count,
        failed=failed_count,
        running=running_count,
        queued=queued_count,
        success_rate=success_rate,
        daily_stats=daily_stats,
    )


# ============================================================
# 步骤可观测：状态回调(独立 session 写库，不阻塞执行器)
# ============================================================


async def _collection_step_status_callback(
    task_id: str,
    progress: int,
    message: str,
    current_domain: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """
    采集步骤状态回调：更新任务进度并可选写入步骤日志。
    使用独立 AsyncSession 每次写后 commit，不与后台任务 session 混用。
    异常仅打日志不 re-raise，避免回调失败中断采集。
    """
    from backend.models.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(CollectionTask).where(CollectionTask.task_id == task_id)
            )
            task = result.scalar_one_or_none()
            if not task:
                return
            diagnostic_only = bool((details or {}).get("diagnostic_only"))
            task.progress = progress
            if not diagnostic_only:
                task.current_step = message
            if current_domain is not None:
                task.current_domain = current_domain
            if details is not None:
                log_level = "error" if details.get("error") else "info"
                log = CollectionTaskLog(
                    task_id=task.id, level=log_level, message=message, details=details
                )
                session.add(log)
            await session.commit()
            await _mirror_collection_task(session, task)
            if details is not None:
                await _mirror_collection_task_log(
                    session,
                    task.task_id,
                    level=log_level,
                    event_type="progress",
                    message=message,
                    details=details,
                )
            if not diagnostic_only:
                await connection_manager.send_progress(
                    task_id,
                    progress,
                    message,
                    status=getattr(task, "status", None) or TASK_STATUS.RUNNING,
                )
    except Exception as e:
        logger.error(f"Step status callback failed for task {task_id}: {e}")


async def _is_collection_task_cancelled(task_id: str) -> bool:
    """检测任务是否已被用户取消(供 executor is_cancelled_callback)."""
    from backend.models.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(CollectionTask).where(CollectionTask.task_id == task_id)
            )
            task = result.scalar_one_or_none()
            return task is not None and task.status == TASK_STATUS.CANCELLED
    except Exception as e:
        logger.error(f"Cancel check failed for task {task_id}: {e}")
        return False


# ============================================================
# 后台任务执行(v4.7.0)
# ============================================================


async def _on_verification_required(
    task_id: str,
    verification_type: str,
    screenshot_path: Optional[str],
    app: Any,
) -> Optional[str]:
    """
    验证码需要时的回调：持久化到任务表并置 paused，然后轮询 Redis 等待用户回传，超时返回 None。
    返回用户提交的 captcha_code/otp 或 None(超时)。
    """
    from backend.models.database import AsyncSessionLocal

    next_status = (
        TASK_STATUS.MANUAL_INTERVENTION_REQUIRED
        if verification_input_mode(verification_type) == "manual_continue"
        else TASK_STATUS.VERIFICATION_REQUIRED
    )
    waiting_message = (
        "等待人工处理"
        if next_status == TASK_STATUS.MANUAL_INTERVENTION_REQUIRED
        else "等待验证码回填"
    )
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(CollectionTask).where(CollectionTask.task_id == task_id)
            )
            task = result.scalar_one_or_none()
            if task:
                task.verification_type = verification_type
                task.verification_screenshot = screenshot_path
                task.status = next_status
                task.current_step = waiting_message
                session.add(
                    CollectionTaskLog(
                        task_id=task.id,
                        level="info",
                        message=waiting_message,
                        details={
                            "verification_type": verification_type,
                            "waiting_status": next_status,
                        },
                    )
                )
                await session.commit()
                await _mirror_collection_task(session, task)
                await connection_manager.send_verification_required(
                    task_id,
                    verification_type,
                    screenshot_path,
                )
    except Exception as e:
        logger.error(f"Verification persist failed for task {task_id}: {e}")
    redis_client = (
        getattr(app, "state", None) and getattr(app.state, "redis", None)
        if app
        else None
    )
    if not redis_client:
        logger.warning(
            f"Task {task_id}: Redis not available, verification wait will timeout immediately"
        )
        await asyncio.sleep(min(5, VERIFICATION_WAIT_TIMEOUT))
        return None
    key = f"{CAPTCHA_REDIS_KEY_PREFIX}{task_id}"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + VERIFICATION_WAIT_TIMEOUT
    while loop.time() < deadline:
        if await _is_collection_task_cancelled(task_id):
            logger.info(
                "Task %s: verification wait stopped because task was cancelled",
                task_id,
            )
            return None
        try:
            val = await redis_client.get(key)
            if val is not None:
                try:
                    await redis_client.delete(key)
                except Exception as redis_cleanup_error:
                    logger.debug(
                        "Task %s: failed to delete verification redis key %s: %s",
                        task_id,
                        key,
                        redis_cleanup_error,
                    )
                try:
                    async with AsyncSessionLocal() as session:
                        result = await session.execute(
                            select(CollectionTask).where(
                                CollectionTask.task_id == task_id
                            )
                        )
                        task = result.scalar_one_or_none()
                        if task and task.status != TASK_STATUS.CANCELLED:
                            task.status = TASK_STATUS.RUNNING
                            await session.commit()
                            await _mirror_collection_task(session, task)
                except Exception as e:
                    logger.warning(
                        f"Task {task_id}: failed to switch status back to running after verification: {e}"
                    )
                return val
        except Exception as e:
            logger.debug(f"Redis get during verification wait: {e}")
        await asyncio.sleep(VERIFICATION_POLL_INTERVAL)
    logger.info(
        f"Task {task_id}: verification wait timed out after {VERIFICATION_WAIT_TIMEOUT}s"
    )
    return None


async def _load_collection_account_payload(account_id: str) -> dict:
    from backend.models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return await load_collection_account_runtime(account_id, db=db)


async def _persist_collection_task_state(
    task_id: str,
    *,
    mutate,
    retry_attempts: int = 1,
) -> CollectionTask | None:
    from backend.models.database import AsyncSessionLocal

    last_error: Exception | None = None
    for attempt in range(retry_attempts + 1):
        try:
            async with AsyncSessionLocal() as db:
                result = await db.execute(
                    select(CollectionTask).where(CollectionTask.task_id == task_id)
                )
                task = result.scalar_one_or_none()
                if task is None:
                    return None
                mutate(task)
                await db.commit()
                await _mirror_collection_task(db, task)
                return task
        except Exception as exc:
            last_error = exc
            if attempt >= retry_attempts:
                raise
            logger.warning(
                "Task %s state writeback attempt %s failed, retrying with fresh session: %s",
                task_id,
                attempt + 1,
                exc,
            )

    if last_error is not None:
        raise last_error
    return None


async def _mark_collection_task_running(task_id: str) -> CollectionTask | None:
    now = datetime.now(timezone.utc)

    def _mutate(task: CollectionTask) -> None:
        if task.status == TASK_STATUS.CANCELLED:
            return
        task.status = TASK_STATUS.RUNNING
        task.started_at = now

    return await _persist_collection_task_state(
        task_id, mutate=_mutate, retry_attempts=0
    )


async def _alert_standalone_collection_failure(task: CollectionTask | None) -> None:
    """采集失败**主动告警**（批次 3.4 / 任务单 P2-5）。

    只处理「**不属于配置轮次**」的失败任务（快速采集走这条）：
    属于配置轮次的任务由轮次收尾时统一聚合告警
    （``collection_queue_runner.CollectionQueueRunner._finalize_run``）——
    否则同一轮 7 个店会被拆成 7 条通知。

    告警失败**绝不影响**采集主流程 ⇒ 这里把异常全部吞掉。
    """
    if task is None:
        return
    if str(getattr(task, "status", "") or "") != TASK_STATUS.FAILED:
        return
    if getattr(task, "config_run_id", None) is not None:
        return

    from backend.models.database import AsyncSessionLocal
    from backend.services.collection_failure_alert_service import (
        alert_collection_task_failure,
    )

    try:
        async with AsyncSessionLocal() as db:
            await alert_collection_task_failure(db, task_id=task.task_id)
    except Exception as exc:  # noqa: BLE001 —— 告警失败不影响采集落库
        logger.error(
            "采集失败告警派发失败（不影响采集）: task_id=%s error=%s",
            getattr(task, "task_id", ""),
            exc,
        )


async def _mark_collection_task_failed(
    task_id: str,
    *,
    error_message: str,
) -> CollectionTask | None:
    now = datetime.now(timezone.utc)

    def _mutate(task: CollectionTask) -> None:
        task.status = TASK_STATUS.FAILED
        task.error_message = error_message
        task.completed_at = now

    task = await _persist_collection_task_state(
        task_id, mutate=_mutate, retry_attempts=1
    )
    await _alert_standalone_collection_failure(task)
    return task


async def _persist_collection_task_result(
    task_id: str,
    result: Any,
) -> CollectionTask | None:
    completed_at = (
        None
        if result.status
        in [TASK_STATUS.PAUSED, TASK_STATUS.MANUAL_INTERVENTION_REQUIRED]
        else datetime.now(timezone.utc)
    )
    duration_seconds = (
        None
        if result.status
        in [TASK_STATUS.PAUSED, TASK_STATUS.MANUAL_INTERVENTION_REQUIRED]
        else result.duration_seconds
    )

    def _mutate(task: CollectionTask) -> None:
        if task.status == TASK_STATUS.CANCELLED:
            return
        task.status = result.status
        if result.status in [TASK_STATUS.COMPLETED, TASK_STATUS.PARTIAL_SUCCESS]:
            task.progress = 100
        elif result.status in [
            TASK_STATUS.PAUSED,
            TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
        ]:
            task.progress = max(getattr(task, "progress", 0) or 0, 1)
        else:
            task.progress = 0
        task.files_collected = result.files_collected
        task.error_message = result.error_message
        task.completed_at = completed_at
        task.duration_seconds = duration_seconds
        task.completed_domains = result.completed_domains
        task.failed_domains = result.failed_domains
        if result.status not in [
            TASK_STATUS.PAUSED,
            TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
        ]:
            task.verification_type = None
            task.verification_screenshot = None

    task = await _persist_collection_task_state(
        task_id, mutate=_mutate, retry_attempts=1
    )
    if result.status in [TASK_STATUS.COMPLETED, TASK_STATUS.PARTIAL_SUCCESS]:
        from backend.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            await _enqueue_post_collection_ingest_tasks(db, task_id, result=result)
    # [批次 3.4] 只有真正的失败终态才主动告警；``partial_success`` 不算失败。
    await _alert_standalone_collection_failure(task)
    return task


async def _execute_collection_task_background_v2(
    task_id: str,
    platform: str,
    account_id: str,
    data_domains: List[str],
    sub_domains: Optional[List[str]],
    date_range: Dict[str, str],
    granularity: str,
    debug_mode: bool,
    parallel_mode: bool,
    max_parallel: int,
    execution_mode: str = "headless",
    runtime_manifests: Optional[Dict[str, Any]] = None,
    app: Any = None,
):
    from modules.apps.collection_center.executor_v2 import CollectionExecutorV2

    async def _verification_callback(
        t_id: str, v_type: str, s_path: Optional[str]
    ) -> Optional[str]:
        return await _on_verification_required(t_id, v_type, s_path, app)

    try:
        task = await _mark_collection_task_running(task_id)
        if not task:
            logger.error(f"Task {task_id} not found in database")
            return
        if task.status == TASK_STATUS.CANCELLED:
            logger.info("Task %s was cancelled before execution started", task_id)
            await connection_manager.send_complete(
                task_id,
                TASK_STATUS.CANCELLED,
                files_collected=getattr(task, "files_collected", 0) or 0,
                error_message=getattr(task, "error_message", None),
            )
            return

        try:
            account = await _load_collection_account_payload(account_id)
        except CollectionAccountRuntimeError as e:
            logger.error(
                "Failed to load account %s [%s]: %s",
                account_id,
                e.code,
                e.log_message,
            )
            failed_task = await _mark_collection_task_failed(
                task_id,
                error_message=e.user_message,
            )
            await connection_manager.send_complete(
                task_id,
                TASK_STATUS.FAILED,
                files_collected=getattr(failed_task, "files_collected", 0) or 0,
                error_message=getattr(failed_task, "error_message", str(e)),
            )
            return
        except Exception as e:
            logger.exception(
                "Unexpected account runtime failure for %s: %s", account_id, e
            )
            failed_task = await _mark_collection_task_failed(
                task_id,
                error_message=f"账号运行时预检失败: {str(e)}",
            )
            await connection_manager.send_complete(
                task_id,
                TASK_STATUS.FAILED,
                files_collected=getattr(failed_task, "files_collected", 0) or 0,
                error_message=getattr(failed_task, "error_message", str(e)),
            )
            return

        executor = CollectionExecutorV2(
            status_callback=_collection_step_status_callback,
            is_cancelled_callback=_is_collection_task_cancelled,
            verification_required_callback=_verification_callback,
        )

        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            from modules.apps.collection_center.browser_config_helper import (
                get_browser_launch_args,
            )

            browser = None
            try:
                # 账号级代理：账号自有的 proxy_server 优先，绝不回退到遗留地区池
                account_proxy = resolve_account_proxy(account)
                if parallel_mode:
                    browser = await p.chromium.launch(
                        **get_browser_launch_args(
                            debug_mode=debug_mode,
                            execution_mode=execution_mode,
                        ),
                        # 浏览器级全局代理：并行扇出的所有 context 都继承同一个出口 IP
                        **({"proxy": account_proxy} if account_proxy else {}),
                    )
                    logger.info(
                        f"Task {task_id}: Using PARALLEL execution mode (max_parallel={max_parallel})"
                    )
                    result = await executor.execute_parallel_domains(
                        task_id=task_id,
                        platform=platform,
                        account_id=account_id,
                        account=account,
                        data_domains=data_domains,
                        date_range=date_range,
                        granularity=granularity,
                        browser=browser,
                        browser_type=p.chromium,
                        max_parallel=max_parallel,
                        debug_mode=debug_mode,
                        runtime_manifests=runtime_manifests,
                        proxy=account_proxy,
                    )
                else:
                    result = await executor.execute(
                        task_id=task_id,
                        platform=platform,
                        account_id=account_id,
                        account=account,
                        data_domains=data_domains,
                        sub_domains=sub_domains,
                        date_range=date_range,
                        granularity=granularity,
                        browser=None,
                        browser_type=p.chromium,
                        debug_mode=debug_mode,
                        runtime_manifests=runtime_manifests,
                        session_runtime_mode="auto",
                        proxy=account_proxy,
                    )
            finally:
                if browser is not None:
                    await browser.close()

        await _persist_collection_task_result(task_id, result)
        await connection_manager.send_complete(
            task_id,
            result.status,
            files_collected=result.files_collected,
            error_message=result.error_message,
        )
        logger.info(
            f"Task {task_id} completed: {result.status}, files={result.files_collected}"
        )

    except Exception as e:
        logger.exception(f"Background task {task_id} failed: {e}")

        try:
            failed_task = await _mark_collection_task_failed(
                task_id,
                error_message=str(e),
            )
            await connection_manager.send_complete(
                task_id,
                TASK_STATUS.FAILED,
                files_collected=getattr(failed_task, "files_collected", 0) or 0,
                error_message=str(e),
            )
        except Exception as db_error:
            logger.error(f"Failed to update task status: {db_error}")


async def _execute_collection_task_background(
    task_id: str,
    platform: str,
    account_id: str,
    data_domains: List[str],
    sub_domains: Optional[List[str]],
    date_range: Dict[str, str],
    granularity: str,
    debug_mode: bool,
    parallel_mode: bool,
    max_parallel: int,
    execution_mode: str = "headless",
    runtime_manifests: Optional[Dict[str, Any]] = None,
    app: Any = None,
):
    """
    后台执行采集任务(v4.7.0 + Phase 9.1)
    """
    return await _execute_collection_task_background_v2(
        task_id=task_id,
        platform=platform,
        account_id=account_id,
        data_domains=data_domains,
        sub_domains=sub_domains,
        date_range=date_range,
        granularity=granularity,
        debug_mode=debug_mode,
        parallel_mode=parallel_mode,
        max_parallel=max_parallel,
        execution_mode=execution_mode,
        runtime_manifests=runtime_manifests,
        app=app,
    )

    from backend.models.database import AsyncSessionLocal
    from modules.apps.collection_center.executor_v2 import CollectionExecutorV2

    async def _verification_callback(
        t_id: str, v_type: str, s_path: Optional[str]
    ) -> Optional[str]:
        return await _on_verification_required(t_id, v_type, s_path, app)

    async with AsyncSessionLocal() as db:
        try:
            result = await db.execute(
                select(CollectionTask).where(CollectionTask.task_id == task_id)
            )
            task = result.scalar_one_or_none()
            if not task:
                logger.error(f"Task {task_id} not found in database")
                return

            task.status = "running"
            task.started_at = datetime.now(timezone.utc)
            await db.commit()
            await _mirror_collection_task(db, task)

            try:
                account = None
                try:
                    from backend.services.shop_account_loader_service import (
                        get_shop_account_loader_service,
                    )

                    shop_account_loader = get_shop_account_loader_service()
                    shop_payload = await shop_account_loader.load_shop_account_async(
                        account_id, db
                    )
                    if shop_payload:
                        account = {
                            **shop_payload["compat_account"],
                            "main_account_id": shop_payload["main_account"][
                                "main_account_id"
                            ],
                            "shop_account_id": shop_payload["shop_context"][
                                "shop_account_id"
                            ],
                        }
                except Exception:
                    account = None

                if not account:
                    from backend.services.account_loader_service import (
                        get_account_loader_service,
                    )

                    account_loader = get_account_loader_service()
                    account = await account_loader.load_account_async(account_id, db)

                if not account:
                    raise ValueError(f"Account {account_id} not found or disabled")

            except Exception as e:
                logger.error(f"Failed to load account {account_id}: {e}")
                task.status = TASK_STATUS.FAILED
                task.error_message = f"账号加载失败: {str(e)}"
                task.completed_at = datetime.now(timezone.utc)
                await db.commit()
                await _mirror_collection_task(db, task)
                await connection_manager.send_complete(
                    task_id,
                    TASK_STATUS.FAILED,
                    files_collected=getattr(task, "files_collected", 0) or 0,
                    error_message=task.error_message,
                )
                return

            executor = CollectionExecutorV2(
                status_callback=_collection_step_status_callback,
                is_cancelled_callback=_is_collection_task_cancelled,
                verification_required_callback=_verification_callback,
            )

            from playwright.async_api import async_playwright

            async with async_playwright() as p:
                from modules.apps.collection_center.browser_config_helper import (
                    get_browser_launch_args,
                )

                browser = None
                try:
                    # 账号级代理：账号自有的 proxy_server 优先，绝不回退到遗留地区池
                    account_proxy = resolve_account_proxy(account)
                    if parallel_mode:
                        browser = await p.chromium.launch(
                            **get_browser_launch_args(
                                debug_mode=debug_mode,
                                execution_mode=execution_mode,
                            ),
                            # 浏览器级全局代理：并行扇出的所有 context 都继承同一个出口 IP
                            **({"proxy": account_proxy} if account_proxy else {}),
                        )
                        logger.info(
                            f"Task {task_id}: Using PARALLEL execution mode (max_parallel={max_parallel})"
                        )
                        result = await executor.execute_parallel_domains(
                            task_id=task_id,
                            platform=platform,
                            account_id=account_id,
                            account=account,
                            data_domains=data_domains,
                            date_range=date_range,
                            granularity=granularity,
                            browser=browser,
                            browser_type=p.chromium,
                            max_parallel=max_parallel,
                            debug_mode=debug_mode,
                            runtime_manifests=runtime_manifests,
                            proxy=account_proxy,
                        )
                    else:
                        result = await executor.execute(
                            task_id=task_id,
                            platform=platform,
                            account_id=account_id,
                            account=account,
                            data_domains=data_domains,
                            sub_domains=sub_domains,
                            date_range=date_range,
                            granularity=granularity,
                            browser=None,
                            browser_type=p.chromium,
                            debug_mode=debug_mode,
                            runtime_manifests=runtime_manifests,
                            session_runtime_mode="auto",
                            proxy=account_proxy,
                        )

                    task.status = result.status
                    if result.status in [
                        TASK_STATUS.COMPLETED,
                        TASK_STATUS.PARTIAL_SUCCESS,
                    ]:
                        task.progress = 100
                    elif result.status in [
                        TASK_STATUS.PAUSED,
                        TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
                    ]:
                        task.progress = max(getattr(task, "progress", 0) or 0, 1)
                    else:
                        task.progress = 0
                    task.files_collected = result.files_collected
                    task.error_message = result.error_message
                    if result.status in [
                        TASK_STATUS.PAUSED,
                        TASK_STATUS.MANUAL_INTERVENTION_REQUIRED,
                    ]:
                        task.completed_at = None
                        task.duration_seconds = None
                    else:
                        task.completed_at = datetime.now(timezone.utc)
                        task.duration_seconds = result.duration_seconds
                    task.completed_domains = result.completed_domains
                    task.failed_domains = result.failed_domains
                    await db.commit()
                    await _mirror_collection_task(db, task)
                    await connection_manager.send_complete(
                        task_id,
                        result.status,
                        files_collected=result.files_collected,
                        error_message=result.error_message,
                    )
                    logger.info(
                        f"Task {task_id} completed: {result.status}, files={result.files_collected}"
                    )
                finally:
                    if browser is not None:
                        await browser.close()

        except Exception as e:
            logger.exception(f"Background task {task_id} failed: {e}")

            try:
                result = await db.execute(
                    select(CollectionTask).where(CollectionTask.task_id == task_id)
                )
                task = result.scalar_one_or_none()
                if task:
                    task.status = TASK_STATUS.FAILED
                    task.error_message = str(e)
                    task.completed_at = datetime.now(timezone.utc)
                    await db.commit()
                    await _mirror_collection_task(db, task)
                    await connection_manager.send_complete(
                        task_id,
                        TASK_STATUS.FAILED,
                        files_collected=getattr(task, "files_collected", 0) or 0,
                        error_message=str(e),
                    )
            except Exception as db_error:
                logger.error(f"Failed to update task status: {db_error}")
