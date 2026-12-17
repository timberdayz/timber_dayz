<template>
  <div class="business-overview erp-page-container erp-page--dashboard">
    <PageHeader
      title="业务概览"
      subtitle="实时监控核心业务指标，洞察业务发展趋势。页面级刷新保留在页面本身，不走全局壳层刷新。"
      family="dashboard"
    >
      <template #actions>
        <el-button type="primary" @click="refreshData" :loading="loading">
          <el-icon><Refresh /></el-icon>
          刷新数据
        </el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="dashboardAssetNotice"
      :title="dashboardAssetNotice.title"
      :description="dashboardAssetNotice.description"
      :type="dashboardAssetNotice.type"
      show-icon
      :closable="false"
      class="dashboard-asset-alert"
    />

    <el-alert
      v-if="businessOverviewDegradedAlert"
      :title="businessOverviewDegradedAlert.title"
      :description="businessOverviewDegradedAlert.description"
      type="warning"
      show-icon
      :closable="false"
      class="dashboard-freshness-alert"
    />

    <el-alert
      v-if="businessOverviewFreshnessAlert"
      :title="businessOverviewFreshnessAlert.title"
      :description="businessOverviewFreshnessAlert.description"
      type="warning"
      show-icon
      :closable="false"
      class="dashboard-freshness-alert"
    />

    <el-alert
      v-if="businessOverviewSemanticReadinessAlert"
      :title="businessOverviewSemanticReadinessAlert.title"
      :description="businessOverviewSemanticReadinessAlert.description"
      type="warning"
      show-icon
      :closable="false"
      class="dashboard-freshness-alert"
    />

    <el-alert
      v-if="businessOverviewIdentityHealthAlert"
      :title="businessOverviewIdentityHealthAlert.title"
      :description="businessOverviewIdentityHealthAlert.description"
      type="warning"
      show-icon
      :closable="false"
      class="dashboard-freshness-alert"
    />

    <!-- 全局日期（页面级主控，各模块可跟随或手动覆盖） -->
    <div class="global-date-bar">
      <span class="global-date-label">全局日期</span>
      <el-radio-group v-model="globalGranularity" size="small" @change="onGlobalGranularityChange">
        <el-radio-button label="daily">日</el-radio-button>
        <el-radio-button label="weekly">周</el-radio-button>
        <el-radio-button label="monthly">月</el-radio-button>
      </el-radio-group>
      <el-date-picker
        v-model="globalDate"
        :type="globalDatePickerType"
        :format="globalDatePickerFormat"
        :value-format="globalDatePickerValueFormat"
        :placeholder="globalDatePickerPlaceholder"
        size="small"
        class="global-date-picker"
        @change="onGlobalDateChange"
      />
    </div>

    <!-- 核心KPI指标卡片 -->
    <div class="kpi-section">
      <!-- KPI 筛选器 -->
      <div class="kpi-filters">
        <span class="filter-label">核心KPI指标</span>
        <el-tooltip
          :content="
            useGlobalDate.kpi
              ? '已跟随全局日期'
              : '点击恢复跟随全局'
          "
        >
          <el-button
            :type="useGlobalDate.kpi ? 'primary' : 'default'"
            link
            size="small"
            @click="syncModuleToGlobal('kpi')"
          >
            <el-icon><Link /></el-icon>
            {{ useGlobalDate.kpi ? '跟随' : '恢复' }}
          </el-button>
        </el-tooltip>
        <el-radio-group
          v-model="kpiGranularity"
          size="small"
          @change="onKpiGranularityChange"
        >
          <el-radio-button label="daily">日</el-radio-button>
          <el-radio-button label="weekly">周</el-radio-button>
          <el-radio-button label="monthly">月</el-radio-button>
        </el-radio-group>
        <el-date-picker
          v-model="kpiMonth"
          :type="kpiDatePickerType"
          :format="kpiDatePickerFormat"
          :value-format="kpiDatePickerValueFormat"
          :placeholder="kpiDatePickerPlaceholder"
          size="small"
          class="control-w-140"
          @change="onKpiMonthChange"
        />
        <el-select
          v-model="kpiPlatform"
          placeholder="全部平台"
          clearable
          size="small"
          class="control-w-120"
          @change="onKpiFilterChange"
        >
          <el-option label="全部平台" value="" />
          <el-option label="Shopee" value="shopee" />
          <el-option label="TikTok" value="tiktok" />
          <el-option label="妙手" value="miaoshou" />
        </el-select>
        <el-button
          size="small"
          @click="onKpiFilterChange"
          :loading="loadingKPI"
        >
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
      </div>

      <!-- KPI 两行紧凑仪表盘 -->
      <div class="kpi-dashboard" v-loading="loadingKPI">
        <div class="kpi-compact-grid">
          <div
            v-for="kpi in coreKpiCards"
            :key="kpi.key"
            class="kpi-card kpi-strip-card"
            :class="{
              'is-primary': kpi.isPrimary,
              'is-funnel': kpi.isFunnel,
              'is-help-active': isKpiHelpVisible(kpi.key)
            }"
          >
            <div class="kpi-content">
              <div class="kpi-icon" :class="kpi.iconClass">
                <el-icon><component :is="kpi.icon" /></el-icon>
              </div>
              <div class="kpi-info">
                <div class="kpi-title-row">
                  <el-popover
                    v-model:visible="kpiHelpVisibility[kpi.key]"
                    trigger="hover"
                    placement="top"
                    :width="320"
                    popper-class="kpi-help-popover"
                  >
                    <template #reference>
                      <button
                        type="button"
                        class="kpi-help-trigger"
                        aria-label="查看指标说明"
                        @click.stop="toggleKpiHelp(kpi.key)"
                        @keydown.enter.prevent="openKpiHelp(kpi.key)"
                        @keydown.space.prevent="openKpiHelp(kpi.key)"
                      >
                        <span class="kpi-title">{{ kpi.title }}</span>
                        <el-icon class="kpi-help-icon"><QuestionFilled /></el-icon>
                      </button>
                    </template>
                    <div v-if="kpi.helpMeta" class="kpi-help-panel">
                      <div class="kpi-help-panel__header">
                        <span class="kpi-help-panel__title">{{ kpi.helpMeta.title }}</span>
                        <el-tag
                          size="small"
                          effect="plain"
                          class="kpi-help-status"
                          :type="getKpiHelpStatusTagType(kpi.helpMeta.status)"
                        >
                          {{ getKpiHelpStatusText(kpi.helpMeta.status) }}
                        </el-tag>
                      </div>
                      <div class="kpi-help-row">
                        <div class="kpi-help-label">指标含义</div>
                        <div class="kpi-help-text">{{ kpi.helpMeta.definition }}</div>
                      </div>
                      <div class="kpi-help-row">
                        <div class="kpi-help-label">计算口径</div>
                        <div class="kpi-help-text">{{ kpi.helpMeta.formulaText }}</div>
                      </div>
                      <div class="kpi-help-row">
                        <div class="kpi-help-label">业务作用</div>
                        <div class="kpi-help-text">{{ kpi.helpMeta.businessValue }}</div>
                      </div>
                      <div class="kpi-help-row">
                        <div class="kpi-help-label">口径状态</div>
                        <div class="kpi-help-text">{{ kpi.helpMeta.caution }}</div>
                      </div>
                    </div>
                  </el-popover>
                </div>
                <div class="kpi-value">{{ kpi.value }}</div>
                <div class="kpi-change" :class="kpi.changeType">
                  <el-icon><component :is="kpi.changeIcon" /></el-icon>
                  {{ kpi.change }}
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 经营指标 + 数据对比分析 -->
    <div class="overview-pair-section overview-top-section">
      <el-row :gutter="16" class="overview-pair-row">
        <el-col :xs="24" :lg="16">
          <el-card class="chart-card" shadow="hover">
            <template #header>
          <div class="card-header">
            <span>经营指标</span>
            <div class="header-controls">
              <el-tooltip :content="useGlobalDate.operational ? '已跟随全局日期' : '点击恢复跟随全局'">
                <el-button
                  :type="useGlobalDate.operational ? 'primary' : 'default'"
                  link
                  size="small"
                  @click="syncModuleToGlobal('operational')"
                >
                  <el-icon><Link /></el-icon>
                  {{ useGlobalDate.operational ? '跟随' : '恢复' }}
                </el-button>
              </el-tooltip>
              <el-date-picker
                v-model="operationalDate"
                type="month"
                format="YYYY-MM"
                value-format="YYYY-MM-01"
                placeholder="????"
                size="small"
                class="control-w-140"
                @change="onOperationalDateChange"
              />
              <el-button
                size="small"
                @click="loadOperationalMetrics"
                :loading="loadingOperational"
              >
                <el-icon><Refresh /></el-icon>
                刷新
              </el-button>
            </div>
          </div>
        </template>
        <div class="operational-metrics-grid" v-loading="loadingOperational">
          <!-- 第一行：月目标、当月总达成、今日销售额、月达成率 -->
          <div class="metrics-row">
            <div class="metric-item">
              <div class="metric-label">月目标</div>
              <div class="metric-value">
                {{ formatNumber(operationalMetrics.monthly_target) }}
              </div>
            </div>
            <div class="metric-item">
              <div class="metric-label">当月总达成</div>
              <div class="metric-value">
                {{ formatNumber(operationalMetrics.monthly_total_achieved) }}
              </div>
            </div>
            <div class="metric-item">
              <div class="metric-label">
                {{ operationalDateLabel }}销售额
              </div>
              <div class="metric-value">
                {{ formatNumber(operationalMetrics.today_sales) }}
              </div>
            </div>
            <div class="metric-item">
              <div class="metric-label">月达成率</div>
              <div class="metric-value">
                <el-tag
                  :type="
                    getAchievementRateTagType(
                      operationalMetrics.monthly_achievement_rate,
                    )
                  "
                  size="small"
                >
                  {{ formatNullablePercent(operationalMetrics.monthly_achievement_rate) }}
                </el-tag>
              </div>
            </div>
            <!-- 公司利润 = Σ店铺经营利润 − 底薪 − 提成 − 绩效工资 = 订单利润 − 当月总成本 -->
            <div class="metric-item metric-result-vertical">
              <div class="metric-label">
                <el-tooltip
                  content="公司利润 = Σ店铺经营利润 − 底薪 − 提成 − 绩效工资；等价于「订单利润 − 当月总成本」。"
                  placement="top"
                >
                  <span>公司利润</span>
                </el-tooltip>
              </div>
              <div class="metric-value">
                {{ formatNumber(operationalMetrics.operating_result) }}
              </div>
              <div>
                <el-tag :type="getOperatingResultTagType(operationalMetrics.operating_result)" size="small">
                  {{ operationalMetrics.operating_result_text }}
                </el-tag>
              </div>
            </div>
          </div>
          <!-- 第二行：时间GAP、预估毛利、预估费用、今日销售单数 -->
          <div class="metrics-row">
            <div class="metric-item">
              <div class="metric-label">时间GAP</div>
              <div class="metric-value">
                <el-tag
                  :type="getTimeGapTagType(operationalMetrics.time_gap)"
                  size="small"
                >
                  {{ operationalMetrics.time_gap != null && operationalMetrics.time_gap > 0 ? "+" : ""
                  }}{{ formatNullablePercent(operationalMetrics.time_gap) }}
                </el-tag>
              </div>
            </div>
            <div class="metric-item">
              <div class="metric-label">
                <el-tooltip
                  content="来源：orders 数据域利润（RMB）字段聚合，未扣除 A 类费用，因此不等同于经营利润。"
                  placement="top"
                >
                  <span>订单利润</span>
                </el-tooltip>
              </div>
              <div class="metric-value">
                {{ formatNumber(operationalMetrics.estimated_gross_profit) }}
              </div>
            </div>
            <div class="metric-item">
              <div class="metric-label">
                <el-tooltip
                  :content="operationalExpensesTooltip"
                  placement="top"
                >
                  <span>当月总成本</span>
                </el-tooltip>
              </div>
              <div class="metric-value">
                {{ operationalMetrics.estimated_expenses == null ? '--' : formatNumber(operationalMetrics.estimated_expenses) }}
              </div>
            </div>
            <div class="metric-item">
              <div class="metric-label">{{ operationalDateLabel }}销售单数</div>
              <div class="metric-value">
                {{ formatInteger(operationalMetrics.today_order_count) }}
              </div>
            </div>
          </div>
          <div class="operational-cost-breakdown" v-if="operationalMetrics.estimated_expenses != null">
            <span>店铺费用 {{ formatNumber(operationalMetrics.expense_amount) }}</span>
            <span>底薪 {{ formatNumber(operationalMetrics.base_salary_amount) }}</span>
            <span>提成 {{ formatNumber(operationalMetrics.commission_amount) }}</span>
            <span>绩效工资 {{ formatNumber(operationalMetrics.performance_salary_amount) }}</span>
            <el-tooltip
              v-if="(operationalMetrics.shops_missing_cost || []).length"
              :content="`以下店铺本月费用未录入（成本按 0 计算，经营利润偏高），请到费用管理补录：${(operationalMetrics.shops_missing_cost || []).join('、')}`"
              placement="top"
            >
              <el-tag size="small" type="warning">
                {{ operationalMetrics.shops_missing_cost.length }} 家店费用未录入
              </el-tag>
            </el-tooltip>
          </div>
        </div>
          </el-card>
        </el-col>

        <!-- 右侧：数据对比图表 -->
        <el-col :xs="24" :lg="8">
          <el-card class="chart-card" shadow="hover">
            <template #header>
                <div class="card-header">
                <span>数据对比分析</span>
                <div class="header-controls">
                  <el-tooltip :content="useGlobalDate.comparison ? '已跟随全局日期' : '点击恢复跟随全局'">
                    <el-button
                      :type="useGlobalDate.comparison ? 'primary' : 'default'"
                      link
                      size="small"
                      @click="syncModuleToGlobal('comparison')"
                    >
                      <el-icon><Link /></el-icon>
                      {{ useGlobalDate.comparison ? '跟随' : '恢复' }}
                    </el-button>
                  </el-tooltip>
                  <el-radio-group
                    v-model="comparisonGranularity"
                    size="small"
                    @change="onComparisonGranularityChange"
                  >
                    <el-radio-button label="daily">日</el-radio-button>
                    <el-radio-button label="weekly">周</el-radio-button>
                    <el-radio-button label="monthly">月</el-radio-button>
                  </el-radio-group>
                  <el-date-picker
                    v-model="comparisonDate"
                    :type="datePickerType"
                    :format="datePickerFormat"
                    :value-format="datePickerValueFormat"
                    :placeholder="datePickerPlaceholder"
                    size="small"
                    class="control-offset control-w-140"
                    @change="onComparisonDateChange"
                  />
                </div>
              </div>
            </template>
            <div class="chart-container">
              <!-- 目标达成率进度条 -->
              <div
                class="target-progress-section"
                v-loading="loadingComparison"
              >
                <div class="target-progress-item">
                  <div class="target-label">{{ targetProgressLabel }}</div>
                  <el-progress
                    :percentage="targetAchievementRate"
                    :color="getTargetProgressColor(targetAchievementRate ?? 0)"
                    :stroke-width="20"
                    :format="(percentage) => (percentage != null && !Number.isNaN(Number(percentage))) ? `${Number(percentage).toFixed(1)}%` : '0.0%'"
                  />
                  <div class="target-details">
                    <span
                      >目标: {{ formatNumber(targetValue)
                      }}{{ targetUnit }}</span
                    >
                    <span
                      >达成: {{ formatNumber(achievedValue)
                      }}{{ targetUnit }}</span
                    >
                  </div>
                </div>
              </div>

              <!-- 数据对比表格 -->
              <div class="comparison-table-container">
                <el-table
                  :data="comparisonTableData"
                  stripe
                  class="erp-w-full"
                  size="small"
                  border
                  :show-header="true"
                  empty-text="暂无数据"
                >
                  <el-table-column
                    prop="metric"
                    label="指标"
                    width="88"
                    align="left"
                    fixed="left"
                  />
                  <el-table-column
                    :label="currentPeriodLabel"
                    width="78"
                    align="right"
                  >
                    <template #default="{ row }">
                      <span :class="row.todayClass">{{ row.today }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column
                    :label="previousPeriodLabel"
                    width="78"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ row.yesterday }}
                    </template>
                  </el-table-column>
                  <el-table-column
                    :label="averageLabel"
                    width="78"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ row.average }}
                    </template>
                  </el-table-column>
                  <el-table-column label="环比" width="74" align="center">
                    <template #default="{ row }">
                      <el-tooltip
                        :content="row.changeTooltip || ''"
                        :disabled="!row.changeTooltip"
                        placement="top"
                      >
                        <div class="change-indicator">
                          <el-icon
                            v-if="row.changeType === 'increase'"
                            class="increase-icon"
                          >
                            <ArrowUp />
                          </el-icon>
                          <el-icon
                            v-else-if="row.changeType === 'decrease'"
                            class="decrease-icon"
                          >
                            <ArrowDown />
                          </el-icon>
                          <el-icon v-else class="neutral-icon">
                            <Minus />
                          </el-icon>
                          <span :class="row.changeClass">{{ row.change }}</span>
                        </div>
                      </el-tooltip>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </div>
          </el-card>
        </el-col>
      </el-row>
    </div>

    <!-- 店铺赛马 + 流量排名 -->
    <div class="overview-pair-section overview-rank-section">
      <el-row :gutter="16" class="overview-half-table-row">
        <el-col :xs="24" :lg="12">
          <el-card class="chart-card ranking-card" shadow="hover">
            <template #header>
              <div class="card-header">
                <span>店铺赛马</span>
                <div class="header-controls">
                  <el-tooltip :content="useGlobalDate.shopRacing ? '已跟随全局日期' : '点击恢复跟随全局'">
                    <el-button
                      :type="useGlobalDate.shopRacing ? 'primary' : 'default'"
                      link
                      size="small"
                      @click="syncModuleToGlobal('shopRacing')"
                    >
                      <el-icon><Link /></el-icon>
                      {{ useGlobalDate.shopRacing ? '跟随' : '恢复' }}
                    </el-button>
                  </el-tooltip>
                  <el-radio-group
                    v-model="shopRacingGranularity"
                    size="small"
                    @change="onShopRacingGranularityChange"
                  >
                    <el-radio-button label="daily">日</el-radio-button>
                    <el-radio-button label="weekly">周</el-radio-button>
                    <el-radio-button label="monthly">月</el-radio-button>
                  </el-radio-group>
                <el-radio-group
                  v-model="racingGroupBy"
                  size="small"
                  class="control-offset"
                  @change="loadShopRacingData"
                >
                    <el-radio-button label="shop">店铺</el-radio-button>
                    <el-radio-button label="account">账号</el-radio-button>
                  </el-radio-group>
                  <el-select
                    v-model="shopRacingSortBy"
                    size="small"
                    class="control-offset control-w-120"
                    placeholder="排序"
                  >
                    <el-option label="销售额" value="sales" />
                    <el-option label="利润" value="profit" />
                    <el-option label="订单数" value="orders" />
                    <el-option label="完成率" value="achievement" />
                  </el-select>
                  <el-date-picker
                    v-model="shopRacingDate"
                    :type="shopRacingDatePickerType"
                    :format="shopRacingDatePickerFormat"
                    :value-format="shopRacingDatePickerValueFormat"
                    :placeholder="shopRacingDatePickerPlaceholder"
                    size="small"
                    class="control-offset control-w-140"
                    @change="onShopRacingDateChange"
                  />
                  <el-button
                    size="small"
                    @click="loadShopRacingData"
                    :loading="loadingShopRacing"
                    class="control-offset"
                  >
                    <el-icon><Refresh /></el-icon>
                    刷新
                  </el-button>
                </div>
              </div>
            </template>
            <div class="racing-container" v-loading="loadingShopRacing">
              <el-table
                :data="sortedShopRacingData"
                stripe
                class="erp-w-full racing-table"
                size="small"
              >
                <el-table-column
                  prop="rank"
                  label="排名"
                  width="48"
                  align="center"
                  fixed="left"
                >
                  <template #default="{ row }">
                    <el-tag
                      :type="row.rank <= 3 ? 'success' : 'info'"
                      size="small"
                    >
                      {{ row.rank }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column prop="name" label="名称" min-width="118" fixed="left" show-overflow-tooltip>
                  <template #default="{ row }">
                    <div class="shop-display-cell" :class="{ 'shop-display-cell--unmatched': isUnmatchedShopRow(row) }">
                      <div>{{ row.name }}</div>
                      <div v-if="row.secondary_name" class="shop-display-secondary">{{ row.secondary_name }}</div>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="platform_code" label="平台" min-width="54" />
                <el-table-column prop="gmv" label="销售额" min-width="86" align="right">
                  <template #default="{ row }">
                    <div class="metric-stack">
                      <span>{{ row.gmv == null ? '--' : formatCurrency(row.gmv) }}</span>
                      <span class="metric-previous-line">
                        <span class="metric-previous">{{ row.gmv_previous == null ? '--' : formatCurrency(row.gmv_previous) }}</span>
                        <el-tooltip :content="getPeriodChangeTooltip(row, 'gmv', 'money')" placement="top">
                          <span class="metric-delta" :class="getPeriodChangeClass(row, 'gmv')">
                            {{ formatPeriodChange(row, 'gmv') }}
                          </span>
                        </el-tooltip>
                      </span>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="profit" label="利润" min-width="86" align="right">
                  <template #default="{ row }">
                    <div class="metric-stack">
                      <span :class="{ 'metric-negative': Number(row.profit) < 0 }">
                        {{ row.profit == null ? '--' : formatCurrency(row.profit) }}
                      </span>
                      <span class="metric-previous-line">
                        <span
                          class="metric-previous"
                          :class="{ 'metric-previous--negative': Number(row.profit_previous) < 0 }"
                        >{{ row.profit_previous == null ? '--' : formatCurrency(row.profit_previous) }}</span>
                        <el-tooltip :content="getPeriodChangeTooltip(row, 'profit', 'money')" placement="top">
                          <span class="metric-delta" :class="getPeriodChangeClass(row, 'profit')">
                            {{ formatPeriodChange(row, 'profit') }}
                          </span>
                        </el-tooltip>
                      </span>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="profit_margin" min-width="60" align="right">
                  <template #header>
                    <div class="metric-header-with-tip">
                      <span>利润率</span>
                      <el-tooltip content="主值为本期，次行为上期与环比">
                        <el-icon class="metric-header-tip"><QuestionFilled /></el-icon>
                      </el-tooltip>
                    </div>
                  </template>
                  <template #default="{ row }">
                    <div class="metric-stack">
                      <span>{{ row.profit_margin == null ? '--' : formatPercent(row.profit_margin) }}</span>
                      <span class="metric-previous-line">
                        <span
                          class="metric-previous"
                          :class="{ 'metric-previous--negative': Number(calculateProfitMargin(row.profit_previous, row.gmv_previous)) < 0 }"
                        >
                          {{
                            calculateProfitMargin(row.profit_previous, row.gmv_previous) == null
                              ? '--'
                              : formatPercent(calculateProfitMargin(row.profit_previous, row.gmv_previous))
                          }}
                        </span>
                        <span class="metric-delta" :class="getPointChangeClass(row, 'profit_margin')">
                          {{ formatPointChange(row.profit_margin_change_value) }}
                        </span>
                      </span>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="order_count" label="订单数" min-width="72" align="right">
                  <template #default="{ row }">
                    <div class="metric-stack">
                      <span>{{ row.order_count == null ? '--' : formatInteger(row.order_count) }}</span>
                      <span class="metric-previous-line">
                        <span class="metric-previous">{{ row.order_count_previous == null ? '--' : formatInteger(row.order_count_previous) }}</span>
                        <el-tooltip :content="getPeriodChangeTooltip(row, 'order_count', 'integer')" placement="top">
                          <span class="metric-delta" :class="getPeriodChangeClass(row, 'order_count')">
                            {{ formatPeriodChange(row, 'order_count') }}
                          </span>
                        </el-tooltip>
                      </span>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="avg_order_value" min-width="68" align="right">
                  <template #header>
                    <div class="metric-header-with-tip">
                      <span>客单价</span>
                      <el-tooltip content="主值为本期，次行为上期与环比">
                        <el-icon class="metric-header-tip"><QuestionFilled /></el-icon>
                      </el-tooltip>
                    </div>
                  </template>
                  <template #default="{ row }">
                    <div class="metric-stack">
                      <span>{{ row.avg_order_value == null ? '--' : formatCurrency(row.avg_order_value) }}</span>
                      <span class="metric-previous-line">
                        <span class="metric-previous">
                          {{ row.avg_order_value_previous == null ? '--' : formatCurrency(row.avg_order_value_previous) }}
                        </span>
                        <el-tooltip :content="getPeriodChangeTooltip(row, 'avg_order_value', 'money')" placement="top">
                          <span class="metric-delta" :class="getPeriodChangeClass(row, 'avg_order_value')">
                            {{ formatPeriodChange(row, 'avg_order_value') }}
                          </span>
                        </el-tooltip>
                      </span>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="target_amount" label="目标" min-width="74" align="right">
                  <template #default="{ row }">
                    <el-tag v-if="!hasShopRacingTarget(row)" type="info" size="small">未设目标</el-tag>
                    <span v-else>{{ formatCurrency(row.target_amount) }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="achievement_rate" label="完成率" min-width="96">
                  <template #default="{ row }">
                    <el-tag v-if="!hasShopRacingTarget(row)" type="info" size="small">未设目标</el-tag>
                    <div v-else class="racing-achievement-cell">
                      <el-progress
                        :percentage="getShopRacingProgressPercentage(row)"
                        :color="getAchievementColor(row.achievement_rate)"
                        :stroke-width="8"
                        :show-text="false"
                      />
                      <div class="metric-stack metric-stack--achievement">
                        <span>{{ getShopRacingAchievementText(row) }}</span>
                        <span class="metric-previous-line">
                          <span class="metric-previous">
                            {{ row.achievement_rate_previous == null ? '--' : `${Math.round(row.achievement_rate_previous)}%` }}
                          </span>
                          <span class="metric-delta" :class="getPointChangeClass(row, 'achievement_rate')">
                            {{ formatPointChange(row.achievement_rate_change_value) }}
                          </span>
                        </span>
                      </div>
                    </div>
                  </template>
                </el-table-column>
              </el-table>
            </div>
          </el-card>
        </el-col>

        <el-col :xs="24" :lg="12">
          <el-card class="chart-card ranking-card" shadow="hover">
            <template #header>
          <div class="card-header">
            <span>流量排名</span>
            <div class="header-controls">
              <el-tooltip :content="useGlobalDate.trafficRanking ? '已跟随全局日期' : '点击恢复跟随全局'">
                <el-button
                  :type="useGlobalDate.trafficRanking ? 'primary' : 'default'"
                  link
                  size="small"
                  @click="syncModuleToGlobal('trafficRanking')"
                >
                  <el-icon><Link /></el-icon>
                  {{ useGlobalDate.trafficRanking ? '跟随' : '恢复' }}
                </el-button>
              </el-tooltip>
              <el-radio-group
                v-model="trafficRankingGranularity"
                size="small"
                @change="onTrafficRankingGranularityChange"
              >
                <el-radio-button label="daily">日</el-radio-button>
                <el-radio-button label="weekly">周</el-radio-button>
                <el-radio-button label="monthly">月</el-radio-button>
              </el-radio-group>
              <el-radio-group
                v-model="trafficRankingDimension"
                size="small"
                class="control-offset"
                @change="loadTrafficRanking"
              >
                <el-radio-button label="shop">店铺</el-radio-button>
                <el-radio-button label="account">账号</el-radio-button>
              </el-radio-group>
              <el-date-picker
                v-model="trafficRankingDate"
                :type="trafficRankingDatePickerType"
                :format="trafficRankingDatePickerFormat"
                :value-format="trafficRankingDatePickerValueFormat"
                :placeholder="trafficRankingDatePickerPlaceholder"
                size="small"
                class="control-offset control-w-140"
                @change="onTrafficRankingDateChange"
              />
              <el-button
                size="small"
                @click="loadTrafficRanking"
                class="control-offset"
              >
                <el-icon><Refresh /></el-icon>
                刷新
              </el-button>
            </div>
          </div>
        </template>
        <div class="traffic-ranking-container" v-loading="loadingTrafficRanking">
          <div
            v-if="trafficRankingData.length && trafficRankingData.every((r) => (r.name === r.platform_code) || r.name === '平台汇总')"
            class="traffic-ranking-hint"
          >
            当前数据未关联店铺，显示为平台汇总；关联店铺后可按店铺查看排名。
          </div>
          <el-table
            :data="trafficRankingData"
            stripe
            class="erp-w-full erp-table"
            size="small"
          >
          <el-table-column
            prop="rank"
            label="排名"
            width="48"
            fixed="left"
            align="center"
          >
            <template #default="{ row }">
              <el-tag
                :type="
                  row.rank === 1
                    ? 'success'
                    : row.rank === 2
                      ? 'warning'
                      : row.rank === 3
                        ? 'info'
                        : 'primary'
                "
                size="small"
              >
                {{ row.rank }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column
            prop="name"
            label="名称"
            min-width="124"
            fixed="left"
            show-overflow-tooltip
          >
            <template #default="{ row }">
              <div class="shop-display-cell" :class="{ 'shop-display-cell--unmatched': isUnmatchedShopRow(row) }">
                <div>{{ row.name }}</div>
                <div v-if="row.secondary_name" class="shop-display-secondary">{{ row.secondary_name }}</div>
              </div>
            </template>
          </el-table-column>
          <el-table-column
            prop="platform_code"
            label="平台"
            min-width="54"
            v-if="trafficRankingDimension === 'shop'"
          />
          <el-table-column
            prop="visitor_count"
            label="访客数(UV)"
            min-width="92"
            align="right"
            sortable
          >
            <template #header>
              <div class="metric-header-with-tip">
                <span>访客数(UV)</span>
                <el-tooltip
                  content="两平台都是「店铺当天的访客数」，口径基本一致、可横向比较；TikTok 那一列的定义是「当天访问过商品的访客」，是否覆盖店铺全部访客待确认"
                  placement="top"
                >
                  <el-icon class="metric-header-tip"><QuestionFilled /></el-icon>
                </el-tooltip>
              </div>
            </template>
            <template #default="{ row }">
              <div class="metric-stack">
                <span>{{ formatNumber(row.visitor_count) }}</span>
                <span class="metric-previous-line">
                  <span class="metric-previous">{{ row.visitor_count_previous == null ? '--' : formatNumber(row.visitor_count_previous) }}</span>
                  <el-tooltip :content="getPeriodChangeTooltip(row, 'visitor_count', 'integer')" placement="top">
                    <span class="metric-delta" :class="getPeriodChangeClass(row, 'visitor_count')">
                      {{ formatPeriodChange(row, 'visitor_count') }}
                    </span>
                  </el-tooltip>
                </span>
              </div>
            </template>
          </el-table-column>
          <el-table-column
            prop="page_views"
            label="浏览量(PV)"
            min-width="92"
            align="right"
            sortable
          >
            <template #default="{ row }">
              <div class="metric-stack">
                <span>{{ formatNumber(row.page_views) }}</span>
                <span class="metric-previous-line">
                  <span class="metric-previous">{{ row.page_views_previous == null ? '--' : formatNumber(row.page_views_previous) }}</span>
                  <el-tooltip :content="getPeriodChangeTooltip(row, 'page_views', 'integer')" placement="top">
                    <span class="metric-delta" :class="getPeriodChangeClass(row, 'page_views')">
                      {{ formatPeriodChange(row, 'page_views') }}
                    </span>
                  </el-tooltip>
                </span>
              </div>
            </template>
          </el-table-column>
          <el-table-column
            prop="uv_conversion_rate"
            label="UV转化率"
            min-width="86"
            align="right"
            sortable
          >
            <template #default="{ row }">
              <div class="metric-stack">
                <span>
                  <template v-if="row.uv_conversion_rate != null && !Number.isNaN(Number(row.uv_conversion_rate))">
                    {{ Number(row.uv_conversion_rate).toFixed(2) + '%' }}
                  </template>
                  <el-tooltip v-else-if="getTrafficConversionMissingReason(row)" :content="getTrafficConversionMissingReason(row)">
                    <span class="metric-missing">--</span>
                  </el-tooltip>
                  <template v-else>--</template>
                </span>
                <span class="metric-previous-line">
                  <span class="metric-previous">
                    {{
                      row.uv_conversion_rate_previous != null && !Number.isNaN(Number(row.uv_conversion_rate_previous))
                        ? Number(row.uv_conversion_rate_previous).toFixed(2) + '%'
                        : '--'
                    }}
                  </span>
                  <span class="metric-delta" :class="getPointChangeClass(row, 'uv_conversion_rate')">
                    {{ formatPointChange(row.uv_conversion_rate_change_value) }}
                  </span>
                </span>
              </div>
            </template>
          </el-table-column>
          <el-table-column
            prop="pv_conversion_rate"
            label="PV转化率"
            min-width="86"
            align="right"
            sortable
          >
            <template #default="{ row }">
              <div class="metric-stack">
                <span>
                  <template v-if="row.pv_conversion_rate != null && !Number.isNaN(Number(row.pv_conversion_rate))">
                    {{ Number(row.pv_conversion_rate).toFixed(2) + '%' }}
                  </template>
                  <el-tooltip v-else-if="getTrafficConversionMissingReason(row)" :content="getTrafficConversionMissingReason(row)">
                    <span class="metric-missing">--</span>
                  </el-tooltip>
                  <template v-else>--</template>
                </span>
                <span class="metric-previous-line">
                  <span class="metric-previous">
                    {{
                      row.pv_conversion_rate_previous != null && !Number.isNaN(Number(row.pv_conversion_rate_previous))
                        ? Number(row.pv_conversion_rate_previous).toFixed(2) + '%'
                        : '--'
                    }}
                  </span>
                  <span class="metric-delta" :class="getPointChangeClass(row, 'pv_conversion_rate')">
                    {{ formatPointChange(row.pv_conversion_rate_change_value) }}
                  </span>
                </span>
              </div>
            </template>
          </el-table-column>
          </el-table>
        </div>
          </el-card>
        </el-col>
      </el-row>
    </div>

    <!-- 库存滞销情况 -->
    <div class="inventory-section">
      <el-card class="chart-card" shadow="hover">
        <template #header>
          <div class="card-header">
            <span>库存积压与滞销风险</span>
            <div class="header-controls">
              <el-button size="small" @click="loadInventoryBacklog">
                <el-icon><Refresh /></el-icon>
                刷新
              </el-button>
            </div>
          </div>
        </template>

        <!-- 库存汇总 -->
        <!-- 2026-11-29：分档改成**业务定价档位**（0/60/90/120），与商品中心定价档、
             行级滞销状态、库存概览页完全一致；旧的 30/90/180 自造分档不再展示
             （30~90 天整段无档 ⇒ 那段货值在卡上看不见）。 -->
        <div class="inventory-summary" v-loading="loadingInventory">
          <el-row :gutter="20">
            <el-col :span="6">
              <div class="summary-item">
                <div class="summary-label">总库存价值</div>
                <div class="summary-value">
                  {{ formatCurrency(inventorySummary.total_value) }}
                </div>
                <div class="summary-ratio">
                  活跃 {{ formatCurrency(inventoryTiers[0]?.value || 0) }}
                  （{{ inventoryTiers[0]?.ratio || 0 }}%）
                </div>
              </div>
            </el-col>
            <el-col :span="6" v-for="tier in inventoryRiskTiers" :key="tier.tier">
              <div class="summary-item">
                <div class="summary-label">{{ tier.label }}</div>
                <div class="summary-value" :class="tier.valueClass">
                  {{ formatCurrency(tier.value) }}
                </div>
                <div class="summary-ratio">{{ tier.ratio }}%</div>
              </div>
            </el-col>
          </el-row>
          <div class="summary-footnote">
            共 {{ inventorySummary.total_row_count }} 行 ·
            {{ inventorySummary.total_sku_count }} 个 SKU
            <span v-if="inventorySummary.unknown_restock_row_count > 0">
              （其中 {{ inventorySummary.unknown_restock_row_count }} 行库龄不可算，未计入任何档位）
            </span>
          </div>
        </div>

        <!-- 高积压风险产品Top20 -->
        <div class="inventory-table">
          <el-table
            :data="inventoryBacklogProducts"
            stripe
            class="erp-w-full"
            size="small"
          >
            <el-table-column
              type="index"
              label="排名"
              width="60"
              align="center"
            />
            <el-table-column
              prop="product_name"
              label="产品名称"
              min-width="150"
              show-overflow-tooltip
            />
            <el-table-column prop="platform_sku" label="SKU" width="120" />
            <el-table-column
              prop="available_stock"
              label="可用库存"
              width="100"
              align="right"
            />
            <el-table-column
              prop="warehouse_name"
              label="仓库"
              width="130"
              show-overflow-tooltip
            />
            <el-table-column
              prop="days_since_restock"
              label="距上次进货天数"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                <el-tag :type="getRestockTagType(row.days_since_restock)" size="small">
                  {{ row.days_since_restock ?? "-" }}天
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              prop="stock_added_at"
              label="上次进货时间"
              width="160"
              align="center"
            >
              <template #default="{ row }">
                {{ formatDateTime(row.stock_added_at) }}
              </template>
            </el-table-column>
            <el-table-column
              prop="restock_tier"
              label="滞销状态"
              width="120"
              align="center"
            >
              <template #default="{ row }">
                <el-tag :type="getRestockTierTagType(row.restock_tier)" size="small">
                  {{ getRestockTierLabel(row.restock_tier) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column
              prop="sold_units_30d"
              label="近30天销量（库存采集）"
              width="150"
              align="right"
            >
              <template #default="{ row }">
                <el-tooltip
                  content="库存数据域（妙手仓库清单）里每个仓库×SKU 自带的近30天销量，与库存同一次采集；库存数据域增量更新时才刷新一次，不是实时动销速度，也不是订单口径"
                  placement="top"
                >
                  <span>{{ row.sold_units_30d ?? "-" }}</span>
                </el-tooltip>
              </template>
            </el-table-column>
            <el-table-column
              prop="checklist_dos_sales90"
              label="可售天数（参考）"
              width="130"
              align="right"
            >
              <template #default="{ row }">
                <el-tooltip
                  content="按最近一次采集到的近90天销量估算；分母只在那一行被写入时才刷新，不是实时动销速度，仅供参考"
                  placement="top"
                >
                  <span>{{ row.checklist_dos_sales90 ?? "-" }}</span>
                </el-tooltip>
              </template>
            </el-table-column>
            <el-table-column
              prop="inventory_value"
              label="积压价值"
              width="120"
              align="right"
            >
              <template #default="{ row }">
                {{ formatCurrency(row.inventory_value) }}
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-card>
    </div>

  </div>
</template>

<script setup>
import { reactive, ref, onMounted, nextTick, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts'
import api from '@/api'
import {
  formatCurrency,
  formatNumber as formatNumberUtil,
  formatPercent as formatPercentUtil,
  formatInteger as formatIntegerUtil
} from '@/utils/dataFormatter'
import {
  showError as showApiError,
  handleApiError,
  getDashboardAssetUnavailableInfo
} from '@/utils/errorHandler'
import {
  KPI_HELP_STATUS,
  businessOverviewKpiMeta,
  getKpiHelpMeta
} from './businessOverviewKpiMeta.js'
import { buildShopAccountLookup, resolveShopDisplay } from '@/utils/shopDisplay'
import PageHeader from '@/components/common/PageHeader.vue'

// 响应式数据
const loading = ref(false)
const dashboardAssetNotice = ref(null)
const businessOverviewDataFreshness = ref(null)
// 后端「语义层就绪状态位」（meta.semantic_readiness）：fresh / updating / stale / unknown
const businessOverviewSemanticReadiness = ref(null)
// 后端「查询超时降级」标记（meta.data_status === 'degraded'）
const businessOverviewDegradedMeta = ref(null)
const trafficRankingIdentityHealth = ref(null)
const loadingKPI = ref(false)
const loadingComparison = ref(false)
const loadingInventory = ref(false)
let shopAccountLookup = new Map()

// 全局日期（页面级主控）
const globalGranularity = ref('monthly')
const globalDate = ref(
  (() => {
    const t = new Date()
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}`
  })()
)

function clearDashboardAssetNotice() {
  dashboardAssetNotice.value = null
}

function setDashboardAssetNotice({ moduleName = '', status = 'warning', message = '', hint = null }) {
  const labels = {
    business_overview: '业务概览',
    inventory_backlog: '库存积压'
  }
  dashboardAssetNotice.value = {
    title:
      status === 'refreshing'
        ? `${labels[moduleName] || 'Dashboard 模块'}数据刷新中`
        : `${labels[moduleName] || 'Dashboard 模块'}暂不可用`,
    description: [message, hint?.bootstrap_command ? `建议命令: ${hint.bootstrap_command}` : '']
      .filter(Boolean)
      .join(' '),
    type: status === 'refreshing' ? 'warning' : 'error'
  }
}

function consumeDashboardAssetError(error, fallbackModuleName = 'business_overview') {
  const info = getDashboardAssetUnavailableInfo(error)
  if (!info) return false
  setDashboardAssetNotice({
    moduleName: info.moduleName || fallbackModuleName,
    status: info.status,
    message: info.message,
    hint: info.hint
  })
  return true
}

const formatFreshnessDate = (value) => {
  if (!value) return '--'
  return String(value).slice(0, 10)
}

const formatFreshnessTime = (value) => {
  if (!value) return '--'
  return String(value).replace('T', ' ').slice(0, 19)
}

// 后端在「查询超时降级」时会在 meta 里写 data_status='degraded' 与
// data_as_of（那次成功结果的时间）。只认 degraded，其余一律当作正常。
const extractDegradedMeta = (meta) => {
  if (!meta || meta.data_status !== 'degraded') return null
  return {
    data_as_of: meta.data_as_of || null,
    degraded_reason: meta.degraded_reason || 'query_timeout'
  }
}

const businessOverviewFreshnessAlert = computed(() => {
  const freshness = businessOverviewDataFreshness.value
  if (!freshness || !freshness.is_stale) return null
  const orders = freshness.orders || {}
  const traffic = freshness.traffic || {}
  return {
    title: '订单/流量数据新鲜度不一致',
    description:
      `订单数据覆盖到 ${formatFreshnessDate(orders.period_end_date)}，` +
      `流量数据覆盖到 ${formatFreshnessDate(traffic.period_end_date)}。` +
      `订单最新入库 ${formatFreshnessTime(orders.latest_ingest_timestamp)}，` +
      `流量最新入库 ${formatFreshnessTime(traffic.latest_ingest_timestamp)}。` +
      '请检查是否存在模板变更阻断或待确认文件。'
  }
})

// 「语义层未就绪」提示：采集已经完成，但语义层（物化视图）还没追上，
// 这段时间页面上的数字是**上一次**的结果 —— 必须说清楚，不能让人对着
// 一个看起来正常的数字猜（2026-11-08 实测这个窗口约 70 秒）。
const businessOverviewSemanticReadinessAlert = computed(() => {
  const readiness = businessOverviewSemanticReadiness.value
  if (!readiness) return null
  const status = String(readiness.status || '')
  if (status !== 'updating' && status !== 'stale') return null
  const ingestAt = formatFreshnessTime(readiness.last_ingest_at)
  const readyAt = formatFreshnessTime(readiness.last_semantic_ready_at)
  if (status === 'updating') {
    return {
      title: '数据更新中（语义层尚未就绪）',
      description:
        `最新采集已于 ${ingestAt} 落库，语义层仍在刷新（上次就绪 ${readyAt}）。` +
        '此刻页面上的数字是上一次的结果，请稍后刷新。'
    }
  }
  return {
    title: '数据已过期（语义层长时间未就绪）',
    description:
      `最新采集于 ${ingestAt} 落库，但语义层一直没有就绪（上次就绪 ${readyAt}）。` +
      '请检查语义层刷新链路（semantic.fact_orders_* 物化视图）。'
  }
})

// 「查询超时降级」提示：后端在语句超时时返回上一次成功的结果，
// 并在 meta 里标明数据截至什么时候 —— 这儿要把它说清楚，不能让用户
// 以为看到的是最新数据。
const businessOverviewDegradedAlert = computed(() => {
  const degraded = businessOverviewDegradedMeta.value
  if (!degraded) return null
  const asOf = degraded.data_as_of ? formatFreshnessTime(degraded.data_as_of) : '--'
  return {
    title: '数据查询超时，当前展示的是上一次成功的结果',
    description:
      `本次查询超过数据库语句超时上限，页面展示的是 ${asOf} 那次成功计算的结果，` +
      '不是最新数据。稍后刷新即可拿到最新结果。'
  }
})

const businessOverviewIdentityHealthAlert = computed(() => {
  const health = trafficRankingIdentityHealth.value
  if (!health) return null
  // 两层信号:
  //   warning_count    —— 语义层(事后): 数据已经落错、进了看板
  //   discovery_issues —— 采集期(事前): 采集时读到的平台店铺编号就对不上账号
  const semanticCount = Number(health.warning_count || 0)
  const discoveryCount = Number(health.discovery_issues?.issue_count || 0)
  if (!semanticCount && !discoveryCount) return null
  const parts = []
  if (semanticCount) parts.push(`发现 ${semanticCount} 个订单/流量店铺身份异常`)
  if (discoveryCount) parts.push(`采集期探测到 ${discoveryCount} 次店铺身份异常`)
  return {
    title: '店铺身份未对齐',
    description:
      `${parts.join('；')}。` +
      '账号管理是权威来源，请检查店铺别名、平台店铺ID，并重新触发身份重算。'
  }
})

const getTrafficConversionMissingReason = (row) => {
  if (!row) return ''
  const hasConversion =
    row.uv_conversion_rate != null ||
    row.pv_conversion_rate != null ||
    row.conversion_rate != null
  if (hasConversion) return ''
  const warnings = trafficRankingIdentityHealth.value?.warnings || []
  const matched = warnings.find((item) => {
    if (!item) return false
    const samePlatform = String(item.platform_code || '') === String(row.platform_code || '')
    const sameShop = String(item.shop_id || '') === String(row.shop_id || '')
    const sameAccount =
      item.shop_account_id &&
      row.shop_account_id &&
      String(item.shop_account_id) === String(row.shop_account_id)
    return samePlatform && (sameShop || sameAccount)
  })
  if (!matched) return ''
  if (matched.warning_code === 'traffic_without_order_match_due_to_identity') {
    return '店铺身份未对齐：流量已入库，但订单落在同一账号的其他 shop_id，暂无法计算转化率。'
  }
  if (matched.warning_code === 'identity_conflict' || matched.warning_code === 'canonical_shop_id_conflict') {
    return '店铺身份未对齐：同一店铺账号出现多个 shop_id，请检查账号管理中的平台店铺ID。'
  }
  return '店铺身份未对齐：请检查账号管理中的店铺别名和平台店铺ID。'
}

async function refreshDashboardAssetNotice() {
  try {
    const payload = await api.getDashboardAssetsStatus()
    const modules = payload?.report?.modules || {}
    // 用后端给的 `ready` 判定「不可用」，而不是硬编码状态名 ——
    // 新增状态时不会出现「后端说可用、前端却弹告警」的错位。
    // `refreshing` 单独列出：它是**可用**状态，但值得提示一句
    //（真有一趟刷新在跑，页面可能暂时是旧数据）。
    const blocked = [modules.business_overview, modules.inventory_backlog].filter(
      (moduleReport) =>
        moduleReport &&
        (moduleReport.ready === false ||
          moduleReport.status === 'refreshing' ||
          // 兼容没有 `ready` 字段的旧后端：按状态名兜底
          (moduleReport.ready === undefined && moduleReport.status !== 'ready'))
    )
    if (!blocked.length) {
      clearDashboardAssetNotice()
      return
    }
    const primary = blocked[0]
    setDashboardAssetNotice({
      moduleName: primary.module_name,
      status: primary.status,
      message:
        primary.status === 'refreshing'
          ? 'Dashboard SQL 资产正在刷新，页面可能展示旧数据或局部空态。'
          : 'Dashboard SQL 资产未就绪，当前页面会降级展示。'
    })
  } catch (_error) {
    // Best-effort only; page can still rely on API-level error fallback.
  }
}
const useGlobalDate = ref({
  comparison: true,
  shopRacing: true,
  trafficRanking: true,
  inventory: true,
  operational: true,
  kpi: true // 仅当全局为月时同步
})
const _syncingFromGlobal = ref(false)
const _globalAutoRefreshReady = ref(false)

// 全局日期选择器类型与格式
const globalDatePickerType = computed(() => {
  if (globalGranularity.value === 'monthly') return 'month'
  if (globalGranularity.value === 'weekly') return 'week'
  return 'date'
})
const globalDatePickerFormat = computed(() => {
  if (globalGranularity.value === 'monthly') return 'YYYY-MM'
  if (globalGranularity.value === 'weekly') return 'YYYY 第 ww 周'
  return 'YYYY-MM-DD'
})
const globalDatePickerValueFormat = computed(() => {
  if (globalGranularity.value === 'monthly') return 'YYYY-MM'
  if (globalGranularity.value === 'weekly') return undefined
  return 'YYYY-MM-DD'
})
const globalDatePickerPlaceholder = computed(() => {
  if (globalGranularity.value === 'monthly') return '选择月份'
  if (globalGranularity.value === 'weekly') return '选择周'
  return '选择日期'
})

// 将全局日期转为 YYYY-MM-DD（用于数据对比、店铺赛马、流量排名）
function globalToDateStr() {
  const val = globalDate.value
  if (globalGranularity.value === 'monthly') {
    const s = typeof val === 'string' ? val : ''
    return s.length >= 7 ? `${s}-01` : ''
  }
  if (globalGranularity.value === 'weekly') {
    if (val instanceof Date && !Number.isNaN(val.getTime())) {
      const d = val
      const dayOfWeek = d.getDay()
      const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
      const mon = new Date(d)
      mon.setDate(d.getDate() + diff)
      const y = mon.getFullYear()
      const m = String(mon.getMonth() + 1).padStart(2, '0')
      const day = String(mon.getDate()).padStart(2, '0')
      return `${y}-${m}-${day}`
    }
    return ''
  }
  if (typeof val === 'string' && val.length >= 10) return val.substring(0, 10)
  if (val instanceof Date && !Number.isNaN(val.getTime())) {
    const y = val.getFullYear()
    const m = String(val.getMonth() + 1).padStart(2, '0')
    const d = String(val.getDate()).padStart(2, '0')
    return `${y}-${m}-${d}`
  }
  return ''
}

// 经营指标映射：日→所选日；周→周一；月→1日
function globalToOperationalDateStr() {
  const val = globalDate.value
  if (globalGranularity.value === 'monthly') {
    const s = typeof val === 'string' ? val : ''
    return s.length >= 7 ? `${s}-01` : ''
  }
  if (globalGranularity.value === 'weekly') {
    if (val instanceof Date && !Number.isNaN(val.getTime())) {
      const d = val
      const dayOfWeek = d.getDay()
      const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
      const mon = new Date(d)
      mon.setDate(d.getDate() + diff)
      const y = mon.getFullYear()
      const m = String(mon.getMonth() + 1).padStart(2, '0')
      const day = String(mon.getDate()).padStart(2, '0')
      return `${y}-${m}-${day}`
    }
    return ''
  }
  return globalToDateStr()
}

function normalizeAnchorDate(value, granularity) {
  const normalizedGranularity = String(granularity || '').trim().toLowerCase()
  if (typeof value === 'string') {
    if (normalizedGranularity === 'monthly') {
      return value.length >= 7 ? `${value.substring(0, 7)}-01` : ''
    }
    return value.length >= 10 ? value.substring(0, 10) : value
  }
  if (value instanceof Date && !Number.isNaN(value.getTime())) {
    const normalizedDate = new Date(value)
    if (normalizedGranularity === 'weekly') {
      const dayOfWeek = normalizedDate.getDay()
      const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
      normalizedDate.setDate(normalizedDate.getDate() + diff)
    } else if (normalizedGranularity === 'monthly') {
      normalizedDate.setDate(1)
    }
    const y = normalizedDate.getFullYear()
    const m = String(normalizedDate.getMonth() + 1).padStart(2, '0')
    const d = String(normalizedDate.getDate()).padStart(2, '0')
    return `${y}-${m}-${d}`
  }
  return ''
}

// 应用全局日期到各跟随模块
function applyGlobalToModules() {
  _syncingFromGlobal.value = true
  const dateStr = globalToDateStr()
  const opDateStr = globalToOperationalDateStr()
  const gr = globalGranularity.value

  if (useGlobalDate.value.comparison && dateStr) {
    comparisonGranularity.value = gr
    if (gr === 'monthly') {
      comparisonDate.value = globalDate.value
    } else if (gr === 'weekly') {
      const [y, m, d] = dateStr.split('-').map(Number)
      comparisonDate.value = new Date(y, m - 1, d)
    } else {
      comparisonDate.value = dateStr
    }
  }
  if (useGlobalDate.value.shopRacing && dateStr) {
    shopRacingGranularity.value = gr
    if (gr === 'monthly') {
      shopRacingDate.value = globalDate.value
    } else if (gr === 'weekly') {
      const [y, m, d] = dateStr.split('-').map(Number)
      shopRacingDate.value = new Date(y, m - 1, d)
    } else {
      shopRacingDate.value = dateStr
    }
  }
  if (useGlobalDate.value.trafficRanking && dateStr) {
    trafficRankingGranularity.value = gr
    if (gr === 'monthly') {
      trafficRankingDate.value = globalDate.value
    } else if (gr === 'weekly') {
      const [y, m, d] = dateStr.split('-').map(Number)
      trafficRankingDate.value = new Date(y, m - 1, d)
    } else {
      trafficRankingDate.value = dateStr
    }
  }
  if (useGlobalDate.value.operational && opDateStr) {
    operationalDate.value = opDateStr
  }
  if (useGlobalDate.value.kpi && dateStr) {
    kpiGranularity.value = gr
    if (gr === 'monthly') {
      const monthVal = globalDate.value
      if (typeof monthVal === 'string' && monthVal.length >= 7) {
        kpiMonth.value = `${monthVal}-01`
      }
    } else if (gr === 'weekly') {
      const [y, m, d] = dateStr.split('-').map(Number)
      kpiMonth.value = new Date(y, m - 1, d)
    } else {
      kpiMonth.value = dateStr
    }
  }

  nextTick(() => {
    _syncingFromGlobal.value = false
  })
}

// 加载跟随全局的模块数据（防抖后调用）
let _globalDebounceTimer = null
function loadModulesAfterGlobalChange() {
  if (_globalDebounceTimer) clearTimeout(_globalDebounceTimer)
  _globalDebounceTimer = setTimeout(() => {
    _globalDebounceTimer = null
    const tasks = []
    const criticalFollowed =
      useGlobalDate.value.kpi &&
      useGlobalDate.value.comparison &&
      useGlobalDate.value.operational

    if (criticalFollowed) {
      tasks.push(loadCriticalTierBootstrap())
    } else {
      if (useGlobalDate.value.kpi) tasks.push(loadKPIData())
      if (useGlobalDate.value.comparison) tasks.push(loadComparisonData())
      if (useGlobalDate.value.operational) tasks.push(loadOperationalMetrics())
    }
    if (useGlobalDate.value.shopRacing) tasks.push(loadShopRacingData())
    if (useGlobalDate.value.trafficRanking) tasks.push(loadTrafficRanking())
    if (useGlobalDate.value.inventory) tasks.push(loadInventoryBacklog())
    if (tasks.length) Promise.all(tasks).catch(() => {})
  }, 250)
}

async function refreshFollowedModules() {
  applyGlobalToModules()
  await nextTick()
  const tasks = []
  const criticalFollowed =
    useGlobalDate.value.kpi &&
    useGlobalDate.value.comparison &&
    useGlobalDate.value.operational

  if (criticalFollowed) {
    tasks.push(loadCriticalTierBootstrap())
  } else {
    if (useGlobalDate.value.kpi) tasks.push(loadKPIData())
    if (useGlobalDate.value.operational) tasks.push(loadOperationalMetrics())
    if (useGlobalDate.value.comparison) tasks.push(loadComparisonData())
  }
  if (useGlobalDate.value.shopRacing) tasks.push(loadShopRacingData())
  if (useGlobalDate.value.trafficRanking) tasks.push(loadTrafficRanking())
  if (useGlobalDate.value.inventory) tasks.push(loadInventoryBacklog())
  if (tasks.length) {
    await Promise.allSettled(tasks)
  }
}

async function onGlobalGranularityChange() {
  useGlobalDate.value = {
    comparison: true,
    shopRacing: true,
    trafficRanking: true,
    inventory: true,
    operational: true,
    kpi: true
  }
  const today = new Date()
  const y = today.getFullYear()
  const m = String(today.getMonth() + 1).padStart(2, '0')
  const d = String(today.getDate()).padStart(2, '0')
  if (globalGranularity.value === 'monthly') {
    globalDate.value = `${y}-${m}`
  } else if (globalGranularity.value === 'weekly') {
    const dayOfWeek = today.getDay()
    const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
    const mon = new Date(today)
    mon.setDate(today.getDate() + diff)
    mon.setHours(0, 0, 0, 0)
    globalDate.value = mon
  } else {
    globalDate.value = `${y}-${m}-${d}`
  }
  await refreshFollowedModules()
}

async function onGlobalDateChange() {
  useGlobalDate.value = {
    comparison: true,
    shopRacing: true,
    trafficRanking: true,
    inventory: true,
    operational: true,
    kpi: true
  }
  await refreshFollowedModules()
}

function syncModuleToGlobal(module) {
  useGlobalDate.value[module] = true
  applyGlobalToModules()
  if (module === 'comparison') loadComparisonData()
  else if (module === 'shopRacing') loadShopRacingData()
  else if (module === 'trafficRanking') loadTrafficRanking()
  else if (module === 'operational') loadOperationalMetrics()
  else if (module === 'kpi') loadKPIData()
}

// KPI 筛选参数（默认与全局一致：当前月 YYYY-MM-01）
const kpiMonth = ref(
  (() => {
    const t = new Date()
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-01`
  })()
)
const kpiGranularity = ref('monthly')

const kpiDatePickerType = computed(() => {
  if (kpiGranularity.value === 'monthly') return 'month'
  if (kpiGranularity.value === 'weekly') return 'week'
  return 'date'
})
const kpiDatePickerFormat = computed(() => {
  if (kpiGranularity.value === 'monthly') return 'YYYY-MM'
  if (kpiGranularity.value === 'weekly') return 'YYYY 第 ww 周'
  return 'YYYY-MM-DD'
})
const kpiDatePickerPlaceholder = computed(() => {
  if (kpiGranularity.value === 'monthly') return '选择月份'
  if (kpiGranularity.value === 'weekly') return '选择周'
  return '选择日期'
})
const kpiDatePickerValueFormat = computed(() => {
  if (kpiGranularity.value === 'monthly') return 'YYYY-MM-01'
  if (kpiGranularity.value === 'weekly') return undefined
  return 'YYYY-MM-DD'
})
const kpiPlatform = ref('') // 默认全部平台
const kpiHelpVisibility = reactive({})
const kpiHelpMetaEntries = businessOverviewKpiMeta

// KPI数据
const kpiData = ref([
  {
    key: 'gmv',
    title: 'GMV',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'Wallet',
    iconClass: 'kpi-gmv'
  },
  {
    key: 'order_count',
    title: '订单数',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'Document',
    iconClass: 'kpi-orders'
  },
  {
    key: 'impressions',
    title: '曝光量',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'View',
    iconClass: 'kpi-traffic'
  },
  {
    key: 'page_views',
    title: '浏览量(PV)',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'DataAnalysis',
    iconClass: 'kpi-traffic'
  },
  {
    key: 'visitor_count',
    title: '访客数(UV)',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'User',
    iconClass: 'kpi-traffic'
  },
  {
    key: 'visit_rate',
    title: '访问率',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'TrendCharts',
    iconClass: 'kpi-conversion'
  },
  {
    key: 'browse_depth',
    title: '浏览深度',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'DataLine',
    iconClass: 'kpi-traffic'
  },
  {
    key: 'uv_conversion_rate',
    title: 'UV转化率',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'DataBoard',
    iconClass: 'kpi-conversion'
  },
  {
    key: 'pv_conversion_rate',
    title: 'PV转化率',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'DataBoard',
    iconClass: 'kpi-conversion'
  },
  {
    key: 'exposure_order_rate',
    title: '曝光成交率',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'TrendCharts',
    iconClass: 'kpi-conversion'
  },
  {
    key: 'avg_order_value',
    title: '客单价',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'Money',
    iconClass: 'kpi-aov'
  },
  {
    key: 'attach_rate',
    title: '连带率',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'ShoppingCart',
    iconClass: 'kpi-attach'
  },
  {
    key: 'labor_efficiency',
    title: '人效(当前)',
    value: '--',
    change: '--',
    changeType: 'neutral',
    changeIcon: 'TrendCharts',
    icon: 'UserFilled',
    iconClass: 'kpi-labor'
  }
])

const findKpiCard = (key) => kpiData.value.find((item) => item.key === key)
const pickKpiCards = (keys) =>
  keys
    .map(findKpiCard)
    .filter(Boolean)
    .map((item) => ({
      ...item,
      helpMeta: getKpiHelpMeta(item.key)
    }))

const primaryKpiKeys = new Set(['gmv', 'order_count', 'uv_conversion_rate', 'avg_order_value'])
const funnelKpiKeys = new Set(['impressions', 'page_views', 'visitor_count'])

const coreKpiCards = computed(() =>
  pickKpiCards([
    'gmv',
    'order_count',
    'uv_conversion_rate',
    'avg_order_value',
    'impressions',
    'page_views',
    'visitor_count',
    'visit_rate',
    'browse_depth',
    'pv_conversion_rate',
    'exposure_order_rate',
    'attach_rate',
    'labor_efficiency'
  ]).map((item) => ({
    ...item,
    isPrimary: primaryKpiKeys.has(item.key),
    isFunnel: funnelKpiKeys.has(item.key)
  }))
)

const isKpiHelpVisible = (key) => Boolean(kpiHelpVisibility[key])

const closeAllKpiHelp = () => {
  for (const item of kpiHelpMetaEntries) {
    kpiHelpVisibility[item.key] = false
  }
}

const openKpiHelp = (key) => {
  closeAllKpiHelp()
  kpiHelpVisibility[key] = true
}

const toggleKpiHelp = (key) => {
  const nextVisible = !kpiHelpVisibility[key]
  closeAllKpiHelp()
  kpiHelpVisibility[key] = nextVisible
}

const getKpiHelpStatusText = (status) => {
  if (status === KPI_HELP_STATUS.observe) return '观察口径'
  if (status === KPI_HELP_STATUS.blocked) return '谨慎使用'
  return '稳定口径'
}

const getKpiHelpStatusTagType = (status) => {
  if (status === KPI_HELP_STATUS.observe) return 'warning'
  if (status === KPI_HELP_STATUS.blocked) return 'danger'
  return 'success'
}

// 数据对比（默认跟随全局：月）
const comparisonChart = ref(null)
const comparisonGranularity = ref('monthly')
const comparisonDate = ref(
  (() => {
    const d = new Date()
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
  })()
)
const comparisonData = ref({
  metrics: {},
  today: {},
  yesterday: {},
  average: {}
})

// 对比表格数据
const comparisonTableData = ref([])

// 目标达成率相关数据
const targetValue = ref(0)
const achievedValue = ref(0)
const targetAchievementRate = ref(0)
const targetUnit = ref("")

// 根据粒度计算列标题
const currentPeriodLabel = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return '本月'
  } else if (comparisonGranularity.value === 'weekly') {
    return '本周'
  } else {
    return '今日'
  }
})

const previousPeriodLabel = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return '上月'
  } else if (comparisonGranularity.value === 'weekly') {
    return '上周'
  } else {
    return '昨日'
  }
})

