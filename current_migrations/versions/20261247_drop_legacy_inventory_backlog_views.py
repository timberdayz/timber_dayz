"""下线旧积压资产：``mart.inventory_backlog_base`` + 2 个 api 视图。

背景
----
2026-12-19 重建「库存积压与滞销风险」模块，旧实现有四处结构性问题：

1. **事实源错位**：旧基表从 ``mart.inventory_snapshot_latest``（快照族）取数，
   行上带着 ``snapshot_date``。积压是「此刻的状态」，却建在带日期的事实上。
2. **语义错位**：接口按期间过滤（``snapshot_date BETWEEN``），于是只剩
   「本期恰好被重新采到过的行」⇒ 看板整张卡塌成 0 行 / 0 SKU / ¥0.00。
3. **口径多份**：库龄算法有 4 份副本（其中 3 份用 ``CURRENT_DATE`` 当基准日），
   档位门槛有 4 份副本，同一指标有 2 条读取路径。
4. **展示自相矛盾**：不可算行计入总数却不计入任何档位；榜单行级而卡片 SKU 级。

新实现
------
* 事实层：``mart.inventory_backlog_current``（只读 ``mart.inventory_state``，
  不带日期口径，不在 SQL 里算库龄/分档）；
* 库龄与分档：Python 唯一实现
  （``backend/services/inventory/inventory_restock_service.py``），
  基准日 = 平台采集水位线；
* 门槛：``finance.sku_pricing_policies`` 唯一来源；
* 消费方：业务概览卡与库存概览页**都**调
  ``backend/services/inventory/backlog_current_service.py``（同一条路）。

删什么
------
* ``api.business_overview_inventory_backlog_module``
* ``api.inventory_backlog_summary_module``
* ``mart.inventory_backlog_base``

删序
----
**先下游后上游**：两个 api 视图都依赖 ``mart.inventory_backlog_base``，
所以必须先删 api 再删 mart。

⚠️ 不用 CASCADE
--------------
沿用 ``20261241`` / ``20261245`` 的口径：万一还有意料之外的引用，
宁可报错停下，也不静默删掉别的东西。

⚠️ 刷新登记同步下线
------------------
这 3 个视图原先登记在 ``backend/services/data_pipeline/refresh_registry.py`` 的
``PIPELINE_DEPENDENCIES`` / ``SQL_TARGET_PATHS`` 里，**必须同步删除** ——
``expand_downstream_targets()`` 会从 ``semantic.fact_orders_atomic``
自动展开全部已登记下游，登记不删 ⇒ 每次订单刷新仍会尝试重建已删除的视图
⇒ 刷新任务持续报错。本迁移的代码侧下线已一并处理。

downgrade
---------
视图**没有数据**，重建即完整恢复 ⇒ downgrade 内嵌被删视图的**原始定义**
（逐字取自被删的 3 个 ``sql/`` 资产文件），按「先上游后下游」顺序重建。

⚠️ 内嵌定义不构成第二份 SSOT：这些视图已下线，**没有任何活动路径会重建
它们**（不在 ``SQL_TARGET_PATHS`` 里 ⇒ 刷新流程与 bootstrap 都不会碰），
内嵌定义只服务于 downgrade 回滚 ⇒ 漂移风险为零。

⚠️ 重建前必须先确认上游关系存在（2026-12-19 实测踩坑）
--------------------------------------------------------
这 3 个旧视图是**资产视图**（由 ``sql/`` 资产文件建、由刷新链路维护），
**不是迁移创建的**。而它们的定义依赖两个同样是资产产物的上游：

* ``mart.inventory_state`` —— 采集写入的状态表（``sql/mart/inventory_state.sql``）
* ``mart.inventory_snapshot_latest`` —— 快照族视图

两种数据库形态：

* **生产库（资产齐备）**：两个上游都在 ⇒ downgrade 精确还原下线前的视图
  ⇒ 回滚代码后旧接口仍可读。
* **全新库（只跑迁移链）**：``mart.inventory_state`` **不存在**
  （它是采集资产，不是迁移产物）⇒ 资产版定义无法应用 ⇒ 跳过重建并打印说明。
  这种库里旧视图本就是基线（``20260805``）建的另一副面孔，
  重建资产版定义既无必要也无可能。

⇒ 因此 downgrade 按**每个视图各自依赖的上游**逐条守卫：
缺上游 ⇒ 跳过该条（不是错误），沿用 ``20261241`` / ``20261242`` /
``20261104`` 的同一套守卫式口径。
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "current_schema_20261247_drop_legacy_inventory_backlog_views"
down_revision = "current_schema_20261245_drop_b_cost_analysis_views"
branch_labels = None
depends_on = None


#: 被删除的视图 —— **按删除顺序排列**（下游 api 在前，上游 mart 在后）。
DROPPED_VIEWS = (
    "api.business_overview_inventory_backlog_module",
    "api.inventory_backlog_summary_module",
    "mart.inventory_backlog_base",
)


#: downgrade 时重建视图用的原始定义 —— **按创建顺序排列**（上游 mart 在前）。
RECREATE_VIEW_STATEMENTS: tuple[str, ...] = (
    # ── sql/mart/inventory_backlog_base.sql ───────────────────────────
    """CREATE SCHEMA IF NOT EXISTS mart;

