"""同步文件 processing 占用回收契约测试(2026-12-15 新增)

背景
----
``sync_single_file`` 把文件置为 ``processing`` 之后, 若进程被杀 / 任务超时 /
容器重启, 异常处理分支**不会执行**, 文件会永久卡在 ``processing``;
而「文件正在处理中」分支此前**无条件跳过**, 后续同步再也进不去。

实测: 三个妙手文件卡在 ``processing`` 后, 每次批量同步都返回
「文件正在处理中」并被统计为 skipped, 直到人工把状态改回 ``ingested``。
auto_ingest 看门狗只回收带 ``auto_ingest`` 元数据的文件, 普通同步文件救不回来。

本文件锁定:
1. 僵尸占用的判定口径(超过阈值才回收, 其余一律保守跳过)
2. 占用起始时间的记录方式(不得覆盖既有 ``file_metadata``)
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend.services.data_sync_service import DataSyncService


def _claim(minutes_ago: int) -> dict:
    return {
        "started_at": (
            datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        ).isoformat(),
        "task_id": "task-1",
    }


def test_fresh_claim_is_not_reclaimed():
    """占用刚开始 ⇒ 真的有人在处理, 必须继续跳过(避免两个进程处理同一文件)。"""
    assert DataSyncService._is_stale_processing_claim(_claim(1)) is False


def test_expired_claim_is_reclaimed():
    """占用超过阈值 ⇒ 原进程没活下来, 允许回收重试。"""
    expired = DataSyncService.STALE_PROCESSING_MINUTES + 1
    assert DataSyncService._is_stale_processing_claim(_claim(expired)) is True


def test_missing_or_malformed_claim_is_never_reclaimed():
    """没有可信起始时间时一律保守跳过, 不做回收。"""
    assert DataSyncService._is_stale_processing_claim(None) is False
    assert DataSyncService._is_stale_processing_claim({}) is False
    assert DataSyncService._is_stale_processing_claim({"started_at": ""}) is False
    assert (
        DataSyncService._is_stale_processing_claim({"started_at": "not-a-date"})
        is False
    )
    assert DataSyncService._is_stale_processing_claim("started_at") is False


def test_naive_timestamp_is_treated_as_utc():
    """无时区的历史时间戳按 UTC 处理, 不能因为比较失败而永远不回收。"""
    naive = (
        (datetime.now(timezone.utc) - timedelta(minutes=120))
        .replace(tzinfo=None)
        .isoformat()
    )

    assert DataSyncService._is_stale_processing_claim({"started_at": naive}) is True


def test_record_sync_claim_keeps_existing_metadata():
    """写占用记录不能覆盖 file_metadata 里已有的其他键。"""
    file_record = SimpleNamespace(
        file_metadata={"shop_resolution": {"source": ".meta.json"}}
    )

    DataSyncService._record_sync_claim(file_record, "task-1")

    claim = file_record.file_metadata["sync_claim"]
    assert claim["task_id"] == "task-1"
    assert claim["started_at"]
    assert file_record.file_metadata["shop_resolution"]["source"] == ".meta.json"


def test_record_sync_claim_handles_missing_metadata():
    """file_metadata 为空/非字典时也要能写下占用记录。"""
    file_record = SimpleNamespace(file_metadata=None)

    DataSyncService._record_sync_claim(file_record, None)

    assert "sync_claim" in file_record.file_metadata
    assert file_record.file_metadata["sync_claim"]["task_id"] is None
