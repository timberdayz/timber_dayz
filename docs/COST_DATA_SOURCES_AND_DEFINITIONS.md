# 成本数据来源与口径定义

## 业务概览当前口径补充

- 核心 KPI：来源为 PostgreSQL-first Dashboard 链路。公司/平台汇总读取 `api.business_overview_kpi_module` 或平台 mart；带 `shop_id` 时读取 `mart.shop_day_kpi`、`mart.shop_week_kpi`、`mart.shop_month_kpi` 并按 `platform_code + shop_id` 过滤。
- KPI 环比：后端按当前粒度自动取上一日、上一周或上一月，返回 `*_change` 字段；公式为 `(current - previous) * 100 / previous`，上一周期为空或为 0 时返回空值。
- 经营指标：月度达成、毛利来自 `mart.shop_month_kpi`；销售目标来自 `a_class.sales_targets_a`，唯一口径为 `platform_code + 店铺ID + 年月`；运营费用来自 `a_class.operating_costs`，按同一平台/店铺/月口径关联。
- 边界：利润缺失仍按现有 KPI 空周期约定处理，不新增“利润数据缺失”状态；费用管理不新增完整性状态机，部分费用缺失时仍按已录入费用计算经营结果。


本文档为「成本数据来源与口径梳理」变更的权威交付物，明确 A 类与 B 类成本的包含项、数据来源、汇总方式及总成本与各比率的计算公式，供年度数据总结、按店铺下钻、趋势图等成本相关实现与验收使用。  
**与字段映射辞典及 `backend/services/field_mapping/standard_fields.py` 中 ORDER_COST_FIELDS 列名保持一致。**

---

## 1. GMV 口径

- **GMV**：本系统成本相关比率均采用 Orders Model 的 **paid_amount（实付金额）** 汇总，与年度数据总结一致。
- **比率分母为 0 时**：展示 **N/A** 或 **「-」**，不展示数值。

---

## 2. A 类成本：定义、项与来源

### 2.1 定义

A 类数据为「用户配置/主数据」，成本侧即**经营成本（运营成本）**，用于按店铺/按年月的人工填报或预估。

### 2.2 包含项与表结构

#### a_class.operating_costs（A 类唯一数据源）

**总成本中的 A 类运营成本仅来自本表**。当前费用管理链路中，相关人工录入列的业务语义已统一为**营销费用**，不再作为正式员工工资录入入口。正式员工工资仅通过工资单链路计算与结算。物理列名迁移完成后，ORM 与数据库列均统一使用 `marketing_fee` / “营销费用”。新增的“人力费用”用于店铺经营成本手工分摊，不从 HR 工资单自动汇总，也不影响个人收入。

| 库表列名（中文） | ORM 属性名 | 类型 | 含义 |
|-----------------|------------|------|------|
| id | id | bigint | 主键 |
| 店铺ID | shop_id | varchar(256) | 平台内店铺标识 |
| platform_code | platform_code | varchar(32) | 平台编码，费用归属的显式维度键 |
| 年月 | year_month | varchar(7) | 年月，格式 YYYY-MM |
| 租金 | rent | numeric(15,2) | 租金 |
| 营销费用 | marketing_fee | numeric(15,2) | 营销费用 |
| 水电费 | utilities | numeric(15,2) | 水电费 |
| AI Token费用 | ai_token_cost | numeric(15,2) | AI Token费用 |
| 人力费用 | labor_cost | numeric(15,2) | 人力费用，店铺经营成本手工分摊 |
| 其他成本 | other_costs | numeric(15,2) | 其他成本 |
| 成本合计 | total_cost | numeric(15,2) | 六类费用合计 |
| 备注 | note | text | 备注 |
| 附件 | attachments | jsonb | 附件列表 |
| 是否锁定 | locked | boolean | 月度锁定标记 |
| 创建时间 | created_at | timestamp | 创建时间 |
| 更新时间 | updated_at | timestamp | 更新时间 |

- **单条运营成本** = 租金 + 营销费用 + 水电费 + AI Token费用 + 人力费用 + 其他成本。
- **唯一约束**：`(platform_code, 店铺ID, 年月)`，名称 `uq_operating_costs_a_platform_shop_month`。
- **索引**：`ix_operating_costs_a_shop`(店铺ID)、`ix_operating_costs_a_platform_shop`(platform_code, 店铺ID)、`ix_operating_costs_a_month`(年月)、`ix_operating_costs_locked`(是否锁定)。
- **表位置**：`modules/core/db/schema.py` 中 `OperatingCost`，schema 为 `a_class`。
- **扩展原则（方案 B）**：费用应尽可能**按科目明确列示**，不全部塞入「其他成本」。后续可通过表结构扩展增加明确列（如广告费、行政费等），由单独变更（如「扩展 operating_costs 费用科目」）实现：迁移加列、费用管理 API/前端增加录入项，总成本公式仍为「operating_costs 所有成本列之和」。

