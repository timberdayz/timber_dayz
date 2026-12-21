import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dirname } from 'node:path'

import {
  DEFAULT_ACTIVE_GRANULARITY,
  GRANULARITY_VALUES,
  getDefaultDynamicDateRangeType,
  normalizeConfigGranularity,
} from '../src/constants/collection.js'

// ---------------------------------------------------------------------------
// 粒度 SSOT 守护（2026-12-21）
//
// 前端与后端各自持有一份「粒度 ↔ preset ↔ 动态策略」的映射表。以前没有任何
// 断言把它们绑在一起 ⇒ 后端加一个 preset、前端忘了加，就会静默归错粒度
// （老配置被重新分类、导出区间跑错）。
//
// ⇒ 这个测试**直接执行**前端 constants（不是字符串匹配），再解析后端 Python
// 真源，断言两侧一致。任何一侧漂移都会红。
//
// 后端真源：
//   - backend/services/collection_time_window.py
//     （DYNAMIC_STRATEGY_TO_GRANULARITY / DYNAMIC_STRATEGY_TO_DATE_RANGE_TYPE /
//       DEFAULT_DYNAMIC_TIME_SELECTION_BY_GRANULARITY）
//   - backend/services/collection_contracts.py
//     （TIME_PRESET_TO_GRANULARITY / DEFAULT_GRANULARITY_DATE_RANGE_TYPE）
//   - backend/domains/collection/routers/collection_schedule.py
//     （GRANULARITY_SCHEDULE_PRESETS —— cron + 描述的唯一真源）
// ---------------------------------------------------------------------------

const here = dirname(fileURLToPath(import.meta.url))
const repoRoot = resolve(here, '..', '..')

const readRepoFile = (relativePath) =>
  readFileSync(resolve(repoRoot, relativePath), 'utf8')

/** 解析后端 Python 里一个扁平的 ``NAME = { "k": "v", ... }`` 字面量。 */
const parsePythonFlatDict = (source, name) => {
  const match = source.match(new RegExp(`${name}[^=\\n]*=\\s*\\{([^}]*)\\}`))
  assert.ok(match, `后端常量 ${name} 未找到`)
  const result = {}
  for (const entry of match[1].split(',')) {
    const pair = entry.match(/["']([^"']+)["']\s*:\s*["']([^"']+)["']/)
    if (pair) result[pair[1]] = pair[2]
  }
  return result
}

