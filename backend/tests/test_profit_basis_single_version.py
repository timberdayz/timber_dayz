"""利润基数**单一口径**守护。

背景（ADR-2026-11-21）：口径归一之后，系统里**只应存在一个**利润基数口径版本
``SETTLEMENT_BASIS_V1``。历史口径版本（``A_ONLY_V1`` /
``A_PRE_COMMISSION_LABOR_V2``）由迁移 ``20261243`` 删除。

口径再收敛（2026-12-18 业务拍板）：金额口径不再读快照行，而是**实时算**::

    店铺经营利润 = 当月订单利润 − 费用管理该店当月成本（不含人力成本）

``finance.shop_profit_basis`` 退化为**留痕归档**（月结写一行，不参与任何金额计算）。

本守护守四件事：

1. **判定唯一**：「什么是历史口径」只有一个判定处
   （``LaborCostPolicyService.is_legacy_basis_version``），
   且它必须认出**全部**历史版本 —— 不是只有 ``A_ONLY_V1``。
2. **读取时跳过**：还读快照行的读方必须跳过历史口径行，
   否则同一个月的看板会同时出现两套口径的数字。
3. **金额口径单一读法**：参与「挂店的人能拿多少提成」这条链路的消费方，
   必须走 ``ProfitBasisService.load_shop_operating_profit_rows``，
   不许自己查快照表。
4. **迁移必须删干净**：删除 legacy 行的迁移存在，且覆盖全部历史版本。
"""

import re
from pathlib import Path

import pytest

from backend.services.labor_cost_policy_service import LaborCostPolicyService

REPO_ROOT = Path(__file__).resolve().parents[2]

#: 迁移文件：删除 legacy 利润基数行
MIGRATION = (
    REPO_ROOT / "current_migrations/versions/20261243_drop_legacy_profit_basis.py"
)

#: 还读快照行的读方（必须跳过历史口径行）
#:
#: ⚠️ 2026-12-18：金额口径的读取器已收敛到
#: ``ProfitBasisService.load_shop_operating_profit_rows``（SSOT）。
#: 这里的两个读方是**留痕快照**的读者（财务结算看板 / 就绪检查脚本），
#: 不参与提成金额计算，但仍必须跳过历史口径行。
READERS = [
    REPO_ROOT / "backend/services/monthly_profit_settlement_service.py",
    REPO_ROOT / "scripts/check_monthly_profit_dashboard_readiness.py",
]

#: 参与「挂店的人能拿多少提成」这条链路的消费方
#: （金额口径必须走同一个读取器，不自己查快照表）
CONSUMERS = [
    REPO_ROOT / "backend/services/hr_income_calculation_service.py",
    REPO_ROOT / "backend/domains/business/routers/hr_commission.py",
    REPO_ROOT / "backend/domains/business/routers/hr_employee.py",
    REPO_ROOT / "backend/domains/business/routers/performance_management.py",
    REPO_ROOT / "backend/services/monthly_settlement_service.py",
]

#: 金额口径读取器的名字
READER_NAME = "load_shop_operating_profit_rows"


class TestLegacy判定:
    """「什么是历史口径」必须只有一处判定，且要认全。"""

    def test_legacy_versions_are_declared_once(self):
        assert LaborCostPolicyService.LEGACY_BASIS_VERSIONS == (
            "A_ONLY_V1",
            "A_PRE_COMMISSION_LABOR_V2",
        )
        assert LaborCostPolicyService.CURRENT_BASIS_VERSION == "SETTLEMENT_BASIS_V1"
        assert LaborCostPolicyService.KNOWN_BASIS_VERSIONS == (
            "SETTLEMENT_BASIS_V1",
            "A_ONLY_V1",
            "A_PRE_COMMISSION_LABOR_V2",
        )

    @pytest.mark.parametrize("version", ["A_ONLY_V1", "A_PRE_COMMISSION_LABOR_V2"])
    def test_is_legacy_basis_version_covers_every_legacy(self, version):
        assert LaborCostPolicyService.is_legacy_basis_version(version) is True

    @pytest.mark.parametrize(
        "version",
        ["SETTLEMENT_BASIS_V1", "", None, "SOMETHING_NEW"],
    )
    def test_is_legacy_basis_version_rejects_non_legacy(self, version):
        assert LaborCostPolicyService.is_legacy_basis_version(version) is False

    def test_is_current_basis_version(self):
        assert LaborCostPolicyService.is_current_basis_version("SETTLEMENT_BASIS_V1")
        assert not LaborCostPolicyService.is_current_basis_version("A_ONLY_V1")
        assert not LaborCostPolicyService.is_current_basis_version("")

    def test_a_only_predicate_keeps_its_narrow_meaning(self):
        """``is_legacy_a_only_basis_version`` 判的是**成本构成**，不能被扩大。

        ``A_PRE_COMMISSION_LABOR_V2`` 的成本构成与现行口径一致 ——
        若把它也判成「仅 A 类成本」，重建快照时成本会算少。
        """
        assert LaborCostPolicyService.is_legacy_a_only_basis_version("A_ONLY_V1")
        assert not LaborCostPolicyService.is_legacy_a_only_basis_version(
            "A_PRE_COMMISSION_LABOR_V2"
        )


