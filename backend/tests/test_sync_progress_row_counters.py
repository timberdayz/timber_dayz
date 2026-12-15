"""批量同步任务计数契约测试(2026-12-15 新增)

背景
----
批量同步任务此前只回写 ``processed_files`` 与 ``status``:
``success_items/failed_items/skipped_items`` 与全部行数维度长期为 0,
任务列表里「成功几个 / 失败几个 / 跳过几个 / 成功行数」全是空白 ——
22 次批量同步历史无一例外。

本文件锁定以下契约:

1. 文件级分类口径(``classify_sync_result``)
2. 行数派生口径(``derive_row_counters``)
3. ``SyncProgressTracker`` 把 legacy 键**同时**写进 task center 原生列与
   legacy 响应字段(``details_json.task_details``), 两套口径不得分叉
4. Celery 批量同步任务确实把文件级计数与行数回写到任务进度
"""

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.services.data_sync_service import (
    classify_sync_result,
    derive_row_counters,
)
from backend.services.sync_progress_tracker import SyncProgressTracker
from modules.core.db import Base, TaskCenterTask


# SQLite 建不了 ``a_class.operating_costs``: 它的 server_default 用了 postgres 专有的
# ``'[]'::jsonb`` 转型表达式, SQLite 解析不了(``unrecognized token: ":"``)。
_SQLITE_UNSUPPORTED_TABLES = {("a_class", "operating_costs")}


def _sqlite_tables():
    return [
        table
        for table in Base.metadata.sorted_tables
        if (str(table.schema), table.name) not in _SQLITE_UNSUPPORTED_TABLES
    ]


@pytest_asyncio.fixture
async def task_center_sqlite_session():
    engine = create_async_engine("sqlite+aiosqlite://", echo=False)

    async with engine.begin() as conn:
        for schema_name in (
            "core",
            "a_class",
            "b_class",
            "c_class",
            "finance",
            "ops",
            "semantic",
        ):
            await conn.execute(text(f"ATTACH DATABASE ':memory:' AS {schema_name}"))
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn, tables=_sqlite_tables()
            )
        )

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    await engine.dispose()


# ── 1. 文件级分类口径 ────────────────────────────────────────────────


def test_classify_sync_result_marks_ingested_file_as_skipped():
    """已入库文件必须算「跳过」, 不能算成功 —— 否则重复同步会虚增成功数。"""
    category, source_rows, imported, quarantined = classify_sync_result(
        {
            "success": True,
            "status": "skipped",
            "skipped": True,
            "skip_reason": "file_already_ingested",
            "source_rows": 0,
            "imported": 0,
            "quarantined": 0,
        }
    )

    assert category == "skipped"
    assert (source_rows, imported, quarantined) == (0, 0, 0)


def test_classify_sync_result_marks_empty_and_duplicate_files_as_skipped():
    """空文件与「全部数据重复」都不算成功入库。"""
    empty_file = classify_sync_result(
        {
            "success": True,
            "status": "success",
            "skipped": True,
            "skip_reason": "empty_file_no_data",
            "source_rows": 0,
            "imported": 0,
        }
    )
    duplicate_file = classify_sync_result(
        {
            "success": True,
            "status": "success",
            "skipped": True,
            "skip_reason": "",
            "source_rows": 310,
            "imported": 0,
            "import_stats": {"inserted": 0, "updated": 0},
        }
    )

    assert empty_file[0] == "skipped"
    assert duplicate_file[0] == "skipped"
    # 重复文件仍要报出源行数, 否则这批行会从行数对账里凭空消失
    assert duplicate_file[1] == 310


def test_classify_sync_result_counts_upsert_update_as_success():
    """UPSERT 全量更新算成功(数据确实进库了)。"""
    category, source_rows, imported, _ = classify_sync_result(
        {
            "success": True,
            "status": "success",
            "skipped": False,
            "source_rows": 1800,
            "imported": 1800,
            "import_stats": {"inserted": 0, "updated": 1800},
        }
    )

    assert category == "success"
    assert (source_rows, imported) == (1800, 1800)


