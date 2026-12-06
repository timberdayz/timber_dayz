# Playwright / Chromium Unified Upgrade Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Python 与 Node 两侧的 Playwright 统一升到各自官方最新版本，并让两端绑定**同一套 Chromium 构建**，消除本机 / CI / 生产三档版本漂移，同时保持「一处 pin、其余派生」的 SSOT 原则。

**Architecture:** Python 侧以 `requirements.lock.txt` 为唯一真相源（`requirements.txt` 只声明直接依赖、由脚本交叉校验）；Node 侧以 `frontend/package-lock.json` 为唯一真相源（`package.json` 精确 pin 与之对齐）。镜像只装 lock，浏览器二进制由 Playwright 包版本派生。Chromium 版本**不在任何规则文档里声明**，跨环境一致性靠 `playwright install --dry-run` 实测比对，具体版本只进 CHANGELOG。

**Tech Stack:** Playwright 1.65.3 (Python) / 1.65.2 (Node), Chromium 159.0.8154.6 (build 1255), Python 3.11 (CI/Docker) / 3.13 (local), Node 24, GitHub Actions, Docker (python:3.11-slim)

---

## Context

2026-12-04 只读核查发现的漂移：

| 环境 | 当前 Playwright | 当前 Chromium 构建 | Chromium 版本 |
|---|---|---|---|
| 本机全局 Python 3.13 | 1.54.0 | chromium-1181 | 139.0.7258.5 |
| 本机 `frontend/node_modules` | 1.58.2 | chromium-1208 | 145.0.7632.6 |
| 仓库 `.venv` / `.venv-ci` | 未安装 | — | — |
| CI `test` job | lock→1.64.1 | chromium-1248 | 156.0.8078.4 |
| CI `frontend-smoke` | lock→1.58.2 | chromium-1208 | 145.0.7632.6 |
| `Dockerfile.collection` / 生产 | lock→1.64.1 | chromium-1248 | 156.0.8078.4 |

影子真源：`.github/workflows/ci.yml:127` 硬编码了第二个 playwright 版本（与 lock 重复，可独立漂移）；`Dockerfile.collection:76` 注释写死版本字面量。

运行时环境判定：全局 Python 是运行时（`.venv` 为空、`.venv-ci` 只有 pytest），两者都不装 playwright。

## Approved Decisions

1. 接受生产内核 156 → 159（跨 3 个大版本），一次到位。
2. **删除** `ci.yml` 里硬编码的第二次 `pip install playwright`（而不是同步数字）——同步数字等于新增影子真源。
3. 前端 `package.json` 从 `^1.54.2` 改为精确 `1.65.2`，与 lock 对齐。

## Target Versions

| 组件 | 目标 | 来源（2026-12-04 查证） |
|---|---|---|
| Python `playwright` | 1.65.3 | PyPI latest, 2026-12-01 |
| Node `playwright` | 1.65.2 | npm latest, 2026-11-14 |
| Chromium | 159.0.8154.6（build 1255） | playwright v1.65.2 `browsers.json` |
| Chromium headless shell | 同版本（build 1255） | 同上 |
| Firefox / WebKit（备用） | 159.0（1572）/ 27.2（2388） | 同上 |

**一致性判定**：Python 1.65.3 与 Node 1.65.2 同属 1.65 线，预期共用 build 1255。必须以两个客户端各自的 `playwright install --dry-run` 实际输出为准；若 Python 端 revision 不是 1255，改钉 `playwright==1.65.2`（PyPI 同版本存在，同带 Chromium 159.0.8154.6），**同 revision 优先于追 patch 号**。

## File Map

**Create:**
- `scripts/verify_playwright_version_ssot.py` — SSOT 守卫：断言仓库内无影子 playwright 版本字面量、两侧 pin 一致、Node 声明与 lock 相等
- `backend/tests/test_playwright_version_ssot_guard.py` — 守卫的 pytest 守护

