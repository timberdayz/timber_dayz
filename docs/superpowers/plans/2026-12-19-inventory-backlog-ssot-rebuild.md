# 库存积压与滞销风险 SSOT 重建 Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把「库存积压与滞销风险」从「快照族 + 期间过滤 + 四份库龄算法 + 四份档位门槛」重建为「状态层单一事实 + 采集水位线基准 + 唯一 Python 口径 + 档位表唯一门槛」，使它不会再因为采集节奏、日期筛选、阈值副本而失真。

**Architecture:** 事实层只读 `mart.inventory_state`（每 SKU×仓 一行，真正的当前状态），SQL 不再计算库龄、不再分档、不再带日期口径；库龄与分档全部在 Python 唯一实现里算，基准日取「该平台最近一次被采集看到的时间」；档位门槛只从 `finance.sku_pricing_policies` 读；接口不再接受期间参数；前端不再复制门槛与文案。

**Tech Stack:** PostgreSQL 视图（mart / api）、FastAPI + SQLAlchemy async + Pydantic、Vue 3 + Element Plus、pytest、node:test。

---

## 0. 为什么要重建（根因，不是症状）

| # | 根因 | 证据 | 复发条件 |
|---|---|---|---|
| 1 | **事实源错位**：积压建在快照族（带 `snapshot_date`）上，而不是状态层上 | `sql/mart/inventory_backlog_base.sql:31-106` 从 `mart.inventory_snapshot_latest` 取数 | 只要有人按日期筛这张卡，结果就塌 |
| 2 | **语义错位**：状态型指标被当期间型指标用 | `backend/services/postgresql_dashboard_service.py:983-1003`、`:1016-1021` 加 `snapshot_date BETWEEN`；`frontend/src/domains/business/views/BusinessOverview.vue:3280-3285` 永远传 `granularity`+`date`；`backend/services/cache_warmup_service.py:81-89` 预热也带月份 | 采集是增量的，行上的日期是「最后一次变动日」，绝大多数行落在窗口外 → 0 行 |
| 3 | **库龄算法有四份**，且基准日是数据库当天 | `sql/mart/inventory_backlog_base.sql:88-91`、`sql/api_modules/sku_clearance_ranking_module.sql:70`、`backend/services/inventory/inventory_restock_query_service.py:50,64` 都写 `CURRENT_DATE - stock_added_at::date`；`backend/services/inventory/inventory_restock_service.py:85` 的「唯一实现」这条链一个都没用 | 停更几天库龄凭空变大；四处任一被改就互相打架 |
| 4 | **档位门槛有四份** | `finance.sku_pricing_policies`（表）、`inventory_restock_service.py:38`（常量 60/90/120）、`sql/api_modules/inventory_backlog_summary_module.sql:39-43`（读表）、`BusinessOverview.vue:2331-2336`（前端兜底） | 业务改档位表，看板这条链不跟随 |
| 5 | **同一指标两条读取路径** | 看板：取行回 Python 重算（`postgresql_dashboard_service.py:964-1005`）；库存概览：读 SQL 汇总视图（`backend/services/inventory/overview_service.py:215-256`） | 两条路各算各的，靠测试去锁 |
| 6 | **展示自相矛盾** | 不可算行计入总数却不计入任何档位（`inventory_restock_service.py:217-221`）；榜单是行级、卡片是 SKU 级；榜单门槛 30 天（`dashboard_api_postgresql.py:1205`）而档位从 60 天起 | 各档加起来对不上总数；榜上出现「活跃」货 |

**结论**：这不是一个 bug，是四层各自正确的零件拼成了一个口径不唯一的整体。补丁只能盖住第 1 条，第 3/4/5 条会继续制造新的「看板和别处对不上」。

---

## 1. 目标口径（写成契约，实现后谁都不许再改）

1. **积压 = 当前状态**。接口不接受任何期间参数；历史走势是另一个模块，不复用这张卡。
2. **事实源 = `mart.inventory_state`**。每 SKU×仓 一行，只算 `available_stock > 0` 的仓（已清仓不压资金）。
3. **库龄 = `as_of − stock_added_at`**，`as_of` = 该平台最近一次被采集看到的时间（`MAX(row_seen_at)`），**不是数据库当天**。
4. **档位门槛唯一来源 = `finance.sku_pricing_policies` 当前生效行**。Python 常量只校验**数量**（必须仍是 3 个滞销档），门槛**值**与展示文案一律由档位表动态生成 —— 不再写死 60/90/120。
5. **五档互斥可加**：`active / light / mid / deep / unknown`，五档货值之和 = 总货值，五档 SKU 数之和 = 总 SKU 数。
6. **榜单 = SKU 级**（多仓合并成一行），只含滞销档（库龄 ≥ 最低滞销门槛），**按积压金额降序**。

---

## 2. 不在本计划范围

- **商品中心定价 / SKU 滞销榜的库龄迁移（计划 B）**：`inventory_restock_query_service.py` 与 `api.sku_clearance_ranking_module` 仍在用 `CURRENT_DATE` 算库龄。改它们会改动最低售价输入 → 可能触发调价通知 → 需要业务单独签字。本计划只加门禁把它们**冻结**（不许再新增第三处），并在计划 B 里迁移。
- **历史趋势模块**（库龄分布随时间变化）：另立需求。
- **采集侧改动**：`mart.inventory_state` 的双闸判定与回放逻辑不动。

---

## 3. 文件结构

