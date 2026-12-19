from datetime import date, datetime, timezone

from backend.services.inventory.inventory_restock_service import (
    RESTOCK_TIER_ACTIVE,
    RESTOCK_TIER_DEEP,
    RESTOCK_TIER_LIGHT,
    RESTOCK_TIER_MID,
    RESTOCK_TIER_UNKNOWN,
    aggregate_sku_restock_days,
    aggregate_sku_restock_tier,
    build_restock_row,
    build_restock_tier_buckets,
    classify_restock_tier,
    compute_days_since_restock,
    has_stock,
)

AS_OF = date(2026, 10, 24)


def _bucket_row(**overrides):
    row = {
        "platform_code": "miaoshou",
        "product_sku": "A",
        "available_stock": 5,
        "inventory_value": 100.0,
        "days_since_restock": 10,
    }
    row.update(overrides)
    return row


def test_days_since_restock_counts_from_last_restock():
    assert (
        compute_days_since_restock(
            stock_added_at=datetime(2026, 7, 26, 3, 0, tzinfo=timezone.utc),
            as_of=AS_OF,
        )
        == 90
    )


def test_days_since_restock_accepts_plain_dates():
    assert (
        compute_days_since_restock(stock_added_at=date(2026, 4, 24), as_of=AS_OF) == 183
    )


def test_days_since_restock_is_zero_when_restocked_today():
    assert compute_days_since_restock(stock_added_at=AS_OF, as_of=AS_OF) == 0


def test_days_since_restock_never_goes_negative():
    assert (
        compute_days_since_restock(stock_added_at=date(2026, 11, 1), as_of=AS_OF) == 0
    )


def test_days_since_restock_is_unknown_without_baseline():
    assert compute_days_since_restock(stock_added_at=None, as_of=AS_OF) is None
    assert compute_days_since_restock(stock_added_at=AS_OF, as_of=None) is None


def test_tier_thresholds_follow_pricing_policy_table():
    """门槛与商品中心档位表一致：0 / 60 / 90 / 120。"""
    assert classify_restock_tier(0) == RESTOCK_TIER_ACTIVE
    assert classify_restock_tier(59) == RESTOCK_TIER_ACTIVE
    assert classify_restock_tier(60) == RESTOCK_TIER_LIGHT
    assert classify_restock_tier(89) == RESTOCK_TIER_LIGHT
    assert classify_restock_tier(90) == RESTOCK_TIER_MID
    assert classify_restock_tier(119) == RESTOCK_TIER_MID
    assert classify_restock_tier(120) == RESTOCK_TIER_DEEP
    assert classify_restock_tier(900) == RESTOCK_TIER_DEEP


def test_unknown_tier_never_falls_back_to_active():
    """缺料不得回落「活跃」——那会让最该降价的 SKU 拿最低折扣。"""
    assert classify_restock_tier(None) == RESTOCK_TIER_UNKNOWN
    assert classify_restock_tier(None) != RESTOCK_TIER_ACTIVE


def test_sku_aggregation_takes_longest_among_warehouses_with_stock():
    rows = [
        {"days_since_restock": 10, "available_stock": 5},
        {"days_since_restock": 240, "available_stock": 3},
        {"days_since_restock": 90, "available_stock": 0},
    ]

    assert aggregate_sku_restock_days(rows) == 240
    assert aggregate_sku_restock_tier(rows) == RESTOCK_TIER_DEEP


def test_sku_aggregation_ignores_warehouses_without_stock():
    rows = [
        {"days_since_restock": 500, "available_stock": 0},
        {"days_since_restock": 45, "available_stock": 2},
    ]

    assert aggregate_sku_restock_days(rows) == 45


def test_sku_aggregation_is_unknown_when_nothing_has_stock():
    rows = [{"days_since_restock": 500, "available_stock": 0}]

    assert aggregate_sku_restock_days(rows) is None
    assert aggregate_sku_restock_tier(rows) == RESTOCK_TIER_UNKNOWN


