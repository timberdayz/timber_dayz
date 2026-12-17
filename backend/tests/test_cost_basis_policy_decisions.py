"""成本基数的口径决策。

1. **绩效工资不计入成本基数**（2026-11 业务确认）
   提成基数是「提成前利润」，绩效工资属于提成之后的支出。
   计进去等于同一笔钱扣两次（先压低基数、再算提成）。
2. **人力成本一律不进店**（2026-12-18 业务确认）
   底薪、提成、绩效工资是**人的成本**，走公司级的「当月总成本」单列。
   以前还会把无归属人力成本二次分摊进各店，那把薄利店压成亏损、提成归零
   （2026-11 实测：利润 626.25 → −8,114.93）。
"""

from backend.services.labor_cost_policy_service import LaborCostPolicyService
from backend.services.labor_cost_projection_service import (
    LaborCostProjectionService,
)


def test_performance_salary_is_not_part_of_pre_commission_labor_cost():
    assert "performance_salary" not in LaborCostProjectionService.PRE_COMMISSION_FIELDS
    assert "performance_salary" in LaborCostPolicyService.EXCLUDED_COST_FIELDS
    assert "commission" in LaborCostPolicyService.EXCLUDED_COST_FIELDS


def test_cost_basis_includes_shop_operating_cost_only():
    """成本基数只剩店铺经营成本 —— 任何人力成本项都不得进来。"""
    assert "other_a_class_cost_amount" in LaborCostPolicyService.INCLUDED_COST_FIELDS
    assert (
        "pre_commission_labor_cost_amount"
        not in LaborCostPolicyService.INCLUDED_COST_FIELDS
    )


def test_shared_labor_cost_is_no_longer_allocated_to_shops():
    """公司池二次分摊已停用（2026-12-18）—— 人的成本是公司级的。"""
    assert LaborCostPolicyService.SHARED_LABOR_ALLOCATION_ENABLED is False


def test_cost_basis_rules_are_describable_in_business_language():
    rules = LaborCostPolicyService.describe_cost_basis_rules()
    assert rules["basis_version"] == LaborCostPolicyService.CURRENT_BASIS_VERSION
    assert "店铺经营利润" in rules["formula"]
    assert rules["notes"]
    # 说明里必须把「绩效工资不进基数」讲清楚
    assert any("绩效工资" in note for note in rules["notes"])
    # 说明里必须把「人力成本不进店」讲清楚
    assert any("人的成本" in note for note in rules["notes"])
    # 口径里不能同时出现「绩效工资」和「计入成本」
    assert not any(
        "绩效工资" in field and field in LaborCostPolicyService.INCLUDED_COST_FIELDS
        for field in LaborCostPolicyService.INCLUDED_COST_FIELDS
    )
