"""积压唯一业务实现（backlog_current_service）的纯函数测试。"""

from datetime import datetime, timezone


def _row(**overrides):
    row = {
        "platform_code": "miaoshou",
        "sku_key": "A-00001",
        "platform_sku": "A-00001",
        "product_sku": "A-00001",
        "product_name": "商品 A",
        "warehouse_name": "新加坡仓",
        "warehouse_code": "SG",
        "available_stock": 5,
        "on_hand_stock": 5,
        "inventory_value": 100.0,
        "stock_added_at": datetime(2026, 12, 9, tzinfo=timezone.utc),
        "row_seen_at": datetime(2026, 12, 19, tzinfo=timezone.utc),
        "platform_as_of": datetime(2026, 12, 19, tzinfo=timezone.utc),
        "checklist_sales_30d": 3,
        "checklist_sales_90d": 9,
    }
    row.update(overrides)
    return row


def test_summarize_uses_platform_watermark_as_of():
    """库龄基准日 = 平台采集水位线，不是数据库当天。"""
    from backend.services.inventory.backlog_current_service import (
        attach_days_since_restock,
        summarize_backlog_rows,
    )

    enriched = attach_days_since_restock([_row()])
    assert enriched[0]["days_since_restock"] == 10

    summary = summarize_backlog_rows(enriched, thresholds=(60, 90, 120))
    assert summary["restock_tiers"][0]["tier"] == "active"
    assert summary["data_as_of"] == {
        "miaoshou": datetime(2026, 12, 19, tzinfo=timezone.utc).isoformat()
    }
    assert summary["total_value"] == 100.0
    assert summary["total_sku_count"] == 1


def test_summarize_buckets_are_additive():
    """五档货值之和 = 总货值（含「不可算」那一档）。"""
    from backend.services.inventory.backlog_current_service import (
        attach_days_since_restock,
        summarize_backlog_rows,
    )

    rows = [
        _row(product_sku="A", inventory_value=100.0, days_hint=10),
        _row(product_sku="B", inventory_value=200.0, days_hint=70),
        _row(product_sku="C", inventory_value=300.0, stock_added_at=None),
    ]
    enriched = []
    for row in rows:
        row.pop("days_hint", None)
        enriched.append(row)
    enriched = attach_days_since_restock(enriched)

    summary = summarize_backlog_rows(enriched, thresholds=(60, 90, 120))
    tiers = {bucket["tier"]: bucket for bucket in summary["restock_tiers"]}
    assert set(tiers) == {"active", "light", "mid", "deep", "unknown"}
    assert tiers["unknown"]["value"] == 300.0
    assert round(sum(b["value"] for b in summary["restock_tiers"]), 2) == (
        summary["total_value"]
    )
    assert sum(b["sku_count"] for b in summary["restock_tiers"]) == (
        summary["total_sku_count"]
    )


def test_rank_is_sku_level_sorted_by_value():
    """榜单 SKU 级（多仓合并）、按金额降序、不含活跃档。"""
    from backend.services.inventory.backlog_current_service import rank_backlog_skus

    rows = [
        _row(product_sku="A", warehouse_name="W1", inventory_value=50.0,
             days_since_restock=200),
        _row(product_sku="A", warehouse_name="W2", inventory_value=60.0,
             days_since_restock=100),
        _row(product_sku="B", warehouse_name="W1", inventory_value=500.0,
             days_since_restock=65),
        _row(product_sku="C", warehouse_name="W1", inventory_value=999.0,
             days_since_restock=5),
    ]
    ranked = rank_backlog_skus(rows, thresholds=(60, 90, 120), limit=20)

    assert [item["product_sku"] for item in ranked] == ["B", "A"]
    assert ranked[0]["rank"] == 1
    assert ranked[1]["warehouse_count"] == 2
    assert ranked[1]["inventory_value"] == 110.0
    # SKU 级库龄 = 各仓**最长**（一个仓压着没补货，这货整体就压着）
    assert ranked[1]["days_since_restock"] == 200
    assert ranked[1]["restock_tier"] == "deep"


def test_attach_falls_back_to_sku_key_for_grouping_key():
    """product_sku 为空时回落 sku_key —— 汇总与榜单必须用同一个分组键。"""
    from backend.services.inventory.backlog_current_service import (
        attach_days_since_restock,
    )

    enriched = attach_days_since_restock([_row(product_sku=None)])
    assert enriched[0]["product_sku"] == "A-00001"
