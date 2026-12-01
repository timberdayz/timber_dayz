-- ====================================================
-- Orders Model - 订单数据域模型（CTE分层架构）
-- 版本: add-metabase-sql-retain-amount-sign (保留符号、shop_id 映射、畸形数据约定)
-- ====================================================
-- 用途：整合所有平台的订单数据，统一字段名，为前端提供完整数据支持
-- 数据源：b_class schema 下的所有 orders 相关表
-- 平台：shopee, tiktok, miaoshou
-- 粒度：daily, weekly, monthly
-- 去重策略：基于 data_hash，优先级 daily > weekly > monthly
-- 优化：CTE分层架构，提升可读性和维护性
-- ====================================================

WITH 
-- ====================================================
-- 第1层：字段映射（提取所有候选字段，不做格式化）
-- ====================================================
field_mapping AS (
  -- Shopee 日度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_shopee_orders_daily
  
  UNION ALL
  
  -- Shopee 周度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_shopee_orders_weekly
  
  UNION ALL
  
  -- Shopee 月度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_shopee_orders_monthly
  
  UNION ALL
  
  -- TikTok 日度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_tiktok_orders_daily
  
  UNION ALL
  
  -- TikTok 周度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_tiktok_orders_weekly
  
  UNION ALL
  
  -- TikTok 月度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_tiktok_orders_monthly
  
  UNION ALL
  
  -- 妙手ERP 日度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_miaoshou_orders_daily
  
  UNION ALL
  
  -- 妙手ERP 周度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_miaoshou_orders_weekly
  
  UNION ALL
  
  -- 妙手ERP 月度订单数据
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    semantic.resolve_alias(raw_data, data_domain, 'order_id', platform_code, granularity) AS order_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_status', platform_code, granularity) AS order_status_raw,
    NULL::text AS sales_amount_raw,  -- 已废止: 源表无「销售额」列, 恒 NULL
    semantic.resolve_alias(raw_data, data_domain, 'paid_amount', platform_code, granularity) AS paid_amount_raw,
    COALESCE(raw_data->>'产品原价', raw_data->>'product_original_price', raw_data->>'原价', raw_data->>'Original Price') AS product_original_price_raw,
    semantic.resolve_alias(raw_data, data_domain, 'estimated_settlement_amount', platform_code, granularity) AS estimated_settlement_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'profit', platform_code, granularity) AS profit_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_date', platform_code, granularity) AS order_time_raw,
    COALESCE(raw_data->>'付款时间', raw_data->>'支付时间', raw_data->>'payment_time', raw_data->>'Payment Time') AS payment_time_raw,
    COALESCE(raw_data->>'订单日期', raw_data->>'日期', raw_data->>'order_date', raw_data->>'Order Date') AS order_date_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_name', platform_code, granularity) AS product_name_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_id', platform_code, granularity) AS product_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_sku', platform_code, granularity) AS platform_sku_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sku_id', platform_code, granularity) AS sku_id_raw,
    semantic.resolve_alias(raw_data, data_domain, 'product_sku', platform_code, granularity) AS product_sku_raw,
    COALESCE(raw_data->>'商品类型', raw_data->>'product_type', raw_data->>'Product Type', raw_data->>'类型') AS product_type_raw,
    COALESCE(raw_data->>'出库仓库', raw_data->>'chu_ku_cang_ku', raw_data->>'outbound_warehouse', raw_data->>'仓库') AS outbound_warehouse_raw,
    semantic.resolve_alias(raw_data, data_domain, 'buyer_count', platform_code, granularity) AS buyer_count_raw,
    COALESCE(raw_data->>'订单数', raw_data->>'订单数量', raw_data->>'order_count', raw_data->>'Order Count') AS order_count_raw,
    semantic.resolve_alias(raw_data, data_domain, 'sales_volume', platform_code, granularity) AS product_quantity_raw,
    semantic.resolve_alias(raw_data, data_domain, 'purchase_amount', platform_code, granularity) AS purchase_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'order_original_amount', platform_code, granularity) AS order_original_amount_raw,
    semantic.resolve_alias(raw_data, data_domain, 'warehouse_operation_fee', platform_code, granularity) AS warehouse_operation_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'shipping_fee', platform_code, granularity) AS shipping_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'promotion_fee', platform_code, granularity) AS promotion_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_commission', platform_code, granularity) AS platform_commission_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_deduction_fee', platform_code, granularity) AS platform_deduction_fee_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_voucher', platform_code, granularity) AS platform_voucher_raw,
    semantic.resolve_alias(raw_data, data_domain, 'platform_service_fee', platform_code, granularity) AS platform_service_fee_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id
  FROM b_class.fact_miaoshou_orders_monthly
),

