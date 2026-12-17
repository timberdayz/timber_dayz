import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const source = fs.readFileSync(
  path.resolve(__dirname, '../src/domains/business/views/hr/ShopAssignment.vue'),
  'utf8'
)

test('ShopAssignment page shows operating profit as the real money caliber', () => {
  assert.equal(source.includes('当月利润'), true)
  // 列标题是「店铺经营利润」：这一列是**实发口径**的经营利润，
  // 可分配利润与预计提成都按它算（与工资单同源）。
  assert.equal(source.includes('结算基数（参考）'), false)
  assert.equal(source.includes('提成计算基数'), false)
  assert.equal(source.includes('店铺经营利润'), true)
  assert.equal(source.includes('profit_basis_amount'), true)
  assert.equal(source.includes('PROFIT_BASIS_REFERENCE_HINT'), true)
  // 旧的三态 / 参考值 / 缺分摊告警必须全部退场：
  // 金额口径实时算，没有快照与锁定；人力成本不再进店。
  assert.equal(source.includes('describeProfitBasisState'), false)
  assert.equal(source.includes('hasProfitBasisSnapshot'), false)
  assert.equal(source.includes('profit_basis_reference_amount'), false)
  assert.equal(source.includes('缺少人力成本分摊'), false)
  // 「费用未录入」标记必须保留（提示补录，不是「提成为 0」的原因）
  assert.equal(source.includes('cost_recorded'), true)
  assert.equal(source.includes('费用未录入'), true)
})

test('ShopAssignment page never squeezes the employee name out of the person cell', () => {
  // 回归防护：姓名曾经被两个「不压缩」的标签挤成 0 宽，
  // 页面上看起来就是「人员这列没显示名字」，但数据其实是对的。
  assert.match(source, /\.person-cell-name\s*\{[^}]*min-width:\s*32px/)
  // 「共担目标」改为 tooltip 说明，不再单独占宽度。
  assert.equal(source.includes('class="person-cell-tag"'), false)
  assert.match(source, /personTooltipOf/)
})

test('ShopAssignment page uses net-profit wording for allocation and payout labels', () => {
  assert.equal(source.includes('可分配净利润率'), true)
  // 提成口径已归一：三列合并为一列「预计提成（实发口径）」，
  // 不再并列展示「主管/操作员提成（未含结算系数）」这种旧口径。
  assert.equal(source.includes('预计提成（实发口径）'), true)
  assert.equal(source.includes('未含结算系数'), false)
})

test('Employee salary page distinguishes draft previews from locked payrolls', () => {
  const salarySource = fs.readFileSync(
    path.resolve(__dirname, '../src/domains/business/views/hr/EmployeeSalary.vue'),
    'utf8'
  )

  assert.equal(salarySource.includes('提成预览，未锁定'), true)
  assert.equal(salarySource.includes('成本与提成已锁定'), true)
})
