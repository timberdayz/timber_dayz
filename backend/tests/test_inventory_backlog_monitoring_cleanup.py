"""守护：旧积压资产退役后，**监控表里不能留僵尸行**。

背景（2026-12-19，v7.49.0 上线后实测发现）：

``20261247`` 下线了三个旧积压视图，但 ``ops.data_freshness_log`` /
``ops.data_lineage_registry`` 里的登记行没跟着清 ⇒

* ``/api/data-pipeline/freshness`` 实时核对对象存在性 ⇒ 把这 3 个目标标成
  ``status=missing`` ⇒ 数据监控页出现**假警报**（是我们主动下线的，不是异常）；
* 血缘页出现 7 条指向不存在对象的边。

沿用 ``20261104``（滞销清理排名模块下线）的口径：**模块退役必须连监控行一起清**。
本文件守护 ``20261248`` 这条清理迁移，并防它与 ``20261247`` 的下线清单脱节。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_REL = (
    "current_migrations/versions/20261248_cleanup_backlog_monitoring_rows.py"
)
RETIRE_MIGRATION_REL = (
    "current_migrations/versions/20261247_drop_legacy_inventory_backlog_views.py"
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _load_migration(rel: str):
    """按文件路径加载迁移模块（迁移目录不是包，不能直接 import）。"""
    spec = importlib.util.spec_from_file_location(
        f"_mig_{Path(rel).stem}", ROOT / rel
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# 静态契约
# --------------------------------------------------------------------------


def test_cleanup_migration_exists_and_chains_after_the_retirement() -> None:
    source = _read(MIGRATION_REL)
    assert (
        'down_revision = "current_schema_20261247_drop_legacy_inventory_backlog_views"'
        in source
    ), "清理迁移必须接在 20261247 之后"
    assert 'revision = "current_schema_20261248_cleanup_backlog_monitoring_rows"' in source


def test_cleanup_targets_match_the_retired_views() -> None:
    """清理清单必须与 20261247 的下线清单**逐条一致**（不能各写一份）。"""
    retire = _load_migration(RETIRE_MIGRATION_REL)
    cleanup = _load_migration(MIGRATION_REL)
    assert set(cleanup.RETIRED_TARGETS) == set(retire.DROPPED_VIEWS)
    assert len(cleanup.RETIRED_TARGETS) == 3


def test_cleanup_covers_both_monitoring_tables() -> None:
    cleanup = _load_migration(MIGRATION_REL)
    tables = dict(cleanup.MONITORING_TABLES)
    assert "data_freshness_log" in tables
    assert "data_lineage_registry" in tables
    # 血缘表要同时清 target 侧与 source 侧
    assert set(tables["data_lineage_registry"]) == {"target_name", "source_name"}
    # 刷新登记表只有 target 侧
    assert set(tables["data_freshness_log"]) == {"target_name"}


def test_retired_targets_are_not_registered_anymore() -> None:
    """旧三视图不得再出现在刷新注册表里（否则刷新链路会持续报错）。"""
    from backend.services.data_pipeline.refresh_registry import SQL_TARGET_PATHS

    cleanup = _load_migration(MIGRATION_REL)
    for target in cleanup.RETIRED_TARGETS:
        assert target not in SQL_TARGET_PATHS, f"{target} 仍登记在刷新注册表里"
    assert "mart.inventory_backlog_current" in SQL_TARGET_PATHS


# --------------------------------------------------------------------------
# 真库行为（pg_only）
# --------------------------------------------------------------------------


@pytest.mark.pg_only
@pytest.mark.asyncio
async def test_cleanup_deletes_zombie_rows_and_keeps_live_rows(pg_database):
    """僵尸行被删、活着的行一行不动。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from urllib.parse import urlparse, urlunparse

    cleanup = _load_migration(MIGRATION_REL)

    async with pg_database() as pg:
        parsed = urlparse(pg.get_connection_url())._replace(
            scheme="postgresql+asyncpg"
        )
        engine = create_async_engine(urlunparse(parsed), echo=False)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with session_factory() as session:
                await session.execute(text("CREATE SCHEMA IF NOT EXISTS ops"))
                await session.execute(
                    text(
                        """
                        CREATE TABLE ops.data_freshness_log (
                            id SERIAL PRIMARY KEY,
                            target_name VARCHAR(128) UNIQUE,
                            target_type VARCHAR(32),
                            last_started_at TIMESTAMPTZ,
                            last_succeeded_at TIMESTAMPTZ,
                            status VARCHAR(32)
                        )
                        """
                    )
                )
                await session.execute(
                    text(
                        """
                        CREATE TABLE ops.data_lineage_registry (
                            id SERIAL PRIMARY KEY,
                            target_name VARCHAR(128),
                            target_type VARCHAR(32),
                            source_name VARCHAR(128),
                            source_type VARCHAR(32),
                            dependency_level INTEGER,
                            active BOOLEAN DEFAULT TRUE,
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        )
                        """
                    )
                )
                for target in cleanup.RETIRED_TARGETS:
                    await session.execute(
                        text(
                            "INSERT INTO ops.data_freshness_log "
                            "(target_name, target_type, status) "
                            "VALUES (:name, 'view', 'success')"
                        ),
                        {"name": target},
                    )
                # 僵尸血缘边：target 侧与 source 侧各一条
                await session.execute(
                    text(
                        "INSERT INTO ops.data_lineage_registry "
                        "(target_name, source_name, active) "
                        "VALUES (:target, :source, TRUE)"
                    ),
                    {
                        "target": "mart.inventory_backlog_current",
                        "source": "mart.inventory_backlog_base",
                    },
                )
                await session.execute(
                    text(
                        "INSERT INTO ops.data_lineage_registry "
                        "(target_name, source_name, active) "
                        "VALUES (:target, :source, TRUE)"
                    ),
                    {
                        "target": "mart.inventory_backlog_base",
                        "source": "mart.inventory_state",
                    },
                )
                # 活着的行：必须一行不动
                await session.execute(
                    text(
                        "INSERT INTO ops.data_freshness_log "
                        "(target_name, target_type, status) "
                        "VALUES ('mart.inventory_backlog_current', 'view', 'success')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO ops.data_lineage_registry "
                        "(target_name, source_name, active) "
                        "VALUES ('mart.inventory_backlog_current', 'mart.inventory_state', TRUE)"
                    )
                )
                await session.commit()

                deleted = await session.run_sync(cleanup.cleanup_monitoring_rows)
                await session.commit()

                assert deleted["data_freshness_log"] == 3
                assert deleted["data_lineage_registry"] == 2

                remaining_freshness = (
                    await session.execute(
                        text("SELECT target_name FROM ops.data_freshness_log")
                    )
                ).scalars().all()
                assert list(remaining_freshness) == ["mart.inventory_backlog_current"]

                remaining_edges = (
                    await session.execute(
                        text(
                            "SELECT target_name, source_name "
                            "FROM ops.data_lineage_registry"
                        )
                    )
               ).all()
                assert [tuple(row) for row in remaining_edges] == [
                    ("mart.inventory_backlog_current", "mart.inventory_state")
                ]
        finally:
            await engine.dispose()