#### fact_expenses_month（不纳入总成本）

- **定位**：月度费用事实表，按 period_month、expense_type、成本中心等记录实际发生的费用；**不参与总成本计算**，仅作费用留档或未来分摊/财务明细等用途，避免与 operating_costs 重复定义。
- **period_month**：格式与 `dim_fiscal_calendar.period_code` 一致（如 YYYY-MM）。**base_amt** 为人民币（CNY），供留档或分摊参考。
- **与总成本的关系**：**结论：不纳入总成本。** A 类运营成本仅来自 operating_costs；fact_expenses_month 不并入总成本。

### 2.3 录入入口与汇总方式

- **operating_costs**：来自**费用管理**功能。
  - API：`/api/expenses`（GET/POST/PUT/DELETE 等，见 `backend/routers/expense_management.py`）。
  - 前端：费用管理页，用户按「platform_code + 店铺ID + 年月」录入或导入。
- **汇总方式**：
  - **按周期**：按「年月」汇总 operating_costs **所有成本列之和**（当前为六列：租金、营销费用、水电费、AI Token费用、人力费用、其他成本）。
  - **按店铺**：按 `platform_code + 店铺ID` 汇总上述金额。按店铺下钻时，A 类与订单侧店铺口径一致方案见第 5 节。

### 2.3.1 店铺范围与分摊口径（2026-11-28 确认）

- **可见店铺**：以 `core.shop_accounts`（`enabled` + `business_role = 'operating_store'`）为权威 SSOT；`core.dim_shops.is_active` 是派生副本，不得作为显示依据。
- **显示规则**：当月有费用记录的店一律显示（已停用的加「已停用」标注）；空白行只给在营店；已停用店不参与快速拆分。
- **分摊范围**：快速拆分支持「全部在营店铺 / 仅 Shopee / 仅 TikTok / 按主账号」，分摊只作用于范围内的在营店铺，范围外的既有金额不被清零。
- **分组维度**：展示按平台（一级）→ 主账号 `main_account_id`（二级）分组；分组只影响展示与操作范围，**不改行的归属口径**（唯一约束仍为 `platform_code + shop_id + year_month`）。
- **历史占位行**：2026-06~12 的「纯占位行」（除人力费外全 0、无备注无附件）已由迁移 `current_schema_20261246_cleanup_expense_placeholder_rows` 软删；这使 2026-06/09/11/12 的看板成本变为缺失（`--`），属刻意结果（人力成本应由工资单链路提供）。
- **用户侧「备注 / 附件」字段已退役（2026-11-28）**：实测 233 行里 113 行有 `remark`，**全部**是占位行清理迁移写下的批次标记（`[占位行清理 2026-11-28]`），人工写的 **0 条**；有附件的行同样 **0 条**。⇒ 前端不再展示/录入备注与附件。
- **`remark` 列转为系统所有（2026-11-28）**：`a_class.operating_costs.remark` 不再是用户字段，只承载**批次标记**（由迁移写入、由 `POST /expenses/{id}/restore` 按前缀清除）。后端**不再用客户端的 `note` 覆盖它**（否则批次溯源会被随手抹掉）。
- **软删行不得被普通保存静默复活（2026-11-28）**：`ON CONFLICT DO UPDATE` 不会重置 `deleted_at`，对已软删行写入会「保存成功但行不可见」。⇒ `POST /expenses` 先探测同键软删行，命中则返回 400；**复活只能走恢复路由**（前端带二次确认）。

---

## 3. B 类成本：定义、项与来源

> ⚠ **口径提醒（2026-11-28）**：本节描述的是**B 类业务事实本身**（妙手导出里
> 有哪些列、各列什么含义），这部分**仍然有效**。
>
> 但**不要**据此推断「系统里有这么一套 B 类成本计算」——
> 2026-04 曾据此做过一个「B类成本分析」页面（见
> [已下线的设计稿](</F:/Vscode/python_programme/AI_code/xihong_erp/docs/superpowers/specs/2026-04-04-b-class-cost-analysis-design.md>)），
> 它自己拿 8 个源列重算了一套成本，结果**与系统真实利润口径不一致**
> （实测推算利润是妙手口径的 2~4 倍），且无任何消费方，已于 2026-11-28 下线。
>
> **系统当前唯一的利润口径是妙手「利润(RMB)」列**（§1 + §3.2），
> 本节 §3.4/§3.5 的「6 项平台费用」与「双总费用列」只作为**列含义说明**保留，
> 不构成系统里任何一处计算的依据。

### 3.1 定义

