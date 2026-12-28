"""采集运行记录增加 ``skipped_targets`` 列：把「没跑的数据域 + 原因」落到库里。

背景
----
2026-12-28 实测发现（生产现象复现）：在采集配置页勾了「库存」数据域，
任务照样「成功」，但**库存域根本没跑**，界面上一个字都不提示。

根因是两道**静默闸门**：

1. **能力闸** —— 店铺没开该数据域能力时，域被剔除，只留一行
   ``logger.info``（``backend/services/collection_config_execution.py``）；
2. **组件闸** —— 域对应的采集组件没有可用的稳定版本时，域被剪掉，只留一行
   ``logger.warning``。

⇒ 「勾了没跑」在系统里**不可见** ⇒ 运营只能靠猜。

本次改动
--------
``core.collection_config_runs`` 增加一个**可空 JSONB 列** ``skipped_targets``，
结构 ``[{"domain": str, "reason": str}, ...]``：

* 空列 = 这次运行没有域被跳过；
* 有值 = 这些域**没有执行**，界面上直接回显「没跑 + 为什么」。

为什么是新迁移、而不是改 ``20261248``
-------------------------------------
已发布的迁移文件不可变，且 ``20261248`` 已在生产应用过 ⇒ 只能作为**新**迁移。

安全边界
--------
* 只**加**一个可空列，**不改**任何既有列、**不写**任何既有行 ⇒ 零数据风险；
* ``downgrade`` 直接删列 ⇒ 可逆。

⚠ 注意：``core.collection_config_runs`` 属于**采集域**（生产模式不注册
collection 路由），本列只影响采集机 / 开发环境的运行记录回显。
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "current_schema_20261249_collection_run_skipped_targets"
down_revision = "current_schema_20261248_cleanup_backlog_monitoring_rows"
branch_labels = None
depends_on = None


#: 目标表（core schema）。
RUNS_TABLE = "core.collection_config_runs"

#: 新增列名。
COLUMN_NAME = "skipped_targets"


def _column_type() -> sa.types.TypeEngine:
    """JSONB（postgres）/ JSON（其它方言）—— 与模型里的 ``JSON_COMPAT`` 对齐。"""
    return sa.JSON().with_variant(postgresql.JSONB, "postgresql")


def upgrade() -> None:
    """加一列可空的 JSONB。"""
    bind = op.get_bind()
    bind.execute(
        sa.text(
            f"ALTER TABLE {RUNS_TABLE} "
            f"ADD COLUMN IF NOT EXISTS {COLUMN_NAME} JSONB"
        )
    )
    print(f"[20261249] {RUNS_TABLE} 增加 {COLUMN_NAME} 列（可空 JSONB）")


def downgrade() -> None:
    """删列 —— 可逆（这一列只是回显用的派生信息，不是业务事实）。"""
    bind = op.get_bind()
    bind.execute(
        sa.text(
            f"ALTER TABLE {RUNS_TABLE} "
            f"DROP COLUMN IF EXISTS {COLUMN_NAME}"
        )
    )
    print(f"[20261249] {RUNS_TABLE} 删除 {COLUMN_NAME} 列")
