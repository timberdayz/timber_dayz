# Metric Status

| metric | status | allowed_in_meeting | reason | owner |
|---|---|---|---|---|
| gmv | stable | yes | 数据源稳定、经营含义明确 | data |
| order_count | stable | yes | 数据源稳定 | data |
| traffic | stable | yes | 当前业务概览与 mart 层口径稳定 | data |
| conversion_rate | stable | yes | 系统统一按订单数 / 访客数计算 | data |
| avg_order_value | stable | yes | 系统统一按 GMV / 订单数计算 | data |
| profit | stable | yes | 可用，但引用时需说明来源模块 | finance |
| estimated_gross_profit | stable | yes | 经营指标模块可用 | finance |
| monthly_target | stable | yes | A 类目标表支持 | ops |
| monthly_total_achieved | stable | yes | 经营指标模块已承接 | ops |
| monthly_achievement_rate | stable | yes | 目标达成逻辑清晰 | ops |
| time_gap | stable | yes | 时间进度与达成率逻辑清晰 | ops |
| inventory_total_value | stable | yes | 库存汇总可用 | ops |
| deep_stagnant_value | stable | yes | 距上次进货≥180天的压资金额 | ops |
| mid_stagnant_value | stable | yes | 距上次进货90~180天的压资金额 | ops |
| backlog_ratio | stable | yes | 滞销货值占总货值比例 | ops |
| clearance_priority_score | stable | yes | 清理排序逻辑已稳定 | ops |
| checklist_dos_sales30 | observe | conditional | 分母只在行被写入时刷新，增量下不新鲜；**降级为参考值，不作判定依据** | ops |
| checklist_dos_sales90 | observe | conditional | 同上；**判滞销本身不用 DOS** | ops |
| days_since_restock | stable | yes | 距上次进货天数：事件时刻，增量下始终准确；滞销与定价判据都用它 | ops |
| order_dos_sales30 | blocked | no | miaoshou 订单域未入库，无原料 | ops |
| order_dos_sales90 | blocked | no | miaoshou 订单域未入库，无原料 | ops |
| attach_rate | observe | conditional | 部分模块稳定，跨模块判断仍需谨慎 | ops |
| labor_efficiency | blocked | no | 当前系统返回固定 0 | ops |
| roas | blocked | no | 尚未形成统一系统口径 | marketing |
| mer | blocked | no | 尚未形成统一系统口径 | marketing |
| repurchase_rate | blocked | no | 尚未形成统一系统口径 | crm |
| hero_sku_ratio | blocked | no | 尚未形成统一系统口径 | founder |
| break_even_roi | observe | conditional | 成本不全时**算不出来**（缺输入不给乐观值）；平台后台没有这个口径 | finance |
| suggested_roi | observe | conditional | 保本ROI × (1+安全边际20%) 并按平台可填上限封顶；依赖保本ROI，成本不全时同样不可用 | finance |
| advertising_contribution_margin_rate | observe | conditional | 广告前利润 ÷ 商家实收；与平台报表毛利率口径不同，横向比较必须说明来源 | finance |
| target_roi | observe | conditional | **手填**的平台投放目标，无自动采集；它是意图不是实测 | marketing |
| platform_reported_roi | observe | conditional | **手抄**的平台实测 ROI，含自然/达人归因 ⇒「达标」≠「赚钱」；归因放大系数拿不到，只提示不给数字 | marketing |
| profit_basis_amount | stable | yes | 店铺经营利润：订单利润 − 费用管理该店当月成本（**不含人力成本**）；**实时算**，不读快照行 | finance |
| employee_allocation_amount | stable | yes | 只取提成后金额（绩效工资 + 提成）；**不含提成前人力成本**（底薪等改走「当月总成本」的底薪合计），口径为人力成本分摊表 | finance |
| monthly_total_cost | stable | yes | 当月总成本 = 费用合计 + 底薪合计 + 提成合计 + 绩效工资合计；真源 `backend/services/monthly_cost_summary_service.py` | finance |
| company_profit | stable | yes | 公司利润 = Σ店铺经营利润 − 底薪 − 提成 − 绩效工资；恒等式「Σ订单利润 − 当月总成本 = 公司利润」当场自检 | finance |
| manual_adjustment_amount | stable | yes | 人工调整项表汇总，带符号（正数减少公司留存） | finance |
| company_retained_amount | stable | yes | 看板聚合层只读汇总：净利润 − 员工侧分配额 − 人工调整额 | finance |
| allocation_ratio | stable | yes | 看板聚合层：(员工侧分配额 + 人工调整额) ÷ 净利润；净利润 ≤ 0 时无意义 | finance |
| over_allocation_flag | stable | yes | 看板聚合层告警标记：公司留存 < 0 或分配占比 > 1；只读提示，不阻断流程 | finance |
| commission_amount | stable | yes | 员工提成 = max(店铺可分配利润, 0) × 归属提成比；**零系数**（赛马评级与绩效分数都不参与提成金额） | finance |
| performance_salary_amount | stable | yes | 绩效工资 = 绩效包金额 × 绩效分数档位系数；**纯个人**，与店铺排名无关 | finance |
| performance_score_coefficient | stable | yes | 绩效分数档位系数（≥90→1.2 / ≥80→1.0 / ≥70→0.9 / ≥60→0.8 / <60→0.5）；只影响绩效工资 | finance |
| ranking_coefficient | stable | yes | 赛马评级系数（店铺名次档位）；**不参与任何金额**，只做考核、预警与展示 | finance |
| period_change_rate | stable | yes | 环比变化率；**上期 ≤ 0 不给百分比**，只给状态结论与绝对额；真源 `backend/services/period_change_caliber.py` | data |
| point_change | stable | yes | 百分点变化（比率型指标用）；任何基期下都成立，无需负基期特殊处理 | data |
