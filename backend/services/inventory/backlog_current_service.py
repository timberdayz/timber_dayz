"""库存积压 —— **唯一业务实现**（业务概览卡、库存概览页都调它）。

业务口径（2026-12-19 重建，详见
``docs/superpowers/plans/2026-12-19-inventory-backlog-ssot-rebuild.md``）
--------------------------------------------------------------------
1. **积压是「此刻的状态」，不是某天的流水** —— 不接受任何期间参数。
2. **事实源** = ``mart.inventory_backlog_current``（只读状态层，无日期口径）。
3. **库龄** = 平台采集水位线（``platform_as_of``）− 上次进货时间；
   不用数据库当天 —— 停更几天库龄不该凭空变大。
4. **档位门槛**来自档位表（``restock_policy_service``），不在这里写死。
5. **五档互斥可加**：活跃 / 压 X-Y 天 / 压 Y-Z 天 / 压 Z 天以上 / 不可算，
   五档货值之和 = 总货值。
6. **榜单 SKU 级**（多仓合并成一行），只含滞销档，**按积压金额降序**。

这个模块是这一块**唯一**能算库龄与分档的地方：SQL 只给原子事实，
Python 唯一实现（``inventory_restock_service``）给判定。
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.database import apply_statement_timeout
from backend.utils.config import get_settings
from backend.services.inventory.inventory_dos_service import compute_dos
from backend.services.inventory.inventory_restock_service import (
    DEEP_STAGNANT_MIN_DAYS,
    MID_STAGNANT_MIN_DAYS,
    RESTOCK_TIER_ACTIVE,
    RESTOCK_TIER_UNKNOWN,
    build_restock_tier_buckets,
    classify_restock_tier,
    compute_days_since_restock,
)

#: 积压事实行（原子事实 + 平台水位线）。
_BACKLOG_ROWS_SQL = text(
    """
    SELECT platform_code,
           sku_key,
           platform_sku,
           product_sku,
           product_name,
           warehouse_name,
           warehouse_code,
           available_stock,
           on_hand_stock,
           inventory_value,
           stock_added_at,
           row_seen_at,
           platform_as_of,
           checklist_sales_30d,
           checklist_sales_90d
    FROM mart.inventory_backlog_current
    """
)

#: DOS 参考值的窗口（与库存数据域自带的近 90 天销量对齐）。
_DOS_WINDOW_DAYS = 90


async def load_backlog_rows(db: AsyncSession) -> list[dict[str, Any]]:
    """取积压事实行（没有库龄、没有档位 —— 那些在 Python 里算）。"""
    # Dashboard 家族的端 axios 超时是 120 秒 ⇒ DB 语句超时必须严格小于它
    #（``DB_STATEMENT_TIMEOUT_MS``，默认 60s），否则前端先报「网络连接失败」
    #而后端还在跑（超时预算倒置）。
    await apply_statement_timeout(db, get_settings().DB_STATEMENT_TIMEOUT_MS)
    rows = (await db.execute(_BACKLOG_ROWS_SQL)).mappings().all()
    return [dict(row) for row in rows]


def attach_days_since_restock(rows: Iterable[dict]) -> list[dict]:
    """库龄 = 平台水位线 − 上次进货时间（唯一实现 ``compute_days_since_restock``）。

    同时把分组键补齐：``build_restock_tier_buckets`` 按
    ``(platform_code, product_sku)`` 分组，榜单也必须用**同一个键**，
    否则汇总与榜单会给出两个 SKU 数。``product_sku`` 为空时回落 ``sku_key``。
    """
    enriched: list[dict] = []
    for row in rows:
        item = dict(row)
        item["product_sku"] = item.get("product_sku") or item.get("sku_key")
        item["days_since_restock"] = compute_days_since_restock(
            stock_added_at=item.get("stock_added_at"),
            as_of=item.get("platform_as_of"),
        )
        enriched.append(item)
    return enriched


def summarize_backlog_rows(
    rows: list[dict], *, thresholds: tuple[int, ...]
) -> dict[str, Any]:
    """积压汇总（总额 + 五档分组 + 数据截至时间）。

    ⚠️ 入参必须是 ``attach_days_since_restock`` 处理过的行
    （``build_restock_tier_buckets`` 只认 ``days_since_restock`` 与
    ``available_stock`` 两个键）。
    """
    tier_summary = build_restock_tier_buckets(rows, thresholds=thresholds)
    total_value = float(tier_summary["total_value"])

    buckets: list[dict[str, Any]] = []
    for bucket in tier_summary["buckets"]:
        item = dict(bucket)
        item["ratio"] = (
            round(float(item["value"]) * 100.0 / total_value, 2) if total_value else 0
        )
        buckets.append(item)

    data_as_of: dict[str, str] = {}
    for row in rows:
        platform_code = row.get("platform_code")
        as_of = row.get("platform_as_of")
        if platform_code is None or as_of is None:
            continue
        data_as_of[str(platform_code)] = as_of.isoformat()

    # 「深度积压 / 中度积压」是**独立指标**（指标词典口径），不是分档：
    # 它们回答的是「压了多久没动」，与 0/60/90/120 档位是两回事，两者并存。
    deep_value = sum(
        float(row.get("inventory_value") or 0)
        for row in rows
        if (row.get("days_since_restock") or 0) >= DEEP_STAGNANT_MIN_DAYS
    )
    mid_value = sum(
        float(row.get("inventory_value") or 0)
        for row in rows
        if MID_STAGNANT_MIN_DAYS
        <= (row.get("days_since_restock") or 0)
        < DEEP_STAGNANT_MIN_DAYS
    )
    backlog_value = deep_value + mid_value
    sku_day_counts = _sku_days_by_sku(rows)

    return {
        "total_value": round(total_value, 2),
        "total_quantity": int(tier_summary["total_quantity"]),
        # **全量**行数 / SKU 数：与 total_value 同口径
        "total_row_count": int(tier_summary["total_row_count"]),
        "total_sku_count": int(tier_summary["total_sku_count"]),
        # 业务定价档位分组（5 档互斥可加：含「不可算」）
        "restock_tiers": buckets,
        # 「数据截至」= 各平台最近一次被采集看到的时间（库龄的基准日）
        "data_as_of": data_as_of,
        # 旧标准指标（指标词典口径，不改）
        "deep_stagnant_value": round(deep_value, 2),
        "deep_stagnant_ratio": (
            round(deep_value * 100.0 / total_value, 2) if total_value else 0
        ),
        "mid_stagnant_value": round(mid_value, 2),
        "mid_stagnant_ratio": (
            round(mid_value * 100.0 / total_value, 2) if total_value else 0
        ),
        "backlog_value": round(backlog_value, 2),
        "backlog_ratio": (
            round(backlog_value * 100.0 / total_value, 2) if total_value else 0
        ),
        # SKU 级去重计数（旧标准指标）
        "deep_stagnant_sku_count": sum(
            1 for days in sku_day_counts.values() if (days or 0) >= DEEP_STAGNANT_MIN_DAYS
        ),
        "mid_stagnant_sku_count": sum(
            1
            for days in sku_day_counts.values()
            if MID_STAGNANT_MIN_DAYS <= (days or 0) < DEEP_STAGNANT_MIN_DAYS
        ),
        "active_sku_count": sum(1 for days in sku_day_counts.values() if (days or 0) < 30),
    }


def _sku_days_by_sku(rows: Iterable[dict]) -> dict[tuple[str, str], Optional[int]]:
    """每个 SKU 的库龄（各仓取最长）—— SKU 级去重计数用。"""
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        key = (
            str(row.get("platform_code")),
            str(row.get("product_sku") or row.get("sku_key")),
        )
        grouped.setdefault(key, []).append(row)
    result: dict[tuple[str, str], Optional[int]] = {}
    for key, group in grouped.items():
        values = [
            row["days_since_restock"]
            for row in group
            if row.get("days_since_restock") is not None
        ]
        result[key] = max(values) if values else None
    return result


def rank_backlog_skus(
    rows: list[dict], *, thresholds: tuple[int, ...], limit: int = 20
) -> list[dict[str, Any]]:
    """SKU 级积压榜单：多仓合并成一行，按**积压金额**降序。

    - 只含滞销档（活跃与「不可算」不进榜）；
    - 门槛与卡片档位**同源**（同一套 ``thresholds``）；
    - 排序依据是钱，不是「压了多久」—— 运营要先清的是压得最重的货。
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        # 与 build_restock_tier_buckets 同一个分组键：(platform_code, product_sku)
        groups.setdefault(
            (str(row.get("platform_code")), str(row.get("product_sku"))), []
        ).append(row)

    items: list[dict[str, Any]] = []
    for (platform_code, product_sku), group in groups.items():
        days = max(
            (
                row["days_since_restock"]
                for row in group
                if row.get("days_since_restock") is not None
            ),
            default=None,
        )
        tier = classify_restock_tier(days, thresholds=thresholds)
        if tier in (RESTOCK_TIER_UNKNOWN, RESTOCK_TIER_ACTIVE):
            continue
        first = group[0]
        total_stock = sum(float(row.get("available_stock") or 0) for row in group)
        sales90 = max(
            (
                float(row["checklist_sales_90d"])
                for row in group
                if row.get("checklist_sales_90d") is not None
            ),
            default=None,
        )
        sold_units_30d = max(
            (
                float(row["checklist_sales_30d"])
                for row in group
                if row.get("checklist_sales_30d") is not None
            ),
            default=None,
        )
        dos: Optional[float] = None
        if sales90:
            computed = compute_dos(
                available_stock=total_stock,
                window_sales=sales90,
                window_days=_DOS_WINDOW_DAYS,
            )
            dos = float(computed) if computed is not None else None
        items.append(
            {
                "platform_code": platform_code,
                "product_sku": product_sku,
                "product_name": first.get("product_name"),
                "warehouse_count": len({row.get("warehouse_name") for row in group}),
                "available_stock": total_stock,
                "inventory_value": round(
                    sum(float(row.get("inventory_value") or 0) for row in group), 2
                ),
                "days_since_restock": days,
                "restock_tier": tier,
                # 参考值：库存数据域口径（妙手清单自带），不是订单口径
                "sold_units_30d": sold_units_30d,
                "checklist_dos_sales90": dos,
            }
        )

    items.sort(
        key=lambda item: (item["inventory_value"], item["days_since_restock"] or 0),
        reverse=True,
    )
    ranked = items[: max(int(limit), 0)]
    for index, item in enumerate(ranked, start=1):
        item["rank"] = index
    return ranked
