"""档位门槛的**唯一来源** = ``finance.sku_pricing_policies`` 当前生效行。

为什么单独一个模块
------------------
2026-12-19 之前，档位门槛有四份副本：档位表、Python 常量、SQL 视图、前端兜底。
业务改了档位表，只有 SQL 视图那一份会跟随 —— 看板与商品中心会给出两个答案。

这里的纪律
----------
- **值**以档位表为准（业务把 60 改成 45，代码不用动）；
- **数量**必须仍是 3 个滞销档（档位 key 只有 light/mid/deep 三个），
  数量对不上就**抛错**（不静默猜一个档位）。
"""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.inventory.inventory_restock_service import (
    RESTOCK_TIER_THRESHOLDS,
)

#: 当前生效的档位规则行（基础档 0 + 三个滞销档）。
_ACTIVE_POLICIES_SQL = text(
    """
    SELECT min_restock_days, tier_label
    FROM finance.sku_pricing_policies
    WHERE status = 'active' AND effective_to IS NULL
    ORDER BY min_restock_days
    """
)


async def load_active_policies(db: AsyncSession) -> list[dict]:
    """读当前生效的档位规则行。

    ⚠️ 读失败（表不存在 / 权限不足）**不要**静默回落常量 ——
    回落会让「业务改了档位表」这件事在页面上完全看不出来。
    异常向上抛，由调用方决定怎么降级。
    """
    rows = (await db.execute(_ACTIVE_POLICIES_SQL)).mappings().all()
    return [dict(row) for row in rows]


def thresholds_from_policies(policies: Iterable[dict]) -> tuple[int, ...]:
    """基础档（0）之外的都是滞销门槛，升序返回。"""
    return tuple(
        sorted(
            int(policy["min_restock_days"])
            for policy in policies
            if policy.get("min_restock_days") is not None
            and int(policy["min_restock_days"]) > 0
        )
    )


def assert_thresholds_aligned(thresholds: tuple[int, ...]) -> tuple[int, ...]:
    """只校验**数量**：值以档位表为准，数量必须与档位 key 数量一致。

    数量变了 = 业务增删了档位 ⇒ 唯一实现（``classify_restock_tier`` 与
    ``RESTOCK_TIER_ORDER``）必须同步，否则 key 与门槛会错位 ⇒ 立刻暴露。
    """
    if len(tuple(thresholds)) != len(RESTOCK_TIER_THRESHOLDS):
        raise ValueError(
            f"档位表门槛 {thresholds} 与唯一实现的档位 key 数量 "
            f"{RESTOCK_TIER_THRESHOLDS} 对不上 —— 业务增删了档位，必须同步 "
            "RESTOCK_TIER_ORDER / classify_restock_tier"
        )
    return tuple(thresholds)
