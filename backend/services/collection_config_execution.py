from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.services.collection_contracts import (
    INCREMENTAL_RANGE_END_KEY,
    INCREMENTAL_RANGE_START_KEY,
    build_date_range_from_time_selection,
    build_execution_time_selection,
    count_collection_targets,
    derive_granularity_from_time_selection,
    iter_domain_targets,
    normalize_config_domain_subtypes,
    normalize_domain_subtypes,
    normalize_time_selection,
    resolve_shop_capabilities,
)
from backend.services.component_runtime_resolver import (
    ComponentRuntimeResolver,
    ComponentRuntimeResolverError,
)
from modules.core.db import (
    CollectionConfig,
    CollectionConfigRun,
    CollectionTask,
    ShopAccount,
    ShopAccountCapability,
)
from modules.core.logger import get_logger
from backend.services.collection_task_status import ACTIVE_STATUSES
from backend.services.inventory.inventory_collection_window_service import (
    resolve_incremental_range,
)


logger = get_logger(__name__)

ACTIVE_COLLECTION_TASK_STATUSES = list(ACTIVE_STATUSES)

#: 2026-12-28：域被跳过时的**业务口径**原因（界面直接回显给人看）。
SKIP_REASON_CAPABILITY = "店铺未开启该数据域能力"
SKIP_REASON_NO_COMPONENT = "该平台没有可用的采集组件"
SKIP_REASON_PREFLIGHT_BLOCKED = "运行组件预检未通过"


async def _resolve_runnable_scope_runtime(
    db: AsyncSession,
    *,
    platform: str,
    data_domains: List[str],
    sub_domains: Optional[Dict[str, List[str]]],
) -> tuple[
    List[str], Optional[Dict[str, List[str]]], Dict[str, Any], List[Dict[str, str]]
]:
    resolver = ComponentRuntimeResolver.from_async_session(db)
    login_manifest = await resolver.resolve_login_component(platform)

    normalized_sub_domains = normalize_domain_subtypes(
        data_domains=data_domains,
        sub_domains=sub_domains,
    )
    runnable_domains: List[str] = []
    runnable_sub_domains: Dict[str, List[str]] = {}
    exports = []
    exports_by_domain: Dict[str, Any] = {}
    skipped_targets: List[Dict[str, str]] = []

    for data_domain, sub_domain, domain_key in iter_domain_targets(
        data_domains, normalized_sub_domains
    ):
        try:
            export_manifest = await resolver.resolve_export_component(
                platform=platform,
                data_domain=data_domain,
                sub_domain=sub_domain,
            )
        except ComponentRuntimeResolverError as exc:
            skipped_targets.append({"domain": domain_key, "error": str(exc)})
            continue

        if data_domain not in runnable_domains:
            runnable_domains.append(data_domain)
        if sub_domain:
            runnable_sub_domains.setdefault(data_domain, []).append(sub_domain)
        exports.append(export_manifest)
        exports_by_domain[domain_key] = export_manifest

    return (
        runnable_domains,
        runnable_sub_domains or None,
        {
            "login": login_manifest,
            "exports": exports,
            "exports_by_domain": exports_by_domain,
        },
        skipped_targets,
    )


async def _resolve_inventory_incremental_range(
    db: AsyncSession,
    *,
    platform: str,
    data_domains: List[str],
    time_selection: Dict[str, Any],
    config_id: int,
    now: Optional[datetime],
) -> Optional[Dict[str, Any]]:
    """库存域这一次的采集窗口（只对含 inventory 的妙手任务生效）。

    运营显式指定的区间优先；否则用状态层水位线算增量窗口；
    没有水位线（首次采集）→ 返回 None = 不设筛选，导全量建基线。
    """
    if "inventory" not in (data_domains or []):
        return None
    if str(platform or "").lower() != "miaoshou":
        return None

    custom_range = None
    if str((time_selection or {}).get("mode") or "").strip().lower() == "custom":
        start_date = str((time_selection or {}).get("start_date") or "").strip()
        end_date = str((time_selection or {}).get("end_date") or "").strip()
        if start_date and end_date:
            custom_range = {
                "start": (
                    f"{start_date} "
                    f"{str((time_selection or {}).get('start_time') or '00:00:00')}"
                ),
                "end": (
                    f"{end_date} "
                    f"{str((time_selection or {}).get('end_time') or '23:59:59')}"
                ),
            }

    resolved = await resolve_incremental_range(
        db,
        platform_code=str(platform or ""),
        custom_range=custom_range,
        config_id=config_id,
        now=now,
    )
    if resolved:
        logger.info(
            "Config %s inventory incremental window: %s -> %s (%s)",
            config_id,
            resolved.get("start"),
            resolved.get("end"),
            resolved.get("reason"),
        )
    return resolved