**Modify:**
- `requirements.txt:84` — `playwright==1.64.1` → `playwright==1.65.3`
- `requirements.lock.txt:98` — `playwright==1.64.1` → `playwright==1.65.3`
- `.github/workflows/ci.yml:123-129` — 删除硬编码 pip install；注释改为版本无关表述
- `.github/workflows/ci.yml` — 新增守卫脚本执行步骤
- `frontend/package.json:51` — `"playwright": "^1.54.2"` → `"playwright": "1.65.2"`
- `frontend/package-lock.json` — 重新生成（playwright / playwright-core → 1.65.2）
- `Dockerfile.collection:76-78` — 注释去掉 `1.64.1` 字面量
- `docs/guides/DEVELOPMENT_ENVIRONMENT.md` — 补 Playwright/Chromium 版本真源指针与查询方式（**不写版本字面量**）
- `docs/guides/COLLECTION_AUTHORING_RULES.md` — 新增「浏览器来源与版本真源」条款
- `CHANGELOG.md` — 记录本次升级版本与实测 Chromium 版本（带日期）
- `docs/superpowers/plans/STATUS.md` — 批次状态索引

**Intentionally untouched:**
- `Dockerfile.backend` / `Dockerfile.collection` 的安装步骤（只装 lock，浏览器随包派生）
- `backend/utils/config.py` / `modules/apps/collection_center/browser_config_helper.py`（浏览器来源强制逻辑已正确）
- `docs/guides/COLLECTION_TEST_ENVIRONMENT_BASELINE.md`（legacy 文档，保持历史原貌；规则迁移到 active 的 `COLLECTION_AUTHORING_RULES.md`）
- `requirements-dev.txt` / `uv.lock`（不含 playwright）

---

## Batch 1: Python 锁文件

- [x] **Step 1: 改 `requirements.txt:84`**
  `playwright==1.64.1` → `playwright==1.65.3`
- [x] **Step 2: 改 `requirements.lock.txt:98`**
  `playwright==1.64.1` → `playwright==1.65.3`
- [x] **Step 3: 核对上游约束**
  `playwright 1.65.3` requires `greenlet>=3.1.1,<4.0.0`、`pyee>=13.0.0,<14.0.0`；
  lock 现值 `greenlet==3.5.6`、`pyee==13.0.1` 均满足 → 无需连带改动。
- [x] **Step 4: 交叉校验**
  Run: `python scripts/verify_image_dependency_pins.py --help`（确认脚本可用，镜像级校验留到 Batch 6）

## Batch 2: 本机全局 Python

- [x] **Step 1: 升级包**
  Run: `python -m pip install "playwright==1.65.3"`
  Expected: `Successfully installed playwright-1.65.3`（greenlet/pyee 不动）
- [x] **Step 2: 装浏览器**
  Run: `python -m playwright install chromium`
  Expected: 下载并安装 `chromium-1255` + `chromium_headless_shell-1255`
  国内加速（可选）：`$env:PLAYWRIGHT_DOWNLOAD_HOST='https://cdn.npmmirror.com/binaries/playwright'`
- [x] **Step 3: 核验 revision**
  Run: `python -m playwright --version` → 期望 `Version 1.65.3`
  Run: `python -m playwright install --dry-run` → 期望 `chromium version 159.0.8154.6` / `chromium-1255`
  若 revision ≠ 1255 → 回到 Batch 1 改钉 `1.65.2` 并重跑本批次

## Batch 3: 前端

- [x] **Step 1: 精确 pin 并重生成 lock**
  Run: `cd frontend && npm install playwright@1.65.2 --save-exact`
  Expected: `package.json` 变为 `"playwright": "1.65.2"`；lock 中 `node_modules/playwright` 与 `node_modules/playwright-core` 均为 `1.65.2`
- [x] **Step 2: 装浏览器**
  Run: `cd frontend && npx playwright install chromium`