const averageLabel = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return '本月平均'
  } else if (comparisonGranularity.value === 'weekly') {
    return '本周平均'
  } else {
    return '本月平均'
  }
})

const targetProgressLabel = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return '月度目标达成率'
  } else if (comparisonGranularity.value === 'weekly') {
    return '周度目标达成率'
  } else {
    return '日度目标达成率'
  }
})

// 获取目标进度条颜色
const getTargetProgressColor = (percentage) => {
  if (percentage >= 100) return '#67C23A'
  if (percentage >= 80) return '#E6A23C'
  return '#F56C6C'
}

// 经营指标日期标签（动态显示）
const operationalDateLabel = computed(() => {
  if (!operationalDate.value) return '当月'
  const parts = operationalDate.value.split('-')
  if (parts.length >= 2) {
    const month = parseInt(parts[1], 10)
    return `${month}月`
  }
  return '当月'
})

// 根据粒度计算日期选择器类型和格式
const datePickerType = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return 'month' // 月份选择器
  } else if (comparisonGranularity.value === 'weekly') {
    return 'week' // 周选择器
  } else {
    return 'date' // 日期选择器
  }
})

const datePickerFormat = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return 'YYYY-MM'
  } else if (comparisonGranularity.value === 'weekly') {
    return 'YYYY 第 ww 周'
  } else {
    return 'YYYY-MM-DD'
  }
})

