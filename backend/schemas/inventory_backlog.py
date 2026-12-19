"""库存积压与滞销风险 —— 接口契约（Pydantic）。

2026-12-19 重建：积压是**当前状态**指标
- 不接受任何期间参数；
- 汇总 = 总额 + 五档分组（互斥可加）+ 「数据截至」时间；
- 榜单 = SKU 级（多仓合并），按积压金额降序。
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel


class BacklogTierBucket(BaseModel):
    """一个档位（业务定价档位 + 「不可算」那一档）。"""

    tier: str
    label: str
    # 「不可算」那一档没有门槛 ⇒ None
    threshold_days: Optional[int] = None
    value: float = 0.0
    ratio: float = 0.0
    row_count: int = 0
    sku_count: int = 0


class BacklogSkuItem(BaseModel):
    """榜单一行 = 一个 SKU（多仓合并）。"""

    rank: int
    platform_code: str
    product_sku: str
    product_name: Optional[str] = None
    warehouse_count: int = 0
    available_stock: float = 0.0
    inventory_value: float = 0.0
    days_since_restock: Optional[int] = None
    restock_tier: str
    # 参考值：库存数据域口径（妙手清单自带），不是订单口径
    sold_units_30d: Optional[float] = None
    checklist_dos_sales90: Optional[float] = None


class BacklogSummary(BaseModel):
    """汇总卡：总额 + 五档 + 数据截至。"""

    total_value: float = 0.0
    total_quantity: int = 0
    total_row_count: int = 0
    total_sku_count: int = 0
    restock_tiers: List[BacklogTierBucket] = []
    # 各平台最近一次被采集看到的时间（库龄的基准日）
    data_as_of: dict[str, str] = {}
    # 旧标准指标（指标词典口径，不改）
    deep_stagnant_value: float = 0.0
    deep_stagnant_ratio: float = 0.0
    mid_stagnant_value: float = 0.0
    mid_stagnant_ratio: float = 0.0
    backlog_value: float = 0.0
    backlog_ratio: float = 0.0
    deep_stagnant_sku_count: int = 0
    mid_stagnant_sku_count: int = 0
    active_sku_count: int = 0


class InventoryBacklogResponse(BaseModel):
    summary: BacklogSummary
    top_products: List[BacklogSkuItem] = []
