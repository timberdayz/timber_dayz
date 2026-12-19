from pathlib import Path


def _strip_sql_comments(sql_text: str) -> str:
    """去掉 SQL 注释行，只留真正的语句。"""
    return "\n".join(
        line for line in sql_text.splitlines() if not line.strip().startswith("--")
    )


def _assert_sql_asset(
    path_str: str, expected_prefix: str, required_terms: tuple[str, ...]
) -> None:
    sql_path = Path(path_str)
    assert sql_path.exists()
    sql_text = sql_path.read_text(encoding="utf-8")
    assert expected_prefix in sql_text
    for term in required_terms:
        assert term in sql_text


def test_product_day_kpi_sql_asset():
    _assert_sql_asset(
        "sql/mart/product_day_kpi.sql",
        "CREATE OR REPLACE VIEW mart.product_day_kpi AS",
        (
            "semantic.fact_products_atomic",
            "metric_date",
            "platform_code",
            "shop_id",
            "platform_sku",
            "sales_amount",
            "order_count",
        ),
    )


def test_inventory_current_sql_asset():
    _assert_sql_asset(
        "sql/mart/inventory_current.sql",
        "CREATE OR REPLACE VIEW mart.inventory_current AS",
        (
            "semantic.fact_inventory_snapshot",
            "ROW_NUMBER() OVER",
            "available_stock",
            "inventory_value",
            "snapshot_date",
        ),
    )


def test_inventory_snapshot_latest_sql_uses_company_scope_not_shop_scope():
    sql_text = Path("sql/mart/inventory_snapshot_latest.sql").read_text(
        encoding="utf-8"
    )
    assert "PARTITION BY platform_code" in sql_text
    assert "COALESCE(shop_id, '')" not in sql_text
    # 增量模式下同一天可能落多批 → 必须先按 (snapshot_date, SKU×仓) 取最新一行，
    # 不能直接 SUM（会把同一行重复累加，库存凭空翻倍）。
    # 行为由 test_inventory_snapshot_views_behavior.py 在真实 PostgreSQL 上守住。
    assert "ROW_NUMBER() OVER" in sql_text
    assert "day_rn = 1" in sql_text


def test_inventory_snapshot_change_sql_uses_company_scope_not_shop_scope():
    sql_text = Path("sql/mart/inventory_snapshot_change.sql").read_text(
        encoding="utf-8"
    )
    assert "PARTITION BY platform_code" in sql_text
    assert "COALESCE(shop_id, '')" not in sql_text
    assert "ROW_NUMBER() OVER" in sql_text
    assert "day_rn = 1" in sql_text


def test_inventory_backlog_current_sql_asset():
    """积压事实层只读状态层，且不含任何库龄/分档/日期口径。

    2026-12-19 重建：旧实现从快照族取数、带着 snapshot_date，
    接口按期间一筛就只剩「本期恰好被重采过的行」⇒ 整张卡塌成 0。
    """
    _assert_sql_asset(
        "sql/mart/inventory_backlog_current.sql",
        "CREATE OR REPLACE VIEW mart.inventory_backlog_current AS",
        (
            "mart.inventory_state",
            "stock_added_at",
            "row_seen_at",
            "available_stock",
            "inventory_value",
            "platform_as_of",
        ),
    )
    code_text = _strip_sql_comments(
        Path("sql/mart/inventory_backlog_current.sql").read_text(encoding="utf-8")
    )
    # 库龄与分档只能在 Python 唯一实现里算；日期口径不得回到这一层
    for forbidden in (
        "CURRENT_DATE",
        "days_since_restock",
        "snapshot_date",
        "min_restock_days",
    ):
        assert forbidden not in code_text


def test_retired_backlog_sql_assets_are_gone():
    """旧积压资产（带日期口径的那套）已下线，文件必须不在仓库里。"""
    for rel_path in (
        "sql/mart/inventory_backlog_base.sql",
        "sql/api_modules/business_overview_inventory_backlog_module.sql",
        "sql/api_modules/inventory_backlog_summary_module.sql",
    ):
        assert not Path(rel_path).exists(), f"{rel_path} 已下线，文件应被删除"