const datePickerPlaceholder = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return '选择月份'
  } else if (comparisonGranularity.value === 'weekly') {
    return '选择周'
  } else {
    return '选择日期'
  }
})

// 数据对比日期 value-format：避免 toISOString() 的 UTC 偏差，传参使用本地 YYYY-MM-DD
// 注意：Element Plus 周选择器 (type="week") 不支持 YYYY-MM-DD 格式，需要特殊处理
const datePickerValueFormat = computed(() => {
  if (comparisonGranularity.value === 'monthly') {
    return 'YYYY-MM'
  }
  // 周选择器：不设置 value-format，让它返回 Date 对象，在 loadComparisonData 中处理
  if (comparisonGranularity.value === 'weekly') {
    return undefined
  }
  return 'YYYY-MM-DD'
})

// 流量排名日期选择器类型和格式
const trafficRankingDatePickerType = computed(() => {
  if (trafficRankingGranularity.value === 'monthly') {
    return 'month'
  } else if (trafficRankingGranularity.value === 'weekly') {
    return 'week'
  } else {
    return 'date'
  }
})

const trafficRankingDatePickerFormat = computed(() => {
  if (trafficRankingGranularity.value === 'monthly') {
    return 'YYYY-MM'
  } else if (trafficRankingGranularity.value === 'weekly') {
    return 'YYYY-WW'
  } else {
    return 'YYYY-MM-DD'
  }
})