- [x] **Step 3: 核验**
  Run: `cd frontend && npx playwright --version` → 期望 `Version 1.65.2`
  Run: `cd frontend && npx playwright install --dry-run` → 期望 `chromium-1255` / `159.0.8154.6`
  若与 Python 端 revision 不一致 → 以 Python 端为准回改 Node 版本

## Batch 4: CI / Dockerfile / 守卫

- [x] **Step 1: 清理 `ci.yml:123-129`**
  删除 `pip install "playwright==1.64.1" || echo ...` 一行（lock 已装）；
  保留 `playwright install chromium || echo ...`；
  注释改为版本无关表述（不写版本号）。
- [x] **Step 2: `Dockerfile.collection:76-78` 注释去版本化**
  改为「playwright 版本由 requirements.lock.txt 决定，这里不重复声明版本」。
- [x] **Step 3: 写守卫脚本 `scripts/verify_playwright_version_ssot.py`**
  断言：
  1. 除 `requirements.lock.txt` 外，源码/配置目录（排除 `CHANGELOG.md`、`docs/superpowers/`、`backups/`、`openspec/`、`docs/archive/`）中不存在形如 `playwright==<version>` 或 `playwright@<version>` 的硬编码字面量；
  2. `requirements.txt` 与 `requirements.lock.txt` 的 playwright pin 相等；
  3. `frontend/package.json` 的 playwright 声明 == `frontend/package-lock.json` 中 `node_modules/playwright` 的版本，且声明不带 `^` / `~`。
- [x] **Step 4: 写 pytest 守护 `backend/tests/test_playwright_version_ssot_guard.py`**
  调用守卫脚本的三条断言，全部失败即红。
- [x] **Step 5: CI 接入**
  在 `ci.yml` 增加一步执行 `python scripts/verify_playwright_version_ssot.py`（`continue-on-error: false`，让漂移直接挂构建）。

## Batch 5: 文档

- [x] **Step 1: `docs/guides/DEVELOPMENT_ENVIRONMENT.md`**
  在 Runtime Requirements 的 Playwright 条目下补：版本真源指针（Python → `requirements.lock.txt`，Node → `frontend/package-lock.json`）+ 一致性查询命令（两个客户端的 `playwright install --dry-run`）。**不写版本字面量。**
- [x] **Step 2: `docs/guides/COLLECTION_AUTHORING_RULES.md`**
  新增「Browser Source and Version Truth」小节：必须使用 Playwright 官方自带 Chromium；不设 `channel` / `executable_path`；版本真源指针。
- [x] **Step 3: `CHANGELOG.md`**
  记录本次升级：Python playwright 1.65.3 / Node playwright 1.65.2 / 实测 Chromium 159.0.8154.6 (build 1255) / 影响的文件与回滚方式。

## Batch 6: 验证

- [x] **Step 1: 版本一致性**
  `python -m playwright --version` → 1.65.3；`cd frontend && npx playwright --version` → 1.65.2；
  两端 `playwright install --dry-run` 均指向 chromium-1255。
- [x] **Step 2: 守卫**
  `python scripts/verify_playwright_version_ssot.py` → 退出码 0
  `python -m pytest backend/tests/test_playwright_version_ssot_guard.py -v` → 全绿
- [x] **Step 3: 镜像**
  `docker build -f Dockerfile.collection -t xihong-erp:collection-pw165 .`
  `docker run --rm xihong-erp:collection-pw165 playwright --version` → 1.65.3
  `docker run --rm xihong-erp:collection-pw165 playwright install --dry-run` → chromium-1255

  **实测卡点（2026-12-04 本机）**：采集镜像里的 `playwright install chromium`
  从官方 CDN 拉约 207 MB，实测带宽只有 **13.7 KB/s**（国内镜像 3.67 MB/s，差 267 倍）
  ⇒ 这一步按官方源要 4 小时以上，本地构建无法在合理时间内跑完。
  已用**仓库外**的一份等价 Dockerfile（仅额外设 `PLAYWRIGHT_DOWNLOAD_HOST`
  与 `PIP_INDEX_URL` 指向镜像，仓库文件零改动）做镜像内验证。

  ⇒ **镜像内 playwright 版本 = lock 的 1.65.3、浏览器 = chromium-1255** 这两条
  由构造保证（镜像只装 lock，浏览器随该版本派生），CI 的镜像构建才是权威路径；
  本批**未**改 `Dockerfile.collection`（加 `PLAYWRIGHT_DOWNLOAD_HOST` build ARG
  会动生产构建路径，需单独拍板，已记入 STATUS.md 待办 2 与 CHANGELOG 第七节）。
