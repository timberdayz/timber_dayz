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

## 7. 数据清理执行记录（2026-12-01，业务拍板后执行）

业务口径决定：**不用看历史月份** —— 历史数据可删，不做历史重算。

### 7.1 删除范围与结果

| 位置 | 范围 | 删除行数 |
|---|---|---:|
| 本地 `localhost:15432` | 全部采集表 `granularity='monthly'` 的行（9 张有数据的表） | **74,435** |
| 云端 `134.175.222.171` | `b_class` / `cloud_b_class` 中 `metric_date < 2026-10-01` 的行（10 张表） | **78,424** |

- 本地保留：`b_class.fact_miaoshou_inventory_snapshot`（快照表，非 monthly 粒度，3,855 行）、
  `b_class.entity_aliases`（身份别名表，**不属采集数据，未动**）。
- 云端备份：`/opt/xihong_erp/backups/b_class_pre_oct_20261201_215448/b_class.dump`（29 MB，pg_dump 自定义格式）。
- 执行顺序：**先本地后云端**（本地是同步源，先清源，避免旧行被重新推上云）。
- 事后 `VACUUM (ANALYZE)` 全部 10 张表；磁盘 44G→44G（释放的 119 MB 是索引空间，VACUUM 不缩索引，属正常）。
- 视图刷新：走部署同款入口 `python3 /app/scripts/bootstrap_postgresql_dashboard.py`（在运行容器内 `docker exec`），
  `REFRESH_RC=0`，`module: all`、两个模块均 `ready`。

> ⚠️ 部署脚本用的 `docker-compose.deploy.yml` 与 `.env.cleaned` 都是**临时生成、结束即删**的，
> 事后无法照抄 compose 命令；改用 `docker exec` 在运行容器内执行同一脚本，镜像/环境/网络/DB 连接完全一致。

### 7.2 清理后的现状（云端实测）

| 项 | 清理前 | 清理后 |
|---|---|---|
| `semantic.fact_orders_atomic` | 40,100 行（2026-01-01 ~ 11-23） | **8,686 行**（2026-10-01 ~ 11-23） |
| `mart.shop_month_kpi` | 212 行（1 月 ~ 11 月） | **39 行**（10 月 ~ 11 月） |
| 看板 GMV 合计 | 2,760,118.27 | **566,932.02**（shopee 465,665.41 / tiktok 101,266.61） |

容器 7 个全 healthy，`/healthz/ready` = `v7.42.0` / `ready` / `database=connected` / `dashboard=ready`。

### 7.3 ⚠️ 清理**没有**根治：10–11 月的重复仍在

| platform | 重复组 | 涉及行 | `data_hash` 不同 | **`paid_amount` 不同** | `profit` 不同 | `订单状态` 不同 |
|---|---:|---:|---:|---:|---:|---:|
| shopee | 2,044 | 4,099 | 2,044 | **0** | 1,317 | 338 |
| tiktok | 529 | 1,058 | 376 | **195** | 367 | 95 |

⇒ shopee 的残留重复**金额完全相同**（纯重复累加）；tiktok 有 195 组金额也不同。

10–11 月窗口内的虚高（按订单去重真值比）：

| platform | 看板/行级 L0 | 去重真值 L2 | 虚高 |
|---|---:|---:|---:|
| shopee | 465,665.41 | 305,474.39 | **+52.44%** |
| tiktok | 111,943.67 | 51,085.01 | **+119.13%** |

⇒ **必须先修去重逻辑，再重新采集**；否则下一轮采集（导出窗口与 10–11 月重叠）会再次产生重复行，
云端刚清干净的表会重新变脏。

---

## 8. 相关真源

| 内容 | 位置 |
|---|---|
| KPI 视图定义（口径混用点） | `sql/mart/shop_month_kpi.sql` |
| 语义层订单视图 | `sql/semantic/orders_atomic.sql` / `orders_monthly_atomic_mv.sql` |
| 金额别名表（币种口径纪律） | `sql/semantic/semantic_alias_registry.sql` + `backend/services/semantic_field_registry.py` |
| 采集模板去重字段（tiktok/shopee 的 `deduplication_fields`） | `templates/definitions/{tiktok,shopee}__orders__daily.json` |
| 去重字段与核心字段一致性守护 | `backend/tests/data_pipeline/test_core_fields_hash_consistency.py` |