| 文件 | 责任 |
|---|---|
| `sql/mart/inventory_backlog_current.sql`（新建） | 积压的**唯一事实视图**：只读状态层，只放原子事实 + 平台水位线，不算库龄、不分档、不带日期口径 |
| `backend/services/inventory/restock_policy_service.py`（新建） | 从档位表读当前生效门槛；与 Python 常量对不上就抛错 |
| `backend/services/inventory/backlog_current_service.py`（新建） | 积压的**唯一业务实现**：取行 → 算库龄（as_of）→ 五档汇总 + SKU 级榜单。纯函数部分可无 DB 单测 |
| `backend/schemas/inventory_backlog.py`（新建） | 接口契约（Pydantic） |
| `backend/services/inventory/inventory_restock_service.py`（改） | 五档可加（补 `unknown` 档）；门槛不再当真相 |
| `backend/schemas/inventory_overview.py`（改） | `threshold_days` 放宽为 `Optional[int]`（`unknown` 档没有门槛） |
| `backend/services/postgresql_dashboard_service.py`（改） | 去掉期间参数与自建汇总，委托给新服务 |
| `backend/services/inventory/overview_service.py`（改） | 删掉第二条读取路径，改调同一个服务 |
| `backend/domains/business/routers/dashboard_api_postgresql.py`（改） | 拒收期间参数（422）、挂 `response_model` 并在 producer 里显式校验 |
| `sql/mart/inventory_backlog_base.sql`、`sql/api_modules/business_overview_inventory_backlog_module.sql`、`sql/api_modules/inventory_backlog_summary_module.sql`（删） | 旧资产下线 |
| `backend/services/data_pipeline/refresh_registry.py`、`dashboard_bootstrap.py`、`event_listeners.py`、`scripts/deploy_remote_production.sh`、`scripts/verify_remote_deploy_contracts.py`（改） | 资产注册、刷新链路与**部署重建清单**换名 |
| `frontend/src/domains/business/views/BusinessOverview.vue`、`frontend/src/domains/business/views/InventoryOverview.vue`、`frontend/src/api/index.js`（改） | 去兜底门槛、渲染五档、显示「数据截至」、榜单改 SKU 级 |
| `backend/tests/test_inventory_backlog_ssot_gates.py`（新建） | 防复发门禁 |

---

## 4. 任务

### Task 1: 积压事实视图（只读状态层）

**Files:**
- Create: `sql/mart/inventory_backlog_current.sql`
- Test: `backend/tests/data_pipeline/test_inventory_backlog_module.py`（追加）

- [ ] **Step 1: 写失败测试**

```python
def test_inventory_backlog_current_sql_asset():
    """积压事实层只读状态层，且不含任何库龄/分档/日期口径。"""
    _assert_sql_asset(
        "sql/mart/inventory_backlog_current.sql",
        "CREATE OR REPLACE VIEW mart.inventory_backlog_current AS",
        ("mart.inventory_state", "stock_added_at", "row_seen_at",
         "available_stock", "inventory_value", "platform_as_of"),
    )
    code = _strip_sql_comments(
        Path("sql/mart/inventory_backlog_current.sql").read_text(encoding="utf-8")
    )
    # 库龄与分档只能在 Python 唯一实现里算
    for forbidden in ("CURRENT_DATE", "days_since_restock", "snapshot_date", "min_restock_days"):
        assert forbidden not in code
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest backend/tests/data_pipeline/test_inventory_backlog_module.py -q`
Expected: FAIL（文件不存在）

- [ ] **Step 3: 写视图**

```sql
CREATE SCHEMA IF NOT EXISTS mart;

-- 积压「当前状态」事实层：每 SKU×仓 一行，只读状态层。
--
-- 纪律：
--   1. 只放原子事实 —— 库龄、分档、占比一律不在这里算（Python 唯一实现）。
--   2. 不带 snapshot_date —— 积压是「此刻的状态」，不是某天的流水；
--      带上日期就会有人按日期筛它（这正是旧实现塌成 0 行的原因）。
--   3. platform_as_of = 该平台最近一次被采集看到的时间 = 库龄的基准日。
--      不用 CURRENT_DATE：停更几天库龄不该凭空变大。
--   4. 只算还有可售库存的仓：已清仓不压资金。
DROP VIEW IF EXISTS mart.inventory_backlog_current;
CREATE OR REPLACE VIEW mart.inventory_backlog_current AS
WITH watermark AS (
    -- 平台水位线必须按**全部**状态行算（含零库存行）：
    -- 先过滤 available_stock > 0 再开窗，会把「最近一次被采集看到」的时间算偏。
    SELECT platform_code, MAX(row_seen_at) AS platform_as_of
    FROM mart.inventory_state
    GROUP BY platform_code
)
SELECT
    s.platform_code,
    s.sku_key,
    s.platform_sku,
    s.product_sku,
    s.sku_id,
    s.product_id,
    s.product_name,
    s.warehouse_name,
    s.warehouse_code,
    s.available_stock,
    s.on_hand_stock,
    s.reserved_stock,
    s.inventory_value,
    s.unit_cost,
    s.stock_added_at,
    s.row_seen_at,
    s.last_metric_date,
    s.checklist_sales_7d,
    s.checklist_sales_30d,
    s.checklist_sales_60d,
    s.checklist_sales_90d,
    w.platform_as_of
FROM mart.inventory_state s
JOIN watermark w ON w.platform_code = s.platform_code
WHERE s.available_stock > 0;
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest backend/tests/data_pipeline/test_inventory_backlog_module.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add sql/mart/inventory_backlog_current.sql backend/tests/data_pipeline/test_inventory_backlog_module.py
git commit -m "feat(inventory): add state-layer backlog fact view without date caliber"
```

---

### Task 2: 资产注册与刷新链路

**Files:**
- Modify: `backend/services/data_pipeline/refresh_registry.py:159-162,189-190,247,256-257`
- Modify: `backend/services/data_pipeline/dashboard_bootstrap.py:39-45`
- Modify: `backend/services/event_listeners.py:50,70`
- Test: `backend/tests/data_pipeline/test_refresh_registry_targets.py`

- [ ] **Step 1: 写失败测试**（新视图必须在依赖图里、且只依赖状态层）

```python
def test_inventory_backlog_current_registered():
    from backend.services.data_pipeline.refresh_registry import (
        PIPELINE_DEPENDENCIES, SQL_TARGET_PATHS,
    )
    assert PIPELINE_DEPENDENCIES["mart.inventory_backlog_current"] == ["mart.inventory_state"]
    assert SQL_TARGET_PATHS["mart.inventory_backlog_current"] == "sql/mart/inventory_backlog_current.sql"
```

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest backend/tests/data_pipeline/test_refresh_registry_targets.py -q` → FAIL

- [ ] **Step 3: 改注册表**

`refresh_registry.py`：
```python
    "mart.inventory_backlog_current": ["mart.inventory_state"],