const trafficRankingDatePickerPlaceholder = computed(() => {
  if (trafficRankingGranularity.value === 'monthly') {
    return '选择月份'
  } else if (trafficRankingGranularity.value === 'weekly') {
    return '选择周'
  } else {
    return '选择日期'
  }
})
// 流量排名 value-format：避免 toISOString UTC 偏差
const trafficRankingDatePickerValueFormat = computed(() => {
  if (trafficRankingGranularity.value === 'monthly') return 'YYYY-MM'
  if (trafficRankingGranularity.value === 'weekly') return undefined
  return 'YYYY-MM-DD'
})

// 数据对比：粒度/日期变更（用户手动修改时取消跟随全局）
const onComparisonGranularityChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.comparison = false
  const today = new Date()
  const y = today.getFullYear()
  const m = String(today.getMonth() + 1).padStart(2, '0')
  const d = String(today.getDate()).padStart(2, '0')
  if (comparisonGranularity.value === 'monthly') {
    comparisonDate.value = `${y}-${m}`
  } else if (comparisonGranularity.value === 'weekly') {
    const dayOfWeek = today.getDay()
    const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
    const mon = new Date(today)
    mon.setDate(today.getDate() + diff)
    mon.setHours(0, 0, 0, 0)
    comparisonDate.value = mon
  } else {
    comparisonDate.value = `${y}-${m}-${d}`
  }
  loadComparisonData()
}
const onComparisonDateChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.comparison = false
  loadComparisonData()
}

