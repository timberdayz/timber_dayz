"""订单身份级去重（2026-12-01）的口径守护。

背景：同一张订单被采集多次时，状态/金额一变，内容指纹 ``data_hash`` 也变
⇒ 哈希级去重拦不住 ⇒ 同一张订单在事实表里留下 2~3 行
⇒ 下游按行 ``SUM(paid_amount)`` 把同一笔成交加了两三遍
（生产实测：看板 GMV 虚高 27.9%，而订单数是准的）。

修复口径（**三处消费方必须一致**，否则有的看板修好了、有的没有）：

* ``sql/semantic/orders_atomic.sql``
  → ``semantic.fact_orders_atomic``（普通视图）→ ``semantic.fact_orders_atomic_mv``
  → 日/周粒度 mart 视图与 api 模块
* ``sql/semantic/orders_monthly_atomic_mv.sql``
  → ``semantic.fact_orders_monthly_atomic_mv`` → 月/平台月粒度 mart 视图
* ``sql/metabase_models/orders_model.sql``
  → BI 侧 ``{{MODEL:Orders}}``（业务概览/店铺排行/HR 月度指标）

共同规则：

1. ``collection_batch_key`` = 采集批次号（云端：同步写进 ``raw_data`` 的
   ``_cloud_sync_source_file_id``；本地：事实表 ``file_id``；都没有：入库时间分钟桶）。
   **三处必须逐字一致**，否则本地与云端会算出两个口径。
2. 同一订单只保留**最近一次采集**的那一批行（以平台现状为准）。
3. 保留「整批行」而不是「每单一行」：多 SKU 订单的每个 SKU 行都要留着，
   否则件数（连带率）会少算。
4. 没有订单号的行不参与订单级去重（各自独立成行，必须全部保留）。
"""

from __future__ import annotations

import re
from pathlib import Path

#: 三处消费方的订单去重资产
ORDER_DEDUP_ASSETS = (
    "sql/semantic/orders_atomic.sql",
    "sql/semantic/orders_monthly_atomic_mv.sql",
    "sql/metabase_models/orders_model.sql",
)

#: 批次标识的**唯一口径表达式**（三处必须逐字一致）
COLLECTION_BATCH_KEY_EXPRESSION = (
    "COALESCE(\n"
    "            NULLIF(raw_data->>'_cloud_sync_source_file_id', ''),\n"
    "            NULLIF(file_id::text, ''),\n"
    "            'T' || to_char(\n"
    "                date_trunc('minute', ingest_timestamp AT TIME ZONE 'UTC'),\n"
    "                'YYYYMMDDHH24MI'\n"
    "            )\n"
    "        ) AS collection_batch_key"
)

#: 订单身份级去重的三个 CTE（命名在三处保持一致，便于对拍）
ORDER_DEDUP_CTE_NAMES = (
    "order_batches AS",
    "latest_order_batch AS",
)


def _read(path_str: str) -> str:
    return Path(path_str).read_text(encoding="utf-8")


def test_order_dedup_assets_exist():
    for path_str in ORDER_DEDUP_ASSETS:
        assert Path(path_str).exists(), path_str


def test_every_order_consumer_has_order_level_dedup():
    """三处消费方都必须有「订单身份级去重」，少一处就有看板口径不一致。"""
    for path_str in ORDER_DEDUP_ASSETS:
        sql_text = _read(path_str)
        for cte_name in ORDER_DEDUP_CTE_NAMES:
            assert cte_name in sql_text, f"{path_str} 缺 CTE {cte_name}"
        assert "collection_batch_key" in sql_text, path_str
        # 「保留整批行」的判据：按批次键 JOIN，而不是每单只留一行
        assert (
            "AND d.collection_batch_key = l.collection_batch_key" in sql_text
        ), f"{path_str} 没按采集批次保留整批行"
        # 「最近一次采集」的判据：按批次入库时间倒序取第一条
        assert (
            "ORDER BY platform_code, order_id, batch_ingest DESC, collection_batch_key DESC"
            in sql_text
        ), f"{path_str} 没按批次入库时间取最新一次采集"


def test_collection_batch_key_expression_is_identical_everywhere():
    """批次口径只有一处定义：三处资产必须**逐字一致**（忽略空白差异），
    否则本地与云端会算出两个口径。"""
    normalized_ref = re.sub(r"\s+", "", COLLECTION_BATCH_KEY_EXPRESSION)
    for path_str in ORDER_DEDUP_ASSETS:
        sql_text = _read(path_str)
        normalized = re.sub(r"\s+", "", sql_text)
        assert (
            normalized_ref in normalized
        ), f"{path_str} 的 collection_batch_key 表达式与唯一口径不一致"


def test_hash_dedup_is_kept_as_first_layer():
    """哈希级去重**不能删**：它拦的是「内容完全一样」的重复行（另一类问题）。

    哈希去重的分区键里必须带 ``data_hash``（视图层按源店铺分区、
    物化视图层按解析后的店铺分区，两种写法都允许）。
    """
    for path_str in ORDER_DEDUP_ASSETS:
        sql_text = _read(path_str)
        assert "ROW_NUMBER() OVER (" in sql_text, path_str
        partitions = re.findall(r"PARTITION BY(.*?)ORDER BY", sql_text, re.S)
        assert partitions, f"{path_str} 没有去重分区"
        assert any(
            "data_hash" in partition for partition in partitions
        ), f"{path_str} 的哈希级去重分区里没有 data_hash"


def test_rows_without_order_id_are_never_dropped():
    """没有订单号的行必须保留：漏掉就是少算 GMV，比多算更难被发现。"""
    for path_str in ORDER_DEDUP_ASSETS:
        sql_text = _read(path_str)
        assert (
            "AND (d.order_id IS NULL OR d.order_id = '')" in sql_text
        ), f"{path_str} 缺「无订单号行全部保留」分支"


def test_mart_and_api_consumers_read_the_deduped_semantic_layer():
    """看板/接口层必须读**已去重**的语义层，不许直接汇总原始事实表。"""
    raw_table_readers = (
        "sql/mart/shop_day_kpi.sql",
        "sql/mart/shop_week_kpi.sql",
        "sql/mart/shop_month_kpi.sql",
        "sql/mart/platform_day_kpi.sql",
        "sql/mart/platform_week_kpi.sql",
        "sql/mart/platform_month_kpi.sql",
        "sql/api_modules/business_overview_kpi_module.sql",
        "sql/api_modules/business_overview_operational_metrics_module.sql",
        "sql/api_modules/business_overview_shop_racing_module.sql",
        "sql/api_modules/business_overview_shop_racing_monthly_module.sql",
        "sql/metabase_questions/business_overview_kpi.sql",
        "sql/metabase_questions/business_overview_shop_racing.sql",
        "sql/metabase_questions/business_overview_operational_metrics.sql",
        "sql/metabase_questions/business_overview_comparison.sql",
        "sql/metabase_questions/hr_shop_monthly_metrics.sql",
    )
    for path_str in raw_table_readers:
        sql_text = _read(path_str)
        assert "b_class.fact_" not in sql_text, f"{path_str} 直接读了原始事实表"
        # 允许直接读语义层，或读下游的 mart KPI 视图（它们本身就读语义层）
        assert any(
            marker in sql_text
            for marker in (
                "semantic.fact_orders",
                "mart.platform_month_kpi",
                "mart.shop_month_kpi",
                "mart.shop_week_kpi",
                "mart.shop_day_kpi",
                "{{MODEL:Orders",
            )
        ), f"{path_str} 没有走订单语义层"