```
（同时**保留**旧的三条 `mart.inventory_backlog_base` / 两个 api 视图的条目 —— Task 8 才删，本任务只做加法。）

`dashboard_bootstrap.py` 的 `_INVENTORY_BACKLOG_ASSET_GROUP` 追加 `"mart.inventory_backlog_current"`（新视图与旧视图**并列**，Task 8 再摘掉旧的）。

`event_listeners.py` 的 `inventory` 域追加 `"mart.inventory_backlog_current"`。

- [ ] **Step 4: 跑测试确认通过** — 同上 → PASS

- [ ] **Step 5: 提交**

```bash
git add backend/services/data_pipeline/refresh_registry.py backend/services/data_pipeline/dashboard_bootstrap.py backend/services/event_listeners.py backend/tests/data_pipeline/test_refresh_registry_targets.py
git commit -m "feat(inventory): register backlog current view in refresh chain"
```

---

### Task 3: 档位门槛改为读档位表

**Files:**
- Create: `backend/services/inventory/restock_policy_service.py`
- Test: `backend/tests/test_restock_policy_service.py`（新建）

- [ ] **Step 1: 写失败测试**

```python
def test_thresholds_from_policies_drops_base_tier():
    from backend.services.inventory.restock_policy_service import thresholds_from_policies
    policies = [
        {"min_restock_days": 0, "tier_label": "日常"},
        {"min_restock_days": 60, "tier_label": "库龄≥60天"},
        {"min_restock_days": 90, "tier_label": "库龄≥90天"},
        {"min_restock_days": 120, "tier_label": "库龄≥120天"},
    ]
    assert thresholds_from_policies(policies) == (60, 90, 120)


def test_thresholds_count_mismatch_raises():
    """门槛**值**可以跟着档位表变；**数量**必须与档位 key 数量一致。"""
    from backend.services.inventory.restock_policy_service import assert_thresholds_aligned
    import pytest
    with pytest.raises(ValueError):
        assert_thresholds_aligned((60, 90))          # 业务删了一档，没同步
    assert assert_thresholds_aligned((45, 90, 150)) == (45, 90, 150)  # 值可变
```

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest backend/tests/test_restock_policy_service.py -q` → FAIL

- [ ] **Step 3: 写实现**

```python
"""档位门槛的**唯一来源** = finance.sku_pricing_policies 当前生效行。

Python 侧的 ``RESTOCK_TIER_THRESHOLDS`` 不再是真相，只是一份护栏：
- 门槛**值**以档位表为准（业务把 60 改成 45，代码不用改）；
- 门槛**数量**必须仍是 3 个滞销档（档位 key 只有 light/mid/deep 三个），
  数量对不上就抛错（不静默猜一个档位）。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.inventory.inventory_restock_service import (
    RESTOCK_TIER_THRESHOLDS,
)

_ACTIVE_POLICIES_SQL = text(
    """
    SELECT min_restock_days, tier_label
    FROM finance.sku_pricing_policies
    WHERE status = 'active' AND effective_to IS NULL
    ORDER BY min_restock_days
    """
)


async def load_active_policies(db: AsyncSession) -> list[dict]:
    rows = (await db.execute(_ACTIVE_POLICIES_SQL)).mappings().all()
    return [dict(row) for row in rows]


def thresholds_from_policies(policies: list[dict]) -> tuple[int, ...]:
    """基础档（0）之外的都是滞销门槛。"""
    return tuple(sorted(int(p["min_restock_days"]) for p in policies
                        if int(p["min_restock_days"]) > 0))


def assert_thresholds_aligned(thresholds: tuple[int, ...]) -> tuple[int, ...]:
    """只校验**数量**：值以档位表为准，数量必须与档位 key 数量一致。"""
    if len(tuple(thresholds)) != len(RESTOCK_TIER_THRESHOLDS):
        raise ValueError(
            f"档位表门槛 {thresholds} 与唯一实现的档位 key 数量 "
            f"{RESTOCK_TIER_THRESHOLDS} 对不上 —— 业务增删了档位，必须同步 "
            "RESTOCK_TIER_ORDER / classify_restock_tier"
        )
    return tuple(thresholds)
```

- [ ] **Step 4: 跑测试确认通过** — 同上 → PASS

- [ ] **Step 5: 提交**

```bash
git add backend/services/inventory/restock_policy_service.py backend/tests/test_restock_policy_service.py
git commit -m "feat(inventory): read restock tier thresholds from pricing policy table"
```

---

### Task 4: 五档互斥可加

**Files:**
- Modify: `backend/services/inventory/inventory_restock_service.py:155-249`
- Modify: `backend/schemas/inventory_overview.py:51-63`（`threshold_days: int` → `Optional[int]`）
- Modify: `frontend/src/domains/business/views/InventoryOverview.vue:160-179`（四档兜底 → 直接渲染后端五档）
- Test: `backend/tests/test_inventory_restock_service.py`（新建或追加）

- [ ] **Step 1: 写失败测试**