const loadComparisonData = async () => {
  loadingComparison.value = true
  try {
    const dateStr = normalizeAnchorDate(comparisonDate.value, comparisonGranularity.value)
    if (!dateStr) {
      comparisonData.value = { metrics: {}, today: {}, yesterday: {}, average: {} }
      comparisonTableData.value = []
      targetValue.value = 0
      achievedValue.value = 0
      targetAchievementRate.value = 0
      targetUnit.value = ''
      return
    }

    const response = await api.getBusinessOverviewComparison({
      granularity: comparisonGranularity.value,
      period_key: dateStr,
      platform_code: kpiPlatform.value || undefined
    })

    const normalizedResponse = response || { metrics: {}, target: {} }
    comparisonData.value = normalizedResponse
    targetValue.value = Number(normalizedResponse.target?.sales_amount ?? 0)
    achievedValue.value = Number(normalizedResponse.metrics?.sales_amount?.today ?? 0)
    targetAchievementRate.value = Number(normalizedResponse.target?.achievement_rate ?? 0)
    targetUnit.value = ''
    updateComparisonTable()
  } catch (error) {
    console.error('加载数据对比失败:', error)
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
    comparisonData.value = { metrics: {}, today: {}, yesterday: {}, average: {} }
    comparisonTableData.value = []
    targetValue.value = 0
    achievedValue.value = 0
    targetAchievementRate.value = 0
    targetUnit.value = ''
  } finally {
    loadingComparison.value = false
  }
}

// 店铺赛马（独立日/周/月 + 日期，与数据对比约定一致）
const shopRacingGranularity = ref('monthly')
const shopRacingDate = ref(
  (() => {
    const t = new Date()
    const y = t.getFullYear()
    const m = String(t.getMonth() + 1).padStart(2, '0')
    return `${y}-${m}`
  })()
)
const shopRacingDatePickerType = computed(() => {
  if (shopRacingGranularity.value === 'monthly') return 'month'
  if (shopRacingGranularity.value === 'weekly') return 'week'
  return 'date'
})
const shopRacingDatePickerFormat = computed(() => {
  if (shopRacingGranularity.value === 'monthly') return 'YYYY-MM'
  if (shopRacingGranularity.value === 'weekly') return 'YYYY-WW'
  return 'YYYY-MM-DD'
})
const shopRacingDatePickerPlaceholder = computed(() => {
  if (shopRacingGranularity.value === 'monthly') return '选择月份'
  if (shopRacingGranularity.value === 'weekly') return '选择周'
  return '选择日期'
})
// 店铺赛马 value-format：避免 toISOString() 的 UTC 偏差，传参使用本地日期
const shopRacingDatePickerValueFormat = computed(() => {
  if (shopRacingGranularity.value === 'monthly') return 'YYYY-MM'
  if (shopRacingGranularity.value === 'weekly') return undefined // 周选择器返回 Date，在 loadShopRacingData 中处理
  return 'YYYY-MM-DD'
})
const onShopRacingGranularityChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.shopRacing = false
  const today = new Date()
  const y = today.getFullYear()
  const m = String(today.getMonth() + 1).padStart(2, '0')
  const d = String(today.getDate()).padStart(2, '0')
  if (shopRacingGranularity.value === 'monthly') {
    shopRacingDate.value = `${y}-${m}`
  } else if (shopRacingGranularity.value === 'weekly') {
    const dayOfWeek = today.getDay()
    const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
    const mon = new Date(today)
    mon.setDate(today.getDate() + diff)
    mon.setHours(0, 0, 0, 0)
    shopRacingDate.value = mon
  } else {
    shopRacingDate.value = `${y}-${m}-${d}`
  }
  loadShopRacingData()
}
const onShopRacingDateChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.shopRacing = false
  loadShopRacingData()
}
const racingGroupBy = ref('shop')
const shopRacingData = ref([])
const shopRacingSortBy = ref('sales')
const loadingShopRacing = ref(false)

const toNullableNumber = (value) => {
  if (value === null || value === undefined || value === '') return null
  const numericValue = Number(value)
  return Number.isNaN(numericValue) ? null : numericValue
}

const calculateProfitMargin = (profit, gmv) => {
  const profitValue = toNullableNumber(profit)
  const gmvValue = toNullableNumber(gmv)
  if (profitValue === null || gmvValue === null || gmvValue === 0) return null
  return profitValue / gmvValue
}

const sortMetricValue = (value) => {
  const numericValue = toNullableNumber(value)
  return numericValue === null ? Number.NEGATIVE_INFINITY : numericValue
}

const compareShopRacingMetrics = (left, right, keys) => {
  for (const key of keys) {
    const leftValue = sortMetricValue(left[key])
    const rightValue = sortMetricValue(right[key])
    if (leftValue > rightValue) return -1
    if (leftValue < rightValue) return 1
  }
  return String(left.name || '').localeCompare(String(right.name || ''), 'zh-Hans-CN')
}

const hasShopRacingTarget = (row) => {
  const targetAmount = toNullableNumber(row?.target_amount)
  return targetAmount !== null && targetAmount > 0
}

const getShopRacingProgressPercentage = (row) => {
  if (!hasShopRacingTarget(row)) return 0
  const rate = toNullableNumber(row?.achievement_rate)
  if (rate === null) return 0
  return Math.min(100, Math.max(0, Math.round(rate)))
}

const getShopRacingAchievementText = (row) => {
  if (!hasShopRacingTarget(row)) return '未设目标'
  const rate = toNullableNumber(row?.achievement_rate)
  return rate === null ? '--' : `${Math.round(rate)}%`
}

const sortedShopRacingData = computed(() => {
  const rows = [...shopRacingData.value]
  if (shopRacingSortBy.value === 'profit') {
    rows.sort((left, right) => compareShopRacingMetrics(left, right, ['profit', 'gmv', 'order_count']))
  } else if (shopRacingSortBy.value === 'orders') {
    rows.sort((left, right) => compareShopRacingMetrics(left, right, ['order_count', 'gmv', 'profit']))
  } else if (shopRacingSortBy.value === 'achievement') {
    rows.sort((left, right) => {
      const leftHasTarget = hasShopRacingTarget(left)
      const rightHasTarget = hasShopRacingTarget(right)
      if (leftHasTarget !== rightHasTarget) return leftHasTarget ? -1 : 1
      if (leftHasTarget && rightHasTarget) {
        return compareShopRacingMetrics(left, right, ['achievement_rate', 'gmv', 'profit', 'order_count'])
      }
      return compareShopRacingMetrics(left, right, ['gmv', 'profit', 'order_count'])
    })
  } else {
    rows.sort((left, right) => compareShopRacingMetrics(left, right, ['gmv', 'profit', 'order_count']))
  }
  return rows.map((row, index) => ({ ...row, rank: index + 1 }))
})
// 库存滞销
// 2026-10-24：口径换成「距上次进货时长」——DOS 的分母在增量模式下不新鲜，
// 只作参考值展示；入选 / 汇总卡 / 排序全部用距上次进货时长。
// 2026-11-29：汇总卡的分档改成**业务定价档位**（0/60/90/120）——
// 与商品中心定价档、行级滞销状态、库存概览页**同一套**。
const inventorySummary = ref({
  total_value: 0,
  total_quantity: 0,
  // **全量**行数 / SKU 数：与 total_value 同口径
  total_row_count: 0,
  total_sku_count: 0,
  unknown_restock_row_count: 0,
  // 业务定价档位分组（互斥 4 档，后端给的是唯一权威口径）
  restock_tiers: [],
  // 旧标准指标（≥180 天 / 90~180 天）：口径**不变**，看板不再展示，
  // 但仍随接口返回，供其它消费方与指标词典使用。
  deep_stagnant_value: 0,
  deep_stagnant_ratio: 0,
  mid_stagnant_value: 0,
  mid_stagnant_ratio: 0,
  backlog_value: 0,
  backlog_ratio: 0,
  deep_stagnant_row_count: 0,
  mid_stagnant_row_count: 0,
  active_row_count: 0
})

// 展示层的兜底档位（后端没给 restock_tiers 时的空壳）。
// 门槛与后端唯一实现一致：inventory_restock_service.RESTOCK_TIER_THRESHOLDS。
const INVENTORY_TIER_FALLBACK = [
  { tier: 'active', label: '活跃', threshold_days: 0, valueClass: '' },
  { tier: 'light', label: '压60-90天', threshold_days: 60, valueClass: 'warning' },
  { tier: 'mid', label: '压90-120天', threshold_days: 90, valueClass: 'warning' },
  { tier: 'deep', label: '压120天以上', threshold_days: 120, valueClass: 'danger' }
]

const inventoryTiers = computed(() => {
  const source = Array.isArray(inventorySummary.value.restock_tiers)
    ? inventorySummary.value.restock_tiers
    : []
  const byTier = new Map(source.map((item) => [item.tier, item]))
  return INVENTORY_TIER_FALLBACK.map((base) => {
    const hit = byTier.get(base.tier) || {}
    return {
      ...base,
      value: Number(hit.value || 0),
      ratio: Number(hit.ratio || 0),
      row_count: Number(hit.row_count || 0),
      sku_count: Number(hit.sku_count || 0)
    }
  })
})

// 卡片上展示的三个风险档（压60-90 / 压90-120 / 压120以上）
const inventoryRiskTiers = computed(() => inventoryTiers.value.slice(1))
const inventoryBacklogProducts = ref([])

// 流量排名数据（默认跟随全局：月）
const trafficRankingGranularity = ref('monthly')
const trafficRankingDimension = ref('shop')
const trafficRankingDate = ref(
  (() => {
    const t = new Date()
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}`
  })()
)
const trafficRankingData = ref([])
const loadingTrafficRanking = ref(false)

const onTrafficRankingGranularityChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.trafficRanking = false
  const today = new Date()
  const y = today.getFullYear()
  const m = String(today.getMonth() + 1).padStart(2, '0')
  const d = String(today.getDate()).padStart(2, '0')
  if (trafficRankingGranularity.value === 'monthly') {
    trafficRankingDate.value = `${y}-${m}`
  } else if (trafficRankingGranularity.value === 'weekly') {
    const dayOfWeek = today.getDay()
    const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
    const mon = new Date(today)
    mon.setDate(today.getDate() + diff)
    mon.setHours(0, 0, 0, 0)
    trafficRankingDate.value = mon
  } else {
    trafficRankingDate.value = `${y}-${m}-${d}`
  }
  loadTrafficRanking()
}
const onTrafficRankingDateChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.trafficRanking = false
  loadTrafficRanking()
}

// 经营指标
const loadingOperational = ref(false)
// 经营指标日期选择器（默认今天，格式 YYYY-MM-DD 与 value-format 一致）
const operationalDate = ref(
  (() => {
    const today = new Date()
    const year = today.getFullYear()
    const month = String(today.getMonth() + 1).padStart(2, '0')
    return `${year}-${month}-01`
  })()
)
const operationalMetrics = ref({
  monthly_target: null,
  monthly_total_achieved: null,
  today_sales: null,
  monthly_achievement_rate: null,
  time_gap: null,
  estimated_gross_profit: null,
  estimated_expenses: null,
  operating_result: null,
  operating_result_text: '--',
  monthly_order_count: null,
  today_order_count: null,
  // 当月总成本的拆分（后端算好，前端只渲染）
  expense_amount: null,
  base_salary_amount: null,
  commission_amount: null,
  performance_salary_amount: null,
  company_profit_amount: null,
  // 恒等式自检 + 费用未录入清单
  identity_ok: true,
  shops_missing_cost: []
})
const operationalMeta = ref({
  expenses_source: null,
  warnings: []
})

// 图表实例
let comparisonChartInstance = null

// 使用统一的格式化函数（从dataFormatter导入）
const formatNumber = formatNumberUtil
const formatInteger = formatIntegerUtil
// formatPercent需要特殊处理：如果输入是0-1的小数，需要设置isDecimal=true
const formatPercent = (value, isDecimal = true) => {
  return formatPercentUtil(value, 2, '-', isDecimal)
}

const operationalExpensesTooltip = computed(() => {
  const source = operationalMeta.value?.expenses_source
  const warnings = Array.isArray(operationalMeta.value?.warnings)
    ? operationalMeta.value.warnings
    : []
  const hasPlatformExpenseGap = warnings.some((warning) =>
    String(warning).includes('estimated_expenses_missing_for_platform')
  )
  const sourceLabel =
    source === 'monthly_cost_summary_service'
      ? '来源：当月总成本汇总（后端一次算好，前端只渲染）。'
      : source === 'shop_month_rows_sum'
        ? '来源：经营成本表按平台+店铺+月份汇总。'
        : source === 'company_month_fallback_sum'
          ? '来源：经营成本表公司级月汇总兜底。'
          : source === null
            ? '来源：经营成本表。'
            : `来源：${source}。`
  const warningLabel = hasPlatformExpenseGap
    ? ' 警告：当前平台筛选下缺少费用归属数据，系统不会回退到全公司费用。'
    : warnings.length
      ? ` 警告：${warnings.join('；')}`
      : ''
  return `口径：当月总成本 = 店铺费用（不含人力成本）+ 底薪 + 提成 + 绩效工资。恒等式：订单利润 − 当月总成本 = 公司利润。${warningLabel}`
})

// 涨跌方向与图标一律读后端下发的 ``direction``（见下方「环比渲染」）。
// 原先这里按数值正负判断（getChangeType / getChangeIcon），已随口径改造移除：
// 负基期时数值符号与真实方向相反，正是 2026-12-06 那次缺陷的成因。

// KPI 卡片的环比：读后端下发的整组字段（rate / direction / state / amount / capped）。
// ``{field}_change`` 是历史键名（不是 ``_change_rate``）。
// ``fallbackRate`` 保留改造前对备用载荷形态的回退（``*_obj.change`` / 另一套键名）；
// 走回退时没有 direction / state，退回按数值符号判断（与旧缓存兜底同一策略）。
const buildKpiChange = (data, field, fallbackRate = undefined) => {
  const rate = data?.[`${field}_change`] ?? fallbackRate
  return {
    rate,
    direction: resolveChangeDirection(data?.[`${field}_change_direction`], rate),
    state: data?.[`${field}_change_state`],
    amount: data?.[`${field}_change_amount`],
    capped: data?.[`${field}_change_rate_capped`] === true
  }
}

const updateKpiCard = (key, value, formatter, change = {}) => {
  const card = kpiData.value.find((item) => item.key === key)
  if (!card) return
  card.value = value != null && value !== '' ? formatter(Number(value)) : '--'

  const stateLabel = CHANGE_STATE_LABELS[change.state]
  if (stateLabel) {
    card.change = stateLabel
  } else if (change.rate == null || Number.isNaN(Number(change.rate))) {
    card.change = '--'
  } else if (change.capped) {
    card.change = `${getDirectionArrow(change.direction)}>999%`
  } else {
    const num = Number(change.rate)
    card.change = `${num > 0 ? '+' : ''}${num.toFixed(1)}%`
  }

  // 方向只读后端下发的 direction，不看百分比符号。
  card.changeType =
    change.direction === 'up' ? 'increase' : change.direction === 'down' ? 'decrease' : 'neutral'
  card.changeIcon =
    change.direction === 'up' ? 'ArrowUp' : change.direction === 'down' ? 'ArrowDown' : 'Minus'
}

const applyKpiCards = (data = {}) => {
  updateKpiCard('gmv', data.gmv, (n) => formatCurrency(n), buildKpiChange(data, 'gmv'))
  updateKpiCard('order_count', data.order_count, (n) => formatInteger(n), buildKpiChange(data, 'order_count'))
  updateKpiCard('impressions', data.impressions, (n) => formatInteger(n), buildKpiChange(data, 'impressions'))
  updateKpiCard('page_views', data.page_views, (n) => formatInteger(n), buildKpiChange(data, 'page_views'))
  updateKpiCard('visitor_count', data.visitor_count, (n) => formatInteger(n), buildKpiChange(data, 'visitor_count'))
  updateKpiCard('visit_rate', data.visit_rate, (n) => `${n.toFixed(2)}%`, buildKpiChange(data, 'visit_rate'))
  updateKpiCard('browse_depth', data.browse_depth, (n) => n.toFixed(2), buildKpiChange(data, 'browse_depth'))
  updateKpiCard(
    'uv_conversion_rate',
    data.uv_conversion_rate ?? data.conversion_rate,
    (n) => `${n.toFixed(2)}%`,
    data.uv_conversion_rate != null
      ? buildKpiChange(data, 'uv_conversion_rate')
      : buildKpiChange(data, 'conversion_rate')
  )
  updateKpiCard(
    'pv_conversion_rate',
    data.pv_conversion_rate,
    (n) => `${n.toFixed(2)}%`,
    buildKpiChange(data, 'pv_conversion_rate')
  )
  updateKpiCard(
    'exposure_order_rate',
    data.exposure_order_rate,
    (n) => `${n.toFixed(2)}%`,
    buildKpiChange(data, 'exposure_order_rate')
  )
  updateKpiCard(
    'avg_order_value',
    data.avg_order_value ?? data.average_order_value?.current,
    (n) => formatCurrency(n),
    buildKpiChange(data, 'avg_order_value', data.average_order_value?.change)
  )
  updateKpiCard(
    'attach_rate',
    data.attach_rate ?? data.attach_rate_obj?.current,
    (n) => n.toFixed(2),
    buildKpiChange(data, 'attach_rate', data.attach_rate_obj?.change)
  )
  updateKpiCard(
    'labor_efficiency',
    data.labor_efficiency ?? data.labor_efficiency_obj?.current,
    (n) => formatCurrency(n),
    buildKpiChange(data, 'labor_efficiency', data.labor_efficiency_obj?.change)
  )
}

// 获取完成率颜色
const getAchievementColor = (rate) => {
  if (rate >= 1.0) return '#67C23A'
  if (rate >= 0.8) return '#E6A23C'
  return '#F56C6C'
}

// 距上次进货天数标签类型（阈值与后端 inventory_restock_service 一致：60 / 90 / 120）
const getRestockTagType = (days) => {
  if (days === null || days === undefined) return 'info'
  if (days >= 120) return 'danger'
  if (days >= 90) return 'warning'
  return 'info'
}

// 滞销档位文案（后端 restock_tier 的中文映射）
const RESTOCK_TIER_LABELS = {
  unknown: '不可算',
  active: '活跃',
  light: '压60-90天',
  mid: '压90-120天',
  deep: '压120天以上'
}
const getRestockTierLabel = (tier) => RESTOCK_TIER_LABELS[tier] || tier || '-'
const getRestockTierTagType = (tier) => {
  if (tier === 'deep') return 'danger'
  if (tier === 'mid') return 'warning'
  return 'info'
}

// 时间戳格式化（最后库存变动时间）
const formatDateTime = (value) => {
  if (!value) return '-'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return String(value)
  const pad = (n) => String(n).padStart(2, '0')
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())}`
}

// 获取达成率标签类型
const getAchievementRateTagType = (rate) => {
  if (rate === null || rate === undefined || Number.isNaN(Number(rate))) return 'info'
  if (rate >= 100) return 'success'
  if (rate >= 80) return 'warning'
  return 'danger'
}

// 获取时间GAP标签类型
const getTimeGapTagType = (gap) => {
  if (gap === null || gap === undefined || Number.isNaN(Number(gap))) return 'info'
  if (gap > 0) return 'success'
  if (gap < 0) return 'danger'
  return 'info'
}

const getOperatingResultTagType = (value) => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return 'info'
  return Number(value) >= 0 ? 'success' : 'danger'
}