B 类数据为「业务发生数据」，成本侧即**与订单/商品直接相关的成本**。订单数据来自**妙手 ERP 导出**，各店铺对 orders 数据域已授权，导出含详细费用明细（如 TikTok/Shopee 的商家运费、平台扣费、仓库操作费等）。

### 3.2 五个核心字段（跨平台统一口径）

| 含义 | 导出列名（示例） | Orders 模型列名 | 说明 |
|------|------------------|-----------------|------|
| 采购金额 | 采购价、采购金额 | purchase_amount | 货物实际采购成本（COGS） |
| 利润 | 利润 | profit | 实际销售额 − 采购成本 − 各种仓库/平台扣费 = 毛利润；模型已有 |
| 订单原始金额/产品折后价格 | Shopee: 订单原始金额；TikTok: 产品折后价格/产品折后金额 | order_original_amount | 我们给完折扣后消费者看到的商品售价；需 COALESCE 多平台键名 |
| 实付金额/买家实付金额 | 实付金额、买家实付金额 | paid_amount | 买家在用完平台券等之后最终支付金额；模型已有 |
| 仓库操作费 | 仓库操作费 | warehouse_operation_fee | 第三方仓库贴单等费用，非平台计费 |

### 3.3 恒等式

- **订单原始金额 − (采购金额 + 利润) = 各种成本**  
- **各种成本 = 仓库操作费 + 平台费用**

### 3.4 平台费用分项（6 项，英文列名）

| 含义 | Orders 模型列名 |
|------|-----------------|
| 运费 | shipping_fee |
| 推广费 | promotion_fee |
| 平台佣金 | platform_commission |
| 平台扣费 | platform_deduction_fee |
| 代金券 | platform_voucher |
| 服务费 | platform_service_fee |

### 3.5 平台费用双总费用列（校验与可见管理）

- **平台总费用_倒推**（`platform_total_cost_derived`）  
  **= 订单原始金额 − 采购金额 − 利润 − 仓库操作费**  
  理由：仓库操作费属**第三方**仓库成本，平台属**第二方**，只有减去仓库操作费后才能倒推出纯平台费用。

- **平台总费用_分项合计**（`platform_total_cost_itemized`）  
  **= 运费 + 推广费 + 平台佣金 + 平台扣费 + 代金券 + 服务费**  
  与倒推值比对可校验 raw_data 映射与计算是否正确。

### 3.6 数据来源

- **订单事实表**：`b_class.fact_*_orders_{daily|weekly|monthly}` 的 `raw_data`（JSONB）。各平台（含 Shopee、TikTok、Miaoshou）成本相关**导出列名**与 **raw_data 键名**以实际妙手导出及字段映射为准；标准英文列名与 field_code 见本文档及 `field_mapping_dictionary`（data_domain=orders）、`ORDER_COST_FIELDS`。若某平台暂无成本列，在实现时标注「暂无」或「待补充」。
- **Orders Model**（`sql/metabase_models/orders_model.sql`）：
  - **当前输出列**（与成本/利润相关）：sales_amount、paid_amount、product_original_price、estimated_settlement_amount、profit 等；**未**输出采购金额、仓库操作费、平台费用分项及双总费用列。
  - **建议新增列**：purchase_amount、order_original_amount、warehouse_operation_fee、shipping_fee、promotion_fee、platform_commission、platform_deduction_fee、platform_voucher、platform_service_fee、platform_total_cost_derived、platform_total_cost_itemized（由后续变更「Orders Model 成本列扩展」实现）。
- **库存/产品**：若有 unit_cost，可作为 COGS 备选数据源。

#### 3.6.1 各平台 raw_data 键名约定（速查）

下表为字段映射辞典中与成本相关的 synonyms / platform_synonyms，供 Orders 模型或采集映射时 COALESCE 取数参考；**最终以实际 `b_class.fact_*_orders_*` 的 raw_data 及采集/字段映射配置为准。**

| 标准列名 | Shopee 常见键名 | TikTok 常见键名 | Miaoshou | 备注 |
|----------|-----------------|----------------|----------|------|
| purchase_amount | 采购金额、采购价 | 采购价 | 待补充 | 辞典 synonyms：采购金额、采购价、cogs、产品成本 |
| order_original_amount | 订单原始金额 | 产品折后价格、产品折后金额 | 待补充 | 辞典 synonyms：产品原价等 |
| warehouse_operation_fee | 仓库操作费、贴单费 | 仓库操作费、贴单费 | 待补充 | 两平台导出列名通常一致 |
| shipping_fee | 运费、商家运费等 | 运费等 | 待补充 | 与 ORDER_FIELDS 共用 |
| promotion_fee | 推广费、平台推广费 | 推广费 | 待补充 | 辞典：营销推广费 |
| platform_commission | 平台佣金、佣金 | 平台佣金、TikTok Shop平台佣金 | 待补充 | — |
| platform_deduction_fee | 平台扣费、平台扣款 | 平台扣费、TikTok Shop平台扣费 | 待补充 | — |
| platform_voucher | 代金券、平台代金券 | 代金券、平台优惠券 | 待补充 | — |
| platform_service_fee | 服务费、平台服务费 | 服务费、TikTok Shop平台服务费 | 待补充 | — |