```python
def test_buckets_are_mutually_exclusive_and_additive():
    from backend.services.inventory.inventory_restock_service import build_restock_tier_buckets
    rows = [
        {"platform_code": "miaoshou", "product_sku": "A", "available_stock": 5,
         "inventory_value": 100.0, "days_since_restock": 10},
        {"platform_code": "miaoshou", "product_sku": "B", "available_stock": 5,
         "inventory_value": 200.0, "days_since_restock": 70},
        {"platform_code": "miaoshou", "product_sku": "C", "available_stock": 5,
         "inventory_value": 300.0, "days_since_restock": None},  # 不可算
    ]
    result = build_restock_tier_buckets(rows)
    buckets = {b["tier"]: b for b in result["buckets"]}
    assert set(buckets) == {"active", "light", "mid", "deep", "unknown"}
    assert buckets["unknown"]["value"] == 300.0
    assert round(sum(b["value"] for b in result["buckets"]), 2) == result["total_value"]
    assert sum(b["sku_count"] for b in result["buckets"]) == result["total_sku_count"]


def test_bucket_labels_follow_thresholds_not_hardcoded_constants():
    """业务把门槛改成 45/90/150 时，分类与展示必须一起变。"""
    from backend.services.inventory.inventory_restock_service import build_restock_tier_buckets
    rows = [{"platform_code": "m", "product_sku": "A", "available_stock": 1,
             "inventory_value": 10.0, "days_since_restock": 50}]
    result = build_restock_tier_buckets(rows, thresholds=(45, 90, 150))
    bucket = {b["tier"]: b for b in result["buckets"]}["light"]
    assert bucket["threshold_days"] == 45
    assert "45" in bucket["label"] and "60" not in bucket["label"]
```

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest backend/tests/test_inventory_restock_service.py -q` → FAIL（没有 unknown 档）

- [ ] **Step 3: 改实现**

在 `inventory_restock_service.py`：
1. 新增常量 `RESTOCK_BUCKET_ORDER = RESTOCK_TIER_ORDER + (RESTOCK_TIER_UNKNOWN,)`；
2. `tier_of_sku` 初始化时把 `unknown` 档也建出来（**`threshold_days=None`**）；
3. **档位的 `threshold_days` 与展示文案必须由入参 `thresholds` 动态生成**（新增纯函数 `build_tier_labels(thresholds)`），不再用写死的 `RESTOCK_POLICY_THRESHOLDS`（`:61`）与 `RESTOCK_TIER_LABELS`（`:40-46`）—— 否则业务把 60 改成 45 时，分类按 45、卡片仍显示「压60-90天」，两处自相矛盾；
4. 循环里把 `unknown` 从 `continue` 改为「计入 unknown 档」，不再丢弃；
5. 返回前自检：五档货值之和 == `total_value`、SKU 数之和 == `total_sku_count`，不等就抛错（**不允许悄悄对不上**）。

⚠️ `unknown` 档的 `threshold_days` 是 `None`，会打穿两处既有契约，**必须同一批改**：
- `backend/schemas/inventory_overview.py:59` 的 `threshold_days: int` 改成 `Optional[int]`（否则库存概览接口 500）；
- `frontend/src/domains/business/views/InventoryOverview.vue:160-179` 的 `INVENTORY_TIER_FALLBACK` 是四档硬编码兜底，改成直接渲染后端下发的 `restock_tiers`（与 Task 10 同一批上线）。

- [ ] **Step 4: 跑测试确认通过** — 同上 → PASS

- [ ] **Step 5: 提交**

```bash
git add backend/services/inventory/inventory_restock_service.py backend/tests/test_inventory_restock_service.py
git commit -m "feat(inventory): make restock tier buckets additive including unknown"
```

---

### Task 5: 积压唯一业务实现

**Files:**
- Create: `backend/services/inventory/backlog_current_service.py`
- Test: `backend/tests/test_backlog_current_service.py`（新建）

- [ ] **Step 1: 写失败测试**（纯函数部分，无 DB）

```python
def test_summarize_uses_platform_watermark_as_of():
    from datetime import datetime, timezone
    from backend.services.inventory.backlog_current_service import (
        attach_days_since_restock, summarize_backlog_rows,
    )
    as_of = datetime(2026, 12, 19, tzinfo=timezone.utc)
    rows = [{
        "platform_code": "miaoshou", "sku_key": "A", "product_sku": "A",
        "available_stock": 5, "inventory_value": 100.0,
        "stock_added_at": datetime(2026, 12, 9, tzinfo=timezone.utc),  # 10 天前
        "platform_as_of": as_of, "row_seen_at": as_of,
    }]
    enriched = attach_days_since_restock(rows)   # 汇总只吃「已算好库龄」的行
    assert enriched[0]["days_since_restock"] == 10
    summary = summarize_backlog_rows(enriched, thresholds=(60, 90, 120))
    assert summary["restock_tiers"][0]["tier"] == "active"
    assert summary["data_as_of"] == {"miaoshou": as_of.isoformat()}


def test_rank_is_sku_level_sorted_by_value():
    from backend.services.inventory.backlog_current_service import rank_backlog_skus
    rows = [
        {"platform_code": "m", "sku_key": "A", "product_sku": "A", "warehouse_name": "W1",
         "available_stock": 1, "inventory_value": 50.0, "days_since_restock": 200},
        {"platform_code": "m", "sku_key": "A", "product_sku": "A", "warehouse_name": "W2",
         "available_stock": 1, "inventory_value": 60.0, "days_since_restock": 100},
        {"platform_code": "m", "sku_key": "B", "product_sku": "B", "warehouse_name": "W1",
         "available_stock": 1, "inventory_value": 500.0, "days_since_restock": 65},
    ]
    ranked = rank_backlog_skus(rows, thresholds=(60, 90, 120), limit=20)
    assert [r["product_sku"] for r in ranked] == ["B", "A"]     # 金额优先
    assert ranked[1]["warehouse_count"] == 2                     # 多仓合并
    assert ranked[1]["inventory_value"] == 110.0
```

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest backend/tests/test_backlog_current_service.py -q` → FAIL

- [ ] **Step 3: 写实现**

