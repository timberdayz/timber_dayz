import pytest

from backend.services.postgresql_dashboard_service import PostgresqlDashboardService


@pytest.mark.asyncio
async def test_dashboard_online_query_policy_forbids_raw_sources(monkeypatch):
    """
    This gate is intentionally broad: once a dashboard endpoint has a stable `api.*`
    read model, online request-time reads must not fall back to raw persistence or
    semantic atomic facts.
    """

    service = PostgresqlDashboardService()
    captured: list[str] = []

    async def fake_fetch_rows(query, params):
        captured.append(str(query))
        query_text = str(query)

        if "FROM api.business_overview_kpi_module" in query_text:
            return [
                {
                    "period_key": "2026-04-01",
                    "platform_code": "shopee",
                    "gmv": 100,
                    "order_count": 10,
                    "visitor_count": 200,
                    "conversion_rate": 5,
                    "avg_order_value": 10,
                    "attach_rate": 1.2,
                    "total_items": 12,
                    "profit": 30,
                }
            ]

        return []

    async def fake_fetch_rows_with_statement_timeout(query, params, *_args, **_kwargs):
        return await fake_fetch_rows(query, params)

    async def fake_load_active_employee_count(_period_key):
        return 0

    async def fake_load_active_policies(_session):
        return [
            {"min_restock_days": 0, "tier_label": "日常"},
            {"min_restock_days": 60, "tier_label": "库龄≥60天"},
            {"min_restock_days": 90, "tier_label": "库龄≥90天"},
            {"min_restock_days": 120, "tier_label": "库龄≥120天"},
        ]

    async def fake_load_backlog_rows(_session):
        return []

    monkeypatch.setattr(service, "_fetch_rows", fake_fetch_rows)
    monkeypatch.setattr(
        service,
        "_fetch_rows_with_statement_timeout",
        fake_fetch_rows_with_statement_timeout,
    )
    monkeypatch.setattr(
        service, "_load_active_employee_count", fake_load_active_employee_count
    )
    # 积压走状态层事实视图（mart.inventory_backlog_current），不走 raw/semantic 源；
    # 这里替换掉取数与档位表读取，避免测试依赖真实库。
    monkeypatch.setattr(
        "backend.services.postgresql_dashboard_service.load_active_policies",
        fake_load_active_policies,
    )
    monkeypatch.setattr(
        "backend.services.postgresql_dashboard_service.load_backlog_rows",
        fake_load_backlog_rows,
    )

    # Business overview (homepage/secondary)
    await service.get_business_overview_kpi(month="2026-04-01", platform=None)
    await service.get_business_overview_comparison(
        granularity="monthly", target_date="2026-04-01", platform=None
    )
    await service.get_business_overview_operational_metrics(
        month="2026-04-01", platform=None
    )
    await service.get_business_overview_traffic_ranking(
        granularity="monthly", target_date="2026-04-01", dimension="pv", platform=None
    )
    # 2026-12-19：积压是当前状态指标，不再接受期间参数
    await service.get_business_overview_inventory_backlog(limit=20)

    forbidden = (
        "raw_data->>",
        "REGEXP_REPLACE",
        "FROM b_class.",
        "FROM semantic.fact_",
    )
    for query in captured:
        for token in forbidden:
            assert token not in query
