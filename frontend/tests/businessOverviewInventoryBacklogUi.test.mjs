import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const repoRoot = resolve(import.meta.dirname, '..')
const viewSource = readFileSync(
  resolve(repoRoot, 'src/domains/business/views/BusinessOverview.vue'),
  'utf8'
)
const apiSource = readFileSync(resolve(repoRoot, 'src/api/index.js'), 'utf8')

test('业务概览的积压明细表展示近30天销量（库存采集）', () => {
  assert.match(viewSource, /prop="sold_units_30d"/)
  assert.match(viewSource, /label="近30天销量（库存采集）"/)
  assert.match(viewSource, /row\.sold_units_30d \?\? "-"/)
})

test('近30天销量列说清它是库存数据域口径', () => {
  assert.match(viewSource, /库存数据域（妙手仓库清单）里每个仓库×SKU 自带的近30天销量/)
  assert.match(viewSource, /库存数据域增量更新时才刷新一次/)
  assert.match(viewSource, /不是实时动销速度，也不是订单口径/)
})

test('近30天销量列与积压判据同表，且紧挨可售天数（参考）', () => {
  const daysIndex = viewSource.indexOf('label="距上次进货天数"')
  const sales30Index = viewSource.indexOf('label="近30天销量（库存采集）"')
  const dosIndex = viewSource.indexOf('label="可售天数（参考）"')

  assert.equal(daysIndex > -1, true)
  assert.equal(sales30Index > daysIndex, true)
  assert.equal(dosIndex > sales30Index, true)
})

test('积压明细表的数据源仍是积压模块', () => {
  assert.match(viewSource, /:data="inventoryBacklogProducts"/)
  assert.match(viewSource, /getBusinessOverviewInventoryBacklog/)
})

test('积压卡片不再自带门槛兜底，档位完全由后端下发', () => {
  assert.doesNotMatch(viewSource, /INVENTORY_TIER_FALLBACK/)
  assert.doesNotMatch(viewSource, /threshold_days: 60/)
  assert.doesNotMatch(viewSource, /threshold_days: 120/)
})

test('积压接口调用不再传期间参数', () => {
  const callMatch = viewSource.match(
    /getBusinessOverviewInventoryBacklog\(\{([\s\S]*?)\}\)/
  )
  assert.equal(callMatch !== null, true)
  assert.doesNotMatch(callMatch[1], /granularity/)
  assert.doesNotMatch(callMatch[1], /date/)
  assert.doesNotMatch(callMatch[1], /days/)

  const apiMatch = apiSource.match(
    /async getBusinessOverviewInventoryBacklog\(params = \{\}\) \{([\s\S]*?)\n  \}/
  )
  assert.equal(apiMatch !== null, true)
  assert.doesNotMatch(apiMatch[1], /'days'/)
  assert.doesNotMatch(apiMatch[1], /'granularity'/)
  assert.doesNotMatch(apiMatch[1], /'date'/)
})

test('卡片显示数据截至时间', () => {
  assert.match(viewSource, /数据截至/)
  assert.match(viewSource, /inventoryDataAsOfText/)
})

test('积压明细表是 SKU 级：仓数替代仓库，上次进货时间列已移除', () => {
  assert.match(viewSource, /prop="warehouse_count"/)
  assert.match(viewSource, /label="仓数"/)
  assert.doesNotMatch(viewSource, /prop="warehouse_name"/)
  assert.doesNotMatch(viewSource, /prop="stock_added_at"/)
  assert.match(viewSource, /prop="product_sku"/)
})