```python
"""库存积压 —— **唯一业务实现**（看板、库存概览都调它）。

口径（见 docs/superpowers/plans/2026-12-19-inventory-backlog-ssot-rebuild.md §1）：
- 事实源：mart.inventory_backlog_current（只读状态层，无日期口径）
- 库龄 = platform_as_of − stock_added_at（不是数据库当天）
- 档位门槛来自档位表（restock_policy_service）
- 五档互斥可加；榜单 SKU 级、按金额降序
"""

from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.inventory.inventory_dos_service import compute_dos
from backend.services.inventory.inventory_restock_service import (
    RESTOCK_TIER_UNKNOWN,
    build_restock_tier_buckets,
    classify_restock_tier,
    compute_days_since_restock,
)

_BACKLOG_ROWS_SQL = text(
    """
    SELECT platform_code, sku_key, platform_sku, product_sku, product_name,
           warehouse_name, warehouse_code, available_stock, on_hand_stock,
           inventory_value, stock_added_at, row_seen_at, platform_as_of,
           checklist_sales_30d, checklist_sales_90d
    FROM mart.inventory_backlog_current
    """
)


async def load_backlog_rows(db: AsyncSession) -> list[dict[str, Any]]:
    rows = (await db.execute(_BACKLOG_ROWS_SQL)).mappings().all()
    return [dict(row) for row in rows]


def attach_days_since_restock(rows: Iterable[dict]) -> list[dict]:
    """库龄 = 平台水位线 − 上次进货时间（唯一实现 compute_days_since_restock）。

    同时把分组键补齐：`build_restock_tier_buckets` 按 ``(platform_code, product_sku)``
    分组（见 inventory_restock_service.py:193-196），榜单也必须用**同一个键**，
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


def summarize_backlog_rows(rows: list[dict], *, thresholds: tuple[int, ...]) -> dict:
    """⚠️ 入参必须是 `attach_days_since_restock` 处理过的行（`build_restock_tier_buckets`
    只认 `days_since_restock` 与 `available_stock` 两个键）。"""
    tier_summary = build_restock_tier_buckets(rows, thresholds=thresholds)
    total_value = float(tier_summary["total_value"])
    buckets = []
    for bucket in tier_summary["buckets"]:
        item = dict(bucket)
        item["ratio"] = round(item["value"] * 100.0 / total_value, 2) if total_value else 0
        buckets.append(item)
    return {
        "total_value": round(total_value, 2),
        "total_quantity": int(tier_summary["total_quantity"]),
        "total_row_count": int(tier_summary["total_row_count"]),
        "total_sku_count": int(tier_summary["total_sku_count"]),
        "restock_tiers": buckets,
        "data_as_of": {
            str(row.get("platform_code")): row["platform_as_of"].isoformat()
            for row in rows
            if row.get("platform_as_of") is not None
        },
    }


def rank_backlog_skus(rows: list[dict], *, thresholds: tuple[int, ...], limit: int) -> list[dict]:
    """SKU 级榜单：多仓合并，只含滞销档，按积压金额降序。"""
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        # 与 build_restock_tier_buckets 同一个分组键：(platform_code, product_sku)
        groups.setdefault((str(row.get("platform_code")), str(row.get("product_sku"))), []).append(row)

    items: list[dict] = []
    for (platform_code, product_sku), group in groups.items():
        days = max(
            (r["days_since_restock"] for r in group if r.get("days_since_restock") is not None),
            default=None,
        )
        tier = classify_restock_tier(days, thresholds=thresholds)
        if tier in (RESTOCK_TIER_UNKNOWN, "active"):
            continue
        first = group[0]
        total_stock = sum(float(r.get("available_stock") or 0) for r in group)
        sales90 = max((r.get("checklist_sales_90d") or 0 for r in group), default=None)
        items.append({
            "platform_code": platform_code,
            "product_sku": product_sku,
            "product_name": first.get("product_name"),
            "warehouse_count": len({r.get("warehouse_name") for r in group}),
            "available_stock": total_stock,
            "inventory_value": round(sum(float(r.get("inventory_value") or 0) for r in group), 2),
            "days_since_restock": days,
            "restock_tier": tier,
            "sold_units_30d": max((r.get("checklist_sales_30d") for r in group
                                   if r.get("checklist_sales_30d") is not None), default=None),
            "checklist_dos_sales90": (
                float(compute_dos(available_stock=total_stock,
                                  window_sales=sales90, window_days=90))
                if sales90 else None
            ),
        })

    items.sort(key=lambda i: (i["inventory_value"], i["days_since_restock"] or 0), reverse=True)
    for index, item in enumerate(items[:limit], start=1):
        item["rank"] = index
    return items[:limit]
```

> ✅ `compute_dos` 的真实签名已核对（`backend/services/inventory/inventory_dos_service.py:61-66`）：
> `compute_dos(*, available_stock, window_sales, window_days=90) -> Optional[Decimal]`，
> 不可算返回 `None`（**不要**用 9999 之类的哨兵）。实现时把 `total_stock`（该 SKU 各仓可用库存之和）先算成局部变量再传入，避免在表达式里重复求和。

- [ ] **Step 4: 跑测试确认通过** — `python -m pytest backend/tests/test_backlog_current_service.py -q` → PASS

- [ ] **Step 5: 提交**

```bash
git add backend/services/inventory/backlog_current_service.py backend/tests/test_backlog_current_service.py
git commit -m "feat(inventory): add single backlog business implementation"
```

---

### Task 6: 看板服务改为委托

**Files:**
- Modify: `backend/services/postgresql_dashboard_service.py:606-748, 964-1052, 1726-1754`
- Modify: `backend/tests/data_pipeline/test_postgresql_dashboard_service.py:9-15`（**模块级 import 了待删函数 `rank_inventory_backlog_rows`，不先改这里整个文件 collection 就崩**）、`:559-678`（直调/打桩 `_load_inventory_backlog_summary` 与 `_load_ranked_inventory_backlog_module_rows`，并用 `min_days=` 调旧签名）、`:731-790`、`:2009`、`:3874-3916`
- Modify: `backend/tests/data_pipeline/test_dashboard_online_query_policy_gates.py:66`
- Delete: `backend/tests/data_pipeline/test_inventory_backlog_tier_consistency.py`（整份删除：它 `:32-34` import 了本任务要删的 `summarize_inventory_backlog_rows`，且它锁的是「SQL 视图分档与 Python 一致」——SQL 不再分档后这份测试失去意义）
- Test: `backend/tests/data_pipeline/test_postgresql_dashboard_service.py`

- [ ] **Step 1: 写失败测试**

```python
async def test_inventory_backlog_rejects_period_arguments():
    service = PostgresqlDashboardService()
    with pytest.raises(TypeError):
        await service.get_business_overview_inventory_backlog(granularity="monthly", target_date="2026-12-01")
```

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest backend/tests/data_pipeline/test_postgresql_dashboard_service.py -q` → FAIL

- [ ] **Step 3: 改实现**

- 删除 `rank_inventory_backlog_rows`、`summarize_inventory_backlog_rows`、`_classify_inventory_backlog_restock_tier`、`_compute_checklist_dos_sales90`、`_normalize_inventory_backlog_sold_units_30d`、`_load_inventory_backlog_summary`、`_load_ranked_inventory_backlog_module_rows`（若别处仍引用，先在 Task 8 一起清；本任务只保留新路径）。
- 新签名：

```python
async def get_business_overview_inventory_backlog(self, limit: int = 20) -> dict[str, Any]:
    async with AsyncSessionLocal() as session:
        policies = await load_active_policies(session)
        thresholds = assert_thresholds_aligned(thresholds_from_policies(policies))
        rows = attach_days_since_restock(await load_backlog_rows(session))
    return {
        "summary": summarize_backlog_rows(rows, thresholds=thresholds),
        "top_products": rank_backlog_skus(rows, thresholds=thresholds, limit=limit),
    }