def test_classify_sync_result_treats_read_but_not_written_as_skipped():
    """读到行却一行没进库 —— 必须算跳过, 不能算成功。

    回归背景: ``data_ingestion_service`` 的「异常情况」分支返回
    ``success=True / skipped=False / imported=0``, 若只信上游的 ``skipped``
    标记, 这批被去重挡下的行会被算成成功, 成功数虚增。
    """
    category, source_rows, imported, _ = classify_sync_result(
        {
            "success": True,
            "status": "success",
            "skipped": False,
            "source_rows": 1800,
            "imported": 0,
            "import_stats": {"inserted": 0, "updated": 0, "skipped": 1800},
        }
    )

    assert category == "skipped"
    assert (source_rows, imported) == (1800, 0)


def test_classify_sync_result_separates_manual_states_from_failures():
    """无模板 / 语义异常 属于「待人工处理」, 归 skipped 而非 failed。"""
    no_template = classify_sync_result(
        {
            "success": False,
            "status": "skipped",
            "error_code": "NO_TEMPLATE",
            "message": "无模板, 需人工创建模板",
        }
    )
    broken_file = classify_sync_result(
        {
            "success": False,
            "status": "failed",
            "message": "表头字段已变化",
        }
    )

    assert no_template[0] == "skipped"
    assert broken_file[0] == "failed"


# ── 2. 行数派生口径 ──────────────────────────────────────────────────


def test_derive_row_counters_reports_rows_that_never_reached_the_fact_table():
    """读进来却没进库的行数(去重挡下)必须被单独报出来, 而不是消失。"""
    error_rows, processed_rows = derive_row_counters(
        total_rows=1800, valid_rows=1799, quarantined_rows=0
    )

    assert error_rows == 1
    assert processed_rows == 1800


def test_derive_row_counters_never_goes_negative():
    """有效行数不应超过总量(脏数据保护)。"""
    error_rows, processed_rows = derive_row_counters(
        total_rows=100, valid_rows=120, quarantined_rows=0
    )

    assert error_rows == 0
    assert processed_rows == 120


# ── 3. 适配器层: legacy 键 -> 原生列 + legacy 响应字段 ───────────────


@pytest.mark.asyncio
async def test_sync_progress_tracker_writes_file_counters_to_both_places(
    task_center_sqlite_session,
):
    """legacy 键必须同时落到 task center 原生列与 legacy 响应字段。

    回归背景: ``_legacy_updates_to_task_center`` 的字段映射表此前不含
    success_files/failed_files/skipped_files, 调用方传了会被**静默丢弃**,
    原生列永远是 0; 而 ``_task_to_dict`` 的 legacy 字段读的是
    ``details_json.task_details``。两套口径必须由同一次 update 写入。
    """
    tracker = SyncProgressTracker(task_center_sqlite_session)
    await tracker.create_task(
        task_id="sync-counters-1", total_files=3, task_type="batch_ingest"
    )

    await tracker.update_task(
        "sync-counters-1",
        {
            "processed_files": 3,
            "success_files": 2,
            "failed_files": 1,
            "skipped_files": 0,
            "total_rows": 2110,
            "processed_rows": 2110,
            "valid_rows": 2110,
            "error_rows": 0,
            "quarantined_rows": 0,
            "status": "processing",
        },
    )

    result = await task_center_sqlite_session.execute(
        select(TaskCenterTask).where(TaskCenterTask.task_id == "sync-counters-1")
    )
    row = result.scalar_one()

    # task center 原生列(控制面 SSOT)
    assert row.success_items == 2
    assert row.failed_items == 1
    assert row.skipped_items == 0
    assert row.total_rows == 2110
    assert row.processed_rows == 2110
    assert row.valid_rows == 2110
    assert row.error_rows == 0
    assert row.quarantined_rows == 0

    # legacy 响应字段(前端任务列表消费)
    payload = await tracker.get_task("sync-counters-1")
    assert payload["success_files"] == 2
    assert payload["failed_files"] == 1
    assert payload["skipped_files"] == 0
    assert payload["valid_rows"] == 2110
    assert payload["total_rows"] == 2110