def test_has_stock_handles_none_and_bad_values():
    assert has_stock({"available_stock": 3}) is True
    assert has_stock({"available_stock": 0}) is False
    assert has_stock({"available_stock": None}) is False
    assert has_stock({"available_stock": "abc"}) is False
    assert has_stock({}) is False


def test_build_restock_row_exposes_tier_and_days():
    row = build_restock_row(
        platform_code="miaoshou",
        sku_key="SKU-1",
        warehouse_name="新加坡",
        stock_added_at=date(2026, 1, 1),
        as_of=AS_OF,
        available_stock=10,
    )

    assert row["days_since_restock"] == 296
    assert row["restock_tier"] == RESTOCK_TIER_DEEP
    assert row["platform_code"] == "miaoshou"
    assert row["warehouse_name"] == "新加坡"


# ── 2026-12-19 积压 SSOT 重建：汇总分组的纪律 ────────────────────────────


def test_buckets_are_mutually_exclusive_and_additive():
    """五档（活跃 / 三档滞销 / 不可算）货值之和 == 总货值。"""
    rows = [
        _bucket_row(product_sku="A", inventory_value=100.0, days_since_restock=10),
        _bucket_row(product_sku="B", inventory_value=200.0, days_since_restock=70),
        _bucket_row(product_sku="C", inventory_value=300.0, days_since_restock=None),
    ]
    result = build_restock_tier_buckets(rows)
    buckets = {bucket["tier"]: bucket for bucket in result["buckets"]}

    assert set(buckets) == {"active", "light", "mid", "deep", "unknown"}
    assert buckets["unknown"]["value"] == 300.0
    assert round(sum(b["value"] for b in result["buckets"]), 2) == result["total_value"]
    assert sum(b["sku_count"] for b in result["buckets"]) == result["total_sku_count"]


def test_bucket_labels_follow_thresholds_not_hardcoded_constants():
    """业务把门槛改成 45/90/150 时，分类与展示必须一起变。"""
    rows = [_bucket_row(days_since_restock=50)]
    result = build_restock_tier_buckets(rows, thresholds=(45, 90, 150))
    bucket = {b["tier"]: b for b in result["buckets"]}["light"]
    assert bucket["threshold_days"] == 45
    assert "45" in bucket["label"]
    assert "60" not in bucket["label"]


def test_unknown_tier_is_not_folded_into_active():
    """算不出库龄**不得**回落活跃 —— 回落会让最该降价的货拿最低折扣。"""
    rows = [_bucket_row(days_since_restock=None, inventory_value=300.0)]
    result = build_restock_tier_buckets(rows)
    buckets = {bucket["tier"]: bucket for bucket in result["buckets"]}
    assert buckets["unknown"]["sku_count"] == 1
    assert buckets["active"]["sku_count"] == 0
    assert result["unknown_row_count"] == 1


def test_bucket_sum_invariant_holds_for_mixed_inputs():
    """分档必须恒等可加：任何输入下各档之和都等于总数（口径分叉会被自检拦下）。"""
    rows = [
        _bucket_row(product_sku="A", inventory_value=10.5, days_since_restock=0),
        _bucket_row(product_sku="B", inventory_value=20.25, days_since_restock=59),
        _bucket_row(product_sku="C", inventory_value=30.75, days_since_restock=60),
        _bucket_row(product_sku="D", inventory_value=40.0, days_since_restock=90),
        _bucket_row(product_sku="E", inventory_value=50.5, days_since_restock=120),
        _bucket_row(product_sku="F", inventory_value=60.125, days_since_restock=None),
        _bucket_row(product_sku="G", inventory_value=70.0, days_since_restock=365),
    ]
    result = build_restock_tier_buckets(rows)
    assert round(sum(b["value"] for b in result["buckets"]), 2) == result["total_value"]
    assert sum(b["sku_count"] for b in result["buckets"]) == result["total_sku_count"]
    assert result["total_sku_count"] == 7