```

- [ ] **Step 4: 跑测试确认通过** — `python -m pytest backend/tests/data_pipeline/test_postgresql_dashboard_service.py backend/tests/data_pipeline/test_dashboard_online_query_policy_gates.py -q` → PASS（必须**先**改掉 `:9-15` 的 import 与 `:731-790` 三个 `rank_inventory_backlog_rows` 用例，否则文件无法收集）

- [ ] **Step 5: 提交**

```bash
git add backend/services/postgresql_dashboard_service.py backend/tests/data_pipeline/test_postgresql_dashboard_service.py
git commit -m "refactor(dashboard): delegate inventory backlog to single implementation"
```

---

### Task 7: 库存概览走同一条路

**Files:**
- Modify: `backend/services/inventory/overview_service.py:215-281`
- Test: `backend/tests/`（库存概览相关用例，先 grep 定位）

- [ ] **Step 1: 写失败测试**：断言 `get_summary()` 返回的 `restock_tiers` 与看板接口同源（同一批行、同一套门槛），不再读 `api.inventory_backlog_summary_module`。
- [ ] **Step 2: 跑测试确认失败**
- [ ] **Step 3: 改实现**：删掉那段 `SELECT ... FROM api.inventory_backlog_summary_module` 与 `normalize_policy_tier_buckets` 调用，改为调用 `backlog_current_service`（与 Task 6 同一入口）。`deep_stagnant_* / mid_stagnant_*` 这类旧标准指标若前端已不展示，随之删除；**先确认没有别的消费方**（grep 全仓）再删。
- [ ] **Step 4: 跑测试确认通过**
- [ ] **Step 5: 提交**

```bash
git commit -m "refactor(inventory): route overview summary through single backlog service"
```

---

### Task 8: 下线旧资产

**Files:**
- Delete: `sql/mart/inventory_backlog_base.sql`、`sql/api_modules/business_overview_inventory_backlog_module.sql`、`sql/api_modules/inventory_backlog_summary_module.sql`
- Modify: `backend/services/data_pipeline/refresh_registry.py:159-162,189-190,247,256-257,464-480`（含硬编码两个 api 视图的那段）、`dashboard_bootstrap.py:39-45`、`event_listeners.py:50,70`、`backend/tasks/refresh_queue_tasks.py:219-231`
- Modify（**部署链路，漏了会导致发布校验失败**）: `scripts/deploy_remote_production.sh:1638`（`DEFAULT_REBUILD_VIEW_TARGETS` 里含 `api.business_overview_inventory_backlog_module`）、`scripts/verify_remote_deploy_contracts.py:32`、`tests/test_verify_remote_deploy_contracts.py:31`
- Modify/Delete: `backend/tests/data_pipeline/test_inventory_backlog_module.py`（旧三条资产用例）、`test_inventory_backlog_asset_contract.py`、`test_dashboard_asset_modules.py:47-50`、`test_refresh_registry_targets.py:93`、`test_cache_warmup_service.py:47,81`、`test_postgresql_dashboard_router.py:844-938`、`backend/tests/test_refresh_queue_tasks.py:199-272,1076-1107`（旧目标被删后 `_modules_for_targets` 不再命中，这两处失效断言必须改）

- [ ] **Step 1: 写迁移**：`current_migrations/versions/<新版本>_drop_legacy_inventory_backlog_views.py`，`DROP VIEW IF EXISTS` 三个旧视图（顺序：先 api 后 mart）。
- [ ] **Step 2: 删 SQL 资产与注册项**，并把 `_INVENTORY_BACKLOG_ASSET_GROUP` 收敛为 `["mart.inventory_backlog_current", "api.sku_clearance_ranking_module"]`；同步改部署脚本与部署契约校验里的目标名。
- [ ] **Step 3: 更新/删除锁定旧契约的测试**（`test_inventory_backlog_tier_consistency.py` 已在 Task 6 删除）。
- [ ] **Step 4: 跑相关测试** — `python -m pytest backend/tests/data_pipeline backend/tests/test_refresh_queue_tasks.py tests/test_verify_remote_deploy_contracts.py -q`
- [ ] **Step 5: 提交**

```bash
git commit -m "chore(inventory): drop legacy backlog views and their contracts"
```

---

### Task 9: 接口契约与缓存

**Files:**
- Create: `backend/schemas/inventory_backlog.py`
- Modify: `backend/domains/business/routers/dashboard_api_postgresql.py:1202-1245`
- Modify: `backend/services/cache_warmup_service.py:81-89`（预热参数）与 `:260-267`（**调用点仍按旧签名传 `min_days/granularity/target_date`，不改必 TypeError**）
- Modify: `backend/tests/data_pipeline/test_postgresql_dashboard_router.py:844-938`（`:844-883` 断言透传期间参数；`:886-938` 用旧签名 stub 并断言 `days` 进缓存键 —— 改完应断言 422 与 `{"limit"}` 缓存键）
- Test: `backend/tests/data_pipeline/test_postgresql_dashboard_router.py`

- [ ] **Step 1: 写失败测试**（沿用本文件既有风格：`FastAPI()` + `AsyncClient(ASGITransport)`，**没有 `client` fixture**）

```python
@pytest.mark.asyncio
async def test_inventory_backlog_rejects_period_params(monkeypatch):
    class _ServiceStub:
        async def get_business_overview_inventory_backlog(self, limit=20):
            return {"summary": {"total_value": 0}, "top_products": []}

    monkeypatch.setattr(
        "backend.routers.dashboard_api_postgresql.get_postgresql_dashboard_service",
        lambda: _ServiceStub(),
    )
    app = FastAPI()
    app.state.dashboard_assets_report = {"ready": True}
    app.include_router(router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.get(
            "/api/dashboard/business-overview/inventory-backlog",
            params={"granularity": "monthly", "date": "2026-12-01"},
        )
    assert response.status_code == 422   # 与既有 _reject_business_overview_legacy_params 一致
```

> 既有约定：`dashboard_api_postgresql.py:88-100` 的 `_reject_business_overview_legacy_params` 抛 **422**。
> 本端点自己拒收 `granularity / date / days`（**不要**把 `granularity` 加进全局 legacy 集合 —— 其它端点它是合法参数）。
> 打桩路径沿用本文件既有写法 `backend.routers.dashboard_api_postgresql`（`:24-33` 的 autouse 桥接 fixture 会把它转回真实路由模块）；`app.state` 需要 `dashboard_assets_report`，若 `_resolve_cached_payload` 还要 `cache_service`，照 `:902-919` 的 stub 补一个。

- [ ] **Step 2: 跑测试确认失败** — `python -m pytest backend/tests/data_pipeline/test_postgresql_dashboard_router.py -q`

- [ ] **Step 3: 写 schema**

```python
from pydantic import BaseModel


class BacklogTierBucket(BaseModel):
    tier: str
    label: str
    threshold_days: int | None
    value: float
    ratio: float
    sku_count: int
    row_count: int


class BacklogSkuItem(BaseModel):
    rank: int
    platform_code: str
    product_sku: str
    product_name: str | None
    warehouse_count: int
    available_stock: float
    inventory_value: float
    days_since_restock: int | None
    restock_tier: str
    sold_units_30d: float | None
    checklist_dos_sales90: float | None


class BacklogSummary(BaseModel):
    total_value: float
    total_quantity: int
    total_row_count: int
    total_sku_count: int
    restock_tiers: list[BacklogTierBucket]
    data_as_of: dict[str, str]


class InventoryBacklogResponse(BaseModel):
    summary: BacklogSummary
    top_products: list[BacklogSkuItem]
```

- [ ] **Step 4: 改路由**

```python
@router.get("/business-overview/inventory-backlog", response_model=InventoryBacklogResponse)
async def get_business_overview_inventory_backlog_postgresql(
    request: Request, limit: int = Query(20, ge=1, le=200)
):
    try:
        await _require_dashboard_assets_ready(request)
        # 积压是「此刻的状态」：期间参数一律拒收，避免再次被当流水筛。
        forbidden = {"granularity", "date", "days"} & set(request.query_params)
        if forbidden:
            raise HTTPException(
                status_code=422,
                detail={"message": "库存积压是当前状态指标，不接受期间参数",
                        "params": sorted(forbidden)},
            )
        cache_params = _normalize_cache_params({"limit": limit})

        async def _produce_payload():
            service = get_postgresql_dashboard_service()
            result = await service.get_business_overview_inventory_backlog(limit=limit)
            # ⚠️ 本路由返回 JSONResponse，FastAPI **不会**自动套 response_model ⇒
            #    在这里显式校验，schema 才是真的生效。
            typed = InventoryBacklogResponse.model_validate(result)
            return json.loads(success_response(data=typed.model_dump(mode="json")).body.decode())
        ...
```

> ⚠️ 动手前先读 `backend/services/cache_service.py` 确认 `get_or_set_singleflight` 的真实签名（现有用例 `test_postgresql_dashboard_router.py:886-938` 显示它按 `cache_type + params` 调）。缓存键**只留 `limit`**；若该 API 不支持「跳过写入」，则在路由层对 `total_sku_count == 0` 的结果**直接返回不写缓存**，避免空结果被锁 5 分钟。
> 同时更新 `test_postgresql_dashboard_router.py:844-883`（它断言路由把 `days/granularity/date` 透传给 service，改完必须重写）。

- [ ] **Step 5: 改预热**：`cache_warmup_service.py:81-89` 去掉 `days` / `granularity` / `date`（缓存键必须与路由的 `{"limit"}` 一致）；`:260-267` 的调用点改成 `await service.get_business_overview_inventory_backlog(limit=...)`。
- [ ] **Step 6: 跑测试确认通过**
- [ ] **Step 7: 提交**

```bash
git commit -m "feat(dashboard): type inventory backlog contract and reject period params"
```

---

### Task 10: 前端

**Files:**
- Modify: `frontend/src/domains/business/views/BusinessOverview.vue:1027-1189, 2302-2357, 3276-3304`
- Modify: `frontend/src/domains/business/views/InventoryOverview.vue:160-179`（与 Task 4 同一批：四档兜底 → 渲染后端五档）
- Modify: `frontend/src/api/index.js:2566-2575`
- Modify: `frontend/tests/businessOverviewInventoryBacklogUi.test.mjs`

- [ ] **Step 1: 写失败测试**（node:test，源码断言）

```js
test('积压卡片不再自带门槛兜底，档位完全由后端下发', () => {
  assert.doesNotMatch(viewSource, /INVENTORY_TIER_FALLBACK/)
  assert.doesNotMatch(viewSource, /threshold_days: 60/)
})

test('积压接口调用不再传期间参数', () => {
  assert.doesNotMatch(viewSource, /getBusinessOverviewInventoryBacklog\(\{[\s\S]*granularity/)
})

test('卡片显示数据截至时间', () => {
  assert.match(viewSource, /数据截至/)
})
```

- [ ] **Step 2: 跑测试确认失败** — `node --test frontend/tests/businessOverviewInventoryBacklogUi.test.mjs`

- [ ] **Step 3: 改实现**
  - 删除 `INVENTORY_TIER_FALLBACK` 与 `inventoryTiers` 的兜底映射，直接渲染 `inventorySummary.restock_tiers`（后端已按固定顺序给全五档，含 `unknown`）。
  - 卡片从四档变五档：`unknown` 单独一格并标注「库龄不可算」，让五档加起来等于总数。
  - **删掉过时的脚注**：`BusinessOverview.vue:1073-1075` 那句「其中 N 行库龄不可算，未计入任何档位」不再成立（不可算现在是第五档），`unknown_restock_row_count` 字段也从 `inventorySummary` 里移除。
  - 加一行「数据截至 {data_as_of}」。
  - 表格改 SKU 级：**删「仓库」列**（改「仓数」`warehouse_count`）；**删「上次进货时间」列**（`stock_added_at`，新接口不再返回，`BusinessOverview.vue:1124` 留着会渲染空白）；**SKU 列从 `platform_sku` 改成 `product_sku`**（`:1099`，新接口只给 `product_sku`）；「距上次进货天数」保留；「积压价值」成为主排序依据。
  - `api.getBusinessOverviewInventoryBacklog` 只传 `limit`。
  - 表头列顺序变化后，同步更新 `businessOverviewInventoryBacklogUi.test.mjs` 里锁列序的断言。

- [ ] **Step 4: 跑测试 + 语法检查** — `node --test frontend/tests/businessOverviewInventoryBacklogUi.test.mjs`；`npx vue-tsc --noEmit`（或 `vite build`）
- [ ] **Step 5: 提交**

```bash
git commit -m "feat(frontend): render backlog tiers from backend and drop period params"
```

---

### Task 11: 防复发门禁

**Files:**
- Create: `backend/tests/test_inventory_backlog_ssot_gates.py`

- [ ] **Step 1: 写门禁测试**

```python
"""防复发门禁：口径只允许有一份。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# 计划 B（商品中心 / 滞销榜迁移）完成前，这两处是**已知例外**。
# 例外清单只许缩短，不许增长。
LEGACY_DAYS_SINCE_RESTOCK_SITES = {
    "sql/api_modules/sku_clearance_ranking_module.sql",
    "backend/services/inventory/inventory_restock_query_service.py",
}


def _strip_comments(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.strip().startswith("--"))


# ⚠️ needle 必须拆开拼：门禁会扫 backend/**/*.py，写成字面量会扫到自己。
_NEEDLE = "CURRENT_DATE" + " - " + "stock_added_at"
_SELF = "backend/tests/test_inventory_backlog_ssot_gates.py"


def test_no_new_sql_days_since_restock_implementations():
    offenders = []
    for path in list((ROOT / "sql").rglob("*.sql")) + list((ROOT / "backend").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in LEGACY_DAYS_SINCE_RESTOCK_SITES or rel == _SELF:
            continue
        if _NEEDLE in _strip_comments(path.read_text(encoding="utf-8")):
            offenders.append(rel)
    assert offenders == [], f"库龄只能在 Python 唯一实现里算，新增违规：{offenders}"


def test_legacy_exception_list_only_shrinks():
    assert len(LEGACY_DAYS_SINCE_RESTOCK_SITES) <= 2


def test_no_sql_tier_bucketing():
    """SQL 不许再分档（阈值只能来自档位表 + Python）。"""
    for path in (ROOT / "sql").rglob("*.sql"):
        code = _strip_comments(path.read_text(encoding="utf-8"))
        assert "min_restock_days" not in code or path.name == "sku_clearance_ranking_module.sql"


def test_buckets_always_add_up():
    from backend.services.inventory.inventory_restock_service import build_restock_tier_buckets
    rows = [
        {"platform_code": "m", "product_sku": "A", "available_stock": 1,
         "inventory_value": 10.0, "days_since_restock": 5},
        {"platform_code": "m", "product_sku": "B", "available_stock": 1,
         "inventory_value": 20.0, "days_since_restock": None},
    ]
    result = build_restock_tier_buckets(rows)
    assert round(sum(b["value"] for b in result["buckets"]), 2) == result["total_value"]
    assert sum(b["sku_count"] for b in result["buckets"]) == result["total_sku_count"]
```

- [ ] **Step 2: 跑门禁** — `python -m pytest backend/tests/test_inventory_backlog_ssot_gates.py -q` → 全部 PASS（若某条 FAIL，说明前面的任务没做干净）
- [ ] **Step 3: 提交**

```bash
git commit -m "test(inventory): add SSOT gates for backlog caliber"
```

---

### Task 12: 文档与债务台账

**Files:**
- Modify: `docs/team-skills/sea-metrics-language/references/metrics-dictionary.md`（积压/库龄条目）
- Modify: `docs/architecture/DASHBOARD.md`（积压走状态层，不走快照族）
- Modify: `docs/guides/VERIFICATION_MATRIX.md:52-67`（删除已解决的那条债务记录）
- Modify: `CHANGELOG.md`

- [ ] **Step 1: 指标词典**：写清「积压 = 当前状态、基准日 = 采集水位线、五档可加、榜单按金额排序」。
- [ ] **Step 2: 架构文档**：补一句「状态型指标不得接受期间参数」。
- [ ] **Step 3: 验证矩阵**：删掉 2026-11-04 那条「档位不一致」债务（已解决），新增一条「计划 B：商品中心库龄迁移待办」。
- [ ] **Step 4: 提交**

```bash
git commit -m "docs: record backlog caliber and close stale debt entry"
```

---

## 5. 验收标准

1. 看板接口**不带任何期间参数**也能返回全量积压；传 `granularity` / `date` / `days` 一律 422（与既有 legacy 参数拒收约定一致）。
2. 汇总五档货值之和 == `total_value`，五档 SKU 数之和 == `total_sku_count`（门禁测试锁死）。
3. 库龄基准日 = 平台水位线；停更时库龄不再凭空增长。
4. 榜单是 SKU 级、按金额降序、不含活跃档。
5. 库存概览页与看板给出同一批 SKU 的同一档位（同一服务，同一条路）。
6. 门禁测试全绿；`sql/` 与 `backend/` 中除计划 B 的两处已知例外外，不存在第二份库龄算法。
7. 前后端**同批上线**（接口拒收期间参数，前端同时不再传）。

## 6. 待业务拍板

1. **榜单排序基准**：按积压金额（推荐）还是按压得最久？
2. **不可算行**：单独一档展示（推荐），还是从总数里剔除？
3. **长期未刷新的行**：状态层保留最后一次已知库存，是否需要展示「最久未刷新」提示？（本计划只暴露 `row_seen_at`，不做阈值判断。）
4. **计划 B**（商品中心 / 滞销榜的库龄迁移）是否本轮一起做？它会改动最低售价输入，可能触发调价通知。

---

## 7. 实施后补记（2026-12-19）

### 7.1 v7.49.0 上线后发现的尾巴：监控僵尸行

`20261247` 只删了视图，**没清监控登记行** ⇒ 数据监控页出现 3 条 `status=missing`
假警报（`/api/data-pipeline/freshness` 实时核对对象存在性），血缘页多 7 条指向
不存在对象的边。

沿用 `20261104`（滞销清理排名模块下线）的口径「**模块退役必须连监控行一起清**」，
补一条迁移 `current_schema_20261248_cleanup_backlog_monitoring_rows`
（v7.49.1 发布）：清 `ops.data_freshness_log` 3 行 + `ops.data_lineage_registry` 7 行，
清理清单与 `20261247` 的下线清单由守护测试锁成**同一份**。

### 7.2 生产实测：基准日从「数据库当天」换成「平台水位线」后，积压会明显变小

生产库存快照是**月度**采集（2026-11-01 快照于 11-14 入库；2026-10-01 快照于 11-05 入库），
所以水位线（2026-11-14）天然滞后日历 35 天。旧口径拿数据库当天当基准日 ⇒
**把停更的这 35 天凭空算成库龄**：

| 基准日 | ≥60 天的 SKU | ≥60 天货值 | ≥90 天 SKU |
|---|---|---|---|
| 数据库当天（2026-12-19，旧口径） | 274 | ¥135,484.39 | 6 |
| 平台水位线（2026-11-14，新口径） | 6 | ¥6,818.00 | 0 |

⇒ 旧卡片里「大量积压」的大部分是**口径产物**，不是业务恶化。
这正是本计划 §1.3（库龄基准日 = 平台水位线）要根治的东西。

### 7.3 已知未落地项

- **库存采集的月度节奏**：水位线滞后日历 1~1.5 个月是既有事实；
  积压卡现在会显示「数据截至 2026-11-14」，采集是否需要提速请另立事项。
- **计划 B**（商品中心 / SKU 滞销榜的库龄迁移）本轮仍未做，由门禁冻结。