-- ====================================================
-- 第2层：数据清洗（统一格式化逻辑，处理破折号等特殊字符）
-- ====================================================
cleaned AS (
  SELECT 
    platform_code, shop_id, data_domain, granularity,
    metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
    order_id_raw AS order_id,
    order_status_raw AS order_status,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(sales_amount_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS sales_amount,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(paid_amount_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS paid_amount,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(product_original_price_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS product_original_price,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(estimated_settlement_amount_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS estimated_settlement_amount,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(profit_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS profit,
    -- 日期/时间字段：优先使用数据库已清洗的字段，其次从 raw_data 提取（假设数据同步已清洗）
    COALESCE(
      period_start_time,
      CASE 
        WHEN order_time_raw IS NOT NULL AND order_time_raw != '' AND order_time_raw != CHR(8212) AND order_time_raw != CHR(8211) AND order_time_raw != '-' THEN
          order_time_raw::TIMESTAMP
        ELSE NULL
      END,
      metric_date::TIMESTAMP
    ) AS order_time,
    CASE 
      WHEN payment_time_raw IS NOT NULL AND payment_time_raw != '' AND payment_time_raw != CHR(8212) AND payment_time_raw != CHR(8211) AND payment_time_raw != '-' THEN
        payment_time_raw::TIMESTAMP
      ELSE NULL
    END AS payment_time,
    -- order_date 直接使用数据库字段
    COALESCE(period_start_date, metric_date) AS order_date,
    product_name_raw AS product_name,
    product_id_raw AS product_id,
    platform_sku_raw AS platform_sku,
    sku_id_raw AS sku_id,
    product_sku_raw AS product_sku,
    product_type_raw AS product_type,
    outbound_warehouse_raw AS outbound_warehouse,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(buyer_count_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS buyer_count,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(order_count_raw, ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS order_count,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(product_quantity_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS product_quantity,
    -- 成本列（B 类，与 docs/COST_DATA_SOURCES_AND_DEFINITIONS.md 一致）
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(purchase_amount_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS purchase_amount,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(order_original_amount_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS order_original_amount,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(warehouse_operation_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS warehouse_operation_fee,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(shipping_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS shipping_fee,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(promotion_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS promotion_fee,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_commission_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS platform_commission,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_deduction_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS platform_deduction_fee,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_voucher_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS platform_voucher,
    (SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_service_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s) AS platform_service_fee,
    (COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(order_original_amount_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) - COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(purchase_amount_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) - COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(profit_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) - COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(warehouse_operation_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0)) AS platform_total_cost_derived,
    (COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(shipping_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) + COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(promotion_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) + COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_commission_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) + COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_deduction_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) + COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_voucher_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0) + COALESCE((SELECT CASE WHEN c ~ '^-?([0-9]+\.[0-9]*|[0-9]*\.[0-9]+|[0-9]+)$' AND c IS NOT NULL AND c != '' AND c != '-' AND c != '.' THEN c::NUMERIC ELSE NULL END FROM (SELECT REGEXP_REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(platform_service_fee_raw, ''), ',', ''), ' ', ''), CHR(8212), ''), CHR(8211), ''), $$[^0-9.-]$$, '', 'g') AS c) s), 0)) AS platform_total_cost_itemized,
    TRIM(COALESCE(raw_data->>'店铺', raw_data->>'店铺名称', '')) AS store_alias_raw,
    raw_data, header_columns, data_hash, ingest_timestamp, currency_code, file_id,
    -- ── 采集批次标识（2026-12-01） ──────────────────────────────
    --   同一张订单被采集多次时，用它判断「哪一次采集最新」：
    --   ① 云端：raw_data 内嵌的 `_cloud_sync_source_file_id`（同步写入的本地采集文件号）；
    --   ② 本地：事实表的 file_id 列；
    --   ③ 都没有：入库时间的分钟桶。
    COALESCE(
      NULLIF(raw_data->>'_cloud_sync_source_file_id', ''),
      NULLIF(file_id::text, ''),
      'T' || to_char(date_trunc('minute', ingest_timestamp AT TIME ZONE 'UTC'), 'YYYYMMDDHH24MI')
    ) AS collection_batch_key
  FROM field_mapping
),

-- ====================================================
-- 第3层：去重（基于 data_hash，优先级 daily > weekly > monthly）
-- ====================================================
deduplicated AS (
  SELECT 
    *,
    ROW_NUMBER() OVER (
      PARTITION BY platform_code, shop_id, data_hash 
      ORDER BY 
        CASE granularity
          WHEN 'daily' THEN 1
          WHEN 'weekly' THEN 2
          WHEN 'monthly' THEN 3
        END ASC,
        ingest_timestamp DESC
    ) AS rn
  FROM cleaned
),

-- ====================================================
-- 第3.2层：订单身份级去重（2026-12-01）
-- ====================================================
-- 为什么**在哈希去重之后还要再叠一层**：
--   哈希去重只能拦住「内容完全一样」的重复行。同一张订单被**再次采集**时，
--   状态或金额可能变了 ⇒ 内容指纹 data_hash 也变了 ⇒ 哈希去重拦不住
--   ⇒ 同一张订单在事实表里留下 2~3 行 ⇒ 下游按行 SUM(paid_amount)
--   把同一笔成交**加了两三遍**（生产实测：看板 GMV 虚高 27.9%）。
--
-- 口径：**同一张订单只保留最近一次采集的那一批行**（以平台现状为准）。
--   · 保留「整批行」而不是「每单一行」：多 SKU 订单的每个 SKU 行都要留着，
--     否则会漏掉件数（连带率会跟着错）。订单级金额只在其中一行上有值。
-- ⚠ 没有订单号的行**不参与**订单级去重：它们各自独立成行，必须全部保留。
order_batches AS (
  SELECT
    platform_code,
    order_id,
    collection_batch_key,
    MAX(ingest_timestamp) AS batch_ingest
  FROM deduplicated
  WHERE rn = 1
    AND order_id IS NOT NULL
    AND order_id <> ''
  GROUP BY platform_code, order_id, collection_batch_key
),
latest_order_batch AS (
  SELECT DISTINCT ON (platform_code, order_id)
    platform_code,
    order_id,
    collection_batch_key
  FROM order_batches
  ORDER BY platform_code, order_id, batch_ingest DESC, collection_batch_key DESC
),
order_deduplicated AS (
  SELECT d.*
  FROM deduplicated d
  JOIN latest_order_batch l
    ON d.platform_code = l.platform_code
   AND d.order_id = l.order_id
   AND d.collection_batch_key = l.collection_batch_key
  WHERE d.rn = 1
    AND d.order_id IS NOT NULL
    AND d.order_id <> ''
  UNION ALL
  SELECT d.*
  FROM deduplicated d
  WHERE d.rn = 1
    AND (d.order_id IS NULL OR d.order_id = '')
),

-- ====================================================
-- 第3.5层：shop_id 映射（店铺别称 -> core.platform_accounts，未匹配保留原 shop_id）
-- ====================================================
with_shop_resolved AS (
  SELECT
    d.platform_code,
    COALESCE(pa.mapped_shop_id, d.shop_id) AS shop_id,
    d.data_domain, d.granularity,
    d.metric_date, d.period_start_date, d.period_end_date, d.period_start_time, d.period_end_time,
    d.order_id, d.order_status,
    d.sales_amount, d.paid_amount, d.product_original_price, d.estimated_settlement_amount, d.profit,
    d.purchase_amount, d.order_original_amount, d.warehouse_operation_fee,
    d.shipping_fee, d.promotion_fee, d.platform_commission, d.platform_deduction_fee, d.platform_voucher, d.platform_service_fee,
    d.platform_total_cost_derived, d.platform_total_cost_itemized,
    d.order_time, d.payment_time, d.order_date,
    d.product_name, d.product_id, d.platform_sku, d.sku_id, d.product_sku, d.product_type, d.outbound_warehouse,
    d.buyer_count, d.order_count, d.product_quantity,
    d.raw_data, d.header_columns, d.data_hash, d.ingest_timestamp, d.currency_code
  FROM order_deduplicated d
  LEFT JOIN LATERAL (
    SELECT pa_inner.shop_id AS mapped_shop_id
    FROM core.platform_accounts pa_inner
    WHERE pa_inner.platform = d.platform_code
      AND (TRIM(COALESCE(d.store_alias_raw, '')) <> '' AND (TRIM(COALESCE(d.store_alias_raw, '')) = pa_inner.store_name OR TRIM(COALESCE(d.store_alias_raw, '')) = pa_inner.account_alias))
    ORDER BY pa_inner.id
    LIMIT 1
  ) pa ON true
)

-- ====================================================
-- 第4层：最终输出（只保留去重后的数据，设置默认值）
-- ====================================================
SELECT 
  platform_code, shop_id, data_domain, granularity,
  metric_date, period_start_date, period_end_date, period_start_time, period_end_time,
  order_id, order_status,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  sales_amount AS sales_amount,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  paid_amount AS paid_amount,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  product_original_price AS product_original_price,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  estimated_settlement_amount AS estimated_settlement_amount,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  profit AS profit,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  purchase_amount AS purchase_amount,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  order_original_amount AS order_original_amount,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  warehouse_operation_fee AS warehouse_operation_fee,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  shipping_fee AS shipping_fee,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  promotion_fee AS promotion_fee,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  platform_commission AS platform_commission,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  platform_deduction_fee AS platform_deduction_fee,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  platform_voucher AS platform_voucher,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  platform_service_fee AS platform_service_fee,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  platform_total_cost_derived AS platform_total_cost_derived,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  platform_total_cost_itemized AS platform_total_cost_itemized,
  order_time, payment_time, order_date,
  product_name, product_id, platform_sku, sku_id, product_sku, product_type, outbound_warehouse,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  buyer_count AS buyer_count,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  order_count AS order_count,
  -- ⚠ 不再 COALESCE(..., 0): 「取不到数」= NULL(不知道), 不冒充 0
  product_quantity AS product_quantity,
  raw_data, header_columns, data_hash, ingest_timestamp, currency_code
FROM with_shop_resolved
