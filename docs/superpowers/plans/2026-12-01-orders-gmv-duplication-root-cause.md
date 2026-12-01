# 订单域 GMV 虚高根因分析（生产实测，2026-12-01）

> **状态**：根因已定位，**修复口径待业务拍板**（去重放在哪一层、以哪一次采集为准）。
> **不是 v7.42.0 引入的**：v7.42.0 只给妙手订单采集加了「切到『订单&产品』维度」这一步，
> 与本问题无因果关系（见 §4 的归因对照）。
> 台账指针：`docs/superpowers/plans/STATUS.md` →「已知未落地项」节。

---

## 1. 结论（一句话）

**生产看板的 GMV 虚高 +27.9%**，根因是**同一个订单被重复采集并以两行落库**，
而 `mart.shop_month_kpi` 在**同一张源表**上混用了「行级 `SUM`」与「`COUNT(DISTINCT order_id)`」
两种口径 ⇒ **订单数是对的，金额是错的**。

---

## 2. 生产实测（只读核验，`deploy@134.175.222.171`）

### 2.1 三层 GMV 分解（`semantic.fact_orders_atomic`，`granularity='monthly'`）

| 口径 | 含义 | shopee | tiktok | 合计 |
|---|---|---:|---:|---:|
| **L0** | 行级 `SUM`（当前 KPI 实际累加的口径） | 2,296,750.98 | 474,044.35 | **2,770,795.33** |
| **L1** | 折叠 `(order_id, sku_id)` 重复行后 | 1,964,095.99 | 385,381.97 | 2,349,477.96 |
| **L2** | 每单只留一行（真值口径） | 1,812,474.28 | 346,371.33 | **2,158,845.61** |

⇒ **L0 / L2 = 1.2835 ⇒ 虚高 +28.35%**（L0/L2）。

### 2.2 看板层实际显示的数（`mart.shop_month_kpi`）

| platform_code | KPI 行数 | `SUM(gmv)` | `SUM(order_count)` |
|---|---:|---:|---:|
| shopee | 136 | 2,296,750.98 | 27,594 |
| tiktok | 76 | 463,367.29 | 4,574 |
| **合计** | **212** | **2,760,118.27** | **32,168** |

对照去重真值 2,158,583.13 ⇒ **看板 GMV 虚高 +27.87%**。

> ⚠️ **决定性对照**：同一张表里 `order_count` 的合计 = 27,594 + 4,574 = **32,168**，
> 恰好等于 `semantic.fact_orders_atomic` 里 **DISTINCT order_id 的个数**（32,168）。
> ⇒ **订单数已去重，金额没去重**。同一视图、同一批源行、两种口径，这就是根因所在的形状。

### 2.3 行粒度（源表 `b_class.fact_*_orders_monthly`）

| 表 | 行数 | 不同订单 | 不同 (订单, SKU_ID) | 行/订单 |
|---|---:|---:|---:|---:|
| `fact_tiktok_orders_monthly` | 6,202 | 3,110 | 3,110 | **2.00** |
| `fact_shopee_orders_monthly` | 33,898 | 15,863 | 15,863 | **2.14** |

⇒ **不同 (订单, SKU) 组合数 == 不同订单数** ⇒ 绝大多数订单只有 **1 个 SKU**，
行数翻倍**不是**「一单多 SKU」造成的，而是**同一 (订单, SKU) 落了两行**。

---

## 3. 机制（生产实证，非推断）

### 3.1 直接证据

```sql
-- 同一订单、同一金额、两个采集时点、订单状态不同
platform_code | order_id          | order_status | paid_amount | ingest_timestamp
shopee       | 260606B16H7PS7    | 已完成        | 27.88       | 2026-07-07 10:06:08+00
shopee       | 260606B16H7PS7    | 已发货        | 27.88       | 2026-10-13 08:30:52+00
shopee       | 260606CSK096HQ    | 已完成        | 197.22      | 2026-07-07 10:06:08+00
shopee       | 260606CSK096HQ    | 退款中        | 197.22      | 2026-10-13 08:30:52+00
```

⇒ **同一订单在 2026-07-07 与 2026-10-13 被采了两次**（妙手导出时间窗重叠），
两次之间 `订单状态` 变了 ⇒ `data_hash` 不同 ⇒ 被当作**两条不同的行**插入 ⇒ 金额被累加两次。

### 3.2 重复组的差异字段画像

| platform | 重复组数 | `订单状态` 不同 | `paid_amount` 不同 | `profit` 不同 | `data_hash` 不同 | 仅利润不同 |
|---|---:|---:|---:|---:|---:|---:|
| shopee | 4,827 | 716 | **0** | 3,490 | 4,827 | 3,858 |
| tiktok | 1,178 | 95 | 195 | 367 | 1,025 | 928 |

⇒ shopee 的重复组**金额完全相同**（0 组金额不同）⇒ 纯重复累加；
tiktok 有 195 组金额也不同（上游金额本身漂移）。

### 3.3 根因所在的视图定义

`sql/mart/shop_month_kpi.sql`：

```sql
FROM semantic.fact_orders_monthly_atomic
GROUP BY date_trunc('month', metric_date)::date, platform_code, shop_id
```