const formatNullablePercent = (value, decimals = 2) =>
  value != null && !Number.isNaN(Number(value)) ? `${Number(value).toFixed(decimals)}%` : '--'

const formatChangeRate = (value, decimals = 2) => {
  if (value == null || Number.isNaN(Number(value))) return '--'
  const numericValue = Number(value)
  if (numericValue > 0) return `↑${numericValue.toFixed(decimals)}%`
  if (numericValue < 0) return `↓${Math.abs(numericValue).toFixed(decimals)}%`
  return `${numericValue.toFixed(decimals)}%`
}

const formatPointChange = (value, decimals = 2) => {
  if (value == null || Number.isNaN(Number(value))) return '--'
  const numericValue = Number(value)
  if (numericValue > 0) return `↑${numericValue.toFixed(decimals)}pp`
  if (numericValue < 0) return `↓${Math.abs(numericValue).toFixed(decimals)}pp`
  return `${numericValue.toFixed(decimals)}pp`
}

// 原先的 getDeltaClass（按数值正负决定红绿）已移除：方向一律读后端下发的
// ``direction``。负基期时数值符号与真实方向相反，按符号上色就是错的。

// ── 环比渲染 ──────────────────────────────────────────────────────────
// 口径唯一真源：backend/services/period_change_caliber.py
// 前端**只渲染**后端下发的 direction / state / rate / amount / rate_capped：
// 不自己判定涨跌，也不自己解释负基期（那是后端口径的职责）。
const CHANGE_STATE_LABELS = {
  turnaround: '扭亏为盈',
  loss_expanded: '亏损扩大',
  loss_narrowed: '亏损收窄',
  loss_flat: '亏损持平'
}

const CHANGE_DIRECTIONS = ['up', 'down', 'flat', 'none']

// ⚠️ 兼容兜底，**不是**口径：看板接口有 180 秒缓存，另有 24 小时的
// 「上次成功快照」降级兜底 ⇒ 发版后仍可能收到没有 direction 字段的旧结构。
// 此时退回按数值符号判断，行为与改造前一致；口径本身仍然只在后端。
const resolveChangeDirection = (direction, fallbackValue) => {
  if (CHANGE_DIRECTIONS.includes(direction)) return direction
  if (fallbackValue == null || Number.isNaN(Number(fallbackValue))) return 'none'
  const num = Number(fallbackValue)
  if (num > 0) return 'up'
  if (num < 0) return 'down'
  return 'flat'
}

const getDirectionClass = (direction) => {
  if (direction === 'up') return 'metric-delta--positive'
  if (direction === 'down') return 'metric-delta--negative'
  return 'metric-delta--neutral'
}

const getDirectionArrow = (direction) => {
  if (direction === 'up') return '↑'
  if (direction === 'down') return '↓'
  return ''
}

// 从一行数据里取出某个指标的环比字段（后端下发）。
const pickPeriodChange = (row, field) => ({
  rate: row?.[`${field}_change_rate`],
  direction: resolveChangeDirection(row?.[`${field}_change_direction`], row?.[`${field}_change_rate`]),
  state: row?.[`${field}_change_state`],
  amount: row?.[`${field}_change_amount`],
  capped: row?.[`${field}_change_rate_capped`] === true
})

const getPeriodChangeClass = (row, field) => getDirectionClass(pickPeriodChange(row, field).direction)

const formatPeriodChangeText = (change, decimals = 2) => {
  const stateLabel = CHANGE_STATE_LABELS[change.state]
  if (stateLabel) return stateLabel
  if (change.rate == null || Number.isNaN(Number(change.rate))) return '--'
  if (change.capped) return `${getDirectionArrow(change.direction)}>999%`
  return formatChangeRate(change.rate, decimals)
}

const formatPeriodChange = (row, field, decimals = 2) =>
  formatPeriodChangeText(pickPeriodChange(row, field), decimals)

const formatChangeAmount = (amount, kind = 'money') => {
  if (amount == null || Number.isNaN(Number(amount))) return null
  const num = Number(amount)
  const sign = num > 0 ? '+' : num < 0 ? '-' : ''
  const abs = Math.abs(num)
  if (kind === 'integer') return `${sign}${formatInteger(abs)}`
  if (kind === 'number') return `${sign}${formatNumber(abs)}`
  return `${sign}${formatCurrency(abs)}`
}

const getPeriodChangeTooltip = (row, field, kind = 'money') => {
  const change = pickPeriodChange(row, field)
  if (change.state === 'no_baseline') return '上期没有可比基期，不计算环比'
  const lines = []
  const stateLabel = CHANGE_STATE_LABELS[change.state]
  if (stateLabel) lines.push(`上期为负，不给百分比：${stateLabel}`)
  const amountText = formatChangeAmount(change.amount, kind)
  if (amountText) lines.push(`本期较上期 ${amountText}`)
  if (change.capped) lines.push('变化幅度超过 999%，不展示具体数字')
  return lines.join('；')
}

// 百分点变化（利润率 / 达成率 / 转化率）：差值本身不需要负基期特殊处理，
// 但方向仍然读后端下发的字段。
const pickPointChange = (row, field) => ({
  value: row?.[`${field}_change_value`],
  direction: resolveChangeDirection(row?.[`${field}_change_direction`], row?.[`${field}_change_value`])
})

const getPointChangeClass = (row, field) => getDirectionClass(pickPointChange(row, field).direction)

// 数据对比模块：后端把环比放在 ``change``（历史键名）+ ``{name}_change_*``。
const buildComparisonChange = (metric, name) => ({
  rate: metric?.change,
  direction: resolveChangeDirection(metric?.[`${name}_change_direction`], metric?.change),
  state: metric?.[`${name}_change_state`],
  amount: metric?.[`${name}_change_amount`],
  capped: metric?.[`${name}_change_rate_capped`] === true
})

const comparisonChangeText = (metric, name) => {
  const change = buildComparisonChange(metric, name)
  const stateLabel = CHANGE_STATE_LABELS[change.state]
  if (stateLabel) return stateLabel
  if (change.rate == null || Number.isNaN(Number(change.rate))) return '--'
  if (change.capped) return `${getDirectionArrow(change.direction)}>999%`
  const num = Number(change.rate)
  return `${num > 0 ? '+' : ''}${num.toFixed(2)}%`
}

// 方向只读后端下发的 direction；``change_type`` 是后端为兼容旧契约补的同义词。
const comparisonChangeType = (metric, name) => {
  const { direction } = buildComparisonChange(metric, name)
  if (direction === 'up') return 'increase'
  if (direction === 'down') return 'decrease'
  return 'neutral'
}

const comparisonChangeTooltip = (metric, name, kind = 'money') => {
  const change = buildComparisonChange(metric, name)
  if (change.state === 'no_baseline') return '上期没有可比基期，不计算环比'
  const lines = []
  const stateLabel = CHANGE_STATE_LABELS[change.state]
  if (stateLabel) lines.push(`上期为负，不给百分比：${stateLabel}`)
  const amountText = formatChangeAmount(change.amount, kind)
  if (amountText) lines.push(`本期较上期 ${amountText}`)
  if (change.capped) lines.push('变化幅度超过 999%，不展示具体数字')
  return lines.join('；')
}

// 核心KPI 筛选变化时刷新所有依赖平台口径的模块
const onKpiMonthChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.kpi = false
  loadKPIData()
}

const onKpiGranularityChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.kpi = false
  const today = new Date()
  const y = today.getFullYear()
  const m = String(today.getMonth() + 1).padStart(2, '0')
  const d = String(today.getDate()).padStart(2, '0')
  if (kpiGranularity.value === 'monthly') {
    kpiMonth.value = `${y}-${m}-01`
  } else if (kpiGranularity.value === 'weekly') {
    const dayOfWeek = today.getDay()
    const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
    const mon = new Date(today)
    mon.setDate(today.getDate() + diff)
    mon.setHours(0, 0, 0, 0)
    kpiMonth.value = mon
  } else {
    kpiMonth.value = `${y}-${m}-${d}`
  }
  loadKPIData()
}

const onKpiFilterChange = async () => {
  await Promise.allSettled([
    loadKPIData(),
    loadComparisonData(),
    loadOperationalMetrics(),
    loadShopRacingData(),
    loadTrafficRanking()
  ])
}

// 加载KPI数据
const loadKPIData = async () => {
  loadingKPI.value = true
  try {
    let kpiDateStr = ''
    if (kpiMonth.value) {
      if (typeof kpiMonth.value === 'string') {
        kpiDateStr = kpiMonth.value
      } else if (kpiMonth.value instanceof Date && !Number.isNaN(kpiMonth.value.getTime())) {
        let date = kpiMonth.value
        if (kpiGranularity.value === 'weekly') {
          const dayOfWeek = date.getDay()
          const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
          date = new Date(date)
          date.setDate(date.getDate() + diff)
        }
        const year = date.getFullYear()
        const month = String(date.getMonth() + 1).padStart(2, '0')
        const day = String(date.getDate()).padStart(2, '0')
        kpiDateStr = `${year}-${month}-${day}`
      }
    }
    if (kpiGranularity.value === 'monthly' && kpiDateStr.length === 7) {
      kpiDateStr = `${kpiDateStr}-01`
    }

    const response = await api.getBusinessOverviewKPI({
      granularity: kpiGranularity.value,
      period_key: kpiDateStr,
      platform_code: kpiPlatform.value || undefined
    })

    if (response) {
      const data = response
      businessOverviewDataFreshness.value = data.meta?.data_freshness || null
      businessOverviewSemanticReadiness.value = data.meta?.semantic_readiness || null
      businessOverviewDegradedMeta.value = extractDegradedMeta(data.meta)
      applyKpiCards(data)
    }
  } catch (error) {
    console.error('??KPI????:', error)
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
  } finally {
    loadingKPI.value = false
  }
}

function getMetric(metricsObj, key) {
  if (!metricsObj || typeof metricsObj !== 'object') return {}
  if (Object.prototype.hasOwnProperty.call(metricsObj, key)) return metricsObj[key] || {}
  const lower = key.toLowerCase()
  for (const [k, v] of Object.entries(metricsObj)) {
    if (k != null && String(k).toLowerCase() === lower) return v || {}
  }
  return {}
}