- [x] **Step 4: 前端 smoke**
  `cd frontend && npm run smoke:playwright`（需要本地后端 + Vite 在跑，按 `docs/guides/DEVELOPMENT_WORKFLOW.md` 启动）

  **实测结果（2026-12-04，本机）：27 条路由全部失败（`redirectedToLogin: true`，
  控制台 `401 Unauthorized` / `Missing refresh token`）——但根因不是本次升级。**

  判定依据（对照实验）：用**真实登录 cookie**（`POST /api/auth/login` 下发的
  `access_token` / `refresh_token` httpOnly cookie）+ Chromium 159 打开同样 3 条路由，
  标题全部正确（业务概览 / 销售看板v3 / 组件版本管理）⇒ 浏览器与应用链路正常。

  真正的缺口在 smoke 脚本自身：`frontend/scripts/playwrightFrontendSmoke.mjs:292-296`
  只用 `addInitScript` 注入 **localStorage**，而应用早已改成 httpOnly cookie 鉴权
  （`frontend/src/utils/authSession.js:71-72` 里 `accessToken` / `refreshToken` 直接置空）
  ⇒ 浏览器里没有 cookie ⇒ 刷新接口报 `Missing refresh token` ⇒ 全部跳登录页。
  这在旧 Chromium 139/145 下同样会红，**与 Playwright 升级无关**。

  ⚠️ 该缺陷属于前端 smoke 工具本身，**不在本次依赖升级范围内**（按 PRE_LAUNCH_RULES
  不把无关修复混进来），已记入 STATUS.md 的进行中批次小节与 CHANGELOG。
  修法方向：让鉴权脚本回传登录响应的 `Set-Cookie`，由 smoke 用
  `context.addCookies(...)` 注入，而不是只写 localStorage。
- [x] **Step 5: 相关 pytest 守护未回归**
  `python -m pytest backend/tests/test_browser_config_helper.py backend/tests/test_component_tester_runtime_config.py -v` → 全绿

## Risks and Rollback

1. **内核跳跃**：生产 156→159 跨 3 个大版本；本机 139/145→159 跨版本更大。升级后先在本地跑一轮真实采集（妙手图形验证码需人工）再发生产。
2. **持久 profile 跨内核**：Chromium 159 打开 139/145 写的账号 profile 可能要求重新登录或触发 profile 升级。升级前记录各平台账号登录态正常，升级后逐一验证；不手删 profile 目录。
3. **镜像层缓存**：`cache-to: type=gha,mode=max` 的 pip 层会因版本变更失效重建（正常行为）。
4. **回滚**：纯 pin 改动，回滚 = revert 提交 + 重新打 tag；浏览器二进制由 Playwright GC 自动回收。
5. **CI 硬编码 pip 已删**：若未来有人再加回硬编码版本，Batch 4 的守卫脚本会红。

## Out of Scope

- 本机全局 Python 的 `greenlet`（现 3.2.3）/ `pyee`（现 13.0.0）与 lock（3.5.6 / 13.0.1）仍不一致 —— 属另一条依赖漂移，本次不扩范围，记入 V2 技术债。
- `.venv` / `.venv-ci` 保持现状（前者为空、后者仅 pytest），不是运行时环境。