| 指标 | 写法 | 是否去重 |
|---|---|---|
| `gmv` | `SUM(paid_amount)` | ❌ 行级 |
| `total_items` | `SUM(product_quantity)` | ❌ 行级 |
| `profit` | `SUM(profit)` | ❌ 行级 |
| `order_count` | `COUNT(DISTINCT order_id)` | ✅ 去重 |

⇒ **同一张含重复行的源表上，一半指标去重、一半不去重** ⇒ 金额类指标被重复累加，
而**连带率 / 转化率等用 `order_count` 算的指标不受影响**（这也解释了为什么此前没被发现：
订单数、转化率、连带率看起来都正常）。

> 生产 `product_quantity` 的行级合计 vs 按单去重合计：shopee 37,146 vs 30,086、tiktok 6,329 vs 4,656
> ⇒ 件数同样被重复累加，`total_items` / `avg_order_value` 亦受影响。

---

## 4. 与 v7.42.0（切「订单&产品」维度）的关系：**无因果**

用同一平台、同一采集方式在**维度切换前后**各一次真实导出做对照：

| | 2026-11-14（旧组件） | 2026-12-01（新组件，切维度后） | 列集是否相同 |
|---|---|---|---|
| TikTok | 186 列 | 186 列 | ✅ 列数相同 |
| Shopee | 89 列 | 89 列 | ✅ **逐列全等** |

关键归因点：**11-14 那次旧组件采集本来就在 `orderAndItem` 维度**
（导出里 `产品ID` / `平台SKU` / `SKU ID` 都有值）⇒ 两次是**同维度**对照
⇒ 切维度**没有改变导出列集**。

而重复采集的两个时点（2026-07-07 / 2026-10-13）**都早于 v7.42.0** ⇒ 本问题早于本次发布即已存在。

---

## 5. 修复口径：三个候选，**待业务拍板**

| 方案 | 做法 | 优点 | 风险 |
|---|---|---|---|
| **A. 入库层只留最新行** | 入库时对 `(order_id, sku_id)` 只保留 `ingest_timestamp` 最新的一行 | 根治；下游全部受益 | **会丢掉历史状态轨迹**；需决定「最新」是否总对（退款/撤销场景可能相反） |
| **B. 语义/视图层先折叠再聚合** | `mart` 聚合前先按 `(order_id, sku_id)` 取最新行 | 不动历史事实；可回退 | 只修 `mart` 一处，其他消费者仍会看到重复行 |
| **C. 只调 `mart.shop_month_kpi` 的三个 SUM** | 在视图里改成去重聚合 | 改动最小、见效最快 | 治标；`total_items`/`profit` 之外还有别的消费者要逐个排查 |

**需要业务回答的核心问题**：
1. 同一订单多次采集，**以哪一次为准**（最新？状态最"终态"的那次？金额最大/最小的那次？）
2. 同一订单的**状态轨迹**（已完成 → 退款中）是否要留档？留的话，历史事实表不能物理去重，
   只能「标记当前有效行」并让聚合层只认它。
3. 看板 GMV 口径变更后，**历史月份的数字要不要重算**？重算意味着历史报表数字会变。

---

## 6. 复现方式（只读）

```powershell
ssh -i "$env:USERPROFILE\.ssh\github_actions_deploy" -o BatchMode=yes `
  deploy@134.175.222.171 "<只读 SQL>"
```

关键查询（生产只读，已验证）：

```sql
-- 看板 GMV vs 去重真值
WITH b AS (
  SELECT platform_code, order_id, paid_amount, ingest_timestamp,
         ROW_NUMBER() OVER (PARTITION BY platform_code, order_id ORDER BY ingest_timestamp DESC) rn
  FROM semantic.fact_orders_atomic
  WHERE granularity='monthly' AND data_domain='orders')
SELECT platform_code, SUM(paid_amount) AS L0,
       SUM(paid_amount) FILTER (WHERE rn=1) AS L2
FROM b GROUP BY 1;

-- 重复组与差异字段
WITH b AS (
  SELECT platform_code, order_id, COALESCE(sku_id::text,'') sku,
         order_status, paid_amount, profit, data_hash, ingest_timestamp
  FROM semantic.fact_orders_atomic
  WHERE granularity='monthly' AND data_domain='orders')
SELECT platform_code, order_id, sku,
       count(*) n, count(DISTINCT order_status) ns, count(DISTINCT paid_amount) np
FROM b GROUP BY 1,2,3 HAVING count(*)>1;
```

---

## 7. 相关真源

| 内容 | 位置 |
|---|---|
| KPI 视图定义（口径混用点） | `sql/mart/shop_month_kpi.sql` |
| 语义层订单视图 | `sql/semantic/orders_atomic.sql` / `orders_monthly_atomic_mv.sql` |
| 金额别名表（币种口径纪律） | `sql/semantic/semantic_alias_registry.sql` + `backend/services/semantic_field_registry.py` |
| 采集模板去重字段（tiktok/shopee 的 `deduplication_fields`） | `templates/definitions/{tiktok,shopee}__orders__daily.json` |
| 去重字段与核心字段一致性守护 | `backend/tests/data_pipeline/test_core_fields_hash_consistency.py` |