# ── 4. Celery 批量同步任务: 计数真的回写到任务进度 ─────────────────────


class _FakeTracker:
    """记录 update_task 调用参数的进度跟踪器桩。"""

    def __init__(self, db=None):
        self.updates = []
        self.errors = []
        self.completed = []

    async def get_task(self, task_id):
        return {"task_id": task_id, "status": "pending"}

    async def create_task(self, **kwargs):
        return {}

    async def update_task(self, task_id, updates):
        self.updates.append(dict(updates))
        return {}

    async def complete_task(self, task_id, success=True, error=None):
        self.completed.append({"success": success, "error": error})
        return {}

    async def add_error(self, task_id, error):
        self.errors.append(error)

    async def add_warning(self, task_id, warning):
        pass


class _FakeResult:
    def scalars(self):
        return self

    def all(self):
        return []


class _FakeSession:
    async def execute(self, *args, **kwargs):
        return _FakeResult()

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def close(self):
        pass


class _FakeCacheService:
    async def invalidate_dashboard_business_overview(self):
        return None


def test_celery_batch_sync_task_reports_file_and_row_counters(monkeypatch):
    """Celery 批量同步必须把成功/失败/跳过与行数写进任务进度。

    回归背景: 该路径此前只回写 ``processed_files`` 与 ``status``,
    文件级计数与行数维度全部为 0。
    """
    from backend.tasks.data_sync_tasks import sync_batch_task

    results = {
        3068: {
            "success": True,
            "status": "success",
            "file_name": "shopee_orders_monthly.xls",
            "source_rows": 1800,
            "imported": 1800,
            "quarantined": 0,
            "skipped": False,
            "import_stats": {"inserted": 1800, "updated": 0},
        },
        3069: {
            "success": True,
            "status": "success",
            "file_name": "tiktok_orders_monthly.xls",
            "source_rows": 310,
            "imported": 310,
            "quarantined": 0,
            "skipped": False,
            "import_stats": {"inserted": 310, "updated": 0},
        },
        3067: {
            "success": True,
            "status": "skipped",
            "file_name": "tiktok_orders_monthly_duplicate.xls",
            "source_rows": 0,
            "imported": 0,
            "quarantined": 0,
            "skipped": True,
            "skip_reason": "file_already_ingested",
        },
    }

    class _FakeDataSyncService:
        def __init__(self, db=None):
            pass

        async def sync_single_file(self, file_id, **kwargs):
            return results[file_id]

    trackers = []

    def _tracker_factory(db=None):
        tracker = _FakeTracker(db)
        trackers.append(tracker)
        return tracker

    monkeypatch.setattr(
        "backend.services.sync_progress_tracker.SyncProgressTracker", _tracker_factory
    )
    monkeypatch.setattr(
        "backend.services.data_sync_service.DataSyncService", _FakeDataSyncService
    )
    monkeypatch.setattr(
        "backend.models.database.AsyncSessionLocal", lambda: _FakeSession()
    )
    monkeypatch.setattr(
        "backend.services.cache_service.get_cache_service",
        lambda: _FakeCacheService(),
    )

    # celery 的 bind=True 任务, ``__wrapped__`` 已绑定 task 实例本身
    result = sync_batch_task.__wrapped__([3068, 3069, 3067], "batch-test-1")

    assert result["success_files"] == 2
    assert result["failed_files"] == 0
    assert result["skipped_files"] == 1
    assert result["processed_files"] == 3
    assert result["total_rows"] == 2110
    assert result["valid_rows"] == 2110
    assert result["error_rows"] == 0
    assert result["processed_rows"] == 2110

    # 进度回写里必须带上同样的计数
    final_update = trackers[0].updates[-1]
    assert final_update["success_files"] == 2
    assert final_update["failed_files"] == 0
    assert final_update["skipped_files"] == 1
    assert final_update["total_rows"] == 2110
    assert final_update["valid_rows"] == 2110
    assert final_update["error_rows"] == 0
    assert final_update["quarantined_rows"] == 0