// 更新对比表格
const updateComparisonTable = () => {
  const data = comparisonData.value || {}
  const tableData = []

  // 即使数据为空，也显示所有指标行（前端设计优先）
  const metrics =
    data && typeof data.metrics === 'object' && !Array.isArray(data.metrics)
      ? data.metrics
      : {}

  // 数值安全格式化后 toFixed（null/NaN 显示 --）
  const safeToFixed = (v, decimals = 2) =>
    v != null && !Number.isNaN(Number(v)) ? Number(v).toFixed(decimals) : '--'

  // 销售额
  const salesAmount = getMetric(metrics, 'sales_amount')
  tableData.push({
    metric: '销售额',
    today:
      salesAmount.today !== undefined && salesAmount.today !== null ? formatNumber(salesAmount.today) : '--',
    yesterday:
      salesAmount.yesterday !== undefined && salesAmount.yesterday !== null
        ? formatNumber(salesAmount.yesterday)
        : '--',
    average:
      salesAmount.average !== undefined && salesAmount.average !== null
        ? formatNumber(salesAmount.average)
        : '--',
    change: comparisonChangeText(salesAmount, 'sales_amount'),
    changeType: comparisonChangeType(salesAmount, 'sales_amount'),
    changeClass: comparisonChangeType(salesAmount, 'sales_amount'),
    changeTooltip: comparisonChangeTooltip(salesAmount, 'sales_amount', 'money'),
    todayClass: ''
  })

  // 出库数量
  const salesQty = getMetric(metrics, 'sales_quantity')
  tableData.push({
    metric: '出库数量',
    today: salesQty.today != null ? formatInteger(salesQty.today) : '--',
    yesterday:
      salesQty.yesterday != null ? formatInteger(salesQty.yesterday) : '--',
    average: salesQty.average != null ? formatInteger(salesQty.average) : '--',
    change: comparisonChangeText(salesQty, 'sales_quantity'),
    changeType: comparisonChangeType(salesQty, 'sales_quantity'),
    changeClass: comparisonChangeType(salesQty, 'sales_quantity'),
    changeTooltip: comparisonChangeTooltip(salesQty, 'sales_quantity', 'integer'),
    todayClass: ''
  })

  // 流量
  const traffic = getMetric(metrics, 'traffic')
  tableData.push({
    metric: '流量',
    today: traffic.today != null ? formatInteger(traffic.today) : '--',
    yesterday: traffic.yesterday != null ? formatInteger(traffic.yesterday) : '--',
    average: traffic.average != null ? formatInteger(traffic.average) : '--',
    change: comparisonChangeText(traffic, 'traffic'),
    changeType: comparisonChangeType(traffic, 'traffic'),
    changeClass: comparisonChangeType(traffic, 'traffic'),
    changeTooltip: comparisonChangeTooltip(traffic, 'traffic', 'integer'),
    todayClass: ''
  })

  // 转化率（百分比需带 %）
  const conversion = getMetric(metrics, 'conversion_rate')
  const conversionToday = conversion.today
  const conversionAvg = conversion.average
  const pct = (v) => (v != null && !Number.isNaN(Number(v))) ? `${Number(v).toFixed(2)}%` : '--'
  tableData.push({
    metric: '转化率',
    today: pct(conversionToday),
    yesterday: pct(conversion.yesterday),
    average: pct(conversionAvg),
    change: comparisonChangeText(conversion, 'conversion_rate'),
    changeType: comparisonChangeType(conversion, 'conversion_rate'),
    changeClass: comparisonChangeType(conversion, 'conversion_rate'),
    changeTooltip: comparisonChangeTooltip(conversion, 'conversion_rate', 'number'),
    todayClass: conversionToday > conversionAvg ? 'highlight-positive' : ''
  })

  // 客单价
  const aov = getMetric(metrics, 'avg_order_value')
  const aovToday = aov.today
  const aovAvg = aov.average
  tableData.push({
    metric: '客单价',
    today: aovToday != null ? formatInteger(aovToday) : '--',
    yesterday: aov.yesterday != null ? formatInteger(aov.yesterday) : '--',
    average: aovAvg != null ? formatInteger(aovAvg) : '--',
    change: comparisonChangeText(aov, 'avg_order_value'),
    changeType: comparisonChangeType(aov, 'avg_order_value'),
    changeClass: comparisonChangeType(aov, 'avg_order_value'),
    changeTooltip: comparisonChangeTooltip(aov, 'avg_order_value', 'money'),
    todayClass: aovToday > aovAvg ? 'highlight-positive' : ''
  })

  // 连带率
  const attach = getMetric(metrics, 'attach_rate')
  const attachToday = attach.today
  const attachAvg = attach.average
  tableData.push({
    metric: '连带率',
    today: safeToFixed(attachToday),
    yesterday: safeToFixed(attach.yesterday),
    average: safeToFixed(attachAvg),
    change: comparisonChangeText(attach, 'attach_rate'),
    changeType: comparisonChangeType(attach, 'attach_rate'),
    changeClass: comparisonChangeType(attach, 'attach_rate'),
    changeTooltip: comparisonChangeTooltip(attach, 'attach_rate', 'number'),
    todayClass: attachToday > attachAvg ? 'highlight-positive' : ''
  })

  // 利润
  const profit = getMetric(metrics, 'profit')
  tableData.push({
    metric: '利润',
    today: profit.today != null ? formatNumber(profit.today) : '--',
    yesterday: profit.yesterday != null ? formatNumber(profit.yesterday) : '--',
    average: profit.average != null ? formatNumber(profit.average) : '--',
    change: comparisonChangeText(profit, 'profit'),
    changeType: comparisonChangeType(profit, 'profit'),
    changeClass: comparisonChangeType(profit, 'profit'),
    changeTooltip: comparisonChangeTooltip(profit, 'profit', 'money'),
    todayClass: ''
  })

  console.log('表格数据:', tableData) // 调试信息
  console.log('表格数据长度:', tableData.length) // 调试信息
  comparisonTableData.value = tableData
  console.log(
    'comparisonTableData.value 已设置:',
    comparisonTableData.value.length,
    '行'
  )
}

// 更新对比图表（保留，但暂时不使用）
const updateComparisonChart = () => {
  // 暂时不使用图表，使用表格展示
  updateComparisonTable()
}

// 加载店铺赛马数据（使用独立粒度+日期，与数据对比约定一致）
// 使用本地日期拼接，避免 toISOString() 的 UTC 偏差
const loadShopRacingData = async () => {
  loadingShopRacing.value = true
  try {
    let dateStr = ''
    const val = shopRacingDate.value
    if (typeof val === 'string') {
      dateStr = val.length === 7 ? `${val}-01` : val
    } else if (val instanceof Date && !Number.isNaN(val.getTime())) {
      // 周选择器返回 Date（无 value-format），用本地日期拼接避免 UTC 偏差
      let d = val
      if (shopRacingGranularity.value === 'weekly') {
        const dayOfWeek = d.getDay()
        const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
        d = new Date(d)
        d.setDate(d.getDate() + diff)
      }
      const y = d.getFullYear()
      const m = String(d.getMonth() + 1).padStart(2, '0')
      const day = String(d.getDate()).padStart(2, '0')
      dateStr = `${y}-${m}-${day}`
    }
    if (!dateStr) {
      shopRacingData.value = []
      return
    }

    const response = await api.getBusinessOverviewShopRacing({
      granularity: shopRacingGranularity.value,
      period_key: dateStr,
      group_by: racingGroupBy.value,
      platform_code: kpiPlatform.value || undefined
    })

    // 后端已转为 { name, target, achieved, achievement_rate, rank } 数组
    if (response && Array.isArray(response)) {
      shopRacingData.value = response.map((row) => {
        const displayMeta = resolveShopDisplay(row, shopAccountLookup)
        return {
          ...row,
          name: displayMeta.display_name,
          secondary_name: displayMeta.secondary_name,
          platform_code: row.platform_code ?? null,
          gmv: toNullableNumber(row.gmv),
          profit: toNullableNumber(row.profit),
          profit_margin: calculateProfitMargin(row.profit, row.gmv),
          order_count: toNullableNumber(row.order_count),
          avg_order_value: toNullableNumber(row.avg_order_value),
          target_amount: toNullableNumber(row.target_amount),
          achievement_rate: toNullableNumber(row.achievement_rate),
          gmv_previous: toNullableNumber(row.gmv_previous),
          profit_previous: toNullableNumber(row.profit_previous),
          profit_margin_previous: toNullableNumber(row.profit_margin_previous),
          order_count_previous: toNullableNumber(row.order_count_previous),
          avg_order_value_previous: toNullableNumber(row.avg_order_value_previous),
          achievement_rate_previous: toNullableNumber(row.achievement_rate_previous),
          gmv_change_rate: toNullableNumber(row.gmv_change_rate),
          profit_change_rate: toNullableNumber(row.profit_change_rate),
          profit_margin_change_value: toNullableNumber(row.profit_margin_change_value),
          order_count_change_rate: toNullableNumber(row.order_count_change_rate),
          avg_order_value_change_rate: toNullableNumber(row.avg_order_value_change_rate),
          achievement_rate_change_value: toNullableNumber(row.achievement_rate_change_value),
          // 环比口径字段（方向 / 状态 / 绝对额 / 封顶标记）—— 口径真源在
          // backend/services/period_change_caliber.py，前端只透传。
          // 上面有 ``...row`` 展开兜底，这里仍显式列出，避免以后有人删掉展开时静默丢字段。
          gmv_change_direction: row.gmv_change_direction ?? null,
          gmv_change_state: row.gmv_change_state ?? null,
          gmv_change_amount: toNullableNumber(row.gmv_change_amount),
          gmv_change_rate_capped: row.gmv_change_rate_capped ?? false,
          profit_change_direction: row.profit_change_direction ?? null,
          profit_change_state: row.profit_change_state ?? null,
          profit_change_amount: toNullableNumber(row.profit_change_amount),
          profit_change_rate_capped: row.profit_change_rate_capped ?? false,
          order_count_change_direction: row.order_count_change_direction ?? null,
          order_count_change_state: row.order_count_change_state ?? null,
          order_count_change_amount: toNullableNumber(row.order_count_change_amount),
          order_count_change_rate_capped: row.order_count_change_rate_capped ?? false,
          avg_order_value_change_direction: row.avg_order_value_change_direction ?? null,
          avg_order_value_change_state: row.avg_order_value_change_state ?? null,
          avg_order_value_change_amount: toNullableNumber(row.avg_order_value_change_amount),
          avg_order_value_change_rate_capped: row.avg_order_value_change_rate_capped ?? false,
          profit_margin_change_direction: row.profit_margin_change_direction ?? null,
          achievement_rate_change_direction: row.achievement_rate_change_direction ?? null
        }
      })
    } else {
      shopRacingData.value = []
    }
  } catch (error) {
    console.error('加载店铺赛马数据失败:', error)
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
    shopRacingData.value = []
  } finally {
    loadingShopRacing.value = false
  }
}

function isUnmatchedShopRow(row) {
  return Boolean(row && (row.is_unmatched || row.name === '未匹配店铺'))
}

async function loadShopDisplayLookup() {
  try {
    const response = await api.getShopDirectory({ enabled: true })
    shopAccountLookup = buildShopAccountLookup(Array.isArray(response) ? response : [])
  } catch (error) {
    console.error('加载店铺显示映射失败:', error)
    shopAccountLookup = new Map()
  }
}

const onOperationalDateChange = () => {
  if (!_syncingFromGlobal.value) useGlobalDate.value.operational = false
  loadOperationalMetrics()
}

// 加载经营指标数据（使用独立的日期选择器）
const loadOperationalMetrics = async () => {
  loadingOperational.value = true
  try {
    // operationalDate 已经是 YYYY-MM-DD 格式的字符串（由 value-format 保证）
    const response = await api.getBusinessOverviewOperationalMetrics({
      granularity: 'monthly',
      period_key: operationalDate.value || undefined,
      platform_code: kpiPlatform.value || undefined
    })

    // 响应拦截器已处理success字段，直接使用data
    if (response) {
      operationalMeta.value = {
        expenses_source: response.meta?.expenses_source ?? null,
        warnings: Array.isArray(response.meta?.warnings) ? response.meta.warnings : []
      }
      operationalMetrics.value = {
        monthly_target: response.monthly_target ?? null,
        monthly_total_achieved: response.monthly_total_achieved ?? null,
        today_sales: response.today_sales ?? response.monthly_total_achieved ?? null,
        monthly_achievement_rate: response.monthly_achievement_rate ?? null,
        time_gap: response.time_gap ?? null,
        estimated_gross_profit: response.estimated_gross_profit ?? null,
        estimated_expenses: response.estimated_expenses ?? null,
        operating_result: response.operating_result ?? null,
        operating_result_text: response.operating_result_text ?? '--',
        monthly_order_count: response.monthly_order_count ?? null,
        today_order_count: response.today_order_count ?? response.monthly_order_count ?? null,
        expense_amount: response.expense_amount ?? null,
        base_salary_amount: response.base_salary_amount ?? null,
        commission_amount: response.commission_amount ?? null,
        performance_salary_amount: response.performance_salary_amount ?? null,
        company_profit_amount: response.company_profit_amount ?? null,
        identity_ok: response.identity_ok ?? true,
        shops_missing_cost: Array.isArray(response.shops_missing_cost)
          ? response.shops_missing_cost
          : []
      }
    }
  } catch (error) {
    console.error('加载经营指标数据失败:', error)
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
  } finally {
    loadingOperational.value = false
  }
}

// 加载流量排名（使用本地日期拼接，避免 toISOString UTC 偏差）
const loadTrafficRanking = async () => {
  loadingTrafficRanking.value = true
  try {
    let dateStr = ''
    const val = trafficRankingDate.value
    const gr = trafficRankingGranularity.value
    if (typeof val === 'string') {
      dateStr = val.length === 7 ? `${val}-01` : val.substring(0, 10)
    } else if (val instanceof Date && !Number.isNaN(val.getTime())) {
      let d = val
      if (gr === 'weekly') {
        const dayOfWeek = d.getDay()
        const diff = dayOfWeek === 0 ? -6 : 1 - dayOfWeek
        d = new Date(d)
        d.setDate(d.getDate() + diff)
      }
      const y = d.getFullYear()
      const m = String(d.getMonth() + 1).padStart(2, '0')
      const day = String(d.getDate()).padStart(2, '0')
      dateStr = `${y}-${m}-${day}`
    }
    if (!dateStr) {
      trafficRankingData.value = []
      trafficRankingIdentityHealth.value = null
      return
    }

    const params = {
      granularity: gr,
      dimension: trafficRankingDimension.value,
      period_key: dateStr
    }
    if (kpiPlatform.value) params.platform_code = kpiPlatform.value

    const response = await api.getBusinessOverviewTrafficRanking(params)
    trafficRankingIdentityHealth.value = response?.meta?.identity_health || null

    // 响应拦截器已处理 success 字段，后端已转英文 key；兜底映射兼容中文列名
    const raw = response || []
    const rows = Array.isArray(raw) ? raw : (raw.data || [])
    trafficRankingData.value = rows.map((row, index) => {
      const displayMeta = resolveShopDisplay(row, shopAccountLookup)
      return {
        rank: row.rank ?? row['排名'] ?? index + 1,
        name: displayMeta.display_name,
        secondary_name: displayMeta.secondary_name,
        platform_code: row.platform_code ?? row['平台'],
        shop_id: row.shop_id ?? null,
        shop_account_id: row.shop_account_id ?? null,
        main_account_id: row.main_account_id ?? null,
        main_account_name: row.main_account_name ?? null,
        is_unmatched: Boolean(row.is_unmatched),
        order_count: row.order_count ?? null,
        visitor_count: row.visitor_count ?? row.unique_visitors ?? row['访客数'] ?? 0,
        page_views: row.page_views ?? row['浏览量'] ?? 0,
        uv_conversion_rate: row.uv_conversion_rate ?? row.conversion_rate ?? null,
        pv_conversion_rate: row.pv_conversion_rate ?? null,
        visitor_count_previous: row.visitor_count_previous ?? null,
        page_views_previous: row.page_views_previous ?? null,
        uv_conversion_rate_previous: row.uv_conversion_rate_previous ?? null,
        pv_conversion_rate_previous: row.pv_conversion_rate_previous ?? null,
        visitor_count_change_rate: row.visitor_count_change_rate ?? row.uv_change_rate ?? null,
        page_views_change_rate: row.page_views_change_rate ?? row.pv_change_rate ?? null,
        uv_conversion_rate_change_value: row.uv_conversion_rate_change_value ?? null,
        pv_conversion_rate_change_value: row.pv_conversion_rate_change_value ?? null,
        // 环比口径字段（方向 / 状态 / 绝对额 / 封顶标记）—— 口径真源在
        // backend/services/period_change_caliber.py，前端只透传。
        // ⚠️ 必须显式列出：这里没有 ``...row`` 展开，漏一个字段页面就拿不到。
        visitor_count_change_direction: row.visitor_count_change_direction ?? null,
        visitor_count_change_state: row.visitor_count_change_state ?? null,
        visitor_count_change_amount: row.visitor_count_change_amount ?? null,
        visitor_count_change_rate_capped: row.visitor_count_change_rate_capped ?? false,
        page_views_change_direction: row.page_views_change_direction ?? null,
        page_views_change_state: row.page_views_change_state ?? null,
        page_views_change_amount: row.page_views_change_amount ?? null,
        page_views_change_rate_capped: row.page_views_change_rate_capped ?? false,
        uv_conversion_rate_change_direction: row.uv_conversion_rate_change_direction ?? null,
        pv_conversion_rate_change_direction: row.pv_conversion_rate_change_direction ?? null,
        compare_visitor_count: row.compare_visitor_count ?? row.compare_unique_visitors ?? null,
        compare_page_views: row.compare_page_views ?? null
      }
    })
  } catch (error) {
    console.error('加载流量排名失败:', error)
    trafficRankingIdentityHealth.value = null
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
  } finally {
    loadingTrafficRanking.value = false
  }
}

// 加载库存滞销数据
const loadInventoryBacklog = async () => {
  loadingInventory.value = true
  try {
    const targetDate = normalizeAnchorDate(globalDate.value, globalGranularity.value)
    const response = await api.getBusinessOverviewInventoryBacklog({
      limit: 20,
      granularity: globalGranularity.value,
      date: targetDate || undefined
    })

    // 响应拦截器已处理success字段，直接使用data
    if (response) {
      // 合并而不是整体替换：老后端没有 restock_tiers 时也要保留兜底结构
      inventorySummary.value = {
        ...inventorySummary.value,
        ...(response.summary || {})
      }
      inventoryBacklogProducts.value = response.top_products || []
    }
  } catch (error) {
    console.error('加载库存滞销数据失败:', error)
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
  } finally {
    loadingInventory.value = false
  }
}

