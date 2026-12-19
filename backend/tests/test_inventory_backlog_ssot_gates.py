"""防复发门禁：库存积压的口径**只允许有一份**（2026-12-19）。

三条纪律
--------
1. **库龄只能在 Python 唯一实现里算** —— SQL 侧再写一份
   （``CURRENT_DATE - stock_added_at``）就是又一份口径，迟早漂移。
   例外清单只许**缩短**（计划 B：商品中心 / 滞销榜迁移后清空）。
2. **SQL 不得分档** —— 档位门槛来自业务定价档位表，判定在 Python。
3. **各档必须互斥可加** —— 五档货值之和 = 总货值，SKU 数之和 = 总 SKU 数。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: 计划 B（商品中心 / SKU 滞销榜迁移）完成前的**已知例外**。
#: 例外清单只许缩短，不许增长。
LEGACY_DAYS_SINCE_RESTOCK_SITES = {
    "sql/api_modules/sku_clearance_ranking_module.sql",
    "backend/services/inventory/inventory_restock_query_service.py",
}

#: 门禁文件自身（needle 在下面拼出来，但文件路径仍需排除）。
_SELF = "backend/tests/test_inventory_backlog_ssot_gates.py"

#: needle 必须拆开拼：门禁会扫 backend/**/*.py，写成字面量会扫到自己。
_NEEDLE = "CURRENT_DATE" + " - " + "stock_added_at"


def _strip_comments(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("--")
    )


def _rel_paths() -> list[str]:
    files = list((ROOT / "sql").rglob("*.sql")) + list((ROOT / "backend").rglob("*.py"))
    return [path.relative_to(ROOT).as_posix() for path in files]


def test_no_new_sql_days_since_restock_implementations():
    offenders = []
    for rel in _rel_paths():
        if rel in LEGACY_DAYS_SINCE_RESTOCK_SITES or rel == _SELF:
            continue
        source = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        if _NEEDLE in _strip_comments(source):
            offenders.append(rel)
    assert offenders == [], f"库龄只能在 Python 唯一实现里算，新增违规：{offenders}"


def test_legacy_exception_list_only_shrinks():
    """例外清单只许缩短，不许增长。"""
    assert len(LEGACY_DAYS_SINCE_RESTOCK_SITES) <= 2


def test_sql_does_not_bucket_by_restock_tier():
    """SQL 不得再按库龄分档（阈值只能来自档位表 + Python 唯一实现）。"""
    offenders = []
    for path in (ROOT / "sql").rglob("*.sql"):
        rel = path.relative_to(ROOT).as_posix()
        if rel in LEGACY_DAYS_SINCE_RESTOCK_SITES:
            continue
        code = _strip_comments(path.read_text(encoding="utf-8", errors="replace"))
        if "min_restock_days" in code:
            offenders.append(rel)
    assert offenders == [], f"分档只能在 Python 唯一实现里做：{offenders}"


def test_buckets_always_add_up():
    """各档必须互斥可加：对不上就是口径分叉，必须立刻暴露。"""
    from backend.services.inventory.inventory_restock_service import (
        build_restock_tier_buckets,
    )

    rows = [
        {
            "platform_code": "m",
            "product_sku": "A",
            "available_stock": 1,
            "inventory_value": 10.0,
            "days_since_restock": 5,
        },
        {
            "platform_code": "m",
            "product_sku": "B",
            "available_stock": 1,
            "inventory_value": 20.0,
            "days_since_restock": None,
        },
    ]
    result = build_restock_tier_buckets(rows)
    assert round(sum(b["value"] for b in result["buckets"]), 2) == result["total_value"]
    assert sum(b["sku_count"] for b in result["buckets"]) == result["total_sku_count"]


def test_backlog_fact_view_carries_no_date_caliber():
    """积压事实层不得带日期口径（它是「此刻的状态」）。"""
    code = _strip_comments(
        (ROOT / "sql/mart/inventory_backlog_current.sql").read_text(encoding="utf-8")
    )
    for forbidden in ("CURRENT_DATE", "days_since_restock", "snapshot_date"):
        assert forbidden not in code


def test_thresholds_come_from_pricing_policy_table():
    """门槛的唯一来源是业务定价档位表 —— 服务层必须从表里读。"""
    from backend.services.inventory import restock_policy_service

    source = Path(restock_policy_service.__file__).read_text(encoding="utf-8")
    assert "finance.sku_pricing_policies" in source