---

## 9. 修复落地：订单身份级去重（v7.43.0，2026-12-01）

### 9.1 关键机制发现：**不是「没去重」，是「去重键错了」**

`semantic.fact_orders_monthly_atomic_mv` **本来就有去重**：

```sql
ROW_NUMBER() OVER (
    PARTITION BY platform_code, COALESCE(shop_id, ''), data_hash
    ORDER BY ingest_timestamp DESC
)
```

但去重键是**内容指纹 `data_hash`** ⇒ 它只能拦住「内容完全一样」的重复行。
同一张订单被**再次采集**时，状态或金额变了 ⇒ 指纹也变了 ⇒ 拦不住
⇒ 同一张订单在事实表里留下 2~3 行 ⇒ 下游按行 `SUM(paid_amount)` 把同一笔成交
**加了两三遍**（而订单数用的是 `COUNT(DISTINCT order_id)`，所以订单数一直是准的）。

⇒ 修复 = **把去重键从「内容指纹」换成「订单身份 + 采集批次」**，而不是再加一层去重。

### 9.2 两个口径问题的定案（不再需要业务拍板）

| 问题 | 定案 | 依据 |
|---|---|---|
| 去重放在哪一层 | **语义层**：`semantic.fact_orders_atomic` / `fact_orders_monthly_atomic_mv` / BI 侧 `orders_model` | ① 同一个口径混用遍布 **6 个 mart 视图** + **6 个 api 模块** + **5 个 Metabase 题目**；只改 `mart.shop_month_kpi` 一个视图 ⇒ 另外 5 个看板继续虚高；② 入库层改键要动事实表唯一索引 + 云同步冲突键 + `cloud_b_class` 规范投影唯一索引 + 身份守卫，风险远大于收益；③ 语义层改一次 = 全部下游同时正确，原始采集轨迹仍留在 `b_class` 里可审计 |
| 以哪一次采集为准 | **最近一次采集**（平台现状优先） | 生产实证：tiktok 233 组重复单的较新一次是 `已发货 → 已关闭`、利润由 +7.60 变 −24.00（退款/关闭）⇒ 较新一次才是平台现状；「取最新」不依赖任何人工维护的状态优先级表 |

**为什么不选「入库层只留最新一行」**：那一层是唯一能杜绝重复行继续堆积的地方，
但本轮先在**读取口径**上收口（改动可回退、事实表一行不动），入库层收口留作 V2 议题。

### 9.3 采集批次号（唯一事实源，已存在）

云同步其实**已经**把采集批次号带上了，只是藏在 `raw_data` 里
（`backend/services/cloud_b_class_sync_service.py`：`build_sync_payload`）：

```python
if row.get("file_id") is not None:
    raw_payload["_cloud_sync_source_file_id"] = row.get("file_id")
...
payload["file_id"] = None      # 云端事实表的 file_id 列本身是 NULL（血缘指向本地）
```

⇒ 批次号 = **采集文件号**。取值三级回落（三处资产**逐字一致**，有守护测试）：

```sql
COALESCE(
    NULLIF(raw_data->>'_cloud_sync_source_file_id', ''),   -- 云端：同步内嵌的采集文件号
    NULLIF(file_id::text, ''),                            -- 本地：事实表 file_id
    'T' || to_char(
        date_trunc('minute', ingest_timestamp AT TIME ZONE 'UTC'),
        'YYYYMMDDHH24MI'
    )                                                   -- 兜底：入库时间分钟桶
) AS collection_batch_key
```

生产实测：云端 8686 行**全部**带批次号（0 缺失），10 个批次号 ↔ 10 次采集，一一对应；
用批次号去重与用时间分钟桶去重，算出的数字**完全一致**（互为交叉验证）。

### 9.4 落地的三处资产

