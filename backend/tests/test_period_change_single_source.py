"""环比口径唯一真源守护 —— ``backend/services/period_change_caliber.py``。

为什么需要（2026-12-06 实测缺陷）
----------------------------------
业务概览的环比原先是 ``postgresql_dashboard_service.py`` 里的一句裸除法
``(current - previous) * 100.0 / previous``。上期为负时除以负数 ⇒ 方向整体反转：
上月亏 1,618.63、本月赚 429.30 的店铺被显示成「下降 126.52%」。

根因不是某一行写错，而是「环比」从未被定义过 —— 指标词典里没有这个词条，
代码只是顺手算了一下。口径改造后：

- 唯一实现处：``backend/services/period_change_caliber.py``（纯函数）；
- 业务概览服务的 4 个调用点全部改为调用它；
- 前端只渲染后端下发的方向 / 状态 / 绝对额（见
  ``frontend/tests/businessOverviewPeriodChange.test.mjs``）。

本文件做源码扫描：真源之外再出现环比除法即失败。

⚠️ 全是同步用例（不碰数据库、不起容器），可安全进 CI 根契约清单。
"""

from __future__ import annotations

import re
from pathlib import Path

CALIBER_PATH = Path("backend/services/period_change_caliber.py")
DASHBOARD_SERVICE_PATH = Path("backend/services/postgresql_dashboard_service.py")
BACKEND_ROOT = Path("backend")
CI_WORKFLOW = Path(".github/workflows/ci.yml")

#: 旧实现的公式特征：本期减上期，再乘 100 除以上期。
#: 分母限定为 previous / prev / 上期别名，避免误伤价格变动率（那是另一个口径）。
LEGACY_FORMULA = re.compile(
    r"\)\s*\*\s*100(?:\.0)?\s*/\s*(?:previous|prev|previous_value|previousValue)\b"
)
#: 任何「除以上期」的写法（即使不乘 100）。
DIVIDE_BY_PREVIOUS = re.compile(r"/\s*(?:previous|prev|previous_value|previousValue)\b")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def test_caliber_module_is_the_single_source_of_truth():
    text = _read(CALIBER_PATH)
    for symbol in (
        "def compute_direction(",
        "def compute_period_change(",
        "def compute_point_change(",
        "def attach_period_change_fields(",
        "def attach_point_change_fields(",
        "RATE_CAP_PERCENT",
        "STATE_TURNAROUND",
        "STATE_LOSS_EXPANDED",
        "STATE_LOSS_NARROWED",
        "STATE_LOSS_FLAT",
        "STATE_NO_BASELINE",
    ):
        assert symbol in text, f"口径模块缺少 {symbol} —— 它是唯一真源，不许被搬走"

    # 口径模块必须自述铁律，防止后来者就地复刻公式。
    assert "唯一实现处" in text


def test_dashboard_service_has_no_local_change_helpers():
    text = _read(DASHBOARD_SERVICE_PATH)
    for legacy in ("def _change_pct(", "def _point_change("):
        assert legacy not in text, (
            f"业务概览服务里又出现了本地实现 {legacy} —— "
            "环比口径必须只在 period_change_caliber.py"
        )


def test_dashboard_service_does_not_divide_by_previous():
    text = _read(DASHBOARD_SERVICE_PATH)
    offenders = []
    for index, line in enumerate(text.splitlines(), start=1):
        if DIVIDE_BY_PREVIOUS.search(line):
            offenders.append(f"{DASHBOARD_SERVICE_PATH}:{index} {line.strip()}")
    assert not offenders, "业务概览服务里出现了「除以上期」的裸除法：\n" + "\n".join(
        offenders
    )


def test_dashboard_service_calls_the_caliber():
    text = _read(DASHBOARD_SERVICE_PATH)
    assert "from backend.services.period_change_caliber import" in text
    # 店铺赛马 4 + 流量排名 2 + 数据对比 1 + KPI 卡片 1 = 8 个环比写入点
    assert (
        text.count("attach_period_change_fields(") >= 8
    ), "环比写入点数量少于预期 —— 有调用点可能绕开了口径模块"
    # 店铺赛马 2（利润率 / 完成率）+ 流量排名 2（UV / PV 转化率）= 4 个百分点写入点
    assert text.count("attach_point_change_fields(") >= 4
    # 前端历史契约字段由口径模块翻译，不在服务里手写映射
    assert "legacy_change_type(" in text


def test_no_other_backend_module_reimplements_the_formula():
    offenders = []
    for path in BACKEND_ROOT.rglob("*.py"):
        if path == CALIBER_PATH:
            continue
        if "tests" in path.parts:
            continue
        text = _read(path)
        for index, line in enumerate(text.splitlines(), start=1):
            if LEGACY_FORMULA.search(line):
                offenders.append(f"{path}:{index} {line.strip()}")
    assert not offenders, (
        "真源之外出现了环比公式（SSOT 违规）：\n"
        + "\n".join(offenders)
        + "\n\n环比口径必须调用 backend/services/period_change_caliber.py。"
    )


def test_caliber_module_is_pure_function_without_db_access():
    """铁律 1：入参即全部输入。口径模块里不许出现数据库 / 配置读取。"""
    text = _read(CALIBER_PATH)
    for forbidden in (
        "AsyncSession",
        "get_async_db",
        "select(",
        "text(",
        "get_settings",
        "requests.",
        "httpx.",
    ):
        assert forbidden not in text, f"口径模块不得依赖 {forbidden} —— 它必须是纯函数"


def test_this_guard_is_listed_in_ci_root_contract_suite():
    """没人调用的守护不是守护。"""
    ci_text = _read(CI_WORKFLOW)
    assert (
        "backend/tests/test_period_change_single_source.py" in ci_text
    ), "本守护不在 ci.yml 的根契约清单里 ⇒ 它在 CI 上不会跑，等于没写"
