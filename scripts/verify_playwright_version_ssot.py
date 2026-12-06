"""校验 Playwright 版本真源（SSOT）：一个 pin，其余派生。

背景（2026-12-04 实测）：

    本机 Python 跑 playwright 1.54.0 / Chromium 139，Node 跑 1.58.2 / Chromium 145，
    而仓库锁文件写的是 1.64.1 / Chromium 156 —— 同一台机器、同一批账号 profile，
    前后端与生产落在三个不同的浏览器内核上。

    根因不是"忘了升级"，而是**版本号有多个能被独立改写的来源**：

    - ``requirements.lock.txt``（生产唯一真相源）
    - ``requirements.txt``（直接依赖声明，由镜像门禁交叉校验）
    - ``.github/workflows/ci.yml``（曾硬编码 ``pip install "playwright==1.64.1"``，
      改 lock 不会改它 ⇒ CI 与生产镜像各走各的）
    - ``Dockerfile.collection`` 的注释（写死版本号，升级即过期）
    - ``frontend/package.json`` 的范围声明（``^1.54.2`` ⇒ ``npm install`` 会解析出
      与 lock 不同的版本）

    ⇒ 本脚本把"一个 pin、其余派生"变成**机器可验证的契约**：影子版本一旦出现，
    构建直接失败，而不是等某天有人发现 CI 与生产内核不一致。

三条断言：

1. **无影子钉版**：除允许清单里的文件外，仓库里不允许再出现 playwright 的钉版
   字面量（``playwright==X`` / ``playwright@X``）。历史记录目录（``docs/superpowers``、
   ``docs/archive``、``backups``、``openspec``、``CHANGELOG.md``）不算影子来源。
2. **Python 两侧 pin 相等**：``requirements.txt`` 与 ``requirements.lock.txt``
   的 playwright 版本必须一致（镜像门禁也会校验，这里提前拦）。
3. **Node 声明与 lock 一致**：``frontend/package.json`` 的 playwright 必须是
   **精确版本**（不带 ``^`` / ``~``），且等于 ``frontend/package-lock.json`` 里
   ``node_modules/playwright`` 的解析版本。

另有一项可选断言（``--require-parity``）：当两个 Playwright 客户端都在本机可解析时，
比较它们各自内置的 ``browsers.json`` 里 **chromium 的 revision 与版本号**必须相同。
这是"前后端必须落在同一套 Chromium 构建"的唯一静态可查证据 —— Chromium 版本没有
独立真源，它由 Playwright 版本派生，所以只能比对两个客户端实际内置的元数据。

用法::

    python scripts/verify_playwright_version_ssot.py
    python scripts/verify_playwright_version_ssot.py --require-parity
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent

#: 允许出现 playwright 钉版字面量的文件（其余一律视为影子真源）。
ALLOWED_PIN_FILES = frozenset(
    {
        "requirements.lock.txt",  # Python 侧唯一真相源
        "requirements.txt",  # 直接依赖声明（由镜像门禁交叉校验）
        "frontend/package.json",  # Node 侧声明（必须精确版本，见断言 3）
        "frontend/package-lock.json",  # Node 侧唯一真相源
        "scripts/verify_playwright_version_ssot.py",  # 本脚本自身（正则字面量）
        "tests/test_playwright_version_ssot_guard.py",  # 本脚本的 pytest 守护
    }
)

#: 不扫描的目录（历史记录、依赖目录、运行时产物）。
SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".venv-ci",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "node_modules",
        "output",
        "data",
        "logs",
        "temp",
        "temp_test",
        "dist",
        "build",
        "backups",
        "openspec",
        "migrations",
        "current_migrations",
        "downloads",
        "processed_data",
        "test_downloads",
        "migration_temp",
    }
)

#: 不扫描的历史记录文件（带日期的事实记录，不是规则源）。
SKIP_FILES = frozenset({"CHANGELOG.md"})

#: 不扫描的历史记录目录（相对 PROJECT_ROOT）。
SKIP_DIR_PREFIXES = (
    "docs/superpowers/",
    "docs/archive/",
    "docs/reports/",
    "archive/",
)

#: 只扫描这些后缀（外加 Dockerfile* 这类无后缀文件）。
SCAN_SUFFIXES = frozenset(
    {
        ".py",
        ".yml",
        ".yaml",
        ".md",
        ".txt",
        ".toml",
        ".cfg",
        ".ini",
        ".json",
        ".sh",
        ".ps1",
        ".psm1",
    }
)

#: playwright 钉版字面量：``playwright==1.65.3`` / ``playwright@1.65.2``。
PIN_PATTERN = re.compile(r"playwright\s*(?:==|@)\s*([0-9][0-9A-Za-z.\-]*)")

#: requirements 里的钉版行。
REQUIREMENTS_PIN_PATTERN = re.compile(r"^\s*playwright\s*==\s*([0-9][0-9A-Za-z.\-]*)")


class VerificationError(Exception):
    """校验失败（带可读原因）。"""


def _rel(path: Path) -> str:
    return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _iter_candidate_files() -> Iterable[Path]:
    """列出需要扫描的仓库文件（跳过依赖目录、运行时产物、历史记录）。

    用 ``os.walk`` 并**就地剪枝**跳过目录，而不是先枚举再过滤 ——
    ``node_modules`` 里有十万级文件，走 ``rglob`` 会把 CI 的这一步拖成分钟级。
    """
    for dirpath, dirnames, filenames in os.walk(PROJECT_ROOT):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.name.startswith("Dockerfile"):
                yield path
                continue
            if path.suffix.lower() not in SCAN_SUFFIXES:
                continue
            yield path


def _is_skipped(relative: str) -> bool:
    if relative in SKIP_FILES:
        return True
    return relative.startswith(SKIP_DIR_PREFIXES)


def find_shadow_pins() -> List[Tuple[str, str, str]]:
    """返回 [(相对路径, 命中的字面量, 行号)]，即影子版本真源。"""
    offenders: List[Tuple[str, str, str]] = []
    for path in _iter_candidate_files():
        relative = _rel(path)
        if relative in ALLOWED_PIN_FILES or _is_skipped(relative):
            continue
        try:
            text = _read(path)
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            match = PIN_PATTERN.search(line)
            if match:
                offenders.append((relative, match.group(0).strip(), str(line_no)))
    return offenders


def python_pins() -> Tuple[str, str]:
    """返回 (requirements.txt 的 pin, requirements.lock.txt 的 pin)。"""
    direct = _requirements_pin(PROJECT_ROOT / "requirements.txt")
    locked = _requirements_pin(PROJECT_ROOT / "requirements.lock.txt")
    return direct, locked


def _requirements_pin(path: Path) -> str:
    if not path.exists():
        raise VerificationError("文件不存在: {0}".format(_rel(path)))
    for line in _read(path).splitlines():
        match = REQUIREMENTS_PIN_PATTERN.match(line)
        if match:
            return match.group(1)
    raise VerificationError("{0} 里找不到 playwright 的钉版".format(_rel(path)))


def node_declared_version() -> str:
    """frontend/package.json 里 playwright 的声明（原始字符串）。"""
    package_json = PROJECT_ROOT / "frontend" / "package.json"
    if not package_json.exists():
        raise VerificationError("文件不存在: {0}".format(_rel(package_json)))
    data = json.loads(_read(package_json))
    for section in ("devDependencies", "dependencies"):
        block = data.get(section) or {}
        if "playwright" in block:
            return str(block["playwright"]).strip()
    raise VerificationError("frontend/package.json 里找不到 playwright 声明")


def node_locked_version() -> str:
    """frontend/package-lock.json 里解析出来的 playwright 版本。"""
    lock_path = PROJECT_ROOT / "frontend" / "package-lock.json"
    if not lock_path.exists():
        raise VerificationError("文件不存在: {0}".format(_rel(lock_path)))
    data = json.loads(_read(lock_path))
    packages = data.get("packages") or {}
    entry = packages.get("node_modules/playwright") or {}
    version = entry.get("version")
    if not version:
        raise VerificationError(
            "frontend/package-lock.json 里找不到 node_modules/playwright"
        )
    return str(version)


def _browsers_json_from_python_driver() -> Optional[Path]:
    """Python 侧 playwright 自带的 browsers.json（找不到 ⇒ None）。"""
    try:
        import playwright  # noqa: PLC0415  (运行时定位，缺失不应让脚本崩)
    except Exception:
        return None
    driver = (
        Path(playwright.__file__).resolve().parent
        / "driver"
        / "package"
        / "browsers.json"
    )
    return driver if driver.exists() else None


def _browsers_json_from_node() -> Optional[Path]:
    """Node 侧 playwright-core 自带的 browsers.json（找不到 ⇒ None）。"""
    candidate = (
        PROJECT_ROOT / "frontend" / "node_modules" / "playwright-core" / "browsers.json"
    )
    return candidate if candidate.exists() else None


def chromium_revision_from_browsers_json(path: Path) -> Tuple[str, str]:
    """从 browsers.json 里取 chromium 的 (revision, browserVersion)。"""
    data = json.loads(_read(path))
    for item in data.get("browsers") or []:
        if item.get("name") == "chromium":
            return str(item.get("revision", "")), str(item.get("browserVersion", ""))
    raise VerificationError("{0} 里没有 chromium 条目".format(_rel(path)))


def check_browser_parity() -> List[str]:
    """比较两端内置的 Chromium 构建；返回问题描述列表（空 = 一致）。"""
    python_json = _browsers_json_from_python_driver()
    node_json = _browsers_json_from_node()
    if python_json is None or node_json is None:
        missing = []
        if python_json is None:
            missing.append("Python 侧 playwright 不可用")
        if node_json is None:
            missing.append("Node 侧 playwright-core 未安装")
        return ["无法比较两端 Chromium 构建: {0}".format("、".join(missing))]

    python_revision, python_version = chromium_revision_from_browsers_json(python_json)
    node_revision, node_version = chromium_revision_from_browsers_json(node_json)
    if python_revision != node_revision or python_version != node_version:
        return [
            "两端 Chromium 构建不一致: Python=chromium-{0} ({1}) / Node=chromium-{2} ({3})".format(
                python_revision, python_version, node_revision, node_version
            )
        ]
    return []


def _ok(message: str) -> None:
    print("[OK] {0}".format(message))


def _fail(message: str) -> None:
    print("[FAIL] {0}".format(message))


def verify(require_parity: bool = False) -> List[str]:
    """执行全部断言，返回失败项描述（空 = 全通过）。"""
    failures: List[str] = []

    offenders = find_shadow_pins()
    if offenders:
        detail = "; ".join(
            "{0}:{1} -> {2}".format(path, line_no, literal)
            for path, literal, line_no in offenders
        )
        failures.append("发现影子 playwright 钉版（真源只能一处）: {0}".format(detail))
    else:
        _ok(
            "无影子 playwright 钉版（除允许清单外，仓库内无 playwright==X / playwright@X）"
        )

    try:
        direct, locked = python_pins()
        if direct != locked:
            failures.append(
                "Python 两侧 pin 不一致: requirements.txt={0} / requirements.lock.txt={1}".format(
                    direct, locked
                )
            )
        else:
            _ok("Python 两侧 pin 一致: playwright=={0}".format(direct))
    except VerificationError as exc:
        failures.append(str(exc))

    try:
        declared = node_declared_version()
        locked_node = node_locked_version()
        if declared != locked_node:
            failures.append(
                "Node 声明与 lock 不一致: package.json={0} / package-lock.json={1}".format(
                    declared, locked_node
                )
            )
        elif declared.startswith(("^", "~", ">", "<", "*")):
            failures.append(
                "Node 侧 playwright 声明必须是精确版本（当前是 {0}）⇒ npm install 会解析出"
                "与 lock 不同的版本".format(declared)
            )
        else:
            _ok("Node 声明与 lock 一致: playwright=={0}".format(declared))
    except VerificationError as exc:
        failures.append(str(exc))

    parity = check_browser_parity()
    if parity:
        if require_parity:
            failures.extend(parity)
        else:
            print("[WARN] {0}".format(parity[0]))
    else:
        _ok("两端内置 Chromium 构建一致")

    for item in failures:
        _fail(item)
    return failures


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Playwright version SSOT (one pin, rest derived)"
    )
    parser.add_argument(
        "--require-parity",
        action="store_true",
        help="两个客户端都可用时，强制要求两端内置的 Chromium 构建完全一致",
    )
    args = parser.parse_args(argv)

    failures = verify(require_parity=args.require_parity)
    if failures:
        print("")
        print("Playwright 版本 SSOT 校验失败（{0} 项）".format(len(failures)))
        return 1
    print("")
    print("Playwright 版本 SSOT 校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
