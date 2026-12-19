from backend.services.data_pipeline.refresh_registry import (
    PIPELINE_DEPENDENCIES,
    SQL_TARGET_PATHS,
)


def test_refresh_registry_includes_remaining_dashboard_api_targets():
    expected_targets = {
        "api.business_overview_shop_racing_module",
        "api.business_overview_shop_racing_monthly_module",
        "api.business_overview_traffic_ranking_module",
        "api.business_overview_operational_metrics_module",
    }

    assert expected_targets.issubset(PIPELINE_DEPENDENCIES.keys())
    assert expected_targets.issubset(SQL_TARGET_PATHS.keys())


def test_refresh_registry_no_longer_registers_sunset_b_cost_analysis_targets():
    """B类成本分析模块已下线 ⇒ 它的 4 个视图必须从刷新登记里消失。

    〔2026-11-28 下线〕``expand_downstream_targets()`` 会自动展开全部**已登记**
    下游 ⇒ 登记不删，订单刷新会持续尝试重建已删除的视图。
    """
    sunset_targets = {
        "mart.b_cost_shop_month",
        "api.b_cost_analysis_shop_month_module",
        "api.b_cost_analysis_overview_module",
        "api.b_cost_analysis_order_detail_module",
    }

    assert not (sunset_targets & PIPELINE_DEPENDENCIES.keys())
    assert not (sunset_targets & SQL_TARGET_PATHS.keys())


def test_refresh_registry_includes_labor_cost_dashboard_pipeline():
    expected_targets = {
        "semantic.shop_month_other_operating_cost",
        "mart.shop_month_labor_cost",
        "api.business_overview_operational_metrics_module",
    }

    assert expected_targets.issubset(PIPELINE_DEPENDENCIES.keys())
    assert expected_targets.issubset(SQL_TARGET_PATHS.keys())
    assert (
        "semantic.shop_month_other_operating_cost"
        in PIPELINE_DEPENDENCIES["api.business_overview_operational_metrics_module"]
    )
    assert (
        "mart.shop_month_labor_cost"
        in PIPELINE_DEPENDENCIES["api.business_overview_operational_metrics_module"]
    )


def test_expand_downstream_targets_includes_all_order_dashboard_dependents():
    from backend.services.data_pipeline.refresh_registry import (
        expand_downstream_targets,
    )

    targets = expand_downstream_targets(
        [
            "semantic.fact_orders_atomic",
            "semantic.fact_orders_monthly_atomic_mv",
        ]
    )

    expected_targets = {
        "semantic.fact_orders_atomic",
        "semantic.fact_orders_monthly_atomic_mv",
        "semantic.fact_orders_monthly_atomic",
        "mart.shop_day_kpi",
        "mart.shop_week_kpi",
        "mart.shop_month_kpi",
        "mart.platform_day_kpi",
        "mart.platform_week_kpi",
        "mart.platform_month_kpi",
        "api.business_overview_kpi_module",
        "api.business_overview_comparison_module",
        "api.business_overview_comparison_platform_module",
        "api.business_overview_shop_racing_module",
        "api.business_overview_shop_racing_monthly_module",
        # 2026-11-04：滞销清理排名模块整体下线，订单域下游不再含
        # api.clearance_ranking_module；库存积压视图改由 inventory 域刷新。
    }

    assert expected_targets.issubset(set(targets))
    assert targets.index("semantic.fact_orders_atomic") < targets.index(
        "mart.platform_day_kpi"
    )
    assert targets.index("mart.platform_day_kpi") < targets.index(
        "api.business_overview_comparison_platform_module"
    )
    assert "mart.inventory_backlog_current" not in set(targets)


def test_resolve_refresh_targets_for_shopee_orders_monthly_expands_cascade_dependents():
    from backend.services.data_pipeline.refresh_registry import (
        resolve_refresh_targets_for_source_table,
    )

    targets = resolve_refresh_targets_for_source_table(
        source_table_name="fact_shopee_orders_monthly",
        data_domain="orders",
        granularity="monthly",
    )

    expected_targets = {
        "semantic.fact_orders_atomic",
        "semantic.fact_orders_monthly_atomic_mv",
        "semantic.fact_orders_monthly_atomic",
        "mart.platform_day_kpi",
        "mart.platform_week_kpi",
        "api.business_overview_comparison_platform_module",
        "api.business_overview_shop_racing_monthly_module",
    }

    assert expected_targets.issubset(set(targets))


def test_resolve_refresh_targets_for_traffic_alias_uses_analytics_pipeline():
    from backend.services.data_pipeline.refresh_registry import (
        resolve_refresh_targets_for_source_table,
    )

    targets = resolve_refresh_targets_for_source_table(
        source_table_name="fact_shopee_traffic_monthly",
        data_domain="traffic",
        granularity="monthly",
    )

    assert "semantic.fact_analytics_atomic" in targets
    assert "semantic.fact_analytics_monthly_atomic_mv" in targets
    assert "api.business_overview_traffic_ranking_module" in targets


def test_resolve_refresh_targets_for_unknown_source_table_returns_empty_list():
    from backend.services.data_pipeline.refresh_registry import (
        resolve_refresh_targets_for_source_table,
    )

    assert (
        resolve_refresh_targets_for_source_table(
            source_table_name="fact_unknown_domain_monthly",
            data_domain="unknown",
            granularity="monthly",
        )
        == []
    )


def test_inventory_backlog_current_registered():
    """2026-12-19：积压事实层必须登记在刷新图里，且只依赖状态层。"""
    from backend.services.data_pipeline.refresh_registry import (
        PIPELINE_DEPENDENCIES,
        SQL_TARGET_PATHS,
    )

    assert PIPELINE_DEPENDENCIES["mart.inventory_backlog_current"] == [
        "mart.inventory_state"
    ]
    assert (
        SQL_TARGET_PATHS["mart.inventory_backlog_current"]
        == "sql/mart/inventory_backlog_current.sql"
    )
