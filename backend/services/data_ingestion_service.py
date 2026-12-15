#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据入库服务(Data Ingestion Service)

v4.12.0新增:
- 统一的数据入库服务,提取ingest_file的核心逻辑
- 复用data_importer函数,不重复实现
- 支持Raw -> Fact -> MV三层数据架构

v4.13.0 DSS架构重构:
- 移除字段映射应用(在 PostgreSQL semantic/api 层完成)
- 移除数据标准化(在 PostgreSQL semantic/api 层完成)
- 移除业务逻辑验证(在 PostgreSQL semantic/api 层完成)
- 移除数据隔离(DSS架构不隔离数据)

职责:
- 文件读取和解析
- 元数据补充(platform_code, shop_id)
- 去重处理(data_hash)
- 数据入库(RawDataImporter写入JSONB格式)
"""

from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pathlib import Path
from datetime import datetime, date
import re
import os
import asyncio

from modules.core.db import CatalogFile
from modules.core.logger import get_logger

# [*] 2026-11-10: 派发 Celery 任务时把发布动作移出 asyncio 事件循环。
from backend.utils.celery_dispatch import dispatch_task
from backend.services.excel_parser import ExcelParser
from backend.services.spreadsheet_header_reader import (
    get_spreadsheet_header_reader,
)
from backend.services.executor_manager import (
    get_executor_manager,
)  # v4.19.0新增:使用统一执行器管理器

# [*] 2026-12 清理:data_importer 的入库函数(stage_*/upsert_*)已统一为 async 实现,
# 本模块不再持有这些导入(此前只 import 未使用,却让读者以为这里能同步调用它们)。
# [*] 2026-12 清理:operational_data_importer 模块无生产调用方,已归档删除。

# [*] v4.6.0 DSS架构:使用RawDataImporter写入JSONB格式
from backend.services.raw_data_importer import get_raw_data_importer
from backend.services.deduplication_service import DeduplicationService
from backend.services.shop_identity_gate_service import (
    evaluate_row_identity_consistency,
    evaluate_shop_identity_gate,
)  # [*] P2-1 入库身份硬门禁
from backend.services.shop_identity_reconciliation_service import (
    RECONCILIATION_ENABLED,
    STATUS_CONVERGED,
    apply_reconciliation,
    collect_row_signals,
    converged_shop_id_value,
    load_identity_index,
    reconcile_identity,
)  # [*] v4.20.0 入库前的行内身份收敛(一行只带一套身份)
from backend.services.currency_extractor import (
    get_currency_extractor,
)  # [*] v4.15.0新增
from backend.services.orders_ingestion_normalizer import (
    extend_orders_deduplication_fields,
    merge_hash_identity_values,
    prepare_orders_rows_for_b_class,
)

# [*] DSS架构:移除验证、标准化、隔离相关导入
# 这些功能在DSS架构下不再使用,数据处理在 PostgreSQL semantic/api 层完成
# from backend.services.data_validator import (
#     validate_orders,
#     validate_product_metrics,
#     validate_services,
#     validate_traffic,
#     validate_analytics,
# )
# from backend.services.enhanced_data_validator import (
#     validate_inventory,
# )
# from backend.services.data_standardizer import standardize_rows
# from backend.services.field_mapping_validator import validate_field_mapping, calculate_mapping_quality_score
# from backend.services.data_importer import quarantine_failed_data

logger = get_logger(__name__)


ORDERS_EXPLICIT_FIELD_MAP = {
    "利润": "profit",
    "利润(RMB)": "profit_rmb",
    "利润（RMB）": "profit_rmb",
    "订单原始金额": "original_amount",
    "订单原始金额(RMB)": "original_amount_rmb",
    "订单原始金额（RMB）": "original_amount_rmb",
    "买家支付": "buyer_payment",
    "买家支付(RMB)": "buyer_payment_rmb",
    "买家支付（RMB）": "buyer_payment_rmb",
    "平台佣金": "platform_commission",
    "平台佣金(RMB)": "platform_commission_rmb",
    "平台佣金（RMB）": "platform_commission_rmb",
    "预估回款金额": "estimated_settlement",
    "预估回款金额(RMB)": "estimated_settlement_rmb",
    "预估回款金额（RMB）": "estimated_settlement_rmb",
}


def _format_sync_stage_error(stage: str, detail: str) -> str:
    return f"数据同步失败:{stage},{detail}"


def resolve_file_identity(file_record: Any) -> str:
    """文件级店铺身份编号。

    优先级：shop_account_id（永不变化，20 个 enabled 店铺账号全部有值） > platform_shop_id > shop_id。
    注意：**店铺账号层 20/20 覆盖 != 文件层覆盖** —— ``public.catalog_files.shop_account_id``
    实测只有 87/460 有值，文件层覆盖要靠 Task 9 补齐。
    三者都拿不到时返回 ``"none"``（与既有 ``file_record.shop_id or "none"`` 语义一致）。

    为什么必须优先用 shop_account_id
    -------------------------------
    ``file_record.shop_id`` 取的是账号级值（如 ``'xihong'``），改名后会变；
    同一份数据改名后再采一次，若用它做 ``data_hash`` 作用域就会重复入库。
    ``shop_account_id`` 是稳定身份编号，改名不影响。
    """
    for attr in ("shop_account_id", "platform_shop_id", "shop_id"):
        value = getattr(file_record, attr, None)
        if not value:
            continue
        normalized = str(value).strip()
        if normalized:
            return normalized
    return "none"


def validate_metric_date_contract(
    *,
    metric_date: Optional[date],
    file_date_from: Optional[date],
    file_date_to: Optional[date],
) -> bool:
    if metric_date is None:
        return True
    if file_date_from and metric_date < file_date_from:
        return False
    if file_date_to and metric_date > file_date_to:
        return False
    return True


def normalize_field_name_for_domain(
    domain: str,
    field_name: str,
    currency_extractor=None,
) -> str:
    if domain and domain.lower() == "inventory":
        return field_name

    def _normalize_orders_ascii_abbreviation(source_field_name: str) -> Optional[str]:
        cleaned = re.sub(r"[(（].*$", "", source_field_name).strip()
        if not cleaned:
            return None

        if re.fullmatch(r"[A-Za-z][A-Za-z0-9\s/_-]*", cleaned):
            ascii_key = re.sub(r"[^A-Za-z0-9]+", "_", cleaned).strip("_").lower()
            return ascii_key or None

        return None

    if (
        domain
        and domain.lower() == "orders"
        and field_name
        in {
            "店铺",
            "店铺名",
            "店铺名称",
            "store_name",
            "store_label_raw",
        }
    ):
        return "store_label_raw"

    if (
        domain
        and domain.lower() == "orders"
        and field_name
        in {
            "站点",
            "site",
        }
    ):
        return "site"

    if (
        domain
        and domain.lower() == "orders"
        and field_name in ORDERS_EXPLICIT_FIELD_MAP
    ):
        return ORDERS_EXPLICIT_FIELD_MAP[field_name]

    if domain and domain.lower() == "orders":
        orders_rmb_match = re.match(
            r"^(.*?)[(（]\s*RMB\s*[)）]\s*$", field_name, flags=re.IGNORECASE
        )
        if orders_rmb_match:
            base_field_name = orders_rmb_match.group(1).strip()
            ascii_key = _normalize_orders_ascii_abbreviation(base_field_name)
            if ascii_key:
                return f"{ascii_key}_rmb"
            extractor = currency_extractor or get_currency_extractor()
            normalized_base_field = extractor.normalize_field_name(base_field_name)
            return f"{normalized_base_field}_rmb"

        ascii_key = _normalize_orders_ascii_abbreviation(field_name)
        if ascii_key:
            return ascii_key

    extractor = currency_extractor or get_currency_extractor()
    return extractor.normalize_field_name(field_name)


def normalize_row_fields_for_domain(
    domain: str,
    row: Dict[str, Any],
    currency_extractor=None,
) -> Dict[str, Any]:
    del domain, currency_extractor
    return dict(row)


def _build_hash_identity_values(
    raw_importer: Any,
    rows: List[Dict[str, Any]],
    field_parse_rules: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    if not field_parse_rules:
        return []

    identity_values: List[Dict[str, Any]] = []
    for row in rows:
        (
            metric_date,
            period_start_date,
            period_end_date,
            period_start_time,
            period_end_time,
        ) = raw_importer._extract_period_dates_by_rules(row, field_parse_rules)
        row_values = {
            key: value
            for key, value in {
                "metric_date": metric_date,
                "period_start_date": period_start_date,
                "period_end_date": period_end_date,
                "period_start_time": period_start_time,
                "period_end_time": period_end_time,
            }.items()
            if value is not None
        }
        identity_values.append(row_values)
    return identity_values


@dataclass
class IngestionHashResult:
    """一次入库的 hash 计算结果(实跑路径的唯一出口)。"""

    rows: List[Dict[str, Any]]
    data_hashes: List[str]
    deduplication_fields: List[str]
    identity_values: List[Dict[str, Any]]
    core_fields_applied: bool


def compute_ingestion_data_hashes(
    *,
    rows: List[Dict[str, Any]],
    deduplication_fields: Optional[List[str]],
    header_bindings: Optional[List[Dict[str, Any]]],
    field_parse_rules: Optional[List[Dict[str, Any]]],
    core_fields: Optional[List[Dict[str, Any]]],
    domain: str,
    sub_domain: Optional[str],
    scope_values: Dict[str, Any],
    raw_importer: Any,
    dedup_service: Any,
) -> IngestionHashResult:
    """按**入库实跑路径**算一批数据的 ``data_hash``。

    为什么要有这个函数
    ----------------
    「口径切换会不会改已入库行的 hash」这个问题, 只能用**和入库完全同一条链**来回答。
    早期版本用回放脚本自己拼字段集合, 与入库路径有三处对不上:

    1. 没传 ``identity_values``(auto-date 身份字段 + orders 身份值);
    2. ``core_fields`` 用推导值, 而入库用的是**版本表里存的清单**;
       ``field_parse_rules`` 也取错了表(variants 而非版本);
    3. 漏了 orders 域的 ``prepare_orders_rows_for_b_class`` 行改写。

    于是「回放结论」不能代表「切开关后的真实结果」⇒ 口径切换前必须重做回放。
    现在入库路径与回放脚本**共用这一个函数**, 结论与实跑天然一致。

    口径开关
    --------
    ``SYNC_CORE_FIELDS_HASH_ENABLED`` 关闭时按旧口径(``deduplication_fields``),
    打开时改由**核心字段清单**驱动取值; 键名保持旧口径 ⇒ 已入库行的 hash 不变。
    """
    from backend.services.deduplication_fields_config import (
        append_auto_date_identity_fields,
        get_deduplication_fields,
    )

    effective_dedup_fields = get_deduplication_fields(
        data_domain=domain,
        template_fields=list(deduplication_fields or []),
        sub_domain=sub_domain,
        header_bindings=header_bindings,
    )
    effective_dedup_fields = append_auto_date_identity_fields(
        effective_dedup_fields,
        field_parse_rules,
    )

    orders_identity_values: List[Dict[str, Any]] = []
    effective_rows = rows
    if (domain or "").lower() == "orders":
        effective_rows, orders_identity_values = prepare_orders_rows_for_b_class(rows)
        effective_dedup_fields = extend_orders_deduplication_fields(
            domain,
            effective_dedup_fields,
        )

    identity_values = _build_hash_identity_values(
        raw_importer,
        effective_rows,
        field_parse_rules,
    )
    identity_values = merge_hash_identity_values(
        identity_values,
        orders_identity_values,
    )

    # [*] 批次 E: 核心字段清单(版本级)。口径切换是**显式开关**(规格 §6.1-4):
    #     默认走旧口径, 打开后才用清单算 hash ⇒ 一键可回退。
    effective_core_fields: Optional[List[Dict[str, Any]]] = None
    if core_fields:
        from backend.services.core_fields_service import core_fields_hash_enabled

        if core_fields_hash_enabled():
            effective_core_fields = list(core_fields)
            logger.info(
                "[Ingest] [*] 批次E: 按核心字段清单计算data_hash "
                f"(核心字段数={len(effective_core_fields)})"
            )
        else:
            logger.info(
                "[Ingest] [*] 批次E: 核心字段清单已提供, 但口径开关未打开"
                "(SYNC_CORE_FIELDS_HASH_ENABLED), 继续用旧口径"
            )

    data_hashes = dedup_service.batch_calculate_data_hash(
        effective_rows,
        deduplication_fields=effective_dedup_fields,
        header_bindings=header_bindings,
        scope_values=scope_values,
        identity_values=identity_values,
        core_fields=effective_core_fields,
    )
    return IngestionHashResult(
        rows=effective_rows,
        data_hashes=list(data_hashes),
        deduplication_fields=list(effective_dedup_fields),
        identity_values=identity_values,
        core_fields_applied=effective_core_fields is not None,
    )


class DataIngestionService:
    """
    数据入库服务(仅支持异步)

    v4.18.2更新:支持 AsyncSession
    v4.19.0更新:移除同步/异步双模式支持,统一为异步架构

    职责:
    - 文件读取和解析
    - 字段映射应用
    - 数据标准化和验证
    - 数据入库(调用data_importer函数)
    - 数据隔离处理
    """

    def __init__(self, db: AsyncSession):
        """
        初始化数据入库服务

        Args:
            db: 异步数据库会话(AsyncSession)
        """
        self.db = db
        # [*] v4.20.0 行内身份收敛用的主数据索引(账号 + 别名), 按实例缓存一次
        self._identity_index_cache = None
        # [*] 统一读表头入口(入库链路与判定链路共用同一套解析规则)
        self._header_reader = get_spreadsheet_header_reader(
            strict_allowed_roots=True,
            log_prefix="Ingest",
            executor_manager_factory=lambda: get_executor_manager(),
        )

    async def _load_identity_index(self):
        """取「账号 + 别名」反查索引(实例级缓存)。

        取不到就返回 ``None`` —— 调用方据此**跳过收敛**(不改数据),
        绝不让一次索引失败把整条入库链路带崩。
        """
        if self._identity_index_cache is not None:
            return self._identity_index_cache
        try:
            self._identity_index_cache = await load_identity_index(self.db)
        except Exception as exc:  # pragma: no cover - 兜底路径
            logger.warning(
                "[Ingest] [v4.20.0] [WARN] 主数据身份索引加载失败, 跳过行内身份收敛: %s",
                exc,
            )
            return None
        return self._identity_index_cache

    def _safe_resolve_path(self, file_path: str) -> str:
        """安全解析文件路径(兼容绝对路径和相对路径)。

        [*] 实现已收敛到 :mod:`backend.services.spreadsheet_header_reader`,
        与判定链路共用同一套解析规则; 这里保留方法名作为**可打桩的接缝**。

        入库链路是严格模式: 路径不在允许根内直接抛错(判定链路默认宽松,
        由 ``DATA_SYNC_STRICT_ALLOWED_ROOTS`` 控制)。
        """
        return self._header_reader.resolve_safe_path(file_path)

    def _resolve_runtime_spreadsheet_path(self, file_path: str) -> str:
        """解析运行时可读的表格路径(必要时产出标准化副本)。

        [*] 统一走 :mod:`backend.services.spreadsheet_header_reader` ——
        与判定链路、治理路由共用同一套「安全路径解析 + 格式归一」规则。
        """
        safe_path = self._safe_resolve_path(file_path)
        return self._header_reader.normalize_runtime_path(safe_path)

    async def ingest_data(
        self,
        file_id: int,
        platform: str,
        domain: str,
        mappings: Dict[str, Any],
        header_row: int = 0,
        task_id: Optional[str] = None,
        extract_images: bool = True,
        header_columns: Optional[
            List[str]
        ] = None,  # [*] v4.6.0 DSS架构:原始表头字段列表
        deduplication_fields: Optional[
            List[str]
        ] = None,  # [*] v4.14.0新增:核心去重字段列表
        header_bindings: Optional[List[Dict[str, Any]]] = None,
        sub_domain: Optional[str] = None,  # [*] v4.14.0新增:子类型
        template_id: Optional[int] = None,
        field_parse_rules: Optional[List[Dict[str, Any]]] = None,
        core_fields: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        数据入库主方法

        Args:
            file_id: 文件ID
            platform: 平台代码
            domain: 数据域(orders/products/inventory/services等)
            mappings: 字段映射字典
            header_row: 表头行(0-based)
            task_id: 同步任务ID
            extract_images: 是否提取图片

        Returns:
            入库结果字典
        """
        try:
            # 1. 获取文件记录
            result = await self.db.execute(
                select(CatalogFile).where(CatalogFile.id == file_id)
            )
            file_record = result.scalar_one_or_none()
            if not file_record:
                raise ValueError(f"文件记录不存在: {file_id}")

            # 2. 从文件记录获取domain(二次确认)
            if not domain and file_record.data_domain:
                domain = file_record.data_domain
                logger.info(f"[Ingest] 从文件记录获取data_domain(二次确认): {domain}")

            logger.info(
                f"[Ingest] 数据域: {domain}, header_row: {header_row} (0-based, Excel第{header_row+1}行)"
            )

            # 3. 检查重复入库(全0文件和空文件)
            if file_record.status == "ingested":
                error_msg = file_record.error_message or ""
                if "[全0数据标识]" in error_msg:
                    return {
                        "success": True,
                        "message": "该文件已识别为全0数据文件,无需重复入库。",
                        "staged": 0,
                        "imported": 0,
                        "amount_imported": 0,
                        "quarantined": 0,
                        "skipped": True,
                        "skip_reason": "all_zero_data_already_processed",
                    }
                elif "[空文件标识]" in error_msg:
                    # [*] v4.15.0新增:检查空文件重复处理
                    return {
                        "success": True,
                        "message": "该文件已识别为空文件(有表头但无数据行),无需重复入库。",
                        "staged": 0,
                        "imported": 0,
                        "amount_imported": 0,
                        "quarantined": 0,
                        "skipped": True,
                        "skip_reason": "empty_file_already_processed",
                    }

            # 4. 读取完整文件
            safe_path = self._resolve_runtime_spreadsheet_path(file_record.file_path)

            # [*] v4.18.2修复:使用 run_in_executor 包装文件系统检查,避免阻塞事件循环
            loop = asyncio.get_running_loop()
            file_exists = await loop.run_in_executor(
                None, lambda: Path(safe_path).exists()
            )
            if not file_exists:
                raise ValueError(f"文件不存在: {file_record.file_path}")

            header_param = None if header_row < 0 else header_row
            logger.info(f"[Ingest] 实际使用的表头行: header_param={header_param}")

            # [*] 统一读表头入口: 入库读出的列与判定链路同源
            header = await self._header_reader.read_columns(
                safe_path,
                header_row=header_param,
                nrows=None,  # 读取完整文件(不限制行数)
            )
            if not header.ok:
                raise ValueError(header.error or "文件读取失败")
            df = header.dataframe

            # [*] v4.18.2修复:使用 run_in_executor 包装文件大小获取,避免阻塞事件循环
            loop = asyncio.get_running_loop()
            file_size_mb = await loop.run_in_executor(
                None, lambda: Path(safe_path).stat().st_size / (1024 * 1024)
            )
            normalization_report = {}
            try:
                df, normalization_report = ExcelParser.normalize_table(
                    df,
                    data_domain=domain or "products",
                    file_size_mb=file_size_mb,  # v4.6.0新增:传入文件大小,大文件只处理关键列
                    source_path=safe_path,
                    header_row=header_row,
                )
                if file_size_mb > 10:
                    logger.info(
                        f"[Ingest] 大文件规范化完成(只处理关键列): {file_size_mb:.2f}MB"
                    )
            except Exception as norm_error:
                logger.warning(
                    f"[Ingest] 规范化失败(使用原始数据): {norm_error}", exc_info=True
                )
                normalization_report = {
                    "filled_columns": [],
                    "filled_rows": 0,
                    "strategy": "none",
                    "error": str(norm_error),
                }

            # 数据清洗
            df.columns = [str(col).strip() for col in df.columns]
            df = df.dropna(how="all")
            df = df.fillna("")

            # 转换为字典列表
            all_rows = df.to_dict("records")
            logger.info(f"[Ingest] 读取完整文件成功: {len(all_rows)}行数据")

            # [*] v4.15.0新增:提前检测空文件(有表头但无数据行)
            if len(all_rows) == 0:
                # 情况:有表头但无数据行
                logger.warning(
                    f"[Ingest] [v4.15.0] 检测到空文件(有表头但无数据行): "
                    f"file_id={file_id}, file_name={file_record.file_name}, "
                    f"表头列数={len(df.columns) if df is not None else 0}"
                )

                # 标记文件状态为已处理(避免重复处理)
                file_record.status = "ingested"
                file_record.error_message = "[空文件标识] 文件有表头但无数据行,无需入库"
                await self.db.commit()

                return {
                    "success": True,  # [*] 改为成功(空文件不是错误,是正常情况)
                    "message": "文件为空:有表头但无数据行,已标记为已处理",
                    "staged": 0,
                    "imported": 0,
                    "amount_imported": 0,
                    "quarantined": 0,
                    "skipped": True,
                    "skip_reason": "empty_file_no_data_rows",
                    "image_extraction_started": False,
                    "normalization_report": (
                        normalization_report
                        if "normalization_report" in locals()
                        else {}
                    ),
                }

            # [*] v4.6.0 DSS架构:优先使用传入的header_columns,否则使用从文件读取的列名
            # [*] v4.16.0修复:始终使用文件原始的列名(包含货币代码)用于追溯
            # 即使传入了归一化的header_columns(来自模板),也要使用文件原始列名
            file_original_columns = list(
                df.columns.tolist()
            )  # 文件原始列名(包含货币代码)
            original_header_columns = (
                file_original_columns  # 始终使用文件原始列名用于追溯
            )

            # [*] DSS架构:跳过字段映射,直接使用原始数据
            # DSS架构原则:数据同步只做数据采集和存储,字段映射在 PostgreSQL semantic/api 层完成
            enhanced_rows = all_rows  # 直接使用原始数据,保留所有原始列名
            logger.info(
                f"[Ingest] [DSS] 跳过字段映射,直接使用原始数据: {len(enhanced_rows)}行,{len(original_header_columns)}个字段"
            )

            # [*] 向后兼容:如果提供了mappings,记录日志但不使用(DSS架构不需要字段映射)
            if mappings:
                logger.info(
                    f"[Ingest] [DSS] 检测到mappings参数({len(mappings)}个),DSS架构将忽略,直接使用原始数据"
                )

            # [*] v4.18.1优化:文件级别检查platform_code和shop_id(减少日志输出)
            # 从file_record获取一次,然后批量应用到所有行
            if file_record:
                # 文件级别确定platform_code
                file_platform_code = file_record.platform_code or platform or "unknown"
                if not file_record.platform_code and not platform:
                    logger.warning(
                        f"[Ingest] [v4.18.1] 文件级别platform_code为空,使用unknown"
                    )

                # 文件级别确定稳定身份编号（spec D14）。
                # 优先级：shop_account_id（永不变化；店铺账号层 20/20 覆盖） > platform_shop_id > shop_id。
                # file_shop_id 会随改名变化，用它做 data_hash 作用域会导致同一份数据重复入库。
                file_shop_account_id = (
                    getattr(file_record, "shop_account_id", None) or None
                )
                file_platform_shop_id = (
                    getattr(file_record, "platform_shop_id", None) or None
                )
                file_shop_id = resolve_file_identity(file_record)
                file_main_account_id = getattr(file_record, "main_account_id", None)
                file_store_name = getattr(file_record, "store_name", None)

                if not file_record.shop_id:
                    logger.info(
                        f"[Ingest] [v4.18.1] 文件级别shop_id为空,稳定身份编号回退为{file_shop_id}"
                        f"(将使用数据库账号主数据进行关联)"
                    )

                # [*] P2-1 入库身份硬门禁: 店铺数据必须带稳定身份戳, 否则拒收。
                # 放在**盖戳之前**, 才能保证「缺戳的数据根本不落库」。
                # 拒收不是错误, 是「等人工补身份」—— 文件会落到 needs_shop 终态,
                # 由调用方(data_sync_service)统一写终态, 这里只负责判定与返回。
                identity_decision = evaluate_shop_identity_gate(
                    file_record=file_record,
                    domain=domain,
                    rows=enhanced_rows,
                )
                if not identity_decision.allowed:
                    logger.error(
                        f"[Ingest] [P2-1] 身份门禁拒收: file_id={file_id}, "
                        f"file_name={getattr(file_record, 'file_name', None)}, "
                        f"reason={identity_decision.skip_reason}, "
                        f"detail={identity_decision.detail}"
                    )
                    return {
                        "success": False,
                        "message": identity_decision.message,
                        "staged": 0,
                        "imported": 0,
                        "amount_imported": 0,
                        "quarantined": 0,
                        "skipped": True,
                        "skip_reason": identity_decision.skip_reason,
                        "identity_blocked": True,
                        "image_extraction_started": False,
                        "normalization_report": (
                            normalization_report
                            if "normalization_report" in locals()
                            else {}
                        ),
                    }

                # 批量应用到所有行(静默处理,不逐行输出日志)
                for row in enhanced_rows:
                    if not row.get("platform_code"):
                        row["platform_code"] = file_platform_code
                    if not row.get("shop_id"):
                        row["shop_id"] = file_shop_id
                    if file_main_account_id and not row.get("main_account_id"):
                        row["main_account_id"] = file_main_account_id
                    if file_shop_account_id and not row.get("shop_account_id"):
                        row["shop_account_id"] = file_shop_account_id
                    if file_store_name and not row.get("store_name"):
                        row["store_name"] = file_store_name
                    if file_platform_shop_id and not row.get("platform_shop_id"):
                        row["platform_shop_id"] = file_platform_shop_id

            # [*] DSS架构:跳过数据标准化,保留原始数据
            # DSS架构原则:数据同步只做数据采集和存储,数据标准化在 PostgreSQL semantic/api 层完成
            # 如果需要数据类型转换,应在 PostgreSQL semantic/api 层通过标准化逻辑处理
            logger.info(f"[Ingest] [DSS] 跳过数据标准化,保留原始数据格式")
            # enhanced_rows 保持不变,直接使用原始数据

            # [*] DSS架构:移除特殊处理,保留原始数据
            # DSS架构原则:不修改原始数据,所有数据处理在 PostgreSQL semantic/api 层完成
            # 如果需要metric_date,应在 PostgreSQL semantic/api 层通过标准化逻辑处理
            logger.info(f"[Ingest] [DSS] 跳过特殊处理,保留原始数据完整性")

            # [*] DSS架构:跳过数据验证,直接使用所有数据
            # DSS架构原则:数据同步只做去重和入库,不做业务逻辑验证
            # 业务逻辑验证应在 PostgreSQL semantic/api 层完成
            logger.info(
                f"[Ingest] [DSS] 跳过数据验证,所有{len(enhanced_rows)}行数据将直接进入去重和入库流程"
            )
            validation_result = {
                "errors": [],
                "warnings": [],
                "ok_rows": len(enhanced_rows),
                "total": len(enhanced_rows),
            }
            quarantined_count = 0  # DSS架构下不隔离数据

            # [*] DSS架构:使用所有数据(不筛选)
            valid_rows = enhanced_rows  # 直接使用所有数据,不做验证筛选

            # 11. 数据入库(使用RawDataImporter写入JSONB格式)[*] v4.6.0 DSS架构
            # [*] v4.12.2增强:添加数据丢失追踪日志
            logger.info(
                f"[Ingest] [DSS] 数据入库开始: file_id={file_id}, 总行数={len(valid_rows)}(DSS架构:跳过验证,所有数据入库)"
            )

            staged = 0
            imported = 0
            amount_imported = 0
            raw_import_error = None

            if not task_id:
                task_id = f"single_file_{file_id}"

            if valid_rows:
                # [*] v4.6.0 DSS架构:使用RawDataImporter写入JSONB格式(保留原始中文表头)
                try:
                    # 获取RawDataImporter和DeduplicationService实例
                    raw_importer = get_raw_data_importer(self.db)
                    dedup_service = DeduplicationService(self.db)
                    if file_record:
                        setattr(
                            raw_importer,
                            "file_date_from",
                            getattr(file_record, "date_from", None),
                        )
                        setattr(
                            raw_importer,
                            "file_date_to",
                            getattr(file_record, "date_to", None),
                        )
                    setattr(raw_importer, "header_bindings", header_bindings or [])
                    raw_importer.field_parse_rules = field_parse_rules

                    # 获取granularity(从file_record或默认daily)
                    granularity = getattr(file_record, "granularity", None) or "daily"

                    # [*] 计算data_hash: 走**实跑路径的公共函数**
                    #     (口径字段集合 / identity_values / orders 行改写 / 批次E 开关
                    #      全部在同一处, 回放脚本也调它 ⇒ 结论与实跑同源)
                    logger.info(
                        f"[Ingest] [DSS] 开始计算data_hash: {len(valid_rows)}行"
                    )
                    hash_scope_values = {
                        "platform_code": (
                            file_platform_code
                            if "file_platform_code" in locals()
                            else platform
                        ),
                        "shop_account_id": (
                            file_shop_account_id
                            if "file_shop_account_id" in locals()
                            else None
                        ),
                        "platform_shop_id": (
                            file_platform_shop_id
                            if "file_platform_shop_id" in locals()
                            else None
                        ),
                        "shop_id": file_shop_id if "file_shop_id" in locals() else None,
                        "data_domain": domain,
                        "granularity": granularity,
                        "sub_domain": sub_domain,
                    }
                    hash_result = compute_ingestion_data_hashes(
                        rows=valid_rows,
                        deduplication_fields=deduplication_fields,
                        header_bindings=getattr(raw_importer, "header_bindings", None),
                        field_parse_rules=field_parse_rules,
                        core_fields=core_fields,
                        domain=domain,
                        sub_domain=sub_domain,
                        scope_values=hash_scope_values,
                        raw_importer=raw_importer,
                        dedup_service=dedup_service,
                    )
                    valid_rows = hash_result.rows
                    final_deduplication_fields = hash_result.deduplication_fields
                    hash_identity_values = hash_result.identity_values
                    data_hashes = hash_result.data_hashes
                    if final_deduplication_fields:
                        logger.info(
                            f"[Ingest] [v4.14.0] 使用核心字段计算data_hash: {final_deduplication_fields} "
                            f"(数据行数={len(valid_rows)})"
                        )
                    else:
                        logger.warning(
                            f"[Ingest] [v4.14.0] [WARN] 未配置核心字段,使用所有业务字段计算data_hash "
                            f"(数据行数={len(valid_rows)})"
                        )
                    # [*] 批次 F-1/F-2: 落库列收窄。
                    #     只为**核心字段**建物理列, 其余字段只进 raw_data JSONB
                    #     (规格 §4 步骤 8: 「消除每个业务字段存两份」)。
                    #
                    #     与批次 E 的 hash 开关**相互独立**: hash 管「指纹怎么算」,
                    #     这里管「落哪些物理列」。
                    #
                    # 2026-11-14: 业务物理列通路**宣告弃用**(没有外部系统直查)
                    #     ⇒ 默认**不建任何业务物理列**, 业务字段只存 raw_data。
                    #     决策集中在 core_fields_service.effective_storage_columns()
                    #     (None=旧行为全建 / []=一列都不建 / [...] = 只建这些列)。
                    #
                    #     清单为空 ⇒ 不收窄(保持旧行为), 避免空配置把数据搞丢。
                    effective_core_columns = None
                    if core_fields:
                        from backend.services.core_fields_service import (
                            effective_storage_columns,
                        )

                        effective_core_columns = effective_storage_columns(core_fields)
                        if effective_core_columns == []:
                            logger.info(
                                "[Ingest] [*] 物理列通路已废弃: 业务字段只存 raw_data, "
                                "不建任何业务物理列"
                            )
                        elif effective_core_columns is None:
                            logger.warning(
                                "[Ingest] [*] 批次F: 保持旧行为(不收窄建列), 避免空配置丢数据"
                            )
                        else:
                            logger.info(
                                "[Ingest] [*] 批次F: 只为核心字段建物理列 "
                                f"(核心列数={len(effective_core_columns)})"
                            )
                    logger.info(
                        f"[Ingest] [DSS] data_hash计算完成: {len(data_hashes)}个哈希"
                    )

                    # 准备header_columns(原始表头字段列表)
                    # [*] v4.6.0 DSS架构:使用原始表头字段列表(保留中文表头)
                    # [*] v4.16.0修复:始终使用文件原始列名(包含货币代码)用于追溯和货币代码提取
                    # 注意:original_header_columns在函数作用域中定义,可以直接访问
                    header_columns_for_storage = original_header_columns  # 用于保存到数据库(原始列名,包含货币代码)
                    if not header_columns_for_storage and valid_rows:
                        # 如果无法获取原始表头,从第一行数据获取键(作为兜底)
                        header_columns_for_storage = list(valid_rows[0].keys())
                        logger.warning(
                            f"[Ingest] [DSS] 无法获取原始表头,使用数据键作为header_columns"
                        )

                    # [*] v4.15.0新增:货币代码提取和字段名归一化
                    currency_extractor = get_currency_extractor()
                    normalized_rows = []
                    currency_codes = []

                    for row in valid_rows:
                        # 归一化字段名(移除货币代码部分)
                        normalized_row = normalize_row_fields_for_domain(
                            domain=domain,
                            row=row,
                            currency_extractor=currency_extractor,
                        )
                        normalized_rows.append(normalized_row)

                        # [*] v4.16.0修复:提取货币代码时使用文件原始列名(row.keys()),而不是归一化的header_columns
                        # 原因:归一化的header_columns已经移除了货币代码,无法提取
                        # 使用 row.keys() 获取文件原始的字段名(包含货币代码)
                        currency_code = currency_extractor.extract_currency_from_row(
                            row,
                            header_columns=None,  # [*] 修复:传入None,让方法使用row.keys()(原始字段名)
                        )
                        currency_codes.append(currency_code)

                    logger.info(
                        f"[Ingest] [v4.15.0] 货币代码提取完成: "
                        f"提取到{sum(1 for c in currency_codes if c)}个货币代码,"
                        f"字段名归一化完成: {len(normalized_rows)}行"
                    )

                    # ------------------------------------------------------------
                    # [*] v4.20.0 入库前的「行内身份收敛」
                    #
                    # 采集侧算错平台店铺编号时, 一行会同时带着「别的店的编号」和
                    # 「本店的标签」⇒ 语义层把它当两路独立候选去计数 ⇒ 候选数 2
                    # ⇒ 整行落 unknown(2026-11 实测 1,946 行矛盾, 8,409 UV 从看板消失)。
                    #
                    # 这里先把归属账号定下来(**账号章权威** —— 行内
                    # raw_data['shop_account_id'] 是文件级盖章, 改名不变、跨平台一致、
                    # 采集器写不坏; 语义层候选池 2026-11-06 起也是它 priority 1),
                    # 再把行内的身份键统一改写成该账号在
                    # core.shop_accounts 里的登记值 ⇒ 行内只剩一套身份。
                    #
                    # ⚠️ 权威口径的 SSOT:
                    #    modules/core/shop_identity_ssot.py(《店铺身份唯一台账声明》)
                    #    ⇒ 收敛顺序必须与它、与语义层候选池**三处一致**,
                    #      否则同一行在入库侧与语义层会解析到不同的账号。
                    #
                    # 实测: 2026-11 开发库有 **1,946 行**「行内编号指向 A、标签指向 B」
                    # 的矛盾行(analytics 18 / products 1,909 / services 19),
                    # 收敛后语义层候选数由 2 变 1。
                    #
                    # ⚠️ 只改身份键, 业务字段一个都不动;
                    # ⚠️ data_hash 的作用域取文件级值, 收敛不影响它 ⇒ 重采不重复入库。
                    # ------------------------------------------------------------
                    reconciled_shop_id = (
                        getattr(file_record, "shop_id", None) if file_record else None
                    )
                    if RECONCILIATION_ENABLED and normalized_rows:
                        identity_index = await self._load_identity_index()
                        if identity_index is None:
                            logger.warning(
                                "[Ingest] [v4.20.0] [WARN] 无主数据身份索引, "
                                "跳过行内身份收敛(不改任何身份键)"
                            )
                        else:
                            reconcile_platform = (
                                file_platform_code
                                if "file_platform_code" in locals()
                                else platform
                            )
                            converged_values: set[str] = set()
                            converged_rows = 0
                            conflict_rows = 0
                            unresolved_rows = 0
                            for row_index, row in enumerate(normalized_rows):
                                result = reconcile_identity(
                                    identity_index,
                                    platform_code=reconcile_platform,
                                    signals=collect_row_signals(row),
                                )
                                if result.status == STATUS_CONVERGED:
                                    normalized_rows[row_index] = apply_reconciliation(
                                        row, result
                                    )
                                    converged_rows += 1
                                    converged_values.add(
                                        converged_shop_id_value(
                                            result.identity,
                                            fallback=str(row.get("shop_id") or ""),
                                        )
                                    )
                                elif result.conflict_signals:
                                    conflict_rows += 1
                                else:
                                    unresolved_rows += 1

                            if len(converged_values) == 1:
                                reconciled_shop_id = converged_values.pop()
                            elif len(converged_values) > 1:
                                logger.warning(
                                    "[Ingest] [v4.20.0] [WARN] 同一文件收敛出多个店铺身份(%s), "
                                    "shop_id 列保持文件级原值",
                                    sorted(converged_values),
                                )
                            logger.info(
                                "[Ingest] [v4.20.0] 行内身份收敛完成: 收敛=%d, 冲突=%d, 未定=%d, shop_id=%s",
                                converged_rows,
                                conflict_rows,
                                unresolved_rows,
                                reconciled_shop_id,
                            )

                            # ------------------------------------------------------------
                            # [*] v4.20.0 收敛之后的行内身份复核(兜底)
                            #
                            # 收敛可能被关掉(SHOP_IDENTITY_RECONCILIATION_ENABLED=0)
                            # 或因主数据索引加载失败而跳过 ⇒ 这里再核一次
                            # 「行内编号 == 主数据登记编号」。
                            #
                            # ⚠️ 只报告、不拒收: 主数据没登记编号的平台(TikTok)没有基准,
                            #    硬拒收会把整批正常数据打进 needs_shop。
                            # ------------------------------------------------------------
                            account_numbers = {
                                identity.shop_account_id: identity.platform_shop_id
                                for identities in identity_index.by_shop_account_id.values()
                                for identity in identities
                                if identity.platform_shop_id
                            }
                            consistency = evaluate_row_identity_consistency(
                                normalized_rows, account_numbers
                            )
                            if consistency.inconsistent_rows:
                                logger.error(
                                    "[Ingest] [v4.20.0] [ERROR] 收敛后仍有 %d/%d 行的编号与主数据登记不符: %s",
                                    consistency.inconsistent_rows,
                                    consistency.checked_rows,
                                    list(consistency.samples),
                                )
                            else:
                                logger.info(
                                    "[Ingest] [v4.20.0] 行内身份复核通过: 核对 %d 行, 0 行不一致",
                                    consistency.checked_rows,
                                )
                    logger.info(
                        "[Ingest] raw import date context: file_id=%s, date_from=%s, date_to=%s, field_parse_rules=%s",
                        file_id,
                        (
                            getattr(file_record, "date_from", None)
                            if file_record
                            else None
                        ),
                        getattr(file_record, "date_to", None) if file_record else None,
                        len(field_parse_rules or []),
                    )

                    # 批量插入(使用RawDataImporter)
                    # [*] v4.16.0更新:获取sub_domain(services域必须提供)
                    sub_domain_value = sub_domain
                    if (
                        not sub_domain_value
                        and file_record
                        and hasattr(file_record, "sub_domain")
                    ):
                        sub_domain_value = file_record.sub_domain

                    # [*] v4.16.0修复:services域必须提供sub_domain,否则抛出详细错误
                    if domain.lower() == "services" and not sub_domain_value:
                        file_name = (
                            file_record.file_name if file_record else f"文件{file_id}"
                        )
                        error_msg = (
                            f"services域必须提供sub_domain参数(ai_assistant或agent),"
                            f"但文件{file_name}({file_id})的sub_domain为空。"
                            f"请检查catalog_files表中的sub_domain字段或模板配置。"
                        )
                        logger.error(f"[Ingest] [ERROR] {error_msg}")
                        raise ValueError(error_msg)

                    table_name_suffix = f"{domain}_{granularity}"
                    if sub_domain_value:
                        table_name_suffix = f"{domain}_{sub_domain_value}_{granularity}"
                    logger.info(
                        f"[Ingest] [DSS] 开始批量插入到fact_raw_data_{table_name_suffix}表"
                    )

                    # [*] v4.16.0修复:准备归一化的header_columns用于动态列管理
                    # 动态列应该使用归一化的列名(不包含货币代码),避免创建重复的列
                    normalized_header_columns = list(header_columns_for_storage)

                    # [*] v4.17.0修复:优先使用file_record.platform_code,确保表名正确
                    # 如果platform_code为空,会导致表名错误(如fact__inventory_snapshot)
                    platform_code_for_table = platform
                    if file_record and file_record.platform_code:
                        platform_code_for_table = file_record.platform_code
                    elif (
                        not platform_code_for_table
                        or platform_code_for_table.strip() == ""
                    ):
                        # 如果platform_code为空,使用"unknown"作为默认值
                        platform_code_for_table = "unknown"
                        logger.warning(
                            f"[Ingest] [v4.17.0] [WARN] platform_code为空,使用默认值: unknown "
                            f"(file_id={file_id}, file_name={file_record.file_name if file_record else 'unknown'}, "
                            f"platform_param={platform})"
                        )

                    # [*] v4.19.0更新:统一使用异步操作
                    import_result = await raw_importer.async_batch_insert_raw_data(
                        rows=normalized_rows,  # [*] v4.15.0更新:使用归一化后的数据(字段名不含货币代码)
                        data_hashes=data_hashes,
                        data_domain=domain,
                        granularity=granularity,
                        platform_code=platform_code_for_table,  # [*] v4.17.0修复:使用正确的platform_code
                        shop_id=reconciled_shop_id,
                        file_id=file_id,
                        header_columns=normalized_header_columns,  # [*] v4.16.0修复:使用归一化的header_columns用于动态列管理(避免创建重复列)
                        currency_codes=currency_codes,  # [*] v4.15.0新增:货币代码列表
                        sub_domain=sub_domain_value,  # [*] v4.16.0新增:子类型(services域必须提供)
                        original_header_columns=header_columns_for_storage,  # [*] v4.16.0新增:原始header_columns(包含货币代码,用于保存到数据库)
                        template_id=template_id,
                        file_date_from=(
                            getattr(file_record, "date_from", None)
                            if file_record
                            else None
                        ),
                        file_date_to=(
                            getattr(file_record, "date_to", None)
                            if file_record
                            else None
                        ),
                        field_parse_rules=field_parse_rules,
                        header_bindings=header_bindings or [],
                        # [*] 批次 F-1/F-2: 只为核心字段建列 + 只为核心列写值
                        core_columns=effective_core_columns,
                    )

                    # [*] v4.15.0修改:处理新的返回值格式(字典)
                    if isinstance(import_result, dict):
                        imported = import_result.get("inserted", 0) + import_result.get(
                            "updated", 0
                        )
                        updated = import_result.get("updated", 0)
                        skipped = import_result.get("skipped", 0)

                        if updated > 0:
                            logger.info(
                                f"[Ingest] [DSS] [v4.15.0] UPSERT策略完成: "
                                f"新插入={import_result.get('inserted', 0)}行, "
                                f"更新={updated}行, "
                                f"总计={imported}行(表=fact_raw_data_{domain}_{granularity})"
                            )
                        else:
                            logger.info(
                                f"[Ingest] [DSS] 批量插入完成: "
                                f"插入={import_result.get('inserted', 0)}行, "
                                f"跳过={skipped}行, "
                                f"总计={imported}行(表=fact_raw_data_{domain}_{granularity})"
                            )
                    else:
                        # 兼容旧格式(整数)
                        imported = import_result
                        updated = 0
                        skipped = 0
                        logger.info(
                            f"[Ingest] [DSS] 批量插入完成: {imported}行成功(表=fact_raw_data_{domain}_{granularity})"
                        )

                    # [*] 添加行数验证:验证导入行数与源文件行数匹配
                    if len(valid_rows) > 0:
                        loss_rate = (len(valid_rows) - imported) / len(valid_rows)
                        if loss_rate > 0.05:  # 超过5%的数据丢失
                            logger.warning(
                                f"[Ingest] [WARN] 警告:检测到显著数据丢失！"
                                f"源文件行数={len(valid_rows)}, "
                                f"导入行数={imported}, "
                                f"丢失率={loss_rate:.2%} "
                                f"(可能原因:核心字段配置不正确导致所有行产生相同的hash)"
                            )
                        elif imported == 1 and len(valid_rows) > 1:
                            logger.error(
                                f"[Ingest] [FAIL] 严重错误:只导入了1行,但源文件有{len(valid_rows)}行！"
                                f"这可能是因为所有行的data_hash都相同,导致去重失败。"
                                f"请检查核心字段配置是否正确。"
                            )

                    # staged等于imported(DSS架构不再需要Staging层)
                    staged = imported

                    # [*] v4.15.0新增:保存updated和skipped信息到结果中
                    # [*] v4.16.0修复:检查import_result是否存在(避免变量作用域错误)
                    if "import_result" in locals() and isinstance(import_result, dict):
                        import_stats = {
                            "inserted": import_result.get("inserted", 0),
                            "updated": import_result.get("updated", 0),
                            "skipped": import_result.get("skipped", 0),
                        }
                    else:
                        # import_result不存在或不是字典格式,使用默认值
                        import_stats = {
                            "inserted": imported if "imported" in locals() else 0,
                            "updated": 0,
                            "skipped": 0,
                        }

                    # [*] v4.15.0新增:构建详细消息
                    # [*] v4.16.0更新:所有数据域都使用UPSERT策略,优先显示更新消息
                    if import_stats["updated"] > 0:
                        if import_stats["inserted"] > 0:
                            message = (
                                f"数据同步完成:新插入{import_stats['inserted']}行,"
                                f"更新{import_stats['updated']}行(UPSERT策略)"
                            )
                        else:
                            message = (
                                f"数据同步完成:所有{import_stats['updated']}行数据都已存在,"
                                f"已更新{import_stats['updated']}行(UPSERT策略)"
                            )
                    elif import_stats["inserted"] > 0:
                        message = f"数据同步完成:新插入{import_stats['inserted']}行"
                    elif import_stats["skipped"] > 0:
                        # [*] v4.16.0更新:UPSERT策略下不应该有skipped,但保留兼容性
                        message = (
                            f"数据同步完成:插入{import_stats['inserted']}行,"
                            f"跳过{import_stats['skipped']}行(重复数据)"
                        )
                    else:
                        message = f"数据入库成功:暂存{staged}行,入库{imported}行(DSS架构:跳过验证,所有数据入库)"

                    # [*] v4.18.2移除:订单金额维度表功能已移除
                    # 原因:DSS架构下,数据已完整存储在 b_class.fact_raw_data_orders_* 表的 JSONB 字段中
                    # 货币代码已提取到 currency_code 系统字段,字段名已归一化
                    # 数据标准化应在 PostgreSQL semantic/api 层完成,该表属于"只写不读"的冗余数据
                    # 如需订单金额统计,请通过 PostgreSQL dashboard 查询链路读取 b_class.fact_raw_data_orders_* 表

                except Exception as e:
                    logger.error(
                        f"[Ingest] [DSS] RawDataImporter入库失败: {e}", exc_info=True
                    )
                    # 如果RawDataImporter失败,记录错误但不抛出异常(让后续流程继续)
                    imported = 0
                    staged = 0
                    raw_import_error = str(e)
                    import_result = (
                        None  # [*] v4.16.0修复:确保import_result被定义,避免后续访问错误
                    )

                    return {
                        "success": False,
                        "message": _format_sync_stage_error(
                            "raw_storage", raw_import_error
                        ),
                        "staged": 0,
                        "imported": 0,
                        "amount_imported": 0,
                        "quarantined": 0,
                        "skipped": False,
                        "import_stats": {
                            "inserted": 0,
                            "updated": 0,
                            "skipped": 0,
                        },
                        "image_extraction_started": False,
                        "normalization_report": normalization_report,
                    }

            # 12. 更新文件状态
            try:
                # [*] DSS架构:不再有验证错误,所有数据都成功入库
                file_record.status = "ingested"

                try:
                    setattr(file_record, "last_processed_at", datetime.now())
                except Exception:
                    file_record.last_processed = datetime.now()

                await self.db.commit()
            except Exception as commit_error:
                # [*] 修复:处理数据库事务回滚问题
                logger.error(
                    f"[Ingest] 更新文件状态失败: {commit_error}", exc_info=True
                )
                try:
                    await self.db.rollback()
                    # 重新查询文件记录并更新
                    result = await self.db.execute(
                        select(CatalogFile).where(CatalogFile.id == file_id)
                    )
                    file_record = result.scalar_one_or_none()
                    if file_record:
                        # [*] DSS架构:不再有验证错误,所有数据都成功入库
                        file_record.status = "ingested"
                        try:
                            setattr(file_record, "last_processed_at", datetime.now())
                        except Exception:
                            file_record.last_processed = datetime.now()
                        await self.db.commit()
                except Exception as retry_error:
                    logger.error(
                        f"[Ingest] 重试更新文件状态失败: {retry_error}", exc_info=True
                    )
                    await self.db.rollback()

            # 13. 异步提取图片(可选)
            #
            # [*] 2026-11-09: 这里原先有两个真实缺陷, 一并修掉:
            #   1) ``except (ImportError, Exception)`` 会吃掉**所有**异常, 使紧随其后的
            #      ``except Exception`` 永远不会执行 —— 那是死代码, 两种日志分支其实只有一条生效。
            #   2) 派发**失败**时却把 ``image_extraction_started`` 置 True, 语义正好相反:
            #      调用方据此对外回「图片提取 processing」, 但实际上任务根本没派出去。
            #      现在只有**真的派发成功**才置 True, 失败即保持 False(对外显示 skipped)。
            image_extraction_started = False
            if extract_images and imported > 0:
                try:
                    from backend.tasks.image_extraction import (
                        extract_product_images_task,
                    )

                    # [*] 2026-11-10: 走 dispatch_task 发布, 不阻塞事件循环
                    await dispatch_task(
                        extract_product_images_task,
                        kwargs={
                            "file_id": file_id,
                            "file_path": file_record.file_path,
                            "platform_code": platform,
                            "shop_id": file_record.shop_id or "unknown",
                        },
                    )
                    # 只有派发成功才标记为「已启动」
                    image_extraction_started = True
                except ImportError:
                    # Celery 未安装/任务模块缺失 —— 不影响主流程
                    logger.warning(
                        "[Ingest] Celery未配置,图片提取任务跳过(同步模式下可手动调用)"
                    )
                except Exception as img_err:
                    # 捕获所有异常(包括Redis连接错误),不影响主流程。
                    # 注意: 这里不能把 image_extraction_started 置 True ——
                    # 任务没派出去, 对外必须如实显示「未启动」。
                    error_type = type(img_err).__name__
                    if (
                        "OperationalError" in error_type
                        or "ConnectionError" in error_type
                    ):
                        logger.warning(
                            f"[数据入库] Redis/Celery连接失败({error_type}),跳过图片提取任务"
                        )
                    else:
                        logger.warning(f"[Ingest] 图片提取任务提交失败: {img_err}")

            # 14. 触发DATA_INGESTED事件(数据流转流程自动化)
            if imported > 0:
                try:
                    from backend.utils.events import DataIngestedEvent
                    from backend.services.event_listeners import event_listener
                    from backend.services.platform_table_manager import (
                        PlatformTableManager,
                    )

                    table_manager = PlatformTableManager(self.db)
                    source_table_name = table_manager.get_table_name(
                        platform=platform_code_for_table,
                        data_domain=domain,
                        sub_domain=sub_domain_value,
                        granularity=granularity,
                    )

                    event = DataIngestedEvent(
                        file_id=file_id,
                        platform_code=platform_code_for_table,
                        data_domain=domain,
                        sub_domain=sub_domain_value,
                        granularity=granularity,
                        source_table_name=source_table_name,
                        row_count=imported,
                    )
                    await event_listener.handle_data_ingested_async(event)
                    logger.info(
                        f"[Ingest] 已触发DATA_INGESTED事件: domain={domain}, rows={imported}"
                    )
                except Exception as event_err:
                    # 事件触发失败不影响主流程
                    logger.warning(f"[Ingest] 触发DATA_INGESTED事件失败: {event_err}")

            # 15. 返回结果
            # [*] v4.15.0修复:区分"空文件"和"全部重复"的情况
            # 注意:空文件应该在上面的提前检测中已经处理,这里是兜底检测
            if imported == 0 and staged == 0:
                # 检查是否是空文件(兜底检测,正常情况下不应该到达这里)
                if not valid_rows or len(valid_rows) == 0:
                    # 空文件:标记为已处理(避免重复处理)
                    logger.warning(
                        f"[Ingest] [v4.15.0] 兜底检测:发现空文件(应该在提前检测中处理): "
                        f"file_id={file_id}, file_name={file_record.file_name if file_record else 'unknown'}"
                    )

                    if file_record:
                        file_record.status = "ingested"
                        file_record.error_message = "[空文件标识] 文件为空,无数据可入库"
                        await self.db.commit()

                    # [*] v4.15.0修改:空文件返回成功(不是错误)
                    return {
                        "success": True,  # [*] 改为成功(空文件不是错误)
                        "message": "文件为空:无数据可入库,已标记为已处理",
                        "staged": 0,
                        "imported": 0,
                        "source_rows": 0,  # [*] 2026-12-15:空文件没有数据行
                        "amount_imported": 0,
                        "quarantined": 0,
                        "skipped": True,
                        "skip_reason": "empty_file_no_data",
                        "image_extraction_started": False,
                        "normalization_report": normalization_report,
                    }
                else:
                    # [*] v4.16.0修复:有数据但入库0行的情况
                    # 在UPSERT策略下,即使所有数据都是重复的,也应该更新它们
                    # 如果imported == 0,可能是import_result格式问题,需要检查import_stats
                    # [*] v4.16.0修复:检查import_result是否存在(避免变量作用域错误)
                    if "import_result" in locals() and isinstance(import_result, dict):
                        # 如果import_result是字典,应该已经有import_stats了
                        # 这种情况不应该到达这里,因为imported = inserted + updated
                        # 但如果到达这里,说明可能是异常情况
                        updated_count = import_result.get("updated", 0)
                        inserted_count = import_result.get("inserted", 0)

                        if updated_count > 0:
                            # UPSERT策略:有更新,显示更新消息
                            logger.info(
                                f"[Ingest] [v4.16.0] UPSERT策略:所有{len(valid_rows)}行数据都已存在,"
                                f"已更新{updated_count}行(新插入{inserted_count}行)"
                            )
                            return {
                                "success": True,
                                "message": f"数据同步完成:所有{len(valid_rows)}行数据都已存在,已更新{updated_count}行",
                                "staged": updated_count + inserted_count,
                                "imported": updated_count + inserted_count,
                                "source_rows": len(
                                    valid_rows
                                ),  # [*] 2026-12-15:源文件解析行数
                                "amount_imported": 0,
                                "quarantined": 0,
                                "skipped": False,  # [*] v4.16.0修复:UPSERT策略下不应该标记为跳过
                                "import_stats": {
                                    "inserted": inserted_count,
                                    "updated": updated_count,
                                    "skipped": 0,
                                },
                                "image_extraction_started": False,
                                "normalization_report": normalization_report,
                            }
                        else:
                            # 异常情况:有数据但updated和inserted都是0
                            logger.warning(
                                f"[Ingest] [v4.16.0] [WARN] 异常情况:有{len(valid_rows)}行数据,"
                                f"但imported=0, updated={updated_count}, inserted={inserted_count}"
                            )
                            return {
                                "success": True,
                                "message": f"数据同步完成:所有{len(valid_rows)}行数据都已存在,已更新0行(异常情况)",
                                "staged": 0,
                                "imported": 0,
                                # [*] 2026-12-15: 源文件行数仍要报出来,
                                #     否则这批行会从行数对账里凭空消失。
                                "source_rows": len(valid_rows),
                                "amount_imported": 0,
                                "quarantined": 0,
                                # [*] 2026-12-15: 读到数据却一行没进库 = 全部被去重挡下,
                                #     必须标成「跳过」, 否则会被算成「成功」。
                                "skipped": True,
                                "import_stats": {
                                    "inserted": inserted_count,
                                    "updated": updated_count,
                                    "skipped": len(valid_rows),
                                },
                                "image_extraction_started": False,
                                "normalization_report": normalization_report,
                            }
                    elif "import_result" in locals() and import_result is not None:
                        # [*] v4.16.0修复:import_result不是字典格式(旧格式兼容,但排除None)
                        # 在UPSERT策略下,这种情况不应该发生,但为了兼容性保留
                        # 注意:只有当import_result不是None时才处理(None表示异常,已在上面处理)
                        logger.warning(
                            f"[Ingest] [v4.16.0] [WARN] import_result不是字典格式(旧格式): "
                            f"type={type(import_result)}, value={import_result}"
                        )
                        # [*] v4.16.0更新:在UPSERT策略下,即使import_result是旧格式(整数),
                        # 也应该假设数据被更新了,而不是跳过
                        from backend.services.deduplication_fields_config import (
                            get_deduplication_strategy,
                        )

                        strategy = get_deduplication_strategy(domain)
                        if strategy == "UPSERT":
                            # UPSERT策略:假设所有数据都被更新了
                            logger.info(
                                f"[Ingest] [v4.16.0] UPSERT策略(旧格式兼容):"
                                f"所有{len(valid_rows)}行数据都已存在,假设已更新"
                            )
                            return {
                                "success": True,
                                "message": f"数据同步完成:所有{len(valid_rows)}行数据都已存在,已更新{len(valid_rows)}行",
                                "staged": len(valid_rows),
                                "imported": len(valid_rows),
                                "source_rows": len(
                                    valid_rows
                                ),  # [*] 2026-12-15:源文件解析行数
                                "amount_imported": 0,
                                "quarantined": 0,
                                "skipped": False,  # [*] v4.16.0修复:UPSERT策略下不应该标记为跳过
                                "import_stats": {
                                    "inserted": 0,
                                    "updated": len(valid_rows),
                                    "skipped": 0,
                                },
                                "image_extraction_started": False,
                                "normalization_report": normalization_report,
                            }
                        else:
                            # INSERT策略:跳过重复数据(旧逻辑,保留兼容性)
                            logger.info(
                                f"[Ingest] [OK] 所有数据都已存在(重复数据),已跳过: "
                                f"准备入库{len(valid_rows)}行,实际入库0行(全部重复,这是正常情况)"
                            )
                            return {
                                "success": True,
                                "message": f"数据同步完成:所有{len(valid_rows)}行数据都已存在,已跳过重复数据",
                                "staged": 0,
                                "imported": 0,
                                # [*] 2026-12-15: 全部重复被挡下时, 源文件行数仍要报出来,
                                #     否则这批行会从行数对账里凭空消失(source_rows > imported)。
                                "source_rows": len(valid_rows),
                                "amount_imported": 0,
                                "quarantined": 0,
                                "skipped": True,
                                "import_stats": {
                                    "inserted": 0,
                                    "updated": 0,
                                    "skipped": len(valid_rows),
                                },
                                "image_extraction_started": False,
                                "normalization_report": normalization_report,
                            }
                    else:
                        # [*] v4.16.0修复:import_result不存在的情况(异常发生在batch_insert_raw_data之前)
                        logger.error(
                            f"[Ingest] [v4.16.0] [WARN] 严重错误:有{len(valid_rows)}行数据,"
                            f"但import_result未定义(可能异常发生在batch_insert_raw_data之前)"
                        )
                        return {
                            "success": False,
                            "message": _format_sync_stage_error(
                                "raw_storage", "import_result未定义"
                            ),
                            "staged": 0,
                            "imported": 0,
                            "amount_imported": 0,
                            "quarantined": 0,
                            "skipped": False,
                            "import_stats": {
                                "inserted": 0,
                                "updated": 0,
                                "skipped": 0,
                            },
                            "image_extraction_started": False,
                            "normalization_report": normalization_report,
                        }

            # [*] v4.16.0修复:确保import_stats被定义(避免变量作用域错误)
            if "import_stats" not in locals():
                import_stats = {
                    "inserted": imported if "imported" in locals() else 0,
                    "updated": 0,
                    "skipped": 0,
                }

            return {
                "success": True,
                "message": (
                    message
                    if "message" in locals()
                    else f"数据入库成功:暂存{staged}行,入库{imported}行(DSS架构:跳过验证,所有数据入库)"
                ),
                "staged": staged,
                "imported": imported,
                # [*] 2026-12-15新增: 源文件解析出的数据行数(不含表头)。
                #     与 imported 严格区分:
                #       source_rows = 文件里解析出来的行数(全部行)
                #       imported   = 真正写入/更新事实表的行数
                #     两者之差 = 被去重挡下或未入库的行数, 是行数维度对账的依据。
                "source_rows": len(valid_rows),
                "amount_imported": amount_imported,
                "quarantined": quarantined_count,  # [*] DSS架构:始终为0,保留字段以兼容API
                "skipped": False,
                "image_extraction_started": image_extraction_started,
                "normalization_report": normalization_report,
                "import_stats": import_stats,  # [*] v4.15.0新增:详细统计信息
            }

        except Exception as e:
            logger.error(f"[Ingest] 数据入库失败: {e}", exc_info=True)
            # [*] 修复:确保异常时回滚事务,避免"transaction has been rolled back"错误
            try:
                await self.db.rollback()
            except Exception as rollback_error:
                logger.warning(f"[Ingest] 回滚事务失败: {rollback_error}")
            raise
