"""守护：**读取 SAEnum 列做等值比较，必须走 `normalize_enum_value`**。

背景（2026-12-18 生产实测）
===========================

`HRIncomeCalculationService._load_eligible_shop_keys()` 里曾经写着::

    if str(getattr(row, "business_role", "") or "") != "operating_store":
        continue

`business_role` 是 ``SAEnum(ShopAccountBusinessRole)`` 列，ORM 返回的是**枚举成员**。
Python 3.11 的 ``Enum.__str__`` 给出的是 ``'ShopAccountBusinessRole.operating_store'``，
**永远不等于** ``'operating_store'`` ⇒ 这一行把**全部**有效经营店铺判成无效：

* 生产 ``core.shop_accounts`` 里明明有 18 条 ``enabled=true + operating_store``，
  但函数返回的 eligible 集合是**空集**；
* 于是每一家店的 ``shop_eligible=false`` ⇒ 结算预览把 ``allocatable_profit_amount``
  强制成 0、``estimated_commission`` 强制成 0，
  零提成原因统一报「该店账号已停用或不是经营店铺，本月暂不参与提成」；
* 归属页于是出现「店铺经营利润 ¥138.57 / 可分配利润 ¥138.57，**但预计提成 ¥0.00**」的自相矛盾。

这个坑 **2026-11-07 已经在 ``shop_identity_reconciliation_service`` 上踩过一次**，
`modules/core/validators.py::normalize_enum_value` 就是那次的产物，
并且写着「凡是读取 SAEnum 列做比较的地方，都必须经过本函数」⇒
本次是**绕过既有 SSOT**，不是没规矩。

守护方式
========

* **行为断言**：喂真枚举成员进去，断言店被保留（只 grep 源码挡不住「换个写法又错」）。
* **源码断言**：`_load_eligible_shop_keys` 必须引用 `normalize_enum_value`。
* **全仓扫描**：任何 `str(getattr(..., "business_role", ...))` 形式的比较都不许再出现。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.services.hr_income_calculation_service import HRIncomeCalculationService
from modules.core.db.schema_parts.platform import ShopAccountBusinessRole
from modules.core.validators import normalize_enum_value

REPO_ROOT = Path(__file__).resolve().parents[2]


class _MockResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    def scalars(self):
        return self

    def all(self):
        return self._rows


def _service_with_shop_accounts(rows):
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_MockResult(rows=rows))
    return HRIncomeCalculationService(db=db)


def test_normalize_enum_value_is_the_single_comparison_entry():
    """SSOT 自身的行为：枚举成员 → 裸字符串；裸字符串 → 原样。"""
    assert normalize_enum_value(ShopAccountBusinessRole.operating_store) == "operating_store"
    assert normalize_enum_value(ShopAccountBusinessRole.collection_source) == "collection_source"
    assert normalize_enum_value("operating_store") == "operating_store"
    assert normalize_enum_value(None) == ""


def test_str_of_enum_member_is_not_the_bare_value():
    """这个坑的根因：``str(枚举成员)`` 不等于它的值（Python 3.11）。"""
    assert str(ShopAccountBusinessRole.operating_store) != "operating_store"


def test_eligible_shop_keys_keeps_operating_store_with_enum_member():
    """行为守护：ORM 返回枚举成员时，有效经营店铺必须被保留。"""
    rows = [
        SimpleNamespace(
            enabled=True,
            business_role=ShopAccountBusinessRole.operating_store,
            platform="TikTok",
            platform_shop_id="tiktok_my_dawie_mall_local",
            shop_account_id="tiktok_my_dawie_mall_local",
        ),
        SimpleNamespace(
            enabled=True,
            business_role=ShopAccountBusinessRole.collection_source,
            platform="miaoshou",
            platform_shop_id="miaoshou_real_001",
            shop_account_id="miaoshou_real_001",
        ),
        SimpleNamespace(
            enabled=False,
            business_role=ShopAccountBusinessRole.operating_store,
            platform="shopee",
            platform_shop_id="1407964586",
            shop_account_id="shopee_sg_xhkj11_local",
        ),
    ]
    service = _service_with_shop_accounts(rows)

    keys = asyncio.run(service._load_eligible_shop_keys())

    assert "tiktok|tiktok_my_dawie_mall_local" in keys
    assert "miaoshou|miaoshou_real_001" not in keys
    assert "shopee|1407964586" not in keys


def test_eligible_shop_keys_keeps_operating_store_with_plain_string():
    """测试替身可能直接给裸字符串，也必须保留（与枚举成员等价）。"""
    rows = [
        SimpleNamespace(
            enabled=True,
            business_role="operating_store",
            platform="shopee",
            platform_shop_id="1407964586",
            shop_account_id="shopee_sg_xhkj11_local",
        )
    ]
    service = _service_with_shop_accounts(rows)

    keys = asyncio.run(service._load_eligible_shop_keys())

    assert "shopee|1407964586" in keys
    assert "shopee|shopee_sg_xhkj11_local" in keys


def test_eligible_shop_keys_uses_the_enum_normalizer():
    """源码守护：这处比较必须走 SSOT，不得自己 str() 枚举成员。"""
    source = (
        REPO_ROOT / "backend" / "services" / "hr_income_calculation_service.py"
    ).read_text(encoding="utf-8")
    start = source.index("async def _load_eligible_shop_keys")
    end = source.index("\n    @staticmethod", start)
    section = source[start:end]

    assert "normalize_enum_value" in section
    assert not re.search(r'str\(\s*getattr\([^)]*business_role', section)


def test_no_other_place_compares_enum_member_with_str_getattr():
    """全仓扫描：`business_role` 是唯一的 SAEnum 列，不许再有 str(getattr(...)) 式比较。"""
    offenders = []
    pattern = re.compile(r'str\(\s*getattr\([^)]*business_role')
    for path in (REPO_ROOT / "backend").rglob("*.py"):
        if "tests" in path.parts:
            continue
        if pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"business_role 是 SAEnum 列，比较必须走 normalize_enum_value：{offenders}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
