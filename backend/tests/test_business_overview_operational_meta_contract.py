from pathlib import Path


def test_business_overview_frontend_consumes_operational_meta():
    source = Path("frontend/src/domains/business/views/BusinessOverview.vue").read_text(
        encoding="utf-8"
    )

    assert "operationalMeta" in source
    assert "expenses_source" in source
    assert "estimated_expenses_missing_for_platform" in source


def test_operational_metrics_sql_uses_platform_code_and_ai_token_fallback():
    source = Path(
        "sql/api_modules/business_overview_operational_metrics_module.sql"
    ).read_text(encoding="utf-8")
    other_cost_source = Path(
        "sql/semantic/shop_month_other_operating_cost.sql"
    ).read_text(encoding="utf-8")

    assert '"platform_code"' in source or "platform_code" in source
    assert "semantic.shop_month_other_operating_cost" in source
    assert "mart.shop_month_labor_cost" in source
    # 第三批-B：operating_costs 的物理列名已统一为英文
    assert "COALESCE(ai_token_amount, 0)" in other_cost_source
    assert "COALESCE(labor_amount, 0)" in other_cost_source
    assert "total_amount" in other_cost_source
    assert "deleted_at IS NULL" in other_cost_source


def test_operational_metrics_target_join_uses_platform_shop_month_identity():
    source = Path(
        "sql/api_modules/business_overview_operational_metrics_module.sql"
    ).read_text(encoding="utf-8")

    assert "LOWER(TRIM(COALESCE(tb.platform_code, '')))" in source
    assert (
        "LOWER(COALESCE(m.platform_code, '')) = COALESCE(t.platform_code, '')" in source
    )
    assert "COALESCE(m.shop_id, '') = COALESCE(t.shop_id, '')" in source


def test_business_overview_total_cost_uses_monthly_cost_summary_service():
    """概览「预估费用」= **当月总成本**（费用 + 底薪 + 提成 + 绩效工资）。

    口径见 ADR-2026-12-18。旧的「手工费用 + V2 人力投影」合并口径已下线：
    人力成本只出现一次（公司级），不再摊进店，也不再摊进概览的费用。
    """
    overview_source = Path("backend/services/postgresql_dashboard_service.py").read_text(
        encoding="utf-8"
    )
    summary_source = Path(
        "backend/services/monthly_cost_summary_service.py"
    ).read_text(encoding="utf-8")
    basis_source = Path("backend/services/profit_basis_service.py").read_text(
        encoding="utf-8"
    )

    # 概览服务通过当月总成本服务取数
    assert "MonthlyCostSummaryService" in overview_source
    assert "monthly_cost_summary_service" in overview_source
    # 旧的人力投影合并口径已下线
    assert "finance.employee_labor_cost_allocations" not in overview_source
    assert "expense_management_month_summary" not in overview_source

    # 店铺费用的物理列口径（total_amount 减掉历史遗留的 labor_amount）
    assert "total_amount" in basis_source
    assert "labor_amount" in basis_source
    assert "deleted_at IS NULL" in basis_source

    # 当月总成本的组成部分与恒等式自检
    for token in (
        "expense_amount",
        "base_salary_amount",
        "commission_amount",
        "performance_salary_amount",
        "total_cost_amount",
        "company_profit_amount",
        "identity_ok",
    ):
        assert token in summary_source, f"当月总成本服务缺少字段：{token}"

    # 旧的中文列名已全部退场
    assert '"成本合计"' not in overview_source
    assert '"人力费用"' not in overview_source
    assert '"删除时间"' not in overview_source
