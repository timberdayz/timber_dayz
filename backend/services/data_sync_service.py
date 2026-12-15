#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据同步服务(Data Sync Service)

v4.12.0新增:
- 统一的数据同步入口
- 移除HTTP调用,改为直接函数调用DataIngestionService
- 支持单文件和批量同步

v4.18.2更新:
- 支持异步数据库操作(AsyncSession)
- 所有数据库操作改为 await 调用

v4.19.0更新:
- 移除同步/异步双模式支持,统一为异步架构

职责:
- 编排流程(查找模板 -> 预览文件 -> 应用模板 -> 调用DataIngestionService)
- 不重复实现(复用现有服务)
- 并发控制(状态机)
- 进度跟踪
"""

from typing import Optional, List, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, func
from datetime import datetime, timedelta, timezone
import uuid
import asyncio
import copy
import time

from pathlib import Path
import os
from modules.core.db import CatalogFile, FieldMappingTemplate
from modules.core.logger import get_logger
from backend.services.template_matcher import get_template_matcher
from backend.services.template_family_service import get_template_resolver
from backend.services.template_variant_takeover_service import (
    resolve_baseline_for_file,
)
from backend.services.template_contract_service import (
    read_template_contract,
    resolve_valid_contract_template,
)
from backend.services.excel_parser import ExcelParser
from backend.services.data_ingestion_service import DataIngestionService
from backend.services.c_class_data_validator import get_c_class_data_validator
from backend.services.executor_manager import (
    get_executor_manager,
)  # v4.19.0新增:使用统一执行器管理器
from backend.services.data_sync_template_status_service import (
    DataSyncTemplateStatusService,
)
from backend.services.data_sync_cache_key import build_template_status_cache_key
from backend.services.data_sync_status_semantics import governance_status_for
from backend.services.data_sync_status_semantics import (
    SEMANTIC_CONTRACT_STATUS_NON_BREAKING_DRIFT,
    SEMANTIC_CONTRACT_STATUS_READY,
    TEMPLATE_BASELINE_CROSS_FAMILY_VARIANT,
    TEMPLATE_BASELINE_CURRENT,
)
from backend.services.spreadsheet_header_reader import get_spreadsheet_header_reader
from backend.services.data_sync_file_state_service import (
    apply_identity_blocked_state,
    apply_template_blocked_state,
    resolve_template_blocked_catalog_status,
)
from modules.services.file_semantics import validate_file_semantics

logger = get_logger(__name__)


# ── 批量同步结果口径(单点定义) ────────────────────────────────────────
#
# 批量同步有两条执行路径: Celery 任务(backend/tasks/data_sync_tasks.py)与
# Celery 不可用时的降级路径(backend/domains/data_platform/routers/data_sync.py)。
# 两条路径必须给出**同一套**文件级与行级口径 —— 否则同一个文件在不同执行器下
# 会被统计成不同结果, 任务列表上的数字也就不可信。
#
# 文件级口径:
#   success —— 文件处理成功, 数据已入库(含 UPSERT 更新)
#   skipped —— 文件被跳过(已入库/空文件/全部重复/并发占用/待人工建模板)
#   failed  —— 文件处理失败(表头漂移/入库失败/未预期异常)
#
# 行级口径(全部来自真实数据, 不做推算):
#   total_rows       —— 源文件解析出的数据行数合计
#   valid_rows       —— 真正写入/更新事实表的行数
#   quarantined_rows —— 被隔离的行数(DSS 架构下恒为 0)
#   error_rows       —— 读进来但没进库的行数(去重挡下 + 未入库)
#   processed_rows   —— 已完成判定的行数(= total_rows)

SYNC_RESULT_SUCCESS = "success"
SYNC_RESULT_SKIPPED = "skipped"
SYNC_RESULT_FAILED = "failed"


def classify_sync_result(result: Dict[str, Any]) -> tuple[str, int, int, int]:
    """把单文件同步结果归类, 并取出行数。

    Args:
        result: ``DataSyncService.sync_single_file`` 的返回字典

    Returns:
        ``(category, source_rows, imported, quarantined)``
        category 取值: ``success`` / ``skipped`` / ``failed``
    """
    source_rows = int(result.get("source_rows", 0) or 0)
    imported = int(result.get("imported", 0) or 0)
    quarantined = int(result.get("quarantined", 0) or 0)

    if result.get("success"):
        skip_reason = result.get("skip_reason") or ""
        import_stats = result.get("import_stats") or {}
        updated_count = int(import_stats.get("updated", 0) or 0)

        if skip_reason == "file_already_ingested":
            # 已入库文件: 跳过(不是失败)
            category = SYNC_RESULT_SKIPPED
        elif result.get("skipped", False) and updated_count == 0:
            # 空文件 / 全部数据重复: 跳过
            category = SYNC_RESULT_SKIPPED
        elif imported == 0 and source_rows > 0:
            # 兜底: 读到了行却一行都没进库 —— 无论上游分支有没有标 skipped,
            # 这种结果都**不是成功**(算成成功会虚增成功数, 让任务列表失真)
            category = SYNC_RESULT_SKIPPED
        else:
            category = SYNC_RESULT_SUCCESS
    elif result.get("status", "") == "skipped":
        # 无模板 / 语义异常 / 并发占用: 需要人工处理, 不算失败
        category = SYNC_RESULT_SKIPPED
    else:
        category = SYNC_RESULT_FAILED

    return category, source_rows, imported, quarantined


def derive_row_counters(
    total_rows: int, valid_rows: int, quarantined_rows: int
) -> tuple[int, int]:
    """由行数总量派生 error_rows 与 processed_rows。

    error_rows: 读进来但没进库的行数(去重挡下 + 未入库)
    processed_rows: 已完成判定的行数
    """
    error_rows = max(0, total_rows - valid_rows - quarantined_rows)
    processed_rows = valid_rows + quarantined_rows + error_rows
    return error_rows, processed_rows


# ── 就绪判定缓存 ─────────────────────────────────────────────────────
#
# 「这个文件能不能自动同步」要**全量解析 xls + 逐列比对表头**才算得出来，
# 一个 3 MB 的 xls 单独就要好几秒。数据治理概览接口要对每个待同步文件各算一次
# → 不缓存的话，概览接口会慢到前端超时（实测 GET /data-sync/files 最慢 15.6 秒），
# 而**客户端超时会让请求被取消**，进而触发会话收尾竞态（见 backend/models/database.py）。
#
# 键里带文件标识 + 状态 + 修改时间 + 表头行口径 → 文件或状态变了自然失效。
# TTL 很短（180 秒），模板改动最多延迟一个 TTL。
READINESS_CACHE_TTL_SECONDS = 180
_readiness_cache: Dict[tuple, tuple] = {}


def _readiness_cache_key(
    catalog_file: CatalogFile, use_template_header_row: bool
) -> tuple:
    """就绪判定缓存键。

    [*] 统一走 :func:`build_template_status_cache_key`, 与治理接口的行级缓存
    共用同一把尺子 —— 否则两处会给出互相矛盾的结论。
    """
    return build_template_status_cache_key(
        catalog_file,
        None,
        use_template_header_row=use_template_header_row,
    )


def _get_cached_readiness(cache_key: tuple) -> Optional[Dict[str, Any]]:
    cached = _readiness_cache.get(cache_key)
    if cached is None:
        return None
    expires_at, payload = cached
    if expires_at <= time.monotonic():
        _readiness_cache.pop(cache_key, None)
        return None
    return copy.deepcopy(payload)


def _set_cached_readiness(cache_key: tuple, payload: Dict[str, Any]) -> None:
    _readiness_cache[cache_key] = (
        time.monotonic() + READINESS_CACHE_TTL_SECONDS,
        copy.deepcopy(payload),
    )


class DataSyncService:
    """
    数据同步服务(仅支持异步)

    v4.18.2更新:支持 AsyncSession,所有数据库操作改为异步
    v4.19.0更新:移除同步/异步双模式支持,统一为异步架构

    职责:
    - 编排流程(查找模板 -> 预览文件 -> 应用模板 -> 调用DataIngestionService)
    - 不重复实现(复用现有服务)
    - 并发控制(状态机)
    - 进度跟踪
    """

    def __init__(self, db: AsyncSession):
        """
        数据同步服务(仅支持异步)

        v4.19.0更新:移除同步/异步双模式支持,统一为异步架构

        Args:
            db: 异步数据库会话(AsyncSession)
        """
        self.db = db
        self.template_matcher = get_template_matcher(db)
        self.template_resolver = get_template_resolver(db)
        self.ingestion_service = DataIngestionService(db)
        self.template_status_service = DataSyncTemplateStatusService(db)
        # [*] 统一读表头入口(判定链路与入库链路共用同一套解析规则)
        self._header_reader = get_spreadsheet_header_reader(
            log_prefix="DataSync",
            executor_manager_factory=lambda: get_executor_manager(),
        )
        # 模板契约解析状态(按 catalog_file.id 索引)。契约读取异常时会被写入，
        # 让「回退到当前已发布模板」这件事对调用方可见，而不是只留一条日志。
        # 按文件维度存，避免同一 service 实例并发处理多个文件时互相串扰。
        self.contract_resolution_status: Dict[Any, Dict[str, Any]] = {}

    def _resolve_runtime_spreadsheet_path(self, file_path: str) -> str:
        """解析运行时可读的表格路径。

        [*] 统一走 :mod:`backend.services.spreadsheet_header_reader` ——
        与入库链路、治理路由共用同一套「安全路径解析 + 格式归一」规则。
        """
        resolved_path = self._safe_resolve_path(file_path)
        return self._header_reader.normalize_runtime_path(resolved_path)

    def _safe_resolve_path(self, file_path: str) -> str:
        """安全解析文件路径(兼容绝对路径和相对路径)。

        [*] 实现已收敛到 :mod:`backend.services.spreadsheet_header_reader`,
        这里保留方法名作为**可打桩的接缝**(测试与调用方都依赖它)。
        """
        return self._header_reader.resolve_safe_path(file_path)

    async def _source_file_exists(self, catalog_file: CatalogFile) -> bool:
        """源文件(表格本体)是否还在磁盘上。

        [*] 判定「没有可用模板」时必须先看源文件在不在 ——
        源文件已经不在磁盘上的文件, 报「无模板」是误报,
        正确结论是 ``source_missing``(人工补文件), 而不是「等模板」。
        """
        raw_path = getattr(catalog_file, "file_path", None)
        if not raw_path:
            return False
        try:
            file_path = self._resolve_runtime_spreadsheet_path(raw_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[DataSync] 解析源文件路径失败, 判定为缺失: %s (%s)",
                raw_path,
                exc,
            )
            return False
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(None, lambda: Path(file_path).exists())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[DataSync] 检查源文件是否存在失败: %s (%s)", file_path, exc)
            return False

    async def mark_file_template_blocked(
        self,
        catalog_file: CatalogFile,
        *,
        reason: str,
        status_info: Optional[Dict[str, Any]] = None,
        source_exists: Optional[bool] = None,
    ) -> str:
        """把「没有可用模板」的文件落到**终态**, 返回落到的 ``catalog_files.status``。

        为什么必须落终态
        ----------------
        「无模板」是确定性结论, 重试不会改变它。如果只写 ``auto_ingest`` 元数据
        而不动 ``catalog_files.status``, 文件会一直停在 ``processing``:
        看门狗判成「任务超时」回退成 pending, 兜底任务再捞回来,
        于是形成无限重试闭环(实测 8 个文件 2 天内 72 次无效同步)。

        终态归属见
        :func:`backend.services.data_sync_file_state_service.resolve_template_blocked_catalog_status`:
        源文件还在 -> ``template_update_required``(人工建模板, 自带轮转重检通道);
        源文件也没了 -> ``source_missing``(人工补文件)。
        """
        if source_exists is None:
            source_exists = await self._source_file_exists(catalog_file)
        target_status = resolve_template_blocked_catalog_status(
            source_exists=bool(source_exists)
        )
        return apply_template_blocked_state(
            catalog_file,
            target_status=target_status,
            reason=reason,
            status_info=status_info,
        )

    @staticmethod
    def _touch_auto_meta(
        catalog_file: CatalogFile,
    ) -> tuple[Dict[str, Any], Dict[str, Any]]:
        """获取或创建auto_ingest元数据"""
        meta = (
            catalog_file.file_metadata
            if isinstance(catalog_file.file_metadata, dict)
            else {}
        )
        auto_meta = meta.get("auto_ingest")
        if not isinstance(auto_meta, dict):
            auto_meta = {}
        return meta, auto_meta

    def _save_auto_meta(
        self, catalog_file: CatalogFile, meta: Dict[str, Any], auto_meta: Dict[str, Any]
    ) -> None:
        """保存auto_ingest元数据"""
        meta["auto_ingest"] = auto_meta
        catalog_file.file_metadata = meta

    def _record_attempt(self, catalog_file: CatalogFile) -> None:
        """记录尝试次数"""
        meta, auto_meta = self._touch_auto_meta(catalog_file)
        auto_meta["attempts"] = auto_meta.get("attempts", 0) + 1
        auto_meta["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
        self._save_auto_meta(catalog_file, meta, auto_meta)

    def _record_status(
        self, catalog_file: CatalogFile, status: str, message: Optional[str] = None
    ) -> None:
        """记录状态"""
        meta, auto_meta = self._touch_auto_meta(catalog_file)
        auto_meta["last_status"] = status
        timestamp = datetime.now(timezone.utc).isoformat()
        if status in ("success", "quarantined"):
            auto_meta["last_success_at"] = timestamp
            if message:
                auto_meta["last_success_message"] = message
        else:
            auto_meta["last_failure_at"] = timestamp
            if message:
                auto_meta["last_reason"] = message
        self._save_auto_meta(catalog_file, meta, auto_meta)

    @staticmethod
    def _mark_file_failed(catalog_file: CatalogFile, message: Optional[str]) -> None:
        catalog_file.status = "failed"
        catalog_file.error_message = message or "未知错误"

    # [*] 2026-12-15新增: processing 占用记录与僵尸回收。
    #
    #     背景: 置 processing 之后, 若进程被杀 / 任务超时 / 容器重启,
    #     异常处理分支**不会执行**, 文件会永久卡在 processing;
    #     而「文件正在处理中」分支无条件跳过, 后续同步再也进不去 ——
    #     auto_ingest 看门狗只回收带 auto_ingest 元数据的文件, 普通同步文件救不回来。
    #
    #     做法: 置 processing 时记录起始时间; 再次遇到 processing 时,
    #     占用超过阈值即判定为僵尸占用并回收重试。
    #     阈值与 scheduled_tasks._recover_stale_auto_ingest_records(timeout_minutes=45) 对齐。
    STALE_PROCESSING_MINUTES = 45

    @staticmethod
    def _record_sync_claim(catalog_file: CatalogFile, task_id: Optional[str]) -> None:
        """记录 processing 占用起始时间, 供僵尸占用回收判定。"""
        meta = (
            dict(catalog_file.file_metadata)
            if isinstance(catalog_file.file_metadata, dict)
            else {}
        )
        meta["sync_claim"] = {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "task_id": task_id,
        }
        catalog_file.file_metadata = meta

    @staticmethod
    def _is_stale_processing_claim(sync_claim: Any) -> bool:
        """判断 processing 占用是否已经僵尸(超过阈值)。

        没有起始时间(历史残留或旧流程)时一律返回 False —— 保守, 不回收,
        避免把「真在处理」误判成僵尸, 导致两个进程同时处理同一个文件。
        """
        if not isinstance(sync_claim, dict):
            return False
        started_at = sync_claim.get("started_at")
        if not started_at:
            return False
        try:
            started = datetime.fromisoformat(str(started_at))
        except (TypeError, ValueError):
            return False
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - started) > timedelta(
            minutes=DataSyncService.STALE_PROCESSING_MINUTES
        )

    @staticmethod
    def _mark_file_ingested(catalog_file: CatalogFile) -> None:
        catalog_file.status = "ingested"
        catalog_file.error_message = None
        try:
            setattr(catalog_file, "last_processed_at", datetime.now())
        except Exception:
            catalog_file.last_processed = datetime.now()

    @staticmethod
    def _format_header_change_reason(header_changes: Dict[str, Any]) -> str:
        added_fields = header_changes.get("added_fields", []) or []
        removed_fields = header_changes.get("removed_fields", []) or []
        match_rate = header_changes.get("match_rate", 0) or 0

        if added_fields or removed_fields:
            return f"新增{len(added_fields)}个字段, 删除{len(removed_fields)}个字段 (匹配率: {match_rate:.1f}%)"
        return f"字段顺序变化 (匹配率: {match_rate:.1f}%)"

    @staticmethod
    def _format_header_match_rate(match_rate: Any) -> str:
        try:
            value = float(match_rate or 0)
        except Exception:
            value = 0.0
        return f"{value:.1f}%"

    @staticmethod
    def _build_sample_rows(df, limit: int = 3) -> List[Dict[str, Any]]:
        try:
            if df is None or getattr(df, "empty", True):
                return []
            return df.head(limit).to_dict("records")
        except Exception:
            return []

    async def _resolve_template_from_resolver_result(
        self,
        resolve_result: Optional[Dict[str, Any]],
    ) -> Optional[FieldMappingTemplate]:
        if not resolve_result:
            return None
        variant = resolve_result.get("variant") or {}
        legacy_template_id = variant.get("source_legacy_template_id")
        if not legacy_template_id:
            shadow_compare = resolve_result.get("shadow_compare") or {}
            legacy_template_id = shadow_compare.get("legacy_template_id")
        if not legacy_template_id:
            return None
        return await self.db.get(FieldMappingTemplate, legacy_template_id)

    async def _resolve_contract_template(
        self, catalog_file: CatalogFile
    ) -> Optional[FieldMappingTemplate]:
        """取出文件自带的模板契约对应的模板行 —— 即「治理这个文件的模板」。

        契约缺失(历史文件)、模板行已被删除、或模板行被原地改写过
        (columns_hash 对不上)时返回 None, 由调用方回退到「当前已发布模板」。

        为什么契约优先
        --------------
        没有契约的历史文件只能拿「当前最新已发布模板」当基准, 于是我们每升级一次
        模板, 历史上按旧模板采集的文件全被判成结构漂移, 而且无法区分
        「源文件变了」与「我们自己升级了模板」。

        有了契约, 基准就是**采集当时生效的那一版模板** —— 我们自己升级模板
        (v5 -> v6)不会让按 v5 采集的文件突然变成漂移, 源文件结构真的变了才会。

        读取契约时抛异常**不再静默**: 异常被记到 ``self.contract_resolution_status``,
        调用方可以据此把「回退到当前已发布模板」这件事显式地告诉使用者,
        而不是只留一条 warning 日志。
        """
        try:
            resolved = await resolve_valid_contract_template(self.db, catalog_file)
        except Exception as exc:  # noqa: BLE001
            self.contract_resolution_status[getattr(catalog_file, "id", None)] = {
                "file_id": getattr(catalog_file, "id", None),
                "file_name": getattr(catalog_file, "file_name", None),
                "contract_status": "error",
                "contract_error": f"{type(exc).__name__}: {exc}",
                "fallback_applied": True,
                "fallback_reason": "读取模板契约时发生异常, 已回退到当前已发布模板",
            }
            logger.warning(
                "[DataSync] 读取模板契约失败 %s: %s (已回退到当前已发布模板)",
                getattr(catalog_file, "file_name", None),
                exc,
            )
            return None
        return resolved

    async def _resolve_ingestion_baseline(
        self,
        catalog_file: CatalogFile,
        *,
        template: FieldMappingTemplate,
        file_path: str,
    ) -> tuple[Optional[FieldMappingTemplate], Optional[int]]:
        """入库链路的比较基准(与判定链路同一把尺子)。

        返回 ``(基准模板, 表头行)``; 没有接管发生时返回 ``(None, None)``,
        调用方继续沿用「模板自带表头行」的既有逻辑。

        为什么入库链路也要跑一遍
        ----------------------
        判定链路可能因为跨 family 接管而判定「通过」, 如果入库仍按本粒度模板的
        表头行去读, 读到的会是另一行(比如「全部/全部/…」分组行)——
        判定说通过、入库写进去垃圾, 比判定不过更危险。
        """
        try:

            async def read_columns(row: int) -> List[str]:
                header = await self._header_reader.read_columns(
                    file_path,
                    header_row=row,
                    nrows=5,
                )
                if not getattr(header, "ok", False):
                    return []
                return list(header.columns or [])

            baseline = await resolve_baseline_for_file(
                self.db,
                catalog_file=catalog_file,
                published_template=template,
                contract_template=None,
                read_header=read_columns,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[DataSync] 入库基准解析失败 %s: %s",
                getattr(catalog_file, "file_name", None),
                exc,
            )
            return None, None

        if baseline.get("baseline_kind") != TEMPLATE_BASELINE_CROSS_FAMILY_VARIANT:
            return None, None
        return baseline.get("baseline_template"), baseline.get("header_row")

    @staticmethod
    def _is_blocking_header_change(header_changes: Dict[str, Any]) -> bool:
        # [*] 批次 B: 值形态漂移优先判定。
        #
        # 表头可能**一个字段都没变**(is_exact_match=True), 但值的形态变了 ——
        # 这时候这份文件入库必然整份失败, 所以不能被「精确匹配」放过去。
        if header_changes.get("format_drift"):
            return True
        if not header_changes.get("detected"):
            return False
        if header_changes.get("is_exact_match", False):
            return False
        if header_changes.get("is_semantic_match", False):
            return False
        semantic_contract_status = header_changes.get("semantic_contract_status")
        if semantic_contract_status in {
            SEMANTIC_CONTRACT_STATUS_READY,
            SEMANTIC_CONTRACT_STATUS_NON_BREAKING_DRIFT,
        }:
            missing_required = header_changes.get("missing_required_keys") or []
            blocking_changes = header_changes.get("blocking_changes") or []
            if not missing_required and not blocking_changes:
                return False
        if header_changes.get("should_auto_sync") is True:
            return False
        return True

    @staticmethod
    def _normalize_governance_status(status: Dict[str, Any]) -> Dict[str, Any]:
        """补齐 governance_status。

        [*] 映射关系来自 :mod:`backend.services.data_sync_status_semantics`
        (唯一 SSOT), 这里不再自带第二份映射表。
        """
        if status.get("governance_status"):
            return status
        status["governance_status"] = governance_status_for(
            status.get("template_status")
        )
        return status

    async def evaluate_catalog_file_template_status(
        self,
        catalog_file: CatalogFile,
        *,
        template=None,
        use_template_header_row: bool = True,
    ) -> Dict[str, Any]:
        """评估文件的模板状态，并把契约解析状态合并进返回体。

        契约读取**异常**时，异常被记在 ``self.contract_resolution_status``，
        这里把它合并进返回体，让「回退到当前已发布模板」这件事对调用方可见
        （否则只有一条日志，调用方无从知道契约其实没能用上）。
        """
        payload = await self._evaluate_catalog_file_template_status(
            catalog_file,
            template=template,
            use_template_header_row=use_template_header_row,
        )
        return self._apply_contract_resolution_status(catalog_file, payload)

    def _apply_contract_resolution_status(
        self,
        catalog_file: CatalogFile,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        contract_status = self.contract_resolution_status.get(
            getattr(catalog_file, "id", None)
        )
        if not contract_status or not isinstance(payload, dict):
            return payload
        merged = dict(payload)
        merged["contract_status"] = contract_status.get("contract_status")
        merged["contract_error"] = contract_status.get("contract_error")
        fallback = dict(merged.get("contract_fallback") or {})
        fallback.setdefault("applied", contract_status.get("fallback_applied", True))
        fallback.setdefault("reason", contract_status.get("fallback_reason"))
        merged["contract_fallback"] = fallback
        return merged

    async def _evaluate_catalog_file_template_status(
        self,
        catalog_file: CatalogFile,
        *,
        template=None,
        use_template_header_row: bool = True,
    ) -> Dict[str, Any]:
        semantic_validation = validate_file_semantics(
            source_platform=getattr(catalog_file, "source_platform", None)
            or getattr(catalog_file, "platform_code", None),
            platform_code=getattr(catalog_file, "platform_code", None),
            data_domain=getattr(catalog_file, "data_domain", None),
            granularity=getattr(catalog_file, "granularity", None),
            sub_domain=getattr(catalog_file, "sub_domain", None),
            file_name=getattr(catalog_file, "file_name", None),
        )
        if not semantic_validation.is_valid:
            return {
                "template_status": "semantic_invalid",
                "governance_status": "semantic_invalid",
                "has_template": False,
                "template_name": None,
                "template_header_row": None,
                "template_update_required": False,
                "update_reason": semantic_validation.reason,
                "error_code": "SEMANTIC_INVALID",
                "should_auto_sync": False,
                "exact_match": False,
                "semantic_match": False,
                "shadow_compare": None,
                "semantic_anomaly_type": semantic_validation.reason,
            }

        normalized_sub_domain = (
            catalog_file.sub_domain if catalog_file.sub_domain else None
        )
        resolver_result = None
        try:
            resolver_result = await self.template_resolver.resolve(
                platform=catalog_file.platform_code,
                data_domain=catalog_file.data_domain,
                granularity=catalog_file.granularity,
                sub_domain=normalized_sub_domain,
                header_columns=[],
                sample_rows=[],
                file_date_from=getattr(catalog_file, "date_from", None),
                file_date_to=getattr(catalog_file, "date_to", None),
            )
        except Exception:
            resolver_result = None

        if template is None and resolver_result:
            variant = resolver_result.get("variant") or {}
            legacy_template_id = variant.get("source_legacy_template_id")
            if legacy_template_id:
                template = await self.db.get(FieldMappingTemplate, legacy_template_id)

        published_template = template or await self.template_matcher.find_best_template(
            platform=catalog_file.platform_code,
            data_domain=catalog_file.data_domain,
            granularity=catalog_file.granularity,
            sub_domain=normalized_sub_domain,
            account=(getattr(catalog_file, "account", None) or None),
        )

        # [*] 模板契约优先: 用「采集当时生效的那一版模板」做基准。
        # 表头行也必须按这一版来读 —— 否则读出来的列本身就是错的。
        #
        # 注意: 契约是否**真的**仍然解释这个文件, 要等读到表头才能判定
        # (见下方基准判定段) —— 契约可能指向一个已经过时的模板。
        contract_template = await self._resolve_contract_template(catalog_file)
        template = contract_template or published_template

        if not template:
            status = await self.template_status_service.evaluate_catalog_file(
                catalog_file,
                template=None,
            )
            status = self._normalize_governance_status(status)
            if resolver_result:
                status["shadow_compare"] = resolver_result.get("shadow_compare")
                status["governance_status"] = resolver_result.get(
                    "governance_status",
                    status.get("governance_status", "missing_family"),
                )
            return status

        if not getattr(template, "header_columns", None):
            return {
                "template_status": "ready",
                "governance_status": "ready",
                "has_template": True,
                "template_id": getattr(template, "id", None),
                "template_version": getattr(template, "version", None),
                "template_name": template.template_name,
                "template_header_row": getattr(template, "header_row", None),
                "template_update_required": False,
                "update_reason": None,
                "error_code": None,
                "should_auto_sync": True,
                "exact_match": True,
                "semantic_match": True,
                "shadow_compare": (
                    resolver_result.get("shadow_compare") if resolver_result else None
                ),
            }

        parse_error: Optional[Exception] = None
        missing_file = False
        try:
            file_path = self._resolve_runtime_spreadsheet_path(catalog_file.file_path)
            loop = asyncio.get_running_loop()
            file_exists = await loop.run_in_executor(
                None, lambda: Path(file_path).exists()
            )
            if not file_exists:
                raise FileNotFoundError(file_path)

            # [*] 统一读表头入口: 判定链路与入库链路读出的列必须同源
            header_cache: Dict[int, Any] = {}

            async def read_at(row: int):
                if row not in header_cache:
                    header_cache[row] = await self._header_reader.read_columns(
                        file_path,
                        header_row=row,
                        nrows=5,
                    )
                return header_cache[row]

            async def read_columns_at(row: int) -> List[str]:
                cached = await read_at(row)
                if not getattr(cached, "ok", False):
                    return []
                return list(cached.columns or [])

            # ── 基准判定 ────────────────────────────────────────────
            # 优先级: 契约(仍然解释得了文件) > 跨 family 接管 > 当前已发布模板
            #
            # 判定逻辑放在共享函数里 —— 判定链路与治理路由必须用同一把尺子,
            # 否则治理面板显示「需要更新」而实际链路判定通过, 两边结论互相矛盾。
            #
            # 跨 family 接管是**增强项**: 变体表不可用(SQLite 测试库 / 未迁移的库)
            # 时必须回退到「当前已发布模板」, 而不是让整条判定链路失败。
            try:
                baseline = await resolve_baseline_for_file(
                    self.db,
                    catalog_file=catalog_file,
                    published_template=published_template,
                    contract_template=contract_template,
                    read_header=read_columns_at,
                    use_template_header_row=use_template_header_row,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[DataSync] 基准判定失败, 回退当前已发布模板 %s: %s",
                    getattr(catalog_file, "file_name", None),
                    exc,
                )
                fallback_row = (
                    published_template.header_row
                    if (
                        use_template_header_row
                        and published_template is not None
                        and getattr(published_template, "header_row", None) is not None
                    )
                    else 0
                )
                baseline = {
                    "baseline_template": None,
                    "baseline_kind": TEMPLATE_BASELINE_CURRENT,
                    "header_row": fallback_row,
                    "header_columns": [],
                    "takeover": None,
                    "takeover_candidate": None,
                    "contract_stale": False,
                }
            baseline_template = baseline["baseline_template"]
            baseline_kind = baseline["baseline_kind"]
            header_row = baseline["header_row"]
            takeover_report = baseline["takeover"]
            if baseline_template is not None:
                template = baseline_template

            header = await read_at(header_row)
            if not header.ok:
                raise ValueError(header.error or "文件读取失败")
            df = header.dataframe
            current_columns = list(header.columns)
            if hasattr(df, "head") and hasattr(df, "to_dict"):
                sample_rows = df.head(3).fillna("").to_dict("records")
            else:
                sample_rows = []
            status = await self.template_status_service.evaluate_catalog_file(
                catalog_file,
                template=template,
                current_columns=current_columns,
                sample_rows=sample_rows,
                header_row=header_row,
                takeover=takeover_report,
                baseline_template_override=baseline_template,
                baseline_kind_override=baseline_kind,
                # [*] 当前已发布模板 —— 判定链路用它识别「我们自己升级过模板」,
                #     并在契约失效时作为补救路径(契约晋升)。
                #     传进来而不是让判定链路自己查, 是为了省一次模板查询,
                #     也为了保证两个调用点用的是同一版模板。
                published_template=published_template,
            )
            status = self._normalize_governance_status(status)
            if status.get("template_status") == "update_required":
                status["update_reason"] = self._format_header_change_reason(
                    status.get("header_changes", {})
                )
            status["template_id"] = status.get("template_id") or getattr(
                template, "id", None
            )
            status["template_version"] = status.get("template_version") or getattr(
                template, "version", None
            )
            return status
        except Exception as exc:
            parse_error = exc
            missing_file = isinstance(exc, FileNotFoundError)
            logger.warning(
                "[DataSync] evaluate template status failed for %s: %s",
                catalog_file.file_name,
                exc,
            )

        return {
            "template_status": "file_missing" if missing_file else "parse_failed",
            "governance_status": "parse_failed",
            "has_template": True,
            "template_id": getattr(template, "id", None),
            "template_version": getattr(template, "version", None),
            "template_name": template.template_name,
            "template_header_row": getattr(template, "header_row", None),
            "template_update_required": False,
            "update_reason": (
                f"文件不存在: {parse_error}"
                if missing_file
                else str(parse_error) if parse_error else "文件读取失败"
            ),
            "error_code": "FILE_MISSING" if missing_file else "FILE_PARSE_FAILED",
            "should_auto_sync": False,
            "exact_match": False,
            "semantic_match": False,
            "shadow_compare": (
                resolver_result.get("shadow_compare") if resolver_result else None
            ),
        }

    async def get_file_sync_readiness(
        self,
        file_id: int,
        *,
        use_template_header_row: bool = True,
    ) -> Dict[str, Any]:
        result = await self.db.execute(
            select(CatalogFile).where(CatalogFile.id == file_id)
        )
        catalog_file = result.scalar_one_or_none()
        if not catalog_file:
            return {
                "ready": False,
                "template_status": "missing",
                "message": "文件不存在",
                "should_auto_sync": False,
            }

        cache_key = _readiness_cache_key(catalog_file, use_template_header_row)
        cached = _get_cached_readiness(cache_key)
        if cached is not None:
            return cached

        template_status = await self.evaluate_catalog_file_template_status(
            catalog_file,
            use_template_header_row=use_template_header_row,
        )
        payload = {
            "ready": template_status["template_status"] == "ready",
            **template_status,
            "file_id": catalog_file.id,
            "file_name": catalog_file.file_name,
        }
        _set_cached_readiness(cache_key, payload)
        return payload

    async def sync_single_file(
        self,
        file_id: int,
        only_with_template: bool = True,
        allow_quarantine: bool = True,
        task_id: Optional[str] = None,
        use_template_header_row: bool = True,  # [*] 新增:使用模板表头行(严格模式)
    ) -> Dict[str, Any]:
        """
        同步单个文件

        Args:
            file_id: 文件ID
            only_with_template: 是否只处理有模板的文件
            allow_quarantine: 是否允许隔离数据
            task_id: 同步任务ID

        Returns:
            同步结果字典
        """
        try:
            # 1. 获取文件信息
            result = await self.db.execute(
                select(CatalogFile).where(CatalogFile.id == file_id)
            )
            catalog_file = result.scalar_one_or_none()

            if not catalog_file:
                return {
                    "success": False,
                    "file_id": file_id,
                    "status": "failed",
                    "message": "文件不存在",
                }
            sync_mode = "normal"

            # 2. 检查状态(防止并发)
            semantic_validation = validate_file_semantics(
                source_platform=getattr(catalog_file, "source_platform", None)
                or getattr(catalog_file, "platform_code", None),
                platform_code=getattr(catalog_file, "platform_code", None),
                data_domain=getattr(catalog_file, "data_domain", None),
                granularity=getattr(catalog_file, "granularity", None),
                sub_domain=getattr(catalog_file, "sub_domain", None),
                file_name=getattr(catalog_file, "file_name", None),
            )
            if not semantic_validation.is_valid:
                return {
                    "success": False,
                    "file_id": file_id,
                    "file_name": catalog_file.file_name,
                    "status": "skipped",
                    # [*] 2026-12-15: 原本是双重编码乱码(UTF-8 中文被按 GBK 解码),
                    #     用户可见的同步结果消息会显示成乱码。
                    #     还原依据: data_sync_file_state_service.py:498 的 reason="文件语义异常"。
                    "message": f"文件语义异常: {semantic_validation.reason}",
                    "skip_reason": semantic_validation.reason,
                    "semantic_anomaly_type": semantic_validation.reason,
                }

            if catalog_file.status == "processing":
                file_meta = (
                    catalog_file.file_metadata
                    if isinstance(catalog_file.file_metadata, dict)
                    else {}
                )
                auto_meta = (
                    file_meta.get("auto_ingest")
                    if isinstance(file_meta.get("auto_ingest"), dict)
                    else {}
                )
                claimed_task_id = auto_meta.get("current_task_id")
                sync_claim = (
                    file_meta.get("sync_claim")
                    if isinstance(file_meta.get("sync_claim"), dict)
                    else {}
                )
                if task_id and claimed_task_id == task_id:
                    logger.info(
                        "[DataSync] continuing claimed auto-ingest file: file_id=%s, task_id=%s",
                        file_id,
                        task_id,
                    )
                elif self._is_stale_processing_claim(sync_claim):
                    # [*] 2026-12-15: 僵尸占用回收 —— 占用已超过阈值,
                    #     原进程不可能还在处理(异常分支没执行, 说明它没活下来),
                    #     回收后继续走下面的流程(会重新置 processing 并刷新占用记录)。
                    logger.warning(
                        "[DataSync] 回收僵尸 processing 占用: file_id=%s, started_at=%s, "
                        "task_id=%s, 阈值=%s 分钟",
                        file_id,
                        sync_claim.get("started_at"),
                        sync_claim.get("task_id"),
                        self.STALE_PROCESSING_MINUTES,
                    )
                else:
                    return {
                        "success": False,
                        "file_id": file_id,
                        "file_name": catalog_file.file_name,
                        "status": "skipped",
                        "message": "文件正在处理中",
                    }

            if catalog_file.status in ["ingested", "partial_success"]:
                # [*] v4.17.0修复:UPSERT策略下,允许已入库文件重新同步(更新数据)
                # 检查去重策略:如果是UPSERT策略,允许重新同步
                from backend.services.deduplication_fields_config import (
                    get_deduplication_strategy,
                )

                strategy = get_deduplication_strategy(
                    catalog_file.data_domain or "unknown"
                )

                if strategy == "UPSERT":
                    # UPSERT策略:允许重新同步(更新数据)
                    logger.info(
                        f"[DataSync] [v4.17.0] 文件{catalog_file.file_name}({file_id})已入库,"
                        f"但使用UPSERT策略,允许重新同步(更新数据)"
                    )
                    # 重置状态为pending,允许重新处理
                    catalog_file.status = "pending"
                    await self.db.commit()
                else:
                    # INSERT策略:跳过(重复数据应该跳过)
                    logger.info(
                        f"[DataSync] 文件{catalog_file.file_name}({file_id})已入库(status={catalog_file.status}),跳过同步"
                    )
                    return {
                        "success": True,  # [*] 改为成功(已入库不是错误)
                        "file_id": file_id,
                        "file_name": catalog_file.file_name,
                        "status": "skipped",
                        "message": f"文件已入库(状态: {catalog_file.status}),跳过同步",
                        "staged": 0,
                        "imported": 0,
                        "quarantined": 0,
                        "skipped": True,  # [*] 标记为跳过
                        "skip_reason": "file_already_ingested",  # [*] 跳过原因
                    }

            # 记录尝试
            self._record_attempt(catalog_file)

            # 3. 查找模板([*] v4.18.2:异步调用)
            normalized_sub_domain = (
                catalog_file.sub_domain if catalog_file.sub_domain else None
            )
            resolve_result = None
            try:
                resolve_result = await self.template_resolver.resolve(
                    platform=catalog_file.platform_code,
                    data_domain=catalog_file.data_domain,
                    granularity=catalog_file.granularity,
                    sub_domain=normalized_sub_domain,
                    header_columns=[],
                    sample_rows=[],
                    file_date_from=getattr(catalog_file, "date_from", None),
                    file_date_to=getattr(catalog_file, "date_to", None),
                )
            except Exception:
                resolve_result = None

            template = await self._resolve_template_from_resolver_result(resolve_result)

            template = template or await self.template_matcher.find_best_template(
                platform=catalog_file.platform_code,
                data_domain=catalog_file.data_domain,
                granularity=catalog_file.granularity,
                sub_domain=normalized_sub_domain,
            )

            # [*] 模板契约优先: 用「采集当时生效的那一版模板」解释这个文件。
            # 我们自己升级模板不应该让按旧模板采集的文件无法入库 ——
            # 旧模板仍然能正确解释这个文件的结构。
            contract_template = await self._resolve_contract_template(catalog_file)
            if contract_template is not None:
                template = contract_template

            if not template and only_with_template:
                # [*] 「无模板」是**确定性终态**, 不是瞬时故障 —— 重试不会让模板出现。
                #     如果这里只写 auto_ingest 元数据而不动 catalog_files.status,
                #     文件会一直卡在 processing:
                #       看门狗判成「任务超时」-> 回退成 pending
                #       -> 兜底任务把 pending 当成「被漏掉的文件」再捞回来
                #       => 无限重试闭环
                #     (实测: 8 个文件 2 天内产生 72 次完全无效的同步任务)
                #
                #     终态归属: 源文件还在 -> template_update_required(人工建模板,
                #     自带轮转重检通道); 源文件也没了 -> source_missing(人工补文件)。
                missing_reason = (
                    f"无模板(platform={catalog_file.platform_code}, "
                    f"domain={catalog_file.data_domain}, "
                    f"granularity={catalog_file.granularity}, "
                    f"sub_domain={catalog_file.sub_domain}), 需人工创建模板"
                )
                target_status = await self.mark_file_template_blocked(
                    catalog_file,
                    reason=missing_reason,
                    status_info={
                        "template_status": "missing",
                        "governance_status": "missing_family",
                    },
                )
                await self.db.commit()

                logger.warning(
                    "[DataSync] [v4.16.0] [WARN] 文件%s(%s)无模板, 已落终态 %s: "
                    "platform=%s, domain=%s, granularity=%s, sub_domain=%s",
                    catalog_file.file_name,
                    file_id,
                    target_status,
                    catalog_file.platform_code,
                    catalog_file.data_domain,
                    catalog_file.granularity,
                    catalog_file.sub_domain,
                )

                return {
                    "success": False,
                    "file_id": file_id,
                    "file_name": catalog_file.file_name,
                    "status": "skipped",
                    "error_code": "NO_TEMPLATE",
                    "catalog_status": target_status,
                    "message": missing_reason,
                }

            # 4. 设置processing状态(防止并发)
            catalog_file.status = "processing"
            # [*] 2026-12-15: 记录占用起始时间, 供僵尸占用回收判定(见 _record_sync_claim)
            self._record_sync_claim(catalog_file, task_id)
            await self.db.commit()

            # 5. 预览文件(复用ExcelParser)[*] **v4.6.0重构:严格执行模板表头行**
            try:
                # [*] 修复:使用安全路径解析,确保文件路径正确
                file_path = self._resolve_runtime_spreadsheet_path(
                    catalog_file.file_path
                )

                # [*] v4.18.2修复:使用 run_in_executor 包装文件系统检查,避免阻塞事件循环
                loop = asyncio.get_running_loop()
                file_exists = await loop.run_in_executor(
                    None, lambda: Path(file_path).exists()
                )
                if not file_exists:
                    raise FileNotFoundError(
                        f"文件不存在: {file_path}(原始路径: {catalog_file.file_path})"
                    )

                # [*] v4.6.0重构:如果模板存在且use_template_header_row=True,严格执行模板表头行(不自动检测)
                #
                # [D7] 跨 family 接管: 没有契约时, 先确认「这个文件该按哪一行的表头
                # 解释」—— 必须与判定链路同一把尺子, 否则判定说「通过」、入库却按
                # 另一行的表头读, 写进去的是垃圾数据。
                ingestion_header_row: Optional[int] = None
                if contract_template is None and template is not None:
                    (
                        ingestion_template,
                        ingestion_header_row,
                    ) = await self._resolve_ingestion_baseline(
                        catalog_file,
                        template=template,
                        file_path=file_path,
                    )
                    if ingestion_template is not None:
                        template = ingestion_template

                if ingestion_header_row is not None:
                    header_row = ingestion_header_row
                    logger.info(
                        "[DataSync] [STRICT] 使用接管变体的表头行: %s(严格模式,不自动检测)",
                        header_row,
                    )
                    header = await self._header_reader.read_columns(
                        file_path,
                        header_row=header_row,
                        nrows=100,
                    )
                    if not header.ok:
                        raise ValueError(header.error or "文件读取失败")
                    df = header.dataframe
                    columns = list(header.columns)
                elif (
                    use_template_header_row
                    and template
                    and hasattr(template, "header_row")
                    and template.header_row is not None
                ):
                    # 模板存在且设置了表头行:严格执行,不自动检测
                    header_row = template.header_row
                    logger.info(
                        f"[DataSync] [STRICT] 使用模板表头行: {header_row}(严格模式,不自动检测)"
                    )

                    # 直接使用模板指定的表头行读取文件
                    # [*] 统一读表头入口(与判定链路同源)
                    header = await self._header_reader.read_columns(
                        file_path,
                        header_row=header_row,
                        nrows=100,
                    )
                    if not header.ok:
                        raise ValueError(header.error or "文件读取失败")
                    df = header.dataframe
                    columns = list(header.columns)

                    # 验证表头匹配(可选,仅用于日志)
                    if (
                        template
                        and hasattr(template, "header_columns")
                        and template.header_columns
                    ):
                        expected_headers = template.header_columns
                        actual_headers = columns
                        match_count = len(set(expected_headers) & set(actual_headers))
                        match_rate = (
                            match_count / len(expected_headers)
                            if expected_headers
                            else 0
                        )

                        if match_rate < 0.8:
                            logger.warning(
                                f"[DataSync] [WARN] 表头匹配率低: {match_rate:.2%} "
                                f"(期望{len(expected_headers)}个,实际{len(actual_headers)}个,匹配{match_count}个),"
                                f"但继续使用模板表头行{header_row}(严格模式)"
                            )
                        else:
                            logger.info(
                                f"[DataSync] 表头匹配率: {match_rate:.2%}(匹配{match_count}/{len(expected_headers)}个字段)"
                            )
                else:
                    # 模板不存在或未设置表头行:使用默认值0,提示用户创建模板
                    header_row = 0
                    if template:
                        logger.warning(
                            f"[DataSync] 模板存在但未设置表头行,使用默认值0(建议用户更新模板)"
                        )
                    else:
                        logger.warning(
                            f"[DataSync] 无模板,使用默认表头行0(建议用户创建模板)"
                        )

                    # 使用默认表头行读取文件
                    # [*] 统一读表头入口(与判定链路同源)
                    header = await self._header_reader.read_columns(
                        file_path,
                        header_row=header_row,
                        nrows=100,
                    )
                    if not header.ok:
                        raise ValueError(header.error or "文件读取失败")
                    df = header.dataframe
                    columns = list(header.columns)

                    # [*] v4.6.0重构:无模板时不进行自动检测,直接使用默认值0
                    # 原因:自动检测效果不佳,用户应该手动选择表头行并创建模板
            except Exception as e:
                logger.error(f"[DataSync] 预览文件失败: {e}")
                catalog_file.status = "failed"
                self._record_status(catalog_file, "failed", f"preview_failed: {str(e)}")
                await self.db.commit()
                return {
                    "success": False,
                    "file_id": file_id,
                    "file_name": catalog_file.file_name,
                    "status": "failed",
                    "message": f"预览失败: {str(e)}",
                }

            # 6. [*] v4.14.0安全版本:检测表头变化,任何变化都阻止同步
            # 如果有模板,检测表头是否完全匹配;否则使用从文件读取的columns
            sample_rows = self._build_sample_rows(df)
            # ⚠️ 取**顶层**的 ``deduplication_fields``（resolver 的最终权威输出），
            #    不要只读 ``active_version`` 里的：
            #    变体接管 legacy 模板时，resolver 会用 legacy 模板行的字段**覆盖**
            #    版本上的值（template_family_service._resolve_payload），
            #    只读 active_version 就会拿到旧值/空值。
            resolved_deduplication_fields = list(
                (resolve_result or {}).get("deduplication_fields")
                or ((resolve_result or {}).get("active_version") or {}).get(
                    "deduplication_fields"
                )
                or []
            )
            resolved_header_bindings = list(
                (resolve_result or {}).get("semantic_bindings") or []
            )
            resolved_field_parse_rules = list(
                (resolve_result or {}).get("field_parse_rules") or []
            )
            # [*] 批次 E: 版本级核心字段清单(hash 口径切换用)。
            resolved_core_fields = list((resolve_result or {}).get("core_fields") or [])
            try:
                preview_resolve_result = await self.template_resolver.resolve(
                    platform=catalog_file.platform_code,
                    data_domain=catalog_file.data_domain,
                    granularity=catalog_file.granularity,
                    sub_domain=normalized_sub_domain,
                    header_row=header_row,
                    header_columns=columns,
                    sample_rows=sample_rows,
                    # [*] 批次 A 回归修复: 文件期间必须一起传下去,
                    #     否则 auto_by_companion_period 的变体永远判成「解不出样本」。
                    file_date_from=getattr(catalog_file, "date_from", None),
                    file_date_to=getattr(catalog_file, "date_to", None),
                )
            except Exception:
                preview_resolve_result = None

            preview_template = await self._resolve_template_from_resolver_result(
                preview_resolve_result
            )
            if preview_template is not None and contract_template is None:
                # [*] 有模板契约时不做纠正: 契约记录的是「采集当时生效的那一版模板」,
                # 它才是这个文件的解释依据; 变体解析结果只用于没有契约的历史文件。
                if not template or preview_template.id != template.id:
                    logger.info(
                        "[DataSync] resolver在预览后纠正模板: %s -> %s",
                        getattr(template, "template_name", None) or "None",
                        preview_template.template_name,
                    )
                template = preview_template
                resolve_result = preview_resolve_result
                resolved_deduplication_fields = list(
                    (resolve_result or {}).get("deduplication_fields")
                    or ((resolve_result or {}).get("active_version") or {}).get(
                        "deduplication_fields"
                    )
                    or []
                )
                resolved_header_bindings = list(
                    (resolve_result or {}).get("semantic_bindings") or []
                )
                resolved_field_parse_rules = list(
                    (resolve_result or {}).get("field_parse_rules") or []
                )
                resolved_core_fields = list(
                    (resolve_result or {}).get("core_fields") or []
                )

            if (
                template
                and hasattr(template, "header_columns")
                and template.header_columns
            ):
                template_header_columns = template.header_columns
                file_header_columns = columns  # 使用文件实际的列名

                # [*] 检测表头变化(不进行相似度匹配,任何变化都需要用户确认)
                # [*] v4.18.2:异步调用
                header_changes = await self.template_matcher.detect_header_changes(
                    template_id=template.id,
                    current_columns=file_header_columns,
                    account=(getattr(catalog_file, "account", None) or None),
                    # [*] 批次 E(E-5): 模板级核心字段清单 ⇒ 清单里 required 的字段
                    #     缺失时也阻断(规格 §3.1)。
                    core_fields=resolved_core_fields,
                )
                try:
                    readiness_status = (
                        await self.template_status_service.evaluate_catalog_file(
                            catalog_file,
                            template=template,
                            current_columns=file_header_columns,
                            sample_rows=sample_rows,
                        )
                    )
                    readiness_status = self._normalize_governance_status(
                        dict(readiness_status or {})
                    )
                    readiness_header_changes = readiness_status.get("header_changes")
                    if isinstance(readiness_header_changes, dict):
                        header_changes.update(readiness_header_changes)
                    for readiness_key in (
                        "should_auto_sync",
                        "semantic_contract_status",
                        "missing_required_keys",
                        "blocking_changes",
                        "governance_status",
                    ):
                        if readiness_key in readiness_status:
                            header_changes[readiness_key] = readiness_status.get(
                                readiness_key
                            )
                except Exception as exc:
                    logger.warning(
                        "[DataSync] template readiness check failed during header drift diagnostics: %s",
                        exc,
                    )

                # [WARN] 安全原则:任何变化都阻止同步,要求用户更新模板
                if header_changes.get("detected"):
                    # 构建详细的错误信息
                    added_fields = header_changes.get("added_fields", [])
                    removed_fields = header_changes.get("removed_fields", [])
                    match_rate = header_changes.get("match_rate", 0)

                    if self._is_blocking_header_change(header_changes):
                        # 表头不匹配,阻止同步
                        catalog_file.status = "failed"
                        error_reason = []

                        if added_fields:
                            error_reason.append(
                                f"新增{len(added_fields)}个字段: {', '.join(added_fields[:5])}"
                            )
                        if removed_fields:
                            error_reason.append(
                                f"删除{len(removed_fields)}个字段: {', '.join(removed_fields[:5])}"
                            )
                        if not added_fields and not removed_fields:
                            error_reason.append("字段顺序变化")

                        # [*] v4.17.0增强:记录详细的表头变化日志
                        logger.error(
                            f"[DataSync] [v4.17.0] [FAIL] 表头字段不匹配,阻止同步: "
                            f"文件={catalog_file.file_name}, "
                            f"模板={template.template_name if template else 'None'}, "
                            f"新增字段={len(added_fields)}个, "
                            f"删除字段={len(removed_fields)}个, "
                            f"匹配率={self._format_header_match_rate(match_rate)}"
                        )

                        # [*] v4.16.0增强:构建详细的错误消息,包含文件名和变化详情
                        error_message_parts = [
                            f"文件{catalog_file.file_name}的表头字段已变化"
                        ]
                        error_message_parts.append("; ".join(error_reason))
                        error_message_parts.append(
                            f"(匹配率: {self._format_header_match_rate(match_rate)})"
                        )
                        error_message = (
                            ",".join(error_message_parts) + ",请更新模板后再同步"
                        )

                        self._record_status(
                            catalog_file,
                            "failed",
                            f'header_changed: {"; ".join(error_reason)}',
                        )
                        await self.db.commit()

                        return {
                            "success": False,
                            "file_id": file_id,
                            "file_name": catalog_file.file_name,
                            "status": "failed",
                            "message": error_message,  # [*] v4.16.0增强:包含文件名和详细变化信息
                            "header_changes": header_changes,  # 返回详细变化信息
                            "error_code": "HEADER_CHANGED",
                            "error_details": {
                                "added_fields": added_fields,
                                "removed_fields": removed_fields,
                                "match_rate": match_rate,
                                "template_columns": header_changes.get(
                                    "template_columns", []
                                ),
                                "current_columns": header_changes.get(
                                    "current_columns", []
                                ),
                            },
                        }
                    semantic_contract_status = header_changes.get(
                        "semantic_contract_status"
                    )
                    if (
                        semantic_contract_status
                        == SEMANTIC_CONTRACT_STATUS_NON_BREAKING_DRIFT
                    ):
                        sync_mode = "semantic_drift_allowed"

                # 如果表头完全匹配,使用模板的header_columns
                header_columns = template_header_columns
                logger.info(
                    f"[DataSync] [DSS] 表头匹配,使用模板的header_columns: {len(header_columns)}个字段"
                )
            else:
                # 没有模板或模板没有header_columns,使用从文件读取的列名
                header_columns = columns
                logger.info(
                    f"[DataSync] [DSS] 使用文件读取的header_columns: {len(header_columns)}个字段"
                )

            # [*] v4.14.0新增:从模板读取核心去重字段(deduplication_fields)
            #
            # 2026-11-14：模板没配去重字段 ⇒ **直接报错**，不再回落到域默认表。
            # 回落的后果（开发库实测）：用标准字段键去中文表头里取值，一个都取不到
            # ⇒ 所有行算出**同一个**指纹 ⇒ 同一天互相覆盖 ⇒ 一天只剩一行，
            # 而且**全程不报错**。
            deduplication_fields = None
            if resolved_deduplication_fields:
                deduplication_fields = resolved_deduplication_fields
                logger.info(
                    f"[DataSync] [v4.14.0] 使用模板的核心去重字段: {deduplication_fields}"
                )
            else:
                from backend.services.deduplication_fields_config import (
                    DeduplicationFieldsNotConfiguredError,
                )

                raise DeduplicationFieldsNotConfiguredError(
                    "文件 {file} 所属的数据域 {domain}{sub} 没有可用的去重字段配置"
                    "（模板缺失或模板未配置核心字段）⇒ 无法计算行身份(data_hash)。"
                    "请先在模板工作台配置该维度的去重字段。".format(
                        file=catalog_file.file_name,
                        domain=catalog_file.data_domain or "",
                        sub=(
                            "/{0}".format(normalized_sub_domain)
                            if normalized_sub_domain
                            else ""
                        ),
                    )
                )

            # [*] v4.17.0增强:记录使用的核心字段配置,便于排查data_hash计算一致性问题
            logger.info(
                f"[DataSync] [v4.17.0] 核心字段配置: "
                f"文件={catalog_file.file_name}, "
                f"模板={template.template_name if template else 'None'}, "
                f"核心字段={deduplication_fields}, "
                f"数据域={catalog_file.data_domain}, "
                f"子类型={normalized_sub_domain or 'None'}"
            )
            if not resolved_field_parse_rules and template:
                resolved_field_parse_rules = list(
                    getattr(template, "field_parse_rules", None) or []
                )
            logger.info(
                "[DataSync] field parse rules resolved: file=%s, template=%s, date_from=%s, date_to=%s, rules=%s",
                catalog_file.file_name,
                getattr(template, "template_name", None) if template else None,
                getattr(catalog_file, "date_from", None),
                getattr(catalog_file, "date_to", None),
                len(resolved_field_parse_rules or []),
            )

            # [*] DSS架构:不再需要字段映射检查,直接使用header_columns入库
            # 向后兼容:保留field_mapping参数(但可以为空)
            field_mapping = {}  # DSS架构不需要字段映射,但保留参数以兼容旧代码

            # 7. 调用DataIngestionService(直接函数调用,不通过HTTP)
            try:
                ingest_task_id = task_id if task_id else f"single_file_{file_id}"

                # [*] v4.16.0修复:优先从catalog_file获取sub_domain(因为template可能没有sub_domain)
                sub_domain_value = (
                    catalog_file.sub_domain if catalog_file.sub_domain else None
                )
                if not sub_domain_value and template:
                    sub_domain_value = getattr(template, "sub_domain", None)

                # [*] v4.16.0新增:验证services域必须有sub_domain
                if (
                    catalog_file.data_domain.lower() == "services"
                    and not sub_domain_value
                ):
                    error_msg = (
                        f"services域必须提供sub_domain,但文件{catalog_file.file_name}({file_id})的sub_domain为空。"
                        f"请检查catalog_files表中的sub_domain字段或创建包含sub_domain的模板。"
                    )
                    logger.error(f"[DataSync] [ERROR] {error_msg}")
                    catalog_file.status = "failed"
                    self._record_status(catalog_file, "failed", error_msg)
                    await self.db.commit()
                    return {
                        "success": False,
                        "file_id": file_id,
                        "file_name": catalog_file.file_name,
                        "status": "failed",
                        "message": error_msg,
                    }

                # [*] v4.16.0新增:无模板时的警告日志
                if not template:
                    logger.warning(
                        f"[DataSync] [v4.16.0] [WARN] 文件{catalog_file.file_name}({file_id})无模板,但继续处理: "
                        f"platform={catalog_file.platform_code}, domain={catalog_file.data_domain}, "
                        f"granularity={catalog_file.granularity}, sub_domain={sub_domain_value}"
                    )

                result = await self.ingestion_service.ingest_data(
                    file_id=file_id,
                    platform=catalog_file.platform_code
                    or catalog_file.source_platform
                    or "",
                    domain=catalog_file.data_domain or "",
                    mappings=field_mapping,  # 向后兼容:保留参数,但DSS架构不使用
                    header_columns=header_columns,  # [*] DSS架构:传递原始表头字段列表
                    header_row=header_row,
                    task_id=ingest_task_id,
                    extract_images=True,
                    deduplication_fields=deduplication_fields,  # [*] v4.14.0新增:传递核心去重字段
                    header_bindings=resolved_header_bindings
                    or (
                        getattr(template, "header_bindings", None) if template else None
                    ),
                    sub_domain=sub_domain_value,  # [*] v4.16.0修复:优先从catalog_file获取
                    template_id=getattr(template, "id", None),
                    field_parse_rules=resolved_field_parse_rules,
                    # [*] 批次 E: 核心字段清单(口径开关在 ingest 内部判断)
                    core_fields=resolved_core_fields,
                )

                # 更新状态
                final_status = "success"
                if result.get("success"):
                    # [*] v4.15.0增强:区分跳过原因(重复数据 vs 空文件)
                    skip_reason = result.get("skip_reason", "")
                    if result.get("skipped", False):
                        if skip_reason in [
                            "empty_file_no_data_rows",
                            "empty_file_no_data",
                            "empty_file_already_processed",
                        ]:
                            # 空文件:已在上层处理,这里只记录日志
                            self._mark_file_ingested(catalog_file)
                            self._record_status(
                                catalog_file, "success", f"文件为空,已标记为已处理"
                            )
                            logger.info(
                                f"[DataSync] [v4.15.0] [OK] 文件{catalog_file.file_name}({file_id})为空文件,"
                                f"已标记为已同步(ingested)"
                            )
                        else:
                            # [*] v4.16.0更新:在UPSERT策略下,重复数据应该被更新,而不是跳过
                            # 检查是否有更新统计信息
                            import_stats = result.get("import_stats", {})
                            updated_count = import_stats.get("updated", 0)

                            if updated_count > 0:
                                # UPSERT策略:有更新
                                self._mark_file_ingested(catalog_file)
                                self._record_status(
                                    catalog_file,
                                    "success",
                                    f"所有数据都已存在,已更新{updated_count}行(UPSERT策略)",
                                )
                                logger.info(
                                    f"[DataSync] [v4.16.0] [OK] 文件{catalog_file.file_name}({file_id})所有数据都已存在,"
                                    f"已更新{updated_count}行(UPSERT策略)"
                                )
                            else:
                                # 异常情况:标记为跳过(但应该不会发生)
                                self._mark_file_ingested(catalog_file)
                                self._record_status(
                                    catalog_file,
                                    "success",
                                    f"所有数据都已存在,已跳过重复数据",
                                )
                                logger.warning(
                                    f"[DataSync] [v4.16.0] [WARN] 文件{catalog_file.file_name}({file_id})所有数据都已存在,"
                                    f"但updated=0(异常情况,应该不会发生)"
                                )
                    elif result.get("quarantined", 0) > 0:
                        self._mark_file_ingested(catalog_file)  # 部分隔离也标记为已同步
                        self._record_status(
                            catalog_file, "quarantined", f"部分数据已隔离"
                        )
                    else:
                        self._mark_file_ingested(catalog_file)
                        self._record_status(catalog_file, "success", f"入库成功")
                elif result.get("identity_blocked"):
                    # [*] P2-1 身份门禁拒收: 店铺数据缺稳定身份戳(shop_account_id)。
                    # 落 ``needs_shop`` 终态等人工补身份, **不落 failed** ——
                    # 「重试必然再失败」不是可重试故障, 落 failed 会误导运维反复重试。
                    reason = (
                        result.get("message") or "缺少稳定店铺身份(shop_account_id)"
                    )
                    final_status = apply_identity_blocked_state(
                        catalog_file,
                        reason=reason,
                        skip_reason=result.get("skip_reason"),
                    )
                    self._record_status(catalog_file, final_status, reason)
                    logger.error(
                        f"[DataSync] [P2-1] 文件{file_id}({catalog_file.file_name})"
                        f"身份门禁拒收, 已落 {final_status} 待人工指派店铺: {reason}"
                    )
                else:
                    final_status = "failed"
                    self._mark_file_failed(
                        catalog_file, result.get("message", "未知错误")
                    )
                    self._record_status(
                        catalog_file, "failed", result.get("message", "未知错误")
                    )

                await self.db.commit()

                return {
                    "success": result.get("success", False),
                    "file_id": file_id,
                    "file_name": catalog_file.file_name,
                    "status": final_status,
                    "message": result.get("message")
                    or "数据入库失败(未提供错误信息)",  # [*] v4.15.0修复:确保有错误消息
                    "staged": result.get("staged", 0),
                    "imported": result.get("imported", 0),
                    # [*] 2026-12-15: 源文件解析行数(不含表头), 与 imported 区分。
                    #     行数维度对账: source_rows 是"文件里有多少行",
                    #     imported 是"真正进了库多少行", 差值即损耗。
                    "source_rows": result.get("source_rows", 0),
                    "quarantined": result.get("quarantined", 0),
                    "skipped": result.get("skipped", False),  # [*] 新增:传递skipped标志
                    # [*] 2026-12-15: 透传 skip_reason。
                    #     批量同步层要靠它区分「已入库跳过 / 全部重复 / 空文件」,
                    #     此前该键从未被带出, 导致调用方的跳过分类始终失准。
                    "skip_reason": result.get("skip_reason"),
                    "sync_mode": sync_mode,
                    "import_stats": result.get(
                        "import_stats"
                    ),  # [*] v4.15.0新增:传递详细统计信息
                }

            except Exception as e:
                logger.error(f"[DataSync] 数据入库失败: {e}", exc_info=True)
                # [*] 修复:处理数据库事务回滚问题
                try:
                    await self.db.rollback()  # 先回滚,清除错误状态
                    self._mark_file_failed(catalog_file, f"ingest_failed: {str(e)}")
                    self._record_status(
                        catalog_file, "failed", f"ingest_failed: {str(e)}"
                    )
                    await self.db.commit()
                except Exception as commit_error:
                    logger.error(
                        f"[DataSync] 更新状态失败: {commit_error}", exc_info=True
                    )
                    # 如果commit失败,尝试重新获取session
                    try:
                        await self.db.rollback()
                        # 重新查询文件记录
                        result = await self.db.execute(
                            select(CatalogFile).where(CatalogFile.id == file_id)
                        )
                        catalog_file = result.scalar_one_or_none()
                        if catalog_file:
                            self._mark_file_failed(
                                catalog_file, f"ingest_failed: {str(e)}"
                            )
                            self._record_status(
                                catalog_file, "failed", f"ingest_failed: {str(e)}"
                            )
                            await self.db.commit()
                    except Exception as retry_error:
                        logger.error(
                            f"[DataSync] 重试更新状态失败: {retry_error}", exc_info=True
                        )

                return {
                    "success": False,
                    "file_id": file_id,
                    "file_name": (
                        catalog_file.file_name if catalog_file else f"文件{file_id}"
                    ),
                    "status": "failed",
                    "message": f"数据入库失败: {str(e)}",
                }

        except Exception as e:
            logger.error(f"[DataSync] 同步文件失败: {e}", exc_info=True)
            # [*] v4.15.0修复:处理数据库事务回滚问题(更健壮)
            try:
                # 检查是否是事务错误
                error_str = str(e)
                is_transaction_error = (
                    "InFailedSqlTransaction" in error_str
                    or "current transaction is aborted" in error_str.lower()
                    or "transaction" in error_str.lower()
                )

                if is_transaction_error:
                    logger.warning(f"[DataSync] 检测到事务错误,尝试回滚: {e}")
                    try:
                        await self.db.rollback()
                        # 尝试重新获取文件记录
                        result = await self.db.execute(
                            select(CatalogFile).where(CatalogFile.id == file_id)
                        )
                        catalog_file = result.scalar_one_or_none()
                        if catalog_file and catalog_file.status == "processing":
                            # 如果文件状态还是processing,更新为failed
                            self._mark_file_failed(
                                catalog_file, f"sync_failed: {str(e)}"
                            )
                            self._record_status(
                                catalog_file, "failed", f"sync_failed: {str(e)}"
                            )
                            await self.db.commit()
                    except Exception as retry_error:
                        logger.error(
                            f"[DataSync] 回滚后重试失败: {retry_error}", exc_info=True
                        )
                        # 如果重试也失败,尝试关闭会话
                        try:
                            await self.db.close()
                            # 注意:这里不能创建新会话,因为self.db是传入的
                            # 调用方需要处理会话失效的情况
                        except Exception:
                            pass
                else:
                    # 非事务错误,正常回滚
                    await self.db.rollback()
            except Exception as rollback_error:
                logger.error(f"[DataSync] 回滚失败: {rollback_error}", exc_info=True)
                # 尝试关闭会话(如果可能)
                try:
                    await self.db.close()
                except Exception:
                    pass

            # [*] v4.15.0修复:确保错误消息详细且有用
            error_message = f"同步失败: {str(e)}"
            # 如果是事务错误,添加更详细的说明
            error_str = str(e)
            if (
                "InFailedSqlTransaction" in error_str
                or "current transaction is aborted" in error_str.lower()
            ):
                error_message = (
                    f"数据库事务错误: {str(e)}(可能是并发冲突或数据库连接问题)"
                )

            return {
                "success": False,
                "file_id": file_id,
                "status": "failed",
                "message": error_message,
            }
