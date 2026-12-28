import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync, readdirSync, existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dirname } from 'node:path'

import {
  PLATFORM_SUPPORTED_DATA_DOMAINS,
  getDomainSupportedPlatforms,
  getDomainUnsupportedReason,
  getPlatformSupportedDomains,
  isDomainSupportedByPlatform,
} from '../src/constants/collection.js'

// ---------------------------------------------------------------------------
// 数据域 × 平台 支持矩阵 SSOT 守护（2026-12-28）
//
// 生产现象：配置页勾了「库存」，任务照样成功，但**库存域根本没跑**，界面
// 一个字都不提示。根因之一：页面永远列出全部 7 个数据域，而采集组件只存在于
// ``modules/platforms/{platform}/components/{domain}_export.py`` ⇒ 没有组件的
// 平台，域会被运行时**静默剪掉**。
//
// ⇒ 后端真源 = **代码里的采集组件文件**（不是前端自己写的一份清单）：
//    ``backend/services/active_collection_components.py`` 从
//    ``modules/platforms/*/components/*.py`` 发现「可用组件名」，
//    ``backend/services/component_name_utils.py:parse_component_name`` 把它
//    解析成 (platform, component_type, data_domain, sub_domain)。
//
// ⇒ 这个测试**直接执行**前端 constants，再扫一遍仓库里的组件文件，
//    断言两侧的「平台 → 支持的数据域」完全一致。任何一侧漂移都会红。
//
// ⚠ 边界：运行时还要求组件在 ``core.component_versions`` 里有 stable + active
//    的登记行 —— 那是**运行期状态**，不属于代码级真源，这里不比对；
//    运行期剪掉的域由 ``collection_config_runs.skipped_targets`` 回显。
// ---------------------------------------------------------------------------

const here = dirname(fileURLToPath(import.meta.url))
const repoRoot = resolve(here, '..', '..')

const readRepoFile = (relativePath) =>
  readFileSync(resolve(repoRoot, relativePath), 'utf8')

/** 扫 ``modules/platforms/<platform>/components/<domain>_export.py`` ⇒ 平台 → 数据域集合。 */
const collectBackendPlatformDomains = () => {
  const platformsDir = resolve(repoRoot, 'modules', 'platforms')
  const result = {}
  for (const platform of readdirSync(platformsDir, { withFileTypes: true })) {
    if (!platform.isDirectory()) continue
    const componentsDir = resolve(platformsDir, platform.name, 'components')
    if (!existsSync(componentsDir)) continue
    const domains = new Set()
    for (const file of readdirSync(componentsDir)) {
      if (!file.endsWith('_export.py')) continue
      if (file.startsWith('__')) continue
      const base = file.slice(0, -'_export.py'.length)
      // 与后端 parse_component_name 同口径：base 的第一段是数据域，其余是子类型
      // （orders_shopee_export → orders + shopee；services_agent_export → services + agent）
      const domain = base.split('_')[0]
      if (domain) domains.add(domain)
    }
    if (domains.size) result[platform.name] = [...domains].sort()
  }
  return result
}

const backendMatrix = collectBackendPlatformDomains()

test('前端支持矩阵与后端采集组件文件完全一致', () => {
  const frontendMatrix = Object.fromEntries(
    Object.entries(PLATFORM_SUPPORTED_DATA_DOMAINS).map(([platform, domains]) => [
      platform,
      [...domains].sort(),
    ])
  )
  assert.deepEqual(
    frontendMatrix,
    backendMatrix,
    '前端 PLATFORM_SUPPORTED_DATA_DOMAINS 与 modules/platforms/*/components/*_export.py 不一致'
  )
})

test('库存与采购只有妙手采集器支持', () => {
  assert.equal(isDomainSupportedByPlatform('miaoshou', 'inventory'), true)
  assert.equal(isDomainSupportedByPlatform('shopee', 'inventory'), false)
  assert.equal(isDomainSupportedByPlatform('tiktok', 'inventory'), false)
  assert.equal(isDomainSupportedByPlatform('miaoshou', 'purchase'), true)
  assert.equal(isDomainSupportedByPlatform('shopee', 'purchase'), false)
})

test('订单域只有妙手采集器提供（shopee/tiktok 的订单由 miaoshou 采集器写）', () => {
  assert.equal(isDomainSupportedByPlatform('miaoshou', 'orders'), true)
  assert.equal(isDomainSupportedByPlatform('shopee', 'orders'), false)
  assert.equal(isDomainSupportedByPlatform('tiktok', 'orders'), false)
})

test('没有任何采集组件的数据域不会被任何平台声明支持', () => {
  // 财务域历史上一直挂在页面上，但仓库里**没有** finance_export 组件
  assert.deepEqual(getDomainSupportedPlatforms('finance'), [])
  assert.equal(getPlatformSupportedDomains('miaoshou').includes('finance'), false)
  assert.equal(getPlatformSupportedDomains('shopee').includes('finance'), false)
})

test('未知平台返回空支持列表（不会默认放开）', () => {
  assert.deepEqual(getPlatformSupportedDomains('unknown-platform'), [])
  assert.deepEqual(getPlatformSupportedDomains(''), [])
})

test('不支持的数据域给出人话提示', () => {
  const reason = getDomainUnsupportedReason('shopee', 'inventory')
  assert.ok(reason.includes('库存'), reason)
  assert.ok(reason.includes('miaoshou'), reason)

  const financeReason = getDomainUnsupportedReason('miaoshou', 'finance')
  assert.ok(financeReason.includes('财务'), financeReason)
  assert.ok(financeReason.includes('没有采集组件'), financeReason)
})

test('采集配置页接上了「平台不支持」提示与「未保存」自动保存', () => {
  const viewSource = readRepoFile(
    'frontend/src/domains/collection/views/collection/CollectionConfig.vue'
  )
  assert.ok(
    viewSource.includes('isScopeDomainPlatformUnsupported'),
    '页面缺少「平台不支持该数据域」的判定'
  )
  assert.ok(
    viewSource.includes('getScopeDomainDisabledReason'),
    '页面缺少「为什么不能勾」的说明'
  )
  assert.ok(
    viewSource.includes('hasUnsavedScopeChanges'),
    '页面缺少「勾了没保存」的检测'
  )
  assert.ok(
    viewSource.includes('persistCurrentConfigScopes'),
    '页面缺少「执行前先保存」的落库动作'
  )
  assert.ok(
    viewSource.includes('queue-item-skipped'),
    '页面缺少「本次运行没跑的数据域」回显'
  )
})