async def create_tasks_for_config(
    db: AsyncSession,
    *,
    config_id: int,
    config_run_id: int | None = None,
    trigger_type: str,
    app: Any = None,
    start_background: bool = False,
    resolve_runtime: bool = True,
    time_window_now: datetime | None = None,
) -> List[CollectionTask]:
    result = await db.execute(
        select(CollectionConfig)
        .options(selectinload(CollectionConfig.shop_scopes))
        .where(CollectionConfig.id == config_id, CollectionConfig.is_active == True)
    )
    config = result.scalar_one_or_none()
    if config is None:
        return []

    scope_rows = [
        scope
        for scope in list(config.shop_scopes or [])
        if getattr(scope, "enabled", True)
    ]
    if not scope_rows:
        return []

    shop_ids = [scope.shop_account_id for scope in scope_rows]
    shop_result = await db.execute(
        select(ShopAccount).where(
            ShopAccount.shop_account_id.in_(shop_ids),
            ShopAccount.enabled == True,
        )
    )
    shops = {shop.shop_account_id: shop for shop in shop_result.scalars().all()}

    capability_rows = (
        (
            await db.execute(
                select(ShopAccountCapability).where(
                    ShopAccountCapability.shop_account_id.in_(
                        [shop.id for shop in shops.values()]
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    capability_map: Dict[int, Dict[str, bool]] = {}
    for row in capability_rows:
        capability_map.setdefault(row.shop_account_id, {})[row.data_domain] = bool(
            row.enabled
        )

    time_selection = normalize_time_selection(
        date_range_type=config.date_range_type,
        custom_date_start=config.custom_date_start,
        custom_date_end=config.custom_date_end,
    )
    normalized_date_range = build_date_range_from_time_selection(
        time_selection,
        now=time_window_now,
    )
    normalized_date_range["time_selection"] = time_selection
    effective_granularity = derive_granularity_from_time_selection(
        time_selection, config.granularity
    )
    normalized_date_range["execution_time_selection"] = build_execution_time_selection(
        time_selection,
        normalized_date_range,
        granularity=effective_granularity,
    )

    # 库存域接水位线增量窗口（方案 C：全自动，运营零操作）。
    # 走**专用键**而不是改任务共享的日期区间 → 订单/采购域完全不受影响。
    incremental_range = await _resolve_inventory_incremental_range(
        db,
        platform=config.platform,
        data_domains=list(config.data_domains or []),
        time_selection=time_selection,
        config_id=config_id,
        now=time_window_now,
    )
    if incremental_range:
        # 两个平铺的**字符串**键：任务的 date_range 契约是 Dict[str, str]，
        # 塞嵌套 dict 会让任务列表接口 500。
        normalized_date_range[INCREMENTAL_RANGE_START_KEY] = str(incremental_range["start"])
        normalized_date_range[INCREMENTAL_RANGE_END_KEY] = str(incremental_range["end"])

    created_tasks: List[CollectionTask] = []
    #: 2026-12-28：本次运行里**没跑**的数据域 + 原因（最后落到运行记录）
    all_skipped: List[Dict[str, str]] = []
    for scope in scope_rows:
        shop = shops.get(scope.shop_account_id)
        if shop is None:
            logger.warning(
                "Config %s scope shop %s not found or disabled",
                config_id,
                scope.shop_account_id,
            )
            continue

        existing_task = (
            await db.execute(
                select(CollectionTask).where(
                    CollectionTask.account == scope.shop_account_id,
                    CollectionTask.platform == config.platform,
                    CollectionTask.status.in_(ACTIVE_COLLECTION_TASK_STATUSES),
                )
            )
        ).scalars().first()
        if existing_task is not None:
            logger.warning(
                "Skip config %s scope %s due to active task %s",
                config_id,
                scope.shop_account_id,
                existing_task.task_id,
            )
            continue

        capabilities = resolve_shop_capabilities(
            capability_map.get(shop.id),
            shop_type=shop.shop_type,
        )
        scope_domains = list(scope.data_domains or [])
        filtered_domains = [
            domain for domain in scope_domains if capabilities.get(domain, False)
        ]
        # 2026-12-28：**能力闸**被剔掉的域要**记下来**（过去只有一行
        # logger.info ⇒ 界面上「勾了没跑」完全不可见）。
        for domain in scope_domains:
            if not capabilities.get(domain, False):
                all_skipped.append(
                    {
                        "domain": domain,
                        "reason": SKIP_REASON_CAPABILITY,
                        "shop_account_id": scope.shop_account_id,
                    }
                )
        if not filtered_domains:
            logger.info(
                "Skip config %s scope %s because no supported domains remain",
                config_id,
                scope.shop_account_id,
            )
            continue

        normalized_sub_domains = (
            normalize_config_domain_subtypes(
                data_domains=filtered_domains,
                sub_domains=scope.sub_domains,
            )
            or None
        )

        runtime_manifests: Optional[Dict[str, Any]] = None
        if resolve_runtime:
            try:
                (
                    filtered_domains,
                    normalized_sub_domains,
                    runtime_manifests,
                    skipped_targets,
                ) = await _resolve_runnable_scope_runtime(
                    db,
                    platform=config.platform,
                    data_domains=filtered_domains,
                    sub_domains=normalized_sub_domains,
                )
            except ComponentRuntimeResolverError as exc:
                logger.error(
                    "Config %s scope %s blocked by runtime preflight: %s",
                    config_id,
                    scope.shop_account_id,
                    exc,
                )
                # 预检失败 ⇒ 这个店铺的域一个都没跑 ⇒ 记下来（界面要看得见）
                for domain in scope_domains:
                    all_skipped.append(
                        {
                            "domain": domain,
                            "reason": f"{SKIP_REASON_PREFLIGHT_BLOCKED}：{exc}",
                            "shop_account_id": scope.shop_account_id,
                        }
                    )
                continue
            if skipped_targets:
                logger.warning(
                    "Config %s scope %s pruned unsupported runtime targets: %s",
                    config_id,
                    scope.shop_account_id,
                    skipped_targets,
                )
                # 2026-12-28：**组件闸**剪掉的域也要记下来（界面要看得见
                # 「这个域没跑、因为这个平台没有对应的采集组件」）。
                for item in skipped_targets:
                    all_skipped.append(
                        {
                            "domain": str(item.get("domain") or "").strip(),
                            "reason": (
                                f"{SKIP_REASON_NO_COMPONENT}："
                                f"{str(item.get('error') or '').strip()}"
                            ),
                            "shop_account_id": scope.shop_account_id,
                        }
                    )
            if not filtered_domains:
                logger.warning(
                    "Config %s scope %s has no runtime-eligible domains after preflight",
                    config_id,
                    scope.shop_account_id,
                )
                continue

        task = CollectionTask(
            task_id=str(uuid.uuid4()),
            config_id=config_id,
            config_run_id=config_run_id,
            platform=config.platform,
            account=scope.shop_account_id,
            status="pending",
            progress=0,
            trigger_type=trigger_type,
            data_domains=filtered_domains,
            sub_domains=normalized_sub_domains,
            granularity=effective_granularity,
            date_range=normalized_date_range,
            total_domains=count_collection_targets(
                filtered_domains, normalized_sub_domains
            ),
            completed_domains=[],
            failed_domains=[],
            current_domain=None,
            debug_mode=str(config.execution_mode or "headless").lower() == "headed",
            created_at=datetime.now(timezone.utc),
        )
        task.runtime_manifests = runtime_manifests
        db.add(task)
        created_tasks.append(task)

    await _persist_skipped_targets(db, config_run_id=config_run_id, skipped=all_skipped)

    await db.commit()
    for task in created_tasks:
        await db.refresh(task)
    return created_tasks


async def _persist_skipped_targets(
    db: AsyncSession,
    *,
    config_run_id: Optional[int],
    skipped: List[Dict[str, str]],
) -> None:
    """把「没跑的数据域 + 原因」写进运行记录（2026-12-28）。

    ⚠ 过去这些信息只有一行日志 ⇒ 界面上「勾了库存但没跑」完全不可见。
    ⇒ 落到 ``core.collection_config_runs.skipped_targets``，随接口回显。

    同一个域可能被多个店铺各剔一次 ⇒ 按 (域, 原因) 去重，保留店铺清单。
    """
    if not config_run_id or not skipped:
        return

    merged: Dict[str, Dict[str, str]] = {}
    for item in skipped:
        domain = str(item.get("domain") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not domain:
            continue
        key = f"{domain}|{reason}"
        entry = merged.setdefault(
            key,
            {"domain": domain, "reason": reason, "shop_account_ids": ""},
        )
        shop_id = str(item.get("shop_account_id") or "").strip()
        if shop_id:
            current = [x for x in entry["shop_account_ids"].split(",") if x]
            if shop_id not in current:
                current.append(shop_id)
            entry["shop_account_ids"] = ",".join(current)

    if not merged:
        return

    run = await db.get(CollectionConfigRun, config_run_id)
    if run is None:
        return
    run.skipped_targets = list(merged.values())
    logger.info(
        "Config run %s skipped %d data domain target(s): %s",
        config_run_id,
        len(run.skipped_targets),
        run.skipped_targets,
    )