// 获取周数辅助函数
const getWeekNumber = (date) => {
  const d = new Date(
    Date.UTC(date.getFullYear(), date.getMonth(), date.getDate())
  )
  const dayNum = d.getUTCDay() || 7
  d.setUTCDate(d.getUTCDate() + 4 - dayNum)
  const yearStart = new Date(Date.UTC(d.getUTCFullYear(), 0, 1))
  return Math.ceil(((d - yearStart) / 86400000 + 1) / 7)
}

const loadCriticalTierBootstrap = async () => {
  loadingKPI.value = true
  loadingComparison.value = true
  loadingOperational.value = true
  try {
    const dateStr = globalToDateStr()
    const monthStr = globalToOperationalDateStr()
    const periodKey = dateStr || monthStr
    const payload = await api.getBusinessOverviewBootstrap({
      granularity: globalGranularity.value,
      period_key: periodKey || undefined,
      platform_code: kpiPlatform.value || undefined
    })

    const applyKpiPayload = (data) => {
      if (!data) return
      applyKpiCards(data)
    }

    const applyComparisonPayload = (data) => {
      if (!data) return
      const normalizedResponse = data || { metrics: {}, target: {} }
      comparisonData.value = normalizedResponse
      targetValue.value = Number(normalizedResponse.target?.sales_amount ?? 0)
      achievedValue.value = Number(normalizedResponse.metrics?.sales_amount?.today ?? 0)
      targetAchievementRate.value = Number(normalizedResponse.target?.achievement_rate ?? 0)
      targetUnit.value = ''
      updateComparisonTable()
    }

    const applyOperationalPayload = (data) => {
      if (!data) return
      operationalMeta.value = {
        expenses_source: data.meta?.expenses_source ?? null,
        warnings: Array.isArray(data.meta?.warnings) ? data.meta.warnings : []
      }
      operationalMetrics.value = {
        monthly_target: data.monthly_target ?? null,
        monthly_total_achieved: data.monthly_total_achieved ?? null,
        today_sales: data.today_sales ?? data.monthly_total_achieved ?? null,
        monthly_achievement_rate: data.monthly_achievement_rate ?? null,
        time_gap: data.time_gap ?? null,
        estimated_gross_profit: data.estimated_gross_profit ?? null,
        estimated_expenses: data.estimated_expenses ?? null,
        operating_result: data.operating_result ?? null,
        operating_result_text: data.operating_result_text ?? '--',
        monthly_order_count: data.monthly_order_count ?? null,
        today_order_count: data.today_order_count ?? data.monthly_order_count ?? null,
        expense_amount: data.expense_amount ?? null,
        base_salary_amount: data.base_salary_amount ?? null,
        commission_amount: data.commission_amount ?? null,
        performance_salary_amount: data.performance_salary_amount ?? null,
        company_profit_amount: data.company_profit_amount ?? null,
        identity_ok: data.identity_ok ?? true,
        shops_missing_cost: Array.isArray(data.shops_missing_cost)
          ? data.shops_missing_cost
          : []
      }
    }

    applyKpiPayload(payload?.kpi)
    applyComparisonPayload(payload?.comparison)
    applyOperationalPayload(payload?.operational_metrics)
    businessOverviewDataFreshness.value = payload?.meta?.data_freshness || null
    businessOverviewSemanticReadiness.value = payload?.meta?.semantic_readiness || null
    businessOverviewDegradedMeta.value = extractDegradedMeta(payload?.meta)
  } catch (error) {
    console.error('[BusinessOverview] bootstrap 加载失败:', error)
    if (!consumeDashboardAssetError(error, 'business_overview')) {
      handleApiError(error, { showMessage: true, logError: true })
    }
    await Promise.allSettled([
      loadKPIData(),
      loadComparisonData(),
      loadOperationalMetrics()
    ])
  } finally {
    loadingKPI.value = false
    loadingComparison.value = false
    loadingOperational.value = false
  }
}

const refreshData = async () => {
  loading.value = true
  try {
    await refreshDashboardAssetNotice()
    applyGlobalToModules()
    await loadCriticalTierBootstrap()
    const results = await Promise.allSettled([
      loadShopRacingData(),
      loadTrafficRanking(),
      loadInventoryBacklog()
    ])

    const failedResults = results.filter((result) => result.status === 'rejected')
    if (failedResults.length > 0) {
      console.warn('[BusinessOverview] 部分模块刷新失败，但页面已保留可用数据', failedResults)
      if (!dashboardAssetNotice.value) {
        ElMessage.warning('部分模块刷新失败，已显示可用数据')
      }
      return
    }

    ElMessage.success('数据刷新成功')
  } finally {
    loading.value = false
  }
}

// 生命周期：先应用全局日期到各模块，再加载数据（避免默认值加载后又被全局覆盖导致重复请求）
onMounted(() => {
  updateComparisonTable()
  applyGlobalToModules()
  _globalAutoRefreshReady.value = true
  loadShopDisplayLookup().finally(() => {
    refreshData()
  })
})

watch(
  () => globalGranularity.value,
  async () => {
    if (!_globalAutoRefreshReady.value) return
    useGlobalDate.value = {
      comparison: true,
      shopRacing: true,
      trafficRanking: true,
      inventory: true,
      operational: true,
      kpi: true
    }
    await nextTick()
    refreshData()
  }
)

watch(
  () => globalDate.value,
  async () => {
    if (!_globalAutoRefreshReady.value) return
    useGlobalDate.value = {
      comparison: true,
      shopRacing: true,
      trafficRanking: true,
      inventory: true,
      operational: true,
      kpi: true
    }
    await nextTick()
    refreshData()
  }
)
</script>

<style scoped>
.business-overview {
  background-color: #f5f7fa;
  min-height: calc(100vh - var(--header-height));
}

.global-date-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 24px;
  padding: 12px 16px;
  background: white;
  border-radius: 8px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}

.dashboard-asset-alert {
  margin-bottom: 16px;
}

.dashboard-freshness-alert {
  margin-bottom: 16px;
}

.global-date-label {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
  margin-right: 4px;
}

.global-date-picker {
  width: 150px;
}

.control-w-120 {
  width: 120px;
}

.control-w-140 {
  width: 140px;
}

.control-w-150 {
  width: 150px;
}

.control-w-160 {
  width: 160px;
}

.control-offset {
  margin-left: 0;
}

.kpi-section {
  margin-bottom: 24px;
}

.kpi-filters {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
  padding: 12px 16px;
  background: white;
  border-radius: 8px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}

.filter-label {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
  margin-right: 8px;
}

.kpi-dashboard {
  min-width: 0;
}

.kpi-compact-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 8px;
  min-width: 0;
}

.kpi-card {
  background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%);
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 12px;
  box-shadow: 0 8px 22px rgba(15, 23, 42, 0.05);
}

.kpi-card {
  padding: 10px 12px;
  transition: border-color 0.2s ease, box-shadow 0.2s ease, transform 0.2s ease;
}

.kpi-card:hover {
  border-color: rgba(59, 130, 246, 0.28);
  box-shadow: 0 12px 28px rgba(15, 23, 42, 0.08);
  transform: translateY(-2px);
}

.kpi-strip-card {
  min-height: 78px;
  position: relative;
  overflow: hidden;
}

.kpi-strip-card::before {
  content: '';
  position: absolute;
  left: 0;
  top: 10px;
  bottom: 10px;
  width: 2px;
  border-radius: 999px;
  background: rgba(148, 163, 184, 0.28);
}

.kpi-strip-card.is-primary::before {
  background: #2563eb;
}

.kpi-strip-card.is-funnel::before {
  background: #60a5fa;
}

.kpi-content {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.kpi-icon {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  font-size: 14px;
  color: #2563eb;
  background: rgba(37, 99, 235, 0.1);
}

.kpi-icon.kpi-gmv,
.kpi-icon.kpi-orders,
.kpi-icon.kpi-conversion,
.kpi-icon.kpi-traffic,
.kpi-icon.kpi-aov,
.kpi-icon.kpi-attach,
.kpi-icon.kpi-labor {
  background: rgba(37, 99, 235, 0.1);
}

.kpi-info {
  flex: 1;
  min-width: 0;
}

.kpi-title-row {
  display: flex;
  align-items: center;
  min-width: 0;
  margin-bottom: 4px;
}

.kpi-help-trigger {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
  color: inherit;
  text-align: left;
}

.kpi-help-trigger:focus-visible {
  outline: 2px solid rgba(37, 99, 235, 0.35);
  outline-offset: 2px;
  border-radius: 6px;
}

.kpi-title {
  color: #7b8494;
  font-size: 11px;
  line-height: 1.25;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kpi-help-icon {
  flex: 0 0 auto;
  font-size: 12px;
  color: #94a3b8;
  transition: color 0.2s ease;
}

.kpi-help-trigger:hover .kpi-help-icon,
.kpi-help-trigger:focus-visible .kpi-help-icon,
.kpi-card.is-help-active .kpi-help-icon {
  color: #2563eb;
}

.kpi-card.is-help-active {
  border-color: rgba(59, 130, 246, 0.42);
  box-shadow: 0 12px 28px rgba(37, 99, 235, 0.12);
}

.kpi-value {
  color: #111827;
  font-size: 18px;
  font-weight: 700;
  letter-spacing: 0;
  line-height: 1.15;
  margin-bottom: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kpi-change {
  color: #9aa3b2;
  font-size: 10px;
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 15px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kpi-change.increase {
  color: #67c23a;
}

.kpi-change.decrease {
  color: #f56c6c;
}

.kpi-change.neutral {
  color: #909399;
}

/* ⚠️ 这一条必须放在**非 scoped** 样式块里（见文件末尾）：
      el-popover 默认 teleport 到 body，scoped 的 :deep() 需要一个带
      [data-v-xxx] 的祖先才匹配得到 ⇒ 写在 scoped 里是**失效**的。 */

.kpi-help-panel {
  color: #334155;
}

.kpi-help-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.kpi-help-panel__title {
  font-size: 14px;
  font-weight: 700;
  color: #0f172a;
}

.kpi-help-status {
  flex: 0 0 auto;
}

.kpi-help-row + .kpi-help-row {
  margin-top: 10px;
}

.kpi-help-label {
  margin-bottom: 4px;
  font-size: 11px;
  font-weight: 600;
  color: #64748b;
  letter-spacing: 0.02em;
}

.kpi-help-text {
  font-size: 12px;
  line-height: 1.55;
  color: #334155;
}

.overview-pair-section {
  margin-bottom: 18px;
}

.overview-pair-row,
.overview-half-table-row {
  row-gap: 16px;
}

.overview-rank-section :deep(.el-col) {
  display: flex;
}

.overview-pair-section :deep(.el-card__header) {
  padding: 10px 14px;
}

.overview-pair-section :deep(.el-card__body) {
  padding: 12px 14px;
}

.overview-pair-section :deep(.el-table .cell) {
  padding: 0 6px;
}

.overview-pair-section :deep(.el-table--small .el-table__cell) {
  padding: 5px 0;
}

.chart-card {
  border: none;
  border-radius: 12px;
  overflow: hidden;
}

.ranking-card {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
}

.ranking-card :deep(.el-card__body) {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.traffic-ranking-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-bottom: 8px;
}

.metric-header-with-tip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.metric-header-tip {
  font-size: 12px;
  color: #94a3b8;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
}

.header-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  row-gap: 6px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.chart-container {
  min-height: 0;
}

.target-progress-section {
  margin-bottom: 10px;
  padding: 10px 12px;
  background: #f8f9fa;
  border-radius: 8px;
}

.target-progress-item {
  width: 100%;
}

.target-label {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 8px;
}

.target-details {
  display: flex;
  justify-content: space-between;
  margin-top: 6px;
  font-size: 11px;
  color: #909399;
}

.comparison-table-container {
  padding: 2px 0;
}

.change-indicator {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}

.increase-icon {
  color: #67c23a;
}

.decrease-icon {
  color: #f56c6c;
}

.neutral-icon {
  color: #909399;
}

.change-indicator .increase {
  color: #67c23a;
}

.change-indicator .decrease {
  color: #f56c6c;
}

.change-indicator .neutral {
  color: #909399;
}

.highlight-positive {
  color: #67c23a;
  font-weight: 600;
}

.chart {
  width: 100%;
  height: 100%;
}

.racing-container,
.traffic-ranking-container {
  flex: 1;
  min-height: 720px;
  max-height: 720px;
  overflow: auto;
}

.racing-table {
  min-width: 762px;
}

.shop-display-cell {
  line-height: 1.4;
}

.shop-display-cell--unmatched {
  color: #e6a23c;
}

.shop-display-secondary {
  font-size: 12px;
  color: #909399;
}

.racing-achievement-cell {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 82px;
}

.racing-achievement-cell .el-progress {
  flex: 1;
}

.metric-negative {
  color: #f56c6c;
}

.metric-stack {
  display: inline-flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 1px;
  min-width: 0;
  line-height: 1.15;
  white-space: nowrap;
}

.metric-stack--achievement {
  align-items: flex-start;
  min-width: 58px;
}

.metric-previous-line {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  min-width: 0;
}

.metric-previous {
  color: #909399;
  font-size: 9px;
  line-height: 1.2;
}

.metric-previous--negative {
  color: #f56c6c;
}

.metric-missing {
  color: #e6a23c;
  border-bottom: 1px dotted currentColor;
  cursor: help;
}

.metric-delta {
  font-size: 10px;
  font-weight: 500;
  line-height: 1.2;
}

.metric-delta--positive {
  color: #67c23a;
}

.metric-delta--negative {
  color: #f56c6c;
}

.metric-delta--neutral {
  color: #909399;
}

.operational-metrics-grid {
  padding: 8px 0;
  display: grid;
  grid-template-columns: repeat(4, 1fr) 88px;
  grid-template-rows: auto auto;
  gap: 10px;
}

.metrics-row {
  display: contents;
}

.metrics-row .metric-item {
  margin-bottom: 0;
}

.operational-cost-breakdown {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  padding: 8px 10px;
  color: #606266;
  font-size: 12px;
  background: #f8f9fa;
  border-top: 1px solid #ebeef5;
}

.metric-item {
  padding: 10px;
  background: #f8f9fa;
  border-radius: 8px;
  text-align: center;
}

/* 经营结果：最右侧竖状，跨两行 */
.metric-item.metric-result-vertical {
  grid-column: 5;
  grid-row: 1 / -1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 100%;
}

.metric-label {
  font-size: 12px;
  color: #909399;
  margin-bottom: 6px;
}

.metric-value {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}

@media (max-width: 1200px) {
  .kpi-compact-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }

  .racing-container,
  .traffic-ranking-container {
    min-height: 600px;
    max-height: 600px;
  }

  .operational-metrics-grid {
    grid-template-columns: repeat(2, 1fr);
  }
  .metric-item.metric-result-vertical {
    grid-column: 1 / -1;
    grid-row: auto;
    min-height: auto;
  }
}

@media (max-width: 768px) {
  .kpi-filters {
    align-items: flex-start;
    flex-wrap: wrap;
  }

  .kpi-compact-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .operational-metrics-grid {
    grid-template-columns: 1fr;
  }

  .racing-container,
  .traffic-ranking-container {
    min-height: auto;
    max-height: none;
  }

  .metric-item.metric-result-vertical {
    grid-column: 1;
    grid-row: auto;
  }
}

@media (max-width: 360px) {
  .kpi-compact-grid {
    grid-template-columns: 1fr;
  }
}

.inventory-summary {
  margin-bottom: 20px;
  padding: 20px;
  background: #f8f9fa;
  border-radius: 8px;
}

.summary-item {
  text-align: center;
}

.summary-label {
  font-size: 14px;
  color: #909399;
  margin-bottom: 8px;
}

.summary-value {
  font-size: 24px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 4px;
}

.summary-value.danger {
  color: #f56c6c;
}

.summary-value.warning {
  color: #e6a23c;
}

.summary-ratio {
  font-size: 12px;
  color: #909399;
}

/* 汇总卡下方的口径说明：行数 / SKU 数 / 库龄不可算行数 */
.summary-footnote {
  margin-top: 10px;
  font-size: 12px;
  color: #909399;
}

.inventory-table {
  margin-top: 20px;
}

/* 响应式设计 */
@media (max-width: 768px) {
  .kpi-content {
    align-items: flex-start;
  }

  .kpi-icon {
    width: 28px;
    height: 28px;
    font-size: 14px;
  }

  .header-controls {
    flex-direction: column;
    gap: 8px;
  }
}
</style>

<style>
/* KPI 小问号弹层的外框样式。
   ⚠️ 必须是非 scoped：el-popover 默认 teleport 到 body，
      scoped 的 :deep() 需要一个带 [data-v-xxx] 的祖先才匹配得到 ⇒ 写在 scoped 里会失效。 */
.kpi-help-popover.el-popover {
  padding: 14px 16px;
  border: 1px solid rgba(148, 163, 184, 0.18);
  border-radius: 12px;
  box-shadow: 0 18px 40px rgba(15, 23, 42, 0.14);
}
</style>