| 资产 | 覆盖的下游 |
|---|---|
| `sql/semantic/orders_atomic.sql` | `semantic.fact_orders_atomic`（普通视图）→ `fact_orders_atomic_mv` → 日/周粒度 4 个 mart 视图 + 读 `fact_orders_atomic` 的 api 模块 |
| `sql/semantic/orders_monthly_atomic_mv.sql` | `semantic.fact_orders_monthly_atomic_mv` → 月/平台月粒度 4 个 mart 视图 |
| `sql/metabase_models/orders_model.sql` | BI 侧 `{{MODEL:Orders}}` → 业务概览 KPI / 店铺排行 / 对比 / HR 月度指标 |

规则（三处一致）：

1. 同一订单只保留**最近一次采集的那一批行**；
2. 保留「整批行」而不是「每单一行」：多 SKU 订单的每个 SKU 行都要留着，
   否则件数（连带率）会少算；订单级金额只在其中一行上有值（入库时已把同订单其余行置空）；
3. **没有订单号的行不参与**订单级去重（各自独立成行，必须全部保留）；
4. 哈希级去重**保留**（它拦的是另一类问题：内容完全一样的重复行）。

### 9.5 修复前后的数（生产只读实测，2026-12-01，10–11 月窗口）

| 口径 | shopee | tiktok | 合计 |
|---|---:|---:|---:|
| 修复前（看板现在显示的，行级求和） | 465,665.41 | 111,943.67 | **577,609.08** |
| 修复后（订单级去重，取最近一次采集的整批行） | **335,153.17** | **53,617.46** | **388,770.63** |
| 变化 | −28.0% | −52.1% | **−32.7%** |
| 订单数（修复前 / 修复后） | 4,757 / 4,757 | 783 / 783 | 5,540 / **5,540** |
| 件数（修复前 / 修复后） | 7,620 / 5,468 | 1,738 / 838 | 9,358 / 6,306 |

⇒ **订单数一个没变**（没丢订单），只是同一笔成交不再被加两遍。

### 9.6 ⚠️ 更正：旧文档里的「去重真值」本身低估了约 8%

§7.3 写的「去重真值 L2」（shopee 305,474.39 / tiktok 51,085.01）是用
「每单任取一行」算的 ⇒ 有可能取到**订单级金额被置空的那一行** ⇒ 金额被漏掉。
同一份生产数据下按不同取行规则各算一遍（只读实测）：

| 取行规则 | shopee | tiktok |
|---|---:|---:|
| 行级求和（看板现在显示） | 465,665.41 | 111,943.67 |
| 每单一行，取**最早**那次采集 | 335,120.24 | 53,640.42 |
| 每单一行，取**最近**那次采集 | 305,441.46 | 51,085.01 |
| 每单金额取 MAX | 335,153.17 | 53,661.35 |
| **保留最近一批整批行（本轮口径）** | **335,153.17** | **53,617.46** |

⇒ 本轮口径的真值 = **388,770.63**（比旧估算高约 8%）。这也解释了为什么
「每单一行」的旧估算**比本轮口径低**：它丢的是订单金额，不是重复。

### 9.7 本地可执行验证（合成数据，事务内回滚）

`temp/verify_dedup_local.py`：一个事务里塞入 6 行合成事实行 → 用**仓库里的真实资产**重建
`semantic.fact_orders_atomic` / `fact_orders_monthly_atomic_mv` / BI 模型 → 断言 → 整个事务回滚
（本地库无残留）。断言全部通过：

- 同一订单采两次（状态变了）⇒ 只留**最近一次**那一行，且状态取最新值；
- 多 SKU 订单两行都在、件数完整（3 件没少）；
- 没有订单号的行保留、金额照算；
- 三处资产都能在真实 PG 上建出来并跑通。

### 9.8 守护

`backend/tests/data_pipeline/test_orders_order_level_dedup.py`（6 例同步用例，已进 CI 根契约清单）：
批次口径表达式三处**逐字一致**、三处都有订单级去重、哈希级去重没被删、
无订单号分支还在、看板/接口层不许直接汇总原始事实表。