CREATE OR REPLACE VIEW mart.inventory_backlog_base AS
WITH latest AS (
    SELECT
        snapshot_date,
        platform_code,
        NULL::text AS shop_id,
        product_id,
        product_name,
        platform_sku,
        sku_id,
        product_sku,
        warehouse_name,
        warehouse_code,
        available_stock,
        on_hand_stock,
        inventory_value
    FROM mart.inventory_snapshot_latest
),
state AS (
    SELECT
        platform_code,
        sku_key,
        warehouse_name,
        warehouse_code,
        stock_added_at,
        row_seen_at,
        row_written_at,
        checklist_sales_7d,
        checklist_sales_30d,
        checklist_sales_60d,
        checklist_sales_90d
    FROM mart.inventory_state
),
joined_backlog AS (
    SELECT
        l.snapshot_date,
        l.platform_code,
        l.shop_id,
        l.product_id,
        l.product_name,
        l.platform_sku,
        l.product_sku,
        l.warehouse_name,
        COALESCE(s.warehouse_code, l.warehouse_code) AS warehouse_code,
        l.available_stock,
        l.on_hand_stock,
        l.inventory_value,
        s.stock_added_at,
        s.row_seen_at,
        s.row_written_at,
        s.checklist_sales_7d,
        s.checklist_sales_30d,
        s.checklist_sales_60d,
        s.checklist_sales_90d,
        CASE
            WHEN s.stock_added_at IS NULL THEN NULL
            ELSE (CURRENT_DATE - s.stock_added_at::date)
        END AS days_since_restock
    FROM latest l
    LEFT JOIN state s
        ON s.platform_code = l.platform_code
       AND s.sku_key = COALESCE(
            NULLIF(l.platform_sku, ''),
            NULLIF(l.product_sku, ''),
            NULLIF(l.sku_id, ''),
            NULLIF(l.product_id, '')
       )
       AND COALESCE(s.warehouse_name, '') = COALESCE(l.warehouse_name, '')
    WHERE l.available_stock > 0
)
SELECT
    snapshot_date,
    platform_code,
    shop_id,
    product_id,
    product_name,
    platform_sku,
    product_sku,
    warehouse_name,
    warehouse_code,
    available_stock,
    on_hand_stock,
    inventory_value,
    stock_added_at,
    row_seen_at,
    row_written_at,
    days_since_restock,
    checklist_sales_7d,
    checklist_sales_30d,
    checklist_sales_60d,
    checklist_sales_90d
FROM joined_backlog;""",
    # ── sql/api_modules/business_overview_inventory_backlog_module.sql ──
    """CREATE SCHEMA IF NOT EXISTS api;

CREATE OR REPLACE VIEW api.business_overview_inventory_backlog_module AS
SELECT
    snapshot_date,
    platform_code,
    shop_id,
    product_id,
    product_name,
    platform_sku,
    product_sku,
    warehouse_name,
    available_stock,
    on_hand_stock,
    inventory_value,
    stock_added_at,
    row_seen_at,
    row_written_at,
    days_since_restock,
    checklist_sales_7d,
    checklist_sales_30d,
    checklist_sales_60d,
    checklist_sales_90d
FROM mart.inventory_backlog_base;""",
    # ── sql/api_modules/inventory_backlog_summary_module.sql ───────────
    """CREATE SCHEMA IF NOT EXISTS api;