class Test读取时跳过历史口径:
    """读快照行的读方必须跳过历史口径行。"""

    @pytest.mark.parametrize("path", READERS, ids=lambda p: p.name)
    def test_reader_skips_legacy_rows(self, path):
        assert path.exists(), f"文件不存在：{path}"
        text = path.read_text(encoding="utf-8")
        assert "is_legacy_basis_version" in text, (
            f"{path.name} 没有跳过历史口径行 —— "
            "同一个月的看板会同时出现两套口径的数字。"
        )
        # 读利润基数的地方不许再用「只认 A_ONLY」的旧判定
        assert not re.search(
            r"is_legacy_a_only_basis_version\(\s*\n?\s*getattr\(\s*row",
            text,
        ), f"{path.name} 仍按「仅 A 类成本」判定 legacy，会漏掉 A_PRE_COMMISSION_LABOR_V2"


class Test单一读取器:
    """「这家店当月赚多少」只允许有一个读法（SSOT）。"""

    def test_reader_is_defined_in_profit_basis_service(self):
        text = (
            REPO_ROOT / "backend/services/profit_basis_service.py"
        ).read_text(encoding="utf-8")
        assert f"def {READER_NAME}" in text, (
            f"金额口径的读取器 {READER_NAME} 必须定义在 profit_basis_service.py。"
        )

    @pytest.mark.parametrize("path", CONSUMERS, ids=lambda p: p.name)
    def test_consumer_uses_shared_reader(self, path):
        text = path.read_text(encoding="utf-8")
        assert READER_NAME in text, (
            f"{path.name} 没有走统一读取器 —— "
            "统计页、结算预览、工资单会各自读一遍经营利润，迟早漂移。"
        )
        assert "select(ShopProfitBasis)" not in text, (
            f"{path.name} 自己查了利润基数快照表 —— "
            f"必须走 ProfitBasisService.{READER_NAME}。"
        )

    def test_old_snapshot_reader_does_not_come_back(self):
        """旧的快照读取器不得复活。

        以前「这家店赚多少」有两套读法（快照金额 + 现场估算），
        于是出现「参考值有数、提成却是 0」的自相矛盾。
        """
        offenders = []
        for folder in ("backend/services", "backend/domains"):
            for path in (REPO_ROOT / folder).rglob("*.py"):
                if "load_current_basis_rows" in path.read_text(encoding="utf-8"):
                    offenders.append(str(path.relative_to(REPO_ROOT)))
        assert not offenders, f"旧快照读取器被重新引入：{offenders}"


class Test迁移删除历史口径:
    """删除 legacy 行的迁移必须存在且覆盖全部历史版本。"""

    def test_migration_file_exists(self):
        assert MIGRATION.exists(), f"缺少迁移：{MIGRATION}"

    def test_migration_deletes_all_legacy_versions(self):
        text = MIGRATION.read_text(encoding="utf-8")
        for version in LaborCostPolicyService.LEGACY_BASIS_VERSIONS:
            assert version in text, f"迁移没有覆盖历史口径版本 {version}"
        assert "DELETE FROM" in text

    def test_migration_is_on_the_current_chain(self):
        text = MIGRATION.read_text(encoding="utf-8")
        assert (
            'down_revision = "current_schema_20261242_drop_monthly_profit_snapshots"'
            in text
        )

    def test_migration_declares_no_silent_downgrade(self):
        """downgrade 不许悄悄恢复旧行（恢复出来的数字是假的）。"""
        text = MIGRATION.read_text(encoding="utf-8")
        downgrade = text.split("def downgrade", 1)[-1]
        assert "INSERT" not in downgrade.upper()
