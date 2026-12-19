import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const repoRoot = resolve(import.meta.dirname, '..')
const apiSource = readFileSync(resolve(repoRoot, 'src/api/index.js'), 'utf8')
const viewSource = readFileSync(resolve(repoRoot, 'src/domains/business/views/BusinessOverview.vue'), 'utf8')

test('business overview inventory backlog api helper serializes limit', () => {
  assert.equal(apiSource.includes("if (params.limit) queryParams.append('limit', params.limit)"), true)
})

test('BusinessOverview requests dashboard-sized stagnant board payloads', () => {
  assert.equal(viewSource.includes('api.getBusinessOverviewInventoryBacklog({'), true)
  assert.equal(viewSource.includes('limit: 20'), true)
  // 2026-12-19：积压是「此刻的状态」⇒ **不再传期间参数**
  // （旧实现把库存快照的采集日当期间键，一按月筛就只剩本期重采过的行 ⇒ 整张卡塌成 0）
  // ⚠️ 这里**不能**对全文件断言 granularity/date 不存在 —— 别的模块（流量排名等）
  // 仍然要用全局日期。积压调用块内部的断言见
  // tests/businessOverviewInventoryBacklogUi.test.mjs。
  const backlogCall = viewSource.match(
    /getBusinessOverviewInventoryBacklog\(\{([\s\S]*?)\}\)/
  )
  assert.equal(backlogCall !== null, true)
  assert.equal(backlogCall[1].includes('granularity'), false)
  assert.equal(backlogCall[1].includes('date'), false)
})

test('BusinessOverview no longer ships the retired clearance ranking board', () => {
  // 2026-11-04：滞销清理排名（月度）模块整体下线，前端不得再有任何残留
  assert.equal(viewSource.includes('monthlyClearanceRanking'), false)
  assert.equal(viewSource.includes('loadMonthlyClearanceRanking'), false)
  assert.equal(viewSource.includes('滞销清理排名'), false)
  assert.equal(apiSource.includes('getClearanceRanking'), false)
  assert.equal(apiSource.includes('/dashboard/clearance-ranking'), false)
})
