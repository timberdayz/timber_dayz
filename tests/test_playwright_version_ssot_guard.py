"""契约测试：Playwright 版本真源（SSOT）——一个 pin，其余派生。

这份守护钉住三件事：

1. ``scripts/verify_playwright_version_ssot.py`` 存在且三条断言全过：
   - 仓库里除允许清单外**没有第二处** playwright 钉版字面量（影子真源）；
   - ``requirements.txt`` 与 ``requirements.lock.txt`` 的 pin 相等；
   - ``frontend/package.json`` 的声明是精确版本且等于 lock 解析版本。
2. 两个 Playwright 客户端内置的 **Chromium 构建一致**（同一个 revision + 版本号）
   —— Chromium 版本没有独立真源（由 Playwright 版本派生），所以"前后端同一套
   内核"只能靠比对两个客户端实际内置的 ``browsers.json``。
3. 本守护自己**必须**出现在 CI 根契约清单里（没人调用的守护不是守护）。

为什么需要它（2026-12-04 实测）：
本机 Python 跑 1.54.0 / Chromium 139，Node 跑 1.58.2 / Chromium 145，仓库锁文件
写 1.64.1 / Chromium 156 —— 三档漂移。根因是版本号有多个能独立改写的来源
（lock、CI 硬编码 pip、Dockerfile 注释、package.json 范围声明），
所以约定必须有守护，守护必须进 CI，否则等于没写。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "verify_playwright_version_ssot.py"
CI_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
GUARD_RELATIVE = "tests/test_playwright_version_ssot_guard.py"


def _load_module() -> Any:
    """按文件路径加载守卫脚本（scripts/ 不是包）。"""
    spec = importlib.util.spec_from_file_location(
        "verify_playwright_version_ssot", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None, "无法加载守卫脚本: {0}".format(
        SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def guard_module() -> Any:
    return _load_module()


def test_guard_script_exists():
    assert SCRIPT_PATH.exists(), "守卫脚本必须存在: {0}".format(SCRIPT_PATH)


def test_no_shadow_playwright_pin(guard_module):
    """除允许清单外，仓库里不允许再出现 playwright 的钉版字面量。"""
    offenders = guard_module.find_shadow_pins()
    assert not offenders, "发现影子 playwright 钉版（真源只能一处）: {0}".format(
        "; ".join(
            "{0}:{1} -> {2}".format(path, line_no, literal)
            for path, literal, line_no in offenders
        )
    )


def test_python_pins_are_equal(guard_module):
    """requirements.txt 与 requirements.lock.txt 的 playwright pin 必须一致。"""
    direct, locked = guard_module.python_pins()
    assert (
        direct == locked
    ), "Python 两侧 pin 不一致: requirements.txt={0} / lock={1}".format(direct, locked)


def test_node_declaration_matches_lock(guard_module):
    """frontend/package.json 的 playwright 必须是精确版本且等于 lock 解析版本。"""
    declared = guard_module.node_declared_version()
    locked = guard_module.node_locked_version()
    assert not declared.startswith(
        ("^", "~", ">", "<", "*")
    ), "Node 侧 playwright 声明必须是精确版本（当前是 {0}）⇒ npm install 会解析出与 lock " "不同的版本".format(
        declared
    )
    assert (
        declared == locked
    ), "Node 声明与 lock 不一致: package.json={0} / lock={1}".format(declared, locked)


def test_both_clients_ship_the_same_chromium_build(guard_module):
    """两端内置的 Chromium 构建必须一致（同一 revision + 版本号）。"""
    python_json = guard_module._browsers_json_from_python_driver()
    node_json = guard_module._browsers_json_from_node()
    if python_json is None or node_json is None:
        pytest.skip("本机没有同时可解析 Python 与 Node 两个 Playwright 客户端")
    python_revision, python_version = guard_module.chromium_revision_from_browsers_json(
        python_json
    )
    node_revision, node_version = guard_module.chromium_revision_from_browsers_json(
        node_json
    )
    assert (
        python_revision == node_revision
    ), "两端 Chromium revision 不一致: Python=chromium-{0} / Node=chromium-{1}".format(
        python_revision, node_revision
    )
    assert (
        python_version == node_version
    ), "两端 Chromium 版本号不一致: Python={0} / Node={1}".format(
        python_version, node_version
    )


def test_ci_workflow_has_no_hardcoded_playwright_pin(guard_module):
    """CI 工作流里不得再出现 ``pip install "playwright==X"`` 这类影子真源。"""
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8", errors="replace")
    offenders = guard_module.PIN_PATTERN.findall(ci_text)
    assert not offenders, "CI 工作流里出现 playwright 钉版字面量: {0}".format(offenders)


def test_guard_itself_is_in_ci_root_contract_list():
    """没人调用的守护不是守护。"""
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8", errors="replace")
    assert (
        GUARD_RELATIVE in ci_text
    ), "{0} 不在 CI 根契约清单里 ⇒ 这份守护在 CI 上不会跑".format(GUARD_RELATIVE)


def test_scanner_covers_every_file_in_a_directory(guard_module, tmp_path, monkeypatch):
    """回归：扫描器必须检查目录里的**每一个**文件。

    曾经的实现把 ``yield`` 写在了内层文件循环之外 ⇒ 每个目录只检查了最后一个文件，
    扫描器因此可能漏掉影子钉版（而且因为"没查到"反而显得全绿）。
    这条用例用一个带钉版的文件做阴性对照：扫描器必须报出它。
    """
    (tmp_path / "aaa_first.py").write_text("# no pin here\n", encoding="utf-8")
    (tmp_path / "zzz_last.py").write_text("playwright==1.0.0\n", encoding="utf-8")
    monkeypatch.setattr(guard_module, "PROJECT_ROOT", tmp_path)

    offenders = guard_module.find_shadow_pins()

    assert [path for path, _literal, _line_no in offenders] == [
        "zzz_last.py"
    ], "扫描器必须报出目录末尾文件里的钉版: {0}".format(offenders)
