"""清理旧积压资产退役后遗留的**监控僵尸行**。

背景
----
``20261247`` 下线了三个旧积压视图
（``mart.inventory_backlog_base`` + ``api.business_overview_inventory_backlog_module``
+ ``api.inventory_backlog_summary_module``），但**监控表里的登记行没跟着清**：

* ``ops.data_freshness_log`` —— 3 行。``/api/data-pipeline/freshness`` 会**实时核对
  对象是否还存在**，把「已登记但对象已不存在」的目标标成 ``status=missing``
  ⇒ 数据监控页出现 3 条**假警报**（视图是我们主动下线的，不是异常）。
* ``ops.data_lineage_registry`` —— 7 条血缘边（target 或 source 指向已删视图）
  ⇒ 血缘页出现指向不存在对象的边。

沿用 ``20261104``（滞销清理排名模块下线）的同一套口径：
**模块退役必须连监控行一起清**，否则「退役」只做了一半。

为什么是**新**迁移，而不是改 ``20261247``
-------------------------------------------
已发布的迁移文件不可变（``20260914`` 明确 "Previous migration files remain immutable"），
且 ``20261247`` 已在生产应用过 ⇒ 监控行清理只能作为**新**迁移落地。

delete
------
只删**指向已下线旧积压视图**的行：``target_name`` 或 ``source_name`` 命中那 3 个
已删视图名。其它目标（``mart.inventory_backlog_current`` 等）一行不动。

downgrade
---------
不可逆：监控行是**运行期记账**，不是业务数据。
把已删视图重新登记回监控表 = 造出「上次刷新成功时间」等**编造的监控状态**，
比留着空白更危险（同一原则见 ``20261243``：不恢复编造的数字）。
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "current_schema_20261248_cleanup_backlog_monitoring_rows"
down_revision = "current_schema_20261247_drop_legacy_inventory_backlog_views"
branch_labels = None
depends_on = None


#: 20261247 已下线的三个旧积压视图 —— 监控表里指向它们的行都是僵尸行。
RETIRED_TARGETS: tuple[str, ...] = (
    "mart.inventory_backlog_base",
    "api.business_overview_inventory_backlog_module",
    "api.inventory_backlog_summary_module",
)

#: 需要清理的监控表 → 命中列（``target_name`` 与 ``source_name`` 都要清）。
MONITORING_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("data_freshness_log", ("target_name",)),
    ("data_lineage_registry", ("target_name", "source_name")),
)


def _ops_table_exists(bind, table: str) -> bool:
    """``ops.<table>`` 是否存在（ops 体系由 bootstrap 建，基线库可能没有）。"""
    return bool(
        bind.execute(
            sa.text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = 'ops' AND table_name = :table"
            ),
            {"table": table},
        ).scalar()
    )


def _delete_monitoring_rows(bind, table: str, columns: tuple[str, ...]) -> int:
    """删除 ``ops.<table>`` 里命中已下线视图名的行，返回删除行数。"""
    conditions = []
    params: dict[str, str] = {}
    for column in columns:
        placeholders = []
        for index, target in enumerate(RETIRED_TARGETS):
            key = f"{column}_{index}"
            params[key] = target
            placeholders.append(f":{key}")
        conditions.append(f"{column} IN ({', '.join(placeholders)})")
    statement = sa.text(
        f"DELETE FROM ops.{table} WHERE {' OR '.join(conditions)}"
    )
    result = bind.execute(statement, params)
    return int(result.rowcount or 0)


def cleanup_monitoring_rows(bind) -> dict[str, int]:
    """清理监控僵尸行 —— 返回每张表删除的行数。

    抽成独立函数（不直接用 ``op.get_bind()``）⇒ 可被真库用例直接调用验证。
    """
    deleted: dict[str, int] = {}
    for table, columns in MONITORING_TABLES:
        if not _ops_table_exists(bind, table):
            deleted[table] = 0
            continue
        deleted[table] = _delete_monitoring_rows(bind, table, columns)
    return deleted


def upgrade() -> None:
    """删除旧积压视图在监控表里的僵尸行。"""
    bind = op.get_bind()
    deleted = cleanup_monitoring_rows(bind)
    for table, count in deleted.items():
        print(f"[20261248] ops.{table} 清理僵尸行 {count} 条")


def downgrade() -> None:
    """不可逆：监控行是运行期记账，恢复即制造**编造的监控状态**。

    详见文件头「downgrade」节（与 ``20261243`` 同一原则）。
    """
    print("[20261248] 不可逆：不恢复已下线视图的监控登记行")