/** 解析后端 Python 里一个「值为字典」的 ``NAME = { "k": {...}, ... }`` 的 key 集合。 */
const parsePythonDictKeys = (source, name) => {
  const match = source.match(new RegExp(`${name}[^=\\n]*=\\s*\\{`))
  assert.ok(match, `后端常量 ${name} 未找到`)
  const body = source.slice(match.index + match[0].length)
  const keys = []
  for (const entry of body.matchAll(/["']([a-z_]+)["']\s*:\s*\{/g)) {
    keys.push(entry[1])
  }
  return keys
}

const contractsSource = readRepoFile('backend/services/collection_contracts.py')
const timeWindowSource = readRepoFile('backend/services/collection_time_window.py')
const scheduleSource = readRepoFile(
  'backend/domains/collection/routers/collection_schedule.py'
)
const viewSource = readRepoFile(
  'frontend/src/domains/collection/views/collection/CollectionConfig.vue'
)

const backendTimePresetToGranularity = parsePythonFlatDict(
  contractsSource,
  'TIME_PRESET_TO_GRANULARITY'
)
const backendDefaultDateRangeType = parsePythonFlatDict(
  contractsSource,
  'DEFAULT_GRANULARITY_DATE_RANGE_TYPE'
)
const backendStrategyToGranularity = parsePythonFlatDict(
  timeWindowSource,
  'DYNAMIC_STRATEGY_TO_GRANULARITY'
)
const backendStrategyToDateRangeType = parsePythonFlatDict(
  timeWindowSource,
  'DYNAMIC_STRATEGY_TO_DATE_RANGE_TYPE'
)
const backendDefaultStrategy = parsePythonFlatDict(
  timeWindowSource,
  'DEFAULT_DYNAMIC_TIME_SELECTION_BY_GRANULARITY'
)
const backendScheduleGranularities = parsePythonDictKeys(
  scheduleSource,
  'GRANULARITY_SCHEDULE_PRESETS'
)

// --- 1) 粒度枚举本身必须一致 ---------------------------------------------
assert.deepEqual(
  [...GRANULARITY_VALUES].sort(),
  [...Object.keys(backendDefaultStrategy)].sort(),
  '前端粒度枚举必须与后端 DEFAULT_DYNAMIC_TIME_SELECTION_BY_GRANULARITY 一致'
)

assert.deepEqual(
  [...GRANULARITY_VALUES].sort(),
  [...backendScheduleGranularities].sort(),
  '前端粒度枚举必须与后端 GRANULARITY_SCHEDULE_PRESETS 的粒度一致'
)

// --- 2) 每个粒度的默认动态策略必须一致 -----------------------------------
for (const [granularity, strategy] of Object.entries(backendDefaultStrategy)) {
  const frontendValue = getDefaultDynamicDateRangeType(granularity)
  assert.equal(
    frontendValue,
    `dynamic:${strategy}`,
    `粒度 ${granularity} 的默认动态策略前端与后端不一致`
  )
  assert.equal(
    backendStrategyToGranularity[strategy],
    granularity,
    `后端策略 ${strategy} 映射到的粒度与来源粒度不一致`
  )
}

// --- 3) dynamic:* 与 auto_* 两套命名必须一一对应 ---------------------------
// 前端用 ``dynamic:<strategy>``，后端落库用 ``auto_*``；
// 这两张表必须互相反演，否则前端选「本周累计」后端会当成未知策略。
for (const [strategy, autoValue] of Object.entries(backendStrategyToDateRangeType)) {
  const frontendValue = getDefaultDynamicDateRangeType(
    backendStrategyToGranularity[strategy]
  )
  assert.equal(
    frontendValue,
    `dynamic:${strategy}`,
    `前端 dynamic 值与后端策略 ${strategy} 不匹配`
  )
  assert.equal(
    backendDefaultDateRangeType[backendStrategyToGranularity[strategy]],
    autoValue,
    `后端 ${backendStrategyToGranularity[strategy]} 的落库 preset 与策略 ${strategy} 不一致`
  )
}

// --- 4) preset → 粒度 的归一化必须一致 -----------------------------------
for (const [preset, granularity] of Object.entries(
  backendTimePresetToGranularity
)) {
  assert.equal(
    normalizeConfigGranularity({ date_range_type: preset }),
    granularity,
    `preset ${preset} 的粒度归一化前端与后端不一致`
  )
}

// --- 5) 视图默认值不得污染数据契约的兜底 ---------------------------------
// 页面默认选中「月采集」是**视图决策**；但老配置没有 granularity 字段时
// 仍必须归一到 daily ⇒ 两者不能是同一个常量。
assert.ok(
  GRANULARITY_VALUES.includes(DEFAULT_ACTIVE_GRANULARITY),
  '页面默认粒度必须是合法粒度'
)
assert.equal(
  normalizeConfigGranularity({}),
  'daily',
  '数据归一化的兜底粒度必须保持 daily（不得跟随视图默认值改变）'
)

// --- 6) 前端不得再保留会说谎的调度文案副本 -------------------------------
// 调度描述的真源是后端 GRANULARITY_SCHEDULE_PRESETS 的 description；
// 前端留一份硬编码副本 ⇒ 后端改 cron 后页面会说谎。
for (const [, , presetBlock] of scheduleSource.matchAll(
  /["'](daily|weekly|monthly)["']\s*:\s*\{([^}]*)\}/g
)) {
  const description = presetBlock.match(/["']description["']\s*:\s*["']([^"']+)["']/)
  assert.ok(description, '后端调度预设必须带 description')
  assert.ok(
    !viewSource.includes(description[1]),
    `前端不得硬编码调度描述「${description[1]}」——它必须来自后端下发`
  )
}

// --- 7) 粒度标签只能有一个定义处 -----------------------------------------
assert.ok(
  !/function\s+getGranularityLabel\s*\(/.test(viewSource),
  'CollectionConfig.vue 不得再本地定义 getGranularityLabel（标签真源在 constants）'
)
assert.match(
  viewSource,
  /getGranularityLabel/,
  'CollectionConfig.vue 必须使用 constants 的 getGranularityLabel'
)

console.log('collectionGranularitySsot.test.mjs passed')
