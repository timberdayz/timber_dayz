from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.domains.business.routers.hr_commission import _ensure_dim_shop_exists
from modules.core.db import DimPlatform, DimShop, Employee, MainAccount, ShopAccount


@pytest_asyncio.fixture
async def hr_shop_assignment_session():
    engine = create_async_engine("sqlite+aiosqlite://", echo=False)

    async with engine.begin() as conn:
        for schema_name in ("core", "a_class", "b_class", "c_class", "finance"):
            await conn.execute(text(f"ATTACH DATABASE ':memory:' AS {schema_name}"))
        await conn.run_sync(DimPlatform.__table__.create)
        await conn.run_sync(MainAccount.__table__.create)
        await conn.run_sync(ShopAccount.__table__.create)
        await conn.run_sync(DimShop.__table__.create)
        await conn.run_sync(Employee.__table__.create)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    await engine.dispose()


async def _seed_shop_account(session):
    session.add(DimPlatform(platform_code="shopee", name="Shopee", is_active=True))
    session.add(
        MainAccount(
            platform="shopee",
            main_account_id="main-1",
            username="main-user",
            password_encrypted="encrypted",
            enabled=True,
        )
    )
    session.add(Employee(id=1, employee_code="E001", name="Alice", status="active"))
    session.add(
        ShopAccount(
            platform="shopee",
            shop_account_id="shop-account-1",
            main_account_id="main-1",
            store_name="Shop One",
            platform_shop_id="shop-1",
            enabled=True,
        )
    )
    await session.commit()


@pytest.mark.asyncio
async def test_ensure_dim_shop_exists_autosyncs_from_shop_account(
    hr_shop_assignment_session,
):
    await _seed_shop_account(hr_shop_assignment_session)

    shop = await _ensure_dim_shop_exists(
        hr_shop_assignment_session,
        platform_code="shopee",
        shop_id="shop-1",
    )
    await hr_shop_assignment_session.commit()

    loaded = (
        await hr_shop_assignment_session.execute(
            select(DimShop).where(
                DimShop.platform_code == "shopee",
                DimShop.shop_id == "shop-1",
            )
        )
    ).scalar_one()

    assert shop is not None
    assert loaded.shop_name == "Shop One"


@pytest.mark.asyncio
async def test_ensure_dim_shop_exists_rejects_collection_source(
    hr_shop_assignment_session,
):
    await _seed_shop_account(hr_shop_assignment_session)
    account = (
        await hr_shop_assignment_session.execute(
            select(ShopAccount).where(ShopAccount.shop_account_id == "shop-account-1")
        )
    ).scalar_one()
    account.business_role = "collection_source"
    await hr_shop_assignment_session.commit()

    shop = await _ensure_dim_shop_exists(
        hr_shop_assignment_session,
        platform_code="shopee",
        shop_id="shop-1",
    )

    assert shop is None


def test_shop_assignment_dialog_has_no_retired_role_field():
    """归属的「角色」已退休：一行只回答「谁在这家店分多少提成」。

    这里钉住**角色不再出现**，避免有人又把「主管/操作员」加回页面；
    同时保证「+ 添加人员」入口下仍然可以自由选人（不需要、也不允许选角色）。
    """
    source = Path(
        "frontend/src/domains/business/views/hr/ShopAssignment.vue"
    ).read_text(encoding="utf-8")

    assert 'v-model="form.role"' not in source
    assert ':disabled="!!addForShopRow"' not in source
    assert 'v-model="form.employee_code"' in source


def test_shop_assignment_allocatable_profit_rate_uses_sync_helper():
    source = Path(
        "frontend/src/domains/business/views/hr/ShopAssignment.vue"
    ).read_text(encoding="utf-8")

    assert "setShopAllocatableProfitRate" in source
    # 可分配率的编辑必须走同步辅助函数（它同时更新行对象与来源店铺对象），
    # 改完还要触发一次后端试算 —— 前端不再自己算钱。
    assert (
        '@update:model-value="(v) => { setShopAllocatableProfitRate(row, v); '
        "scheduleEstimate() }" in source
    )
