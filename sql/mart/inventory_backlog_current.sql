CREATE SCHEMA IF NOT EXISTS mart;

-- 积压「当前状态」事实层：每 SKU×仓 一行，只读状态层。
--
-- 纪律（2026-12-19 积压模块重建）：
--   1. 只放**原子事实** —— 库龄、分档、占比一律不在这里算（Python 唯一实现
--      backend/services/inventory/inventory_restock_service.py）。
--   2. **不带 snapshot_date** —— 积压是「此刻的状态」，不是某天的流水。
--      旧实现（inventory_backlog_base）从快照族取数、带着 snapshot_date，
--      于是接口按期间一筛就只剩「本期恰好被重采过的行」⇒ 整张卡塌成 0。
--   3. platform_as_of = 该平台最近一次被采集看到的时间 = 库龄的基准日。
--      不用 CURRENT_DATE：停更几天库龄不该凭空变大。
--   4. 只算还有可售库存的仓：已清仓不压资金。
--
-- ⚠️ 本视图是**纯 SELECT 视图**，没有下游 api 视图依赖它，
--    所以重建它不需要先 DROP 下游（与旧 inventory_backlog_base 的 DROP 链不同）。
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
