import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const repoRoot = resolve(import.meta.dirname, '..')
const overviewPath = join(repoRoot, 'src/domains/business/views/BusinessOverview.vue')

/**
 * 业务概览环比口径守护（2026-12-06）。
 *
 * 背景：上月亏 1,618.63、本月赚 429.30 的店铺被显示成「下降 126.52%」。
 * 根因是「环比」从未被定义过，旧实现直接 `(本期 - 上期) / 上期`，
 * 上期为负时方向整体反转。
 *
 * 口径唯一真源：`backend/services/period_change_caliber.py`。
 * 前端只渲染后端下发的 `*_change_direction` / `*_change_state` /
 * `*_change_amount` / `*_change_rate_capped`，**不得**自己判定涨跌，
 * **不得**自己解释负基期。
 */

const source = readFileSync(overviewPath, 'utf8')
const codeOnly = source
  .split('\n')
  .map((line) => line.replace(/\/\/.*$/, ''))
  .join('\n')

test('前端不得复刻环比计算（不得出现本期减上期再除以上期的式子）', () => {
  const forbidden = [
    { label: '本期减上期除以上期', regex: /\(\s*\w+\s*-\s*\w+\s*\)\s*\*?\s*100(?:\.0)?\s*\/\s*\w+/ },
    { label: '除以上期', regex: /\/\s*(?:previous|prev|previous_value|previousValue)\b/ },
    { label: '除以上期（模板字段）', regex: /\/\s*\w+_previous\b/ }
  ]
  const violations = []
  const lines = codeOnly.split('\n')
  for (let index = 0; index < lines.length; index += 1) {
    for (const { label, regex } of forbidden) {
      if (regex.test(lines[index])) {
        violations.push(`BusinessOverview.vue:${index + 1} [${label}] ${lines[index].trim()}`)
      }
    }
  }
  assert.equal(
    violations.length,
    0,
    '前端复刻了环比计算（SSOT 违规）：\n' +
      violations.join('\n') +
      '\n\n环比口径的真源是 backend/services/period_change_caliber.py。'
  )
})

test('前端不得按数值符号判定涨跌方向', () => {
  // 这三个函数是「看数值正负决定箭头 / 红绿」的旧实现，负基期下方向是反的。
  for (const legacy of ['getDeltaClass', 'getChangeType', 'getChangeIcon']) {
    assert.equal(
      codeOnly.includes(`const ${legacy} =`),
      false,
      `BusinessOverview.vue 仍保留按符号判方向的 ${legacy} —— 方向必须读后端下发的 *_change_direction`
    )
  }
})

test('方向只读后端下发字段，唯一的符号判断只在旧缓存兜底里', () => {
  assert.match(codeOnly, /const resolveChangeDirection =/)
  assert.match(codeOnly, /_change_direction/)
  // 兜底分支必须只出现在 resolveChangeDirection 内部：全文件只允许一处按符号判方向。
  const signBranch = codeOnly.match(/resolveChangeDirection[\s\S]{0,600}?num > 0[\s\S]{0,200}?return 'up'/)
  assert.ok(signBranch, 'resolveChangeDirection 里应保留旧缓存兜底分支')
  const allUpReturns = codeOnly.match(/return 'up'/g) || []
  assert.equal(
    allUpReturns.length,
    1,
    `按符号返回 'up' 的分支只能有一处（旧缓存兜底），实际 ${allUpReturns.length} 处`
  )
})

test('负基期业务结论由后端状态决定，前端只做文案映射', () => {
  for (const label of ['扭亏为盈', '亏损扩大', '亏损收窄', '亏损持平']) {
    assert.ok(source.includes(label), `缺少负基期文案：${label}`)
  }
  assert.match(codeOnly, /_change_state/)
  // 不得在前端自行判定负基期
  assert.equal(
    /Number\(\s*\w+_previous\s*\)\s*<\s*0[\s\S]{0,80}?(?:turnaround|loss_expanded|loss_narrowed)/.test(codeOnly),
    false,
    '前端不得自行判定负基期状态'
  )
})

test('环比字段必须从后端响应里透传（流量排名没有展开兜底）', () => {
  // 流量排名的行归一化是逐字段列举的，漏一个字段页面就拿不到。
  for (const field of [
    'visitor_count_change_direction',
    'visitor_count_change_state',
    'visitor_count_change_amount',
    'visitor_count_change_rate_capped',
    'page_views_change_direction',
    'page_views_change_state',
    'page_views_change_amount',
    'page_views_change_rate_capped',
    'uv_conversion_rate_change_direction',
    'pv_conversion_rate_change_direction'
  ]) {
    assert.ok(
      codeOnly.includes(`${field}: row.${field}`),
      `流量排名归一化漏了 ${field} —— 后端下发的口径字段会被丢掉`
    )
  }
})

test('店铺赛马归一化同样显式透传口径字段', () => {
  for (const field of [
    'gmv_change_direction',
    'gmv_change_state',
    'gmv_change_amount',
    'gmv_change_rate_capped',
    'profit_change_direction',
    'profit_change_state',
    'profit_change_amount',
    'profit_change_rate_capped',
    'order_count_change_direction',
    'order_count_change_state',
    'order_count_change_amount',
    'order_count_change_rate_capped',
    'avg_order_value_change_direction',
    'avg_order_value_change_state',
    'avg_order_value_change_amount',
    'avg_order_value_change_rate_capped',
    'profit_margin_change_direction',
    'achievement_rate_change_direction'
  ]) {
    assert.match(
      codeOnly,
      new RegExp(`${field}:\\s*(?:toNullableNumber\\()?row\\.${field}`),
      `店铺赛马归一化漏了 ${field}`
    )
  }
})

test('百分比封顶由后端标记，前端不得自己比较阈值', () => {
  assert.match(codeOnly, /_change_rate_capped/)
  assert.equal(
    />\s*999\s*%?\s*&&|Math\.abs\([^)]*change[^)]*\)\s*>\s*\d+/.test(codeOnly),
    false,
    '前端不得自己判断「是否超过 999%」—— 阈值真源在后端口径模块'
  )
  assert.ok(source.includes('>999%'), '应保留 >999% 的展示文案')
})

test('对比模块的涨跌箭头读后端方向，不再依赖后端从未下发的 change_type', () => {
  assert.match(codeOnly, /const comparisonChangeType =/)
  assert.match(codeOnly, /_change_direction/)
})