CREATE OR REPLACE VIEW api.inventory_backlog_summary_module AS
WITH base AS (
    SELECT
        COALESCE(inventory_value, 0) AS inventory_value,
        COALESCE(available_stock, 0) AS available_stock,
        days_since_restock,
        platform_code,
        product_sku
    FROM mart.inventory_backlog_base
),
policy AS (
    SELECT min_restock_days, tier_label
    FROM finance.sku_pricing_policies
    WHERE status = 'active' AND effective_to IS NULL
),
sku AS (
    SELECT
        platform_code,
        product_sku,
        MAX(days_since_restock) FILTER (WHERE available_stock > 0) AS sku_days,
        SUM(inventory_value) AS sku_value,
        COUNT(*) AS sku_row_count
    FROM base
    GROUP BY platform_code, product_sku
),
assigned AS (
    SELECT
        s.platform_code,
        s.product_sku,
        s.sku_value,
        s.sku_row_count,
        1 AS row_marker,
        COALESCE(
            (
                SELECT MAX(p.min_restock_days)
                FROM policy p
                WHERE p.min_restock_days <= s.sku_days
            ),
            (SELECT MIN(p.min_restock_days) FROM policy p)
        ) AS tier_threshold
    FROM sku s
    WHERE s.sku_days IS NOT NULL
),
tiers AS (
    SELECT
        p.min_restock_days,
        p.tier_label,
        COALESCE(SUM(a.sku_row_count), 0) AS row_count,
        COUNT(a.row_marker) AS sku_count,
        COALESCE(SUM(a.sku_value), 0) AS inventory_value
    FROM policy p
    LEFT JOIN assigned a ON a.tier_threshold = p.min_restock_days
    GROUP BY p.min_restock_days, p.tier_label
)
SELECT
    SUM(inventory_value) AS total_value,
    SUM(available_stock) AS total_quantity,
    COUNT(*) AS total_row_count,
    COUNT(DISTINCT (platform_code, product_sku)) AS total_sku_count,
    COUNT(*) FILTER (WHERE days_since_restock IS NULL) AS unknown_restock_row_count,
    SUM(CASE WHEN days_since_restock >= 180 THEN inventory_value ELSE 0 END) AS deep_stagnant_value,
    SUM(
        CASE
            WHEN days_since_restock >= 90 AND days_since_restock < 180 THEN inventory_value
            ELSE 0
        END
    ) AS mid_stagnant_value,
    COUNT(*) FILTER (WHERE days_since_restock >= 180) AS deep_stagnant_row_count,
    COUNT(*) FILTER (WHERE days_since_restock >= 90 AND days_since_restock < 180) AS mid_stagnant_row_count,
    COUNT(DISTINCT (platform_code, product_sku))
        FILTER (WHERE days_since_restock >= 180) AS deep_stagnant_sku_count,
    COUNT(DISTINCT (platform_code, product_sku))
        FILTER (WHERE days_since_restock >= 90 AND days_since_restock < 180) AS mid_stagnant_sku_count,
    COUNT(DISTINCT (platform_code, product_sku))
        FILTER (WHERE days_since_restock < 30) AS active_sku_count,
    COALESCE(
        (
            SELECT jsonb_agg(
                jsonb_build_object(
                    'min_restock_days', t.min_restock_days,
                    'tier_label', t.tier_label,
                    'row_count', t.row_count,
                    'sku_count', t.sku_count,
                    'inventory_value', t.inventory_value
                )
                ORDER BY t.min_restock_days
            )
            FROM tiers t
        ),
        '[]'::jsonb
    ) AS restock_tiers
FROM base;""",
)

#: 每条重建语句所依赖的**上游关系** —— 与 ``RECREATE_VIEW_STATEMENTS``
#: **同序同长**（守卫式回滚，见文件头「重建前必须先确认上游关系存在」）。
#:
#: * ``mart.inventory_state`` / ``mart.inventory_snapshot_latest`` 是**采集资产**
#:   （由 ``sql/mart/*.sql`` 建），全新库里不存在 ⇒ 资产版定义无法应用 ⇒ 跳过；
#: * ``finance.sku_pricing_policies`` 是迁移建的表 ⇒ 两个库形态里都在。
RECREATE_VIEW_DEPENDENCIES: tuple[tuple[str, ...], ...] = (
    ("mart.inventory_snapshot_latest", "mart.inventory_state"),
    ("mart.inventory_backlog_base",),
    ("mart.inventory_backlog_base", "finance.sku_pricing_policies"),
)


def _relation_exists(bind, name: str) -> bool:
    """关系（表 / 视图 / 物化视图）是否存在 —— 守卫式回滚用。"""
    return (
        bind.execute(sa.text("SELECT to_regclass(:name)"), {"name": name})
        .scalar_one_or_none()
        is not None
    )


def upgrade() -> None:
    """删除这 3 个视图（下游 api 在前，上游 mart 在后）。"""
    bind = op.get_bind()
    for view in DROPPED_VIEWS:
        # ⚠️ 不用 CASCADE：万一还有意料之外的引用，宁可报错停下，也不静默删掉别的视图。
        bind.execute(sa.text(f"DROP VIEW IF EXISTS {view}"))


def downgrade() -> None:
    """重建这 3 个视图（上游 mart 在前，下游 api 在后）。

    上游关系不存在时（全新库里 ``mart.inventory_state`` 是采集资产、不是迁移产物）
    ⇒ **跳过**对应重建并打印说明 —— 沿用 ``20261241`` / ``20261242`` /
    ``20261104`` 的同一套守卫式回滚口径，不把「库形态不同」当成迁移失败。
    """
    bind = op.get_bind()
    for statement, dependencies in zip(
        RECREATE_VIEW_STATEMENTS, RECREATE_VIEW_DEPENDENCIES
    ):
        missing = [name for name in dependencies if not _relation_exists(bind, name)]
        if missing:
            print(
                "[20261247] 跳过重建旧积压视图（上游关系不存在: {0}）".format(
                    ", ".join(missing)
                )
            )
            continue
        bind.execute(sa.text(statement))