实现时：某平台若尚无成本列，在 orders_model 或配置中标注「暂无」或「待补充」；键名以实际上传后的 raw_data 键为准，上表仅作默认映射参考。

### 3.7 COGS 取数顺序

1. **优先**：订单成本字段「采购金额」/`purchase_amount`（若 raw_data 存在且已映射）。
2. **备选**：GMV − 利润（仅当利润口径与业务一致时）；或库存/产品的 unit_cost 通过订单行关联得到 COGS。

---

## 4. 总成本口径与比率公式

- **总成本** = **A 类运营成本（仅来自 a_class.operating_costs，人工填报，按周期/按店铺汇总所有成本列之和）** + **B 类订单成本（系统采集：采购金额 + 仓库操作费 + 平台费用，按周期/按店铺汇总）**。  
  fact_expenses_month 不纳入总成本。年度数据总结等模块中的「货款成本」或「订单成本」均指本梳理中的 **B 类订单成本**（采购金额 + 仓库操作费 + 平台费用），与上述公式一致。

- **成本产出比** = 总成本 / GMV  
- **ROI** = (GMV − 总成本) / 总成本  
- **毛利率** = (GMV − COGS) / GMV；COGS 即 B 类采购金额（或 GMV−利润 若利润口径一致）  
- **净利率** = (GMV − 总成本) / GMV  

**GMV 口径**：paid_amount（实付金额）汇总。  
**比率边界**：分母为 0 时展示 N/A 或「-」。

**总成本汇总的币种与折算**：A 类 operating_costs 未在表结构上固定币种，通常按录入币种或默认 CNY 处理。B 类订单可能为多币种。总成本汇总的**展示币种**及 B 类多币种**折算规则**以系统现有多币种/财务约定为准（若有统一汇率表或折算配置则从其规定）；若未单独约定，建议以 **CNY** 汇总展示，折算来源见系统配置或财务文档。

---

## 5. 按店铺下钻：A 类与订单侧店铺口径一致方案

- **A 类**：`a_class.operating_costs.platform_code + 店铺ID`（即 ORM 的 `platform_code + shop_id`），与费用管理录入时的「平台 + 店铺」一致。
- **订单侧**：Orders 及事实表使用 `platform_code`、`shop_id`（或组合 `platform_code + shop_id`）标识店铺。
- **JOIN 一致方案**：按店铺下钻时，A 类与 B 类统一按 `platform_code + shop_id` 连接，不再依赖单字符串「店铺ID」猜测映射。成本聚合与年度按店铺接口实现时，必须同时使用平台和店铺两个维度，保证总成本、比率按店铺正确归属。
- **具体约定（add-orders-model-cost-and-annual-kpi 实现）**：  
  - **店铺键**：订单侧统一使用 `platform_code + shop_id` 作为 canonical 业务键；如需单字符串展示，可派生 `platform_code|shop_id`。  
  - **A 类与 B 类一致**：在费用管理录入运营成本时，`platform_code` 与 `店铺ID` 分列保存；后端按店铺汇总时按两个维度合并 A 类与 B 类。  
  - **实现位置**：`backend/services/annual_cost_aggregate.py` 中 `get_annual_cost_aggregate_by_shop()`；接口 `GET /api/dashboard/annual-summary/by-shop` 返回按 `shop_key` 的列表，每项含 total_cost_a、total_cost_b、total_cost、gmv、各比率。  
  - 若存在历史仅 `shop_id` 无 `platform_code` 的记录，必须先回填平台后再纳入业务概览经营费用链路。

---

## 6. 后续实现归属

- **Orders Model 成本列扩展**：在 `sql/metabase_models/orders_model.sql` 中新增上述建议列及 raw_data 映射、双总费用列计算公式，由后续变更实现。
- **年度模块成本落地**：KPI 成本聚合、按店铺 JOIN、趋势图数据等，依赖本梳理结论，在年度数据总结相关变更中实现。

---

**相关约定**：模型与 Question 中金额保留符号、解析约定、店铺别称与 shop_id 映射见 **`docs/AMOUNT_QUANTITY_PARSING_CONVENTION.md`**（变更 add-metabase-sql-retain-amount-sign）。

**文档版本**：与变更 `clarify-cost-data-sources` 一致。  
**字段映射**：B 类订单成本英文 field_code 已同步至 `scripts/init_field_mapping_dictionary.py` 与 `backend/services/field_mapping/standard_fields.py`（ORDER_COST_FIELDS），本文档列名与之一致。
