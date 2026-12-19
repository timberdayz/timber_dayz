"""积压资产链的**结构契约**测试（2026-12-19 重建后）。

2026-12-19 之前这里锁的是「基表删列 → 必须先删下游」的 DROP 链。
重建之后积压事实层变成**叶子视图**（``mart.inventory_backlog_current``，
只读状态层，没有任何下游视图依赖它）⇒ DROP 链消失，契约换成下面几条：

1. **旧三视图不得复活**（``mart.inventory_backlog_base`` +
   两个 api 视图）：它们带日期口径，是「整张卡塌成 0」的根源；
   任何注册表/部署脚本里再出现它们，就是口径分叉回来了。
2. **事实层与滞销清单必须同属一个模块**：bootstrap 与采集后刷新
   都只重建「自己计划里列出来的」目标 → 谁重建事实层，谁就得能重建它的全部下游。
3. **采集后的 refresh pipeline 必须带上事实层**：少列一个就少重建一个
   （表现为「采集跑完，积压视图却 missing」）。
4. 库存增量窗口必须走**两个平铺的字符串键**（任务响应的 date_range 契约是
   Dict[str, str]，塞嵌套 dict 会让采集任务列表接口直接 500）。
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

BACKLOG_SQL = ROOT / "sql" / "mart" / "inventory_backlog_current.sql"
REGISTRY = ROOT / "backend" / "services" / "data_pipeline" / "refresh_registry.py"
BOOTSTRAP = ROOT / "backend" / "services" / "data_pipeline" / "dashboard_bootstrap.py"
CONTRACTS = ROOT / "backend" / "services" / "collection_contracts.py"
DEPLOY_SCRIPT = ROOT / "scripts" / "deploy_remote_production.sh"

#: 已下线的旧积压资产（2026-12-19）。
RETIRED_VIEWS = (
    "mart.inventory_backlog_base",
    "api.business_overview_inventory_backlog_module",
    "api.inventory_backlog_summary_module",
)

#: 现役积压资产。
ACTIVE_VIEWS = (
    "mart.inventory_backlog_current",
    "api.sku_clearance_ranking_module",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _strip_comments(sql_text: str) -> str:
    return "\n".join(
        line for line in sql_text.splitlines() if not line.strip().startswith("--")
    )


def _strip_python_comments(source: str) -> str:
    """去掉 Python 行注释 —— 注释里提到旧视图名不算「注册」。"""
    return "\n".join(
        line for line in source.splitlines() if not line.strip().startswith("#")
    )


def test_retired_backlog_views_are_not_registered_anymore():
    """旧三视图不得复活：注册表里再出现它们 = 日期口径回来了。"""
    registry = _strip_python_comments(_read(REGISTRY))
    for view in RETIRED_VIEWS:
        assert view not in registry, f"{view} 已下线，却仍在刷新注册表里"

    bootstrap = _strip_python_comments(_read(BOOTSTRAP))
    for view in RETIRED_VIEWS:
        assert view not in bootstrap, f"{view} 已下线，却仍在 dashboard bootstrap 里"


def test_backlog_current_has_no_downstream_views_to_drop():
    """事实层是**叶子视图**：没有任何下游视图依赖它 ⇒ 重建它不需要先删下游。

    ⚠️ 如果将来有人又给它加了下游，这里必须同步加回 DROP 链。
    """
    code = _strip_comments(_read(BACKLOG_SQL))
    assert "DROP VIEW IF EXISTS api." not in code
    assert "DROP VIEW IF EXISTS mart.inventory_backlog_base" not in code


def test_refresh_pipeline_rebuilds_every_backlog_asset():
    """采集后的 refresh pipeline 必须重建全部积压资产（少一个就少重建一个）。"""
    source = _read(REGISTRY)
    start = source.index("def _extra_targets_for_refresh_domain")
    block = source[
        start : source.index("def resolve_refresh_targets_for_source_table", start)
    ]
    for view in ACTIVE_VIEWS:
        assert view in block, f"refresh pipeline 没带 {view} —— 采集后会把它删掉且不重建"


def test_backlog_asset_group_stays_in_one_module():
    """事实层与它的下游必须**同属一个模块**。

    两条执行路径（bootstrap 与采集后刷新/安全网自愈）都只重建「自己计划里
    列出来的」目标 → 谁重建事实层，谁就必须能重建它的全部下游。
    跨模块拆分 = 后跑的模块把先跑的模块的视图删掉且不重建。
    """
    from backend.services.data_pipeline.dashboard_bootstrap import (
        DASHBOARD_MODULE_TARGETS,
    )

    owners: dict[str, list[str]] = {}
    for module_name, module in DASHBOARD_MODULE_TARGETS.items():
        for target in module["core_targets"]:
            owners.setdefault(target, []).append(module_name)

    base_owners = owners.get("mart.inventory_backlog_current", [])
    assert len(base_owners) == 1, f"事实层被多个模块持有：{base_owners}"
    owner = base_owners[0]

    for view in ACTIVE_VIEWS:
        assert owners.get(view) == [
            owner
        ], f"{view} 必须与事实层同属模块 {owner}，实际 {owners.get(view)}"


def test_deploy_rebuilds_the_new_backlog_view():
    """部署期必须重建新的事实层（改了 sql/ 资产光部署不会生效）。"""
    source = _read(DEPLOY_SCRIPT)
    assert "mart.inventory_backlog_current" in source
    for view in RETIRED_VIEWS:
        assert view not in source, f"{view} 已下线，部署清单里不该再出现"


def test_incremental_range_keys_are_flat_strings():
    """增量窗口必须是两个平铺的字符串键，不能是嵌套 dict。"""
    from backend.services.collection_contracts import (
        INCREMENTAL_RANGE_END_KEY,
        INCREMENTAL_RANGE_START_KEY,
    )

    assert INCREMENTAL_RANGE_START_KEY != INCREMENTAL_RANGE_END_KEY
    assert INCREMENTAL_RANGE_START_KEY in _read(CONTRACTS)
    assert INCREMENTAL_RANGE_END_KEY in _read(CONTRACTS)


@pytest.mark.parametrize(
    "payload",
    [
        {"inventory_incremental_range": {"start": "x", "end": "y"}},
        {"inventory_incremental_range": {"start": "x", "end": "y", "gap_days": 0}},
    ],
)
def test_task_date_range_contract_rejects_nested_incremental_payload(payload):
    """任务响应的 date_range 契约是 Dict[str, str] —— 嵌套 dict 会让接口 500。"""
    from backend.schemas.collection import TaskResponse

    base = {
        "task_id": "t-1",
        "platform": "miaoshou",
        "status": "pending",
        "created_at": "2026-10-25T00:00:00",
    }
    with pytest.raises(Exception):
        TaskResponse(**base, date_range=payload)
