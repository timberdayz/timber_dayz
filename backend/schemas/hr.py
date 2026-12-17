"""
HR 人力资源管理 API 契约 (Contract-First)

包含：
- 我的收入 / 收入重算响应模型
- 部门 / 职位 / 员工管理
- 考勤 / 请假 / 加班
- 薪资结构 / 工资单
- 绩效与提成
- 员工店铺归属与提成配置
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.schemas.common import SuccessResponse
from backend.services.hr_employee_lifecycle import EMPLOYEE_IDENTITY_VOCABULARY


# ================================================================
# 我的收入 / 收入重算（add-performance-and-personal-income）
# ================================================================


class PayrollIncomeBreakdown(BaseModel):
    base_salary: float
    position_salary: float
    performance_salary: float
    overtime_pay: float
    commission: float
    allowances: float
    bonus: float
    gross_salary: float
    social_insurance_personal: float
    housing_fund_personal: float
    income_tax: float
    other_deductions: float
    total_deductions: float
    net_salary: float
    social_insurance_company: float
    housing_fund_company: float
    total_cost: float
    status: Optional[str] = None
    pay_date: Optional[str] = None
    remark: Optional[str] = None
    data_source: Optional[str] = None
    is_locked: bool = False
    is_stale_against_latest_calc: bool = False
    latest_calculated_at: Optional[str] = None


class MyIncomeBreakdown(BaseModel):
    payroll: Optional[PayrollIncomeBreakdown] = None


class MyIncomeResponse(BaseModel):
    """我的收入响应；未关联员工时 linked=false，仅返回 linked 字段。"""

    linked: bool = Field(True, description="是否已关联员工档案")
    period: Optional[str] = Field(None, description="月份 YYYY-MM")
    base_salary: Optional[float] = Field(None, description="基本工资")
    commission_amount: Optional[float] = Field(None, description="提成金额")
    commission_rate: Optional[float] = Field(None, description="提成比例")
    performance_score: Optional[float] = Field(None, description="绩效得分")
    achievement_rate: Optional[float] = Field(None, description="达成率")
    total_income: Optional[float] = Field(None, description="总收入")
    breakdown: Optional[MyIncomeBreakdown] = Field(None, description="明细 breakdown")


class IncomeCalculationResponse(BaseModel):
    """员工 C 类收入数据重算结果。"""

    year_month: str = Field(..., description="计算月份 YYYY-MM")
    employee_count: int = Field(..., description="参与计算的员工数")
    commission_upserts: int = Field(
        ..., description="employee_commissions 写入/更新条数"
    )
    performance_upserts: int = Field(
        ..., description="employee_performance 写入/更新条数"
    )
    source: str = Field(..., description="数据来源说明")


class LaborCostPolicyUpdateRequest(BaseModel):
    """Legacy compatibility payload; the runtime policy is fixed to V2."""

    effective_month: str = Field(..., pattern=r"^\d{4}-\d{2}$")


class LaborCostPolicyResponse(BaseModel):
    """Fixed profit-basis policy returned to HR administration clients."""

    basis_version: str = Field("SETTLEMENT_BASIS_V1")
    policy_mode: str = Field("single_runtime_basis")
    effective_month: Optional[str] = Field(None)
    v2_basis_version: str = Field("SETTLEMENT_BASIS_V1")


LaborCostPolicyEnvelopeResponse = SuccessResponse[LaborCostPolicyResponse]


# ================================================================
# 部门管理
# ================================================================


class DepartmentCreate(BaseModel):
    department_code: str = Field(
        ..., description="部门编码", min_length=1, max_length=64
    )
    department_name: str = Field(
        ..., description="部门名称", min_length=1, max_length=128
    )
    parent_id: Optional[int] = Field(None, description="上级部门ID")
    level: int = Field(1, ge=1, le=10, description="部门层级")
    sort_order: int = Field(0, ge=0, description="排序序号")
    manager_id: Optional[int] = Field(None, description="部门负责人ID")
    description: Optional[str] = Field(None, description="部门描述")
    status: str = Field("active", description="状态")


class DepartmentUpdate(BaseModel):
    department_name: Optional[str] = Field(None, min_length=1, max_length=128)
    parent_id: Optional[int] = None
    level: Optional[int] = Field(None, ge=1, le=10)
    sort_order: Optional[int] = Field(None, ge=0)
    manager_id: Optional[int] = None
    description: Optional[str] = None
    status: Optional[str] = None


class DepartmentResponse(BaseModel):
    id: int
    department_code: str
    department_name: str
    parent_id: Optional[int]
    level: int
    sort_order: int
    manager_id: Optional[int]
    description: Optional[str]
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 职位管理
# ================================================================


class PositionCreate(BaseModel):
    position_code: str = Field(..., description="职位编码", min_length=1, max_length=64)
    position_name: str = Field(
        ..., description="职位名称", min_length=1, max_length=128
    )
    position_level: int = Field(1, ge=1, le=10, description="职级")
    department_id: Optional[int] = Field(None, description="所属部门ID")
    min_salary: Optional[Decimal] = Field(None, ge=0, description="薪资下限")
    max_salary: Optional[Decimal] = Field(None, ge=0, description="薪资上限")
    description: Optional[str] = Field(None, description="职位描述")
    requirements: Optional[str] = Field(None, description="任职要求")
    status: str = Field("active", description="状态")


class PositionUpdate(BaseModel):
    position_name: Optional[str] = Field(None, min_length=1, max_length=128)
    position_level: Optional[int] = Field(None, ge=1, le=10)
    department_id: Optional[int] = None
    min_salary: Optional[Decimal] = Field(None, ge=0)
    max_salary: Optional[Decimal] = Field(None, ge=0)
    description: Optional[str] = None
    requirements: Optional[str] = None
    status: Optional[str] = None


class PositionResponse(BaseModel):
    id: int
    position_code: str
    position_name: str
    position_level: int
    department_id: Optional[int]
    min_salary: Optional[Decimal]
    max_salary: Optional[Decimal]
    description: Optional[str]
    requirements: Optional[str]
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 员工管理（业界标准字段）
# ================================================================


class EmployeeCreate(BaseModel):
    """创建员工：employee_code 不传或为空时由后端自动生成（格式 EMP+年份后2位+4位流水号）"""

    employee_code: Optional[str] = Field(
        None, description="员工编号，不传则自动生成", max_length=64
    )
    name: str = Field(..., description="姓名", min_length=1, max_length=128)
    gender: Optional[str] = Field(None, description="性别:male/female/other")
    birth_date: Optional[date] = Field(None, description="出生日期")
    id_type: Optional[str] = Field("id_card", description="证件类型")
    id_number: Optional[str] = Field(None, description="证件号码")
    avatar_url: Optional[str] = Field(None, description="头像URL")
    phone: Optional[str] = Field(None, description="手机号码")
    email: Optional[str] = Field(None, description="邮箱")
    address: Optional[str] = Field(None, description="现居地址")
    emergency_contact: Optional[str] = Field(None, description="紧急联系人")
    emergency_phone: Optional[str] = Field(None, description="紧急联系人电话")
    department_id: Optional[int] = Field(None, description="部门ID")
    position_id: Optional[int] = Field(None, description="职位ID")
    manager_id: Optional[int] = Field(None, description="直属上级ID")
    hire_date: Optional[date] = Field(None, description="入职日期")
    probation_end_date: Optional[date] = Field(None, description="试用期结束日期")
    contract_type: Optional[str] = Field(None, description="合同类型")
    contract_start_date: Optional[date] = Field(None, description="合同开始日期")
    contract_end_date: Optional[date] = Field(None, description="合同结束日期")
    bank_name: Optional[str] = Field(None, description="开户银行")
    bank_account: Optional[str] = Field(None, description="银行账号")
    status: str = Field("active", description="状态")
    employee_identity_type: str = Field("employee", description="员工身份类型")
    user_id: Optional[int] = Field(None, description="关联登录账号 dim_users.user_id")

    @field_validator(
        "birth_date",
        "hire_date",
        "probation_end_date",
        "contract_start_date",
        "contract_end_date",
        mode="before",
    )
    @classmethod
    def empty_str_to_none_date(cls, v):
        if v is None or v == "":
            return None
        return v

    @field_validator(
        "gender",
        "id_type",
        "id_number",
        "avatar_url",
        "phone",
        "email",
        "address",
        "emergency_contact",
        "emergency_phone",
        "contract_type",
        "bank_name",
        "bank_account",
        "employee_code",
        mode="before",
    )
    @classmethod
    def empty_str_to_none_str(cls, v):
        if v is not None and isinstance(v, str) and v.strip() == "":
            return None
        return v

    @field_validator("department_id", "position_id", "manager_id", mode="before")
    @classmethod
    def empty_to_none_int(cls, v):
        if v is None or v == "":
            return None
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @field_validator("status", mode="before")
    @classmethod
    def default_status(cls, v):
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return "active"
        return v


class EmployeeUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    gender: Optional[str] = None
    birth_date: Optional[date] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    avatar_url: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    emergency_contact: Optional[str] = None
    emergency_phone: Optional[str] = None
    department_id: Optional[int] = None
    position_id: Optional[int] = None
    manager_id: Optional[int] = None
    hire_date: Optional[date] = None
    probation_end_date: Optional[date] = None
    regularization_date: Optional[date] = None
    leave_date: Optional[date] = None
    contract_type: Optional[str] = None
    contract_start_date: Optional[date] = None
    contract_end_date: Optional[date] = None
    bank_name: Optional[str] = None
    bank_account: Optional[str] = None
    status: Optional[str] = None
    employee_identity_type: Optional[str] = None
    user_id: Optional[int] = Field(None, description="关联登录账号 dim_users.user_id")


class EmployeeOffboardRequest(BaseModel):
    """办理离职：写离职日期 + **最后可结算的工资月**（发钱边界）。

    ``last_payroll_month`` 离职后**只结算到该月为止**；它是必填的，
    因为「离职后还能发几个月的钱」是业务决定，不能靠系统猜。
    """

    leave_date: date = Field(..., description="离职日期")
    last_payroll_month: str = Field(
        ...,
        pattern=r"^\d{4}-\d{2}$",
        description="最后可结算的工资月 YYYY-MM（离职后只结算到该月为止）",
    )
    leave_reason: Optional[str] = Field(None, description="离职原因")


class EmployeeRegularizeRequest(BaseModel):
    """转正：试用期（probation）→ 在职（active）。"""

    regularization_date: date = Field(..., description="转正日期")
    probation_end_date: Optional[date] = Field(
        None, description="试用期结束日期（传了则一并更新）"
    )


class EmployeeVisitorPromotionRequest(BaseModel):
    """访客转正：访客身份（visitor）→ 正式员工（employee）。"""

    department_id: Optional[int] = Field(None, description="部门ID")
    position_id: Optional[int] = Field(None, description="职位ID")
    hire_date: Optional[date] = Field(None, description="入职日期")
    employee_identity_type: str = Field(
        "employee", description="用工身份:employee/visitor"
    )

    @field_validator("employee_identity_type", mode="before")
    @classmethod
    def only_employee_or_visitor(cls, v):
        """用工身份只允许 employee / visitor（词表见 hr_employee_lifecycle SSOT）。"""
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return "employee"
        value = str(v).strip()
        if value not in EMPLOYEE_IDENTITY_VOCABULARY:
            raise ValueError(
                f"用工身份只允许 {'/'.join(EMPLOYEE_IDENTITY_VOCABULARY)}，收到: {value}"
            )
        return value


class EmployeeMergeRequest(BaseModel):
    """合并访客档案：把访客（source）的信息并进正式员工（target）。"""

    source_employee_code: str = Field(
        ..., description="被合并的访客工号", min_length=1, max_length=64
    )


class EmployeeResponse(BaseModel):
    id: int
    employee_code: str
    name: str
    gender: Optional[str]
    birth_date: Optional[date]
    id_type: Optional[str]
    id_number: Optional[str]
    avatar_url: Optional[str]
    phone: Optional[str]
    email: Optional[str]
    address: Optional[str]
    emergency_contact: Optional[str]
    emergency_phone: Optional[str]
    department_id: Optional[int]
    department_name: Optional[str] = None
    position_id: Optional[int]
    position_code: Optional[str] = None
    position_name: Optional[str] = None
    manager_id: Optional[int]
    hire_date: Optional[date]
    probation_end_date: Optional[date]
    regularization_date: Optional[date] = None
    leave_date: Optional[date] = None
    #: 最后可结算的工资月（YYYY-MM）——发钱边界；为空 = 无上限 / 无可结算月份。
    last_payroll_month: Optional[str] = None
    #: 离职原因。
    leave_reason: Optional[str] = None
    contract_type: Optional[str] = None
    contract_start_date: Optional[date] = None
    contract_end_date: Optional[date] = None
    bank_name: Optional[str] = None
    bank_account: Optional[str] = None
    status: str
    employee_identity_type: str = "employee"
    username: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    @field_validator("status", mode="before")
    @classmethod
    def default_status(cls, v):
        """在职状态归一：空值按「在职」处理（与 ``EmployeeCreate.default_status`` 同口径）。

        ⚠️ 字段类型保持 ``str``（不改成枚举）—— 现有调用方按字符串读它，
        改成枚举会把它们的比较逻辑全部打破。
        """
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return "active"
        return v

    class Config:
        from_attributes = True


class EmployeeOffboardResponse(EmployeeResponse):
    """离职结果 = 员工最新档案 + 待处理工资单提醒。

    ``pending_payroll_months`` 是**提醒，不是拦截**：离职当月及之前的草稿工资单
    仍需人工确认（可能补录加班费/奖金），但它**不阻断**离职办理 ——
    离职结算是生命线，不能因为有一张草稿单把人卡在职。
    """

    pending_payroll_months: List[str] = Field(
        default_factory=list, description="待确认的草稿工资单月份（YYYY-MM）"
    )


# ================================================================
# 排班班次
# ================================================================


class WorkShiftCreate(BaseModel):
    shift_code: str = Field(..., description="班次编码", min_length=1, max_length=64)
    shift_name: str = Field(..., description="班次名称", min_length=1, max_length=128)
    start_time: str = Field(
        ..., description="上班时间(HH:MM)", pattern=r"^\d{2}:\d{2}$"
    )
    end_time: str = Field(..., description="下班时间(HH:MM)", pattern=r"^\d{2}:\d{2}$")
    work_hours: float = Field(8.0, ge=0, le=24, description="标准工作时长")
    break_hours: float = Field(1.0, ge=0, le=8, description="休息时长")
    late_tolerance: int = Field(15, ge=0, description="迟到容忍时间(分钟)")
    early_leave_tolerance: int = Field(15, ge=0, description="早退容忍时间(分钟)")
    is_flexible: bool = Field(False, description="是否弹性工时")
    status: str = Field("active", description="状态")


class WorkShiftResponse(BaseModel):
    id: int
    shift_code: str
    shift_name: str
    start_time: str
    end_time: str
    work_hours: float
    break_hours: float
    late_tolerance: int
    early_leave_tolerance: int
    is_flexible: bool
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 考勤记录
# ================================================================


class AttendanceRecordCreate(BaseModel):
    employee_code: str = Field(..., description="员工编号", min_length=1, max_length=64)
    attendance_date: date = Field(..., description="考勤日期")
    clock_in_time: Optional[datetime] = Field(None, description="上班打卡时间")
    clock_out_time: Optional[datetime] = Field(None, description="下班打卡时间")
    clock_in_location: Optional[str] = Field(None, description="上班打卡位置")
    clock_out_location: Optional[str] = Field(None, description="下班打卡位置")
    clock_in_type: Optional[str] = Field("normal", description="上班打卡类型")
    clock_out_type: Optional[str] = Field("normal", description="下班打卡类型")
    shift_id: Optional[int] = Field(None, description="排班班次ID")
    work_hours: Optional[float] = Field(None, ge=0, le=24, description="实际工作时长")
    overtime_hours: Optional[float] = Field(0.0, ge=0, description="加班时长")
    status: str = Field("normal", description="考勤状态")
    remark: Optional[str] = Field(None, description="备注")


class AttendanceRecordUpdate(BaseModel):
    clock_in_time: Optional[datetime] = None
    clock_out_time: Optional[datetime] = None
    clock_in_location: Optional[str] = None
    clock_out_location: Optional[str] = None
    clock_in_type: Optional[str] = None
    clock_out_type: Optional[str] = None
    shift_id: Optional[int] = None
    work_hours: Optional[float] = Field(None, ge=0, le=24)
    overtime_hours: Optional[float] = Field(None, ge=0)
    status: Optional[str] = None
    remark: Optional[str] = None


class AttendanceRecordResponse(BaseModel):
    id: int
    employee_code: str
    attendance_date: date
    clock_in_time: Optional[datetime]
    clock_out_time: Optional[datetime]
    clock_in_location: Optional[str]
    clock_out_location: Optional[str]
    clock_in_type: Optional[str]
    clock_out_type: Optional[str]
    shift_id: Optional[int]
    work_hours: Optional[float]
    overtime_hours: Optional[float]
    status: str
    remark: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 假期类型与请假记录
# ================================================================


class LeaveTypeCreate(BaseModel):
    leave_code: str = Field(..., description="假期编码", min_length=1, max_length=64)
    leave_name: str = Field(..., description="假期名称", min_length=1, max_length=128)
    is_paid: bool = Field(True, description="是否带薪")
    max_days_per_year: Optional[float] = Field(None, ge=0, description="年度最大天数")
    requires_approval: bool = Field(True, description="是否需要审批")
    description: Optional[str] = Field(None, description="假期说明")
    status: str = Field("active", description="状态")


class LeaveTypeResponse(BaseModel):
    id: int
    leave_code: str
    leave_name: str
    is_paid: bool
    max_days_per_year: Optional[float]
    requires_approval: bool
    description: Optional[str]
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class LeaveRecordCreate(BaseModel):
    employee_code: str = Field(..., description="员工编号", min_length=1, max_length=64)
    leave_type_id: int = Field(..., description="假期类型ID")
    start_date: date = Field(..., description="开始日期")
    end_date: date = Field(..., description="结束日期")
    days: float = Field(..., gt=0, description="请假天数")
    reason: Optional[str] = Field(None, description="请假原因")


class LeaveRecordUpdate(BaseModel):
    approval_status: Optional[str] = Field(None, description="审批状态")
    approver_id: Optional[int] = Field(None, description="审批人ID")
    approval_remark: Optional[str] = Field(None, description="审批备注")


class LeaveRecordResponse(BaseModel):
    id: int
    employee_code: str
    leave_type_id: int
    start_date: date
    end_date: date
    days: float
    reason: Optional[str]
    approver_id: Optional[int]
    approval_status: str
    approval_time: Optional[datetime]
    approval_remark: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 加班记录
# ================================================================


class OvertimeRecordCreate(BaseModel):
    employee_code: str = Field(..., description="员工编号", min_length=1, max_length=64)
    overtime_date: date = Field(..., description="加班日期")
    start_time: datetime = Field(..., description="开始时间")
    end_time: datetime = Field(..., description="结束时间")
    hours: float = Field(..., gt=0, description="加班时长")
    overtime_type: str = Field(
        "workday", description="加班类型:workday/weekend/holiday"
    )
    reason: Optional[str] = Field(None, description="加班原因")


class OvertimeRecordUpdate(BaseModel):
    approval_status: Optional[str] = Field(None, description="审批状态")
    approver_id: Optional[int] = Field(None, description="审批人ID")


class OvertimeRecordResponse(BaseModel):
    id: int
    employee_code: str
    overtime_date: date
    start_time: datetime
    end_time: datetime
    hours: float
    overtime_type: str
    reason: Optional[str]
    approver_id: Optional[int]
    approval_status: str
    approval_time: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 薪资结构与工资单
# ================================================================


class SalaryStructureCreate(BaseModel):
    employee_code: str = Field(..., description="????", min_length=1, max_length=64)
    base_salary: Decimal = Field(..., ge=0, description="????")
    position_salary: Decimal = Field(0, ge=0, description="????")
    housing_allowance: Decimal = Field(0, ge=0, description="????")
    transport_allowance: Decimal = Field(0, ge=0, description="????")
    meal_allowance: Decimal = Field(0, ge=0, description="????")
    communication_allowance: Decimal = Field(0, ge=0, description="????")
    other_allowance: Decimal = Field(0, ge=0, description="????")
    performance_package_amount: Decimal = Field(0, ge=0, description="???????")
    performance_ratio: float = Field(0, ge=0, le=1, description="??????")
    commission_ratio: float = Field(0, ge=0, le=1, description="????")
    social_insurance_base: Optional[Decimal] = Field(None, ge=0, description="????")
    housing_fund_base: Optional[Decimal] = Field(None, ge=0, description="?????")
    effective_date: date = Field(..., description="????")
    status: str = Field("active", description="??")


class SalaryStructureResponse(BaseModel):
    id: int
    employee_code: str
    base_salary: Decimal
    position_salary: Decimal
    housing_allowance: Decimal
    transport_allowance: Decimal
    meal_allowance: Decimal
    communication_allowance: Decimal
    other_allowance: Decimal
    performance_package_amount: Decimal
    performance_ratio: float
    commission_ratio: float
    social_insurance_base: Optional[Decimal]
    housing_fund_base: Optional[Decimal]
    effective_date: date
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SalaryStructureUpdate(BaseModel):
    base_salary: Optional[Decimal] = Field(None, ge=0, description="????")
    position_salary: Optional[Decimal] = Field(None, ge=0, description="????")
    housing_allowance: Optional[Decimal] = Field(None, ge=0, description="????")
    transport_allowance: Optional[Decimal] = Field(None, ge=0, description="????")
    meal_allowance: Optional[Decimal] = Field(None, ge=0, description="????")
    communication_allowance: Optional[Decimal] = Field(None, ge=0, description="????")
    other_allowance: Optional[Decimal] = Field(None, ge=0, description="????")
    performance_package_amount: Optional[Decimal] = Field(
        None, ge=0, description="???????"
    )
    performance_ratio: Optional[float] = Field(None, ge=0, le=1, description="??????")
    commission_ratio: Optional[float] = Field(None, ge=0, le=1, description="????")
    social_insurance_base: Optional[Decimal] = Field(None, ge=0, description="????")
    housing_fund_base: Optional[Decimal] = Field(None, ge=0, description="?????")
    effective_date: Optional[date] = Field(None, description="????")
    status: Optional[str] = Field(None, description="??")


class PayrollRecordResponse(BaseModel):
    id: int
    employee_code: str
    year_month: str
    base_salary: Decimal
    position_salary: Decimal
    performance_salary: Decimal
    overtime_pay: Decimal
    commission: Decimal
    allowances: Decimal
    bonus: Decimal
    gross_salary: Decimal
    social_insurance_personal: Decimal
    housing_fund_personal: Decimal
    income_tax: Decimal
    other_deductions: Decimal
    total_deductions: Decimal
    net_salary: Decimal
    social_insurance_company: Decimal
    housing_fund_company: Decimal
    total_cost: Decimal
    status: str
    pay_date: Optional[date]
    remark: Optional[str]
    backfill_source_month: Optional[str] = None
    backfill_note: Optional[str] = None
    # 作废留痕（status='void' 时有值；撤销作废后清空）。
    # ⚠️ 一人一月只有一张工资单（(employee_code, year_month) 唯一索引），
    #    所以作废单**占着坑位** ⇒ 作废必须可撤销，见 ``PayrollRecordUnvoidRequest``。
    void_reason: Optional[str] = None
    voided_at: Optional[datetime] = None
    voided_by: Optional[int] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PayrollRecordVoidRequest(BaseModel):
    """工资单作废请求。"""

    reason: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="作废原因（必填，用于留痕）",
    )


class PayrollRecordUnvoidRequest(BaseModel):
    """撤销作废请求（把已作废的工资单恢复成草稿）。"""

    reason: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="撤销作废原因（必填，用于留痕）",
    )


class PayrollRecordManualUpdate(BaseModel):
    overtime_pay: Optional[Decimal] = Field(None, ge=0)
    bonus: Optional[Decimal] = Field(None, ge=0)
    social_insurance_personal: Optional[Decimal] = Field(None, ge=0)
    housing_fund_personal: Optional[Decimal] = Field(None, ge=0)
    income_tax: Optional[Decimal] = Field(None, ge=0)
    other_deductions: Optional[Decimal] = Field(None, ge=0)
    social_insurance_company: Optional[Decimal] = Field(None, ge=0)
    housing_fund_company: Optional[Decimal] = Field(None, ge=0)
    pay_date: Optional[date] = None
    remark: Optional[str] = None
    backfill_source_month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
    backfill_note: Optional[str] = Field(None, max_length=512)


class PayrollBatchConfirmRequest(BaseModel):
    """整月批量确认工资单。

    工资期是月份级原子的：任意一张确认后，整月禁止重算绩效与提成。
    批量确认把「先确认了一个人、剩下人全被锁死」变成「一次性校验全月，
    全部通过才整体提交」。
    """

    year_month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    backfill_source_month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
    backfill_note: Optional[str] = Field(None, max_length=512)


class PayrollManualInputUpdate(BaseModel):
    overtime_pay: Decimal = Field(0, ge=0)
    bonus: Decimal = Field(0, ge=0)
    social_insurance_personal: Decimal = Field(0, ge=0)
    housing_fund_personal: Decimal = Field(0, ge=0)
    income_tax: Decimal = Field(0, ge=0)
    other_deductions: Decimal = Field(0, ge=0)
    social_insurance_company: Decimal = Field(0, ge=0)
    housing_fund_company: Decimal = Field(0, ge=0)
    pay_date: Optional[date] = None
    remark: Optional[str] = None
    backfill_source_month: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}$")
    backfill_note: Optional[str] = Field(None, max_length=512)


class PayrollManualInputResponse(PayrollManualInputUpdate):
    id: int
    employee_code: str
    year_month: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 员工目标
# ================================================================


class EmployeeTargetCreate(BaseModel):
    """个人目标规划层输入，不直接参与工资单和个人绩效结果计算。"""

    employee_code: str = Field(..., description="员工编号", min_length=1, max_length=64)
    year_month: str = Field(
        ..., description="目标月份(YYYY-MM)", pattern=r"^\d{4}-\d{2}$"
    )
    target_type: str = Field(
        ..., description="目标类型(sales/orders/customers)", max_length=32
    )
    target_value: Decimal = Field(..., ge=0, description="目标值")


class EmployeeTargetUpdate(BaseModel):
    """个人目标规划层更新，不直接参与工资单和个人绩效结果计算。"""

    target_value: Optional[Decimal] = Field(None, ge=0)


class EmployeeTargetResponse(BaseModel):
    """个人目标规划层响应，不直接参与工资单和个人绩效结果计算。"""

    id: int
    employee_code: str
    year_month: str
    target_type: str
    target_value: Decimal
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class EmployeeTargetAllocationShopResponse(BaseModel):
    platform_code: str
    shop_id: str
    shop_name: Optional[str] = None
    responsibility_mode: str
    sales_target: float
    sales_actual: float
    sales_achievement_rate: float
    gross_profit_target: float
    gross_profit_actual: float
    gross_profit_achievement_rate: float


class EmployeeTargetSummaryResponse(BaseModel):
    employee_code: str
    employee_name: Optional[str] = None
    sales_target: float
    sales_actual: float
    sales_achievement_rate: float
    gross_profit_target: float
    gross_profit_actual: float
    gross_profit_achievement_rate: float
    shops: List[EmployeeTargetAllocationShopResponse]


# ================================================================
# 绩效与提成查询（只读）
# ================================================================


class EmployeePerformanceResponse(BaseModel):
    id: int
    employee_code: str
    year_month: str
    actual_sales: Decimal
    achievement_rate: float
    #: 绩效得分**可能为空**。
    #:
    #: ``c_class.employee_performance.performance_score`` 这一列可空，
    #: 而且现在的计算口径就是"算不出来就写 NULL + 明确状态"
    #: （``calculation_status`` = ``pending_store_performance`` /
    #: ``pending_personal_input``），**不再写 0 / 1 这种像"算出来是 0 分"
    #: 的占位值**。
    #:
    #: 旧契约把它声明成 ``float``（必填）⇒ 只要有员工当月绩效待补，
    #: 整个列表接口就 500（``Input should be a valid number, input_value=None``），
    #: 一个人的待补会把所有人的页面一起打挂。
    performance_score: Optional[float] = None
    #: 该行绩效分的计算状态（complete / pending_* / historical_unknown / ...）
    calculation_status: str = "historical_unknown"
    #: 绩效分来源（controlled_targets_v1 / personal_inputs / shop_inherited / ...）
    performance_source_type: str = "historical"
    calculated_at: datetime

    class Config:
        from_attributes = True


class EmployeeCommissionResponse(BaseModel):
    id: int
    employee_code: str
    year_month: str
    sales_amount: Decimal
    commission_amount: Decimal
    commission_rate: float
    calculated_at: datetime

    class Config:
        from_attributes = True


class ShopCommissionResponse(BaseModel):
    """店铺维度提成 —— **已废弃**（2026-11-21 随僵尸接口下线）。

    该接口全仓无页面调用，且漏乘结算系数、与工资单实发对不上。
    保留类定义只为不让历史 import 立刻炸；**新代码不要用它**。
    店铺维度的提成口径请用
    :func:`backend.services.commission_caliber.calculate_employee_commission`。
    """

    platform_code: str
    shop_id: str
    year_month: str
    sales_amount: Decimal
    commission_amount: Decimal
    commission_rate: float
    calculated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 个人资料更新（我的档案）
# ================================================================


class MeProfileUpdate(BaseModel):
    """我的档案：仅允许自助修改的字段"""

    phone: Optional[str] = Field(None, max_length=32)
    email: Optional[str] = Field(None, max_length=128)
    address: Optional[str] = Field(None, max_length=512)
    emergency_contact: Optional[str] = Field(None, max_length=128)
    emergency_phone: Optional[str] = Field(None, max_length=32)


# ================================================================
# 员工店铺归属与提成配置
# ================================================================


class EmployeeShopAssignmentCreate(BaseModel):
    """新增归属（按月份）

    ⚠️ 不再有「角色」：一行 = 人 × 平台 × 店 × 月 × 提成比，
    只回答「谁在这家店分多少提成」。
    ``extra="ignore"`` 是**兼容旧页面**的刻意选择：旧页面仍会带归属角色字段，
    必须被忽略而不是报错。
    """

    model_config = ConfigDict(extra="ignore")

    year_month: str = Field(
        ..., pattern=r"^\d{4}-\d{2}$", description="适用月份 YYYY-MM"
    )
    employee_code: str = Field(..., min_length=1, max_length=64)
    platform_code: str = Field(..., min_length=1, max_length=32)
    shop_id: str = Field(..., min_length=1, max_length=256)
    commission_ratio: Optional[float] = Field(None, ge=0, le=1)
    target_allocation_ratio: float = Field(1.0, ge=0, le=1)
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None

    @field_validator("effective_to")
    @classmethod
    def effective_to_ge_from(cls, v, info):
        if v is not None and info.data.get("effective_from") is not None:
            if v < info.data["effective_from"]:
                raise ValueError("effective_to 须 >= effective_from")
        return v

    @field_validator("target_allocation_ratio")
    @classmethod
    def target_allocation_must_be_shared(cls, v):
        if abs(v - 1.0) > 1e-9:
            raise ValueError("当前仅支持共同承接店铺目标，目标分配比例必须为100%")
        return v


class EmployeeShopAssignmentUpdate(BaseModel):
    """更新归属

    同 ``EmployeeShopAssignmentCreate``：旧页面带归属角色字段时忽略而不是报错。
    """

    model_config = ConfigDict(extra="ignore")

    commission_ratio: Optional[float] = Field(None, ge=0, le=1)
    target_allocation_ratio: Optional[float] = Field(None, ge=0, le=1)
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    status: Optional[str] = Field(None, pattern="^(active|inactive)$")

    @field_validator("effective_to")
    @classmethod
    def effective_to_ge_from(cls, v, info):
        if v is not None and info.data.get("effective_from") is not None:
            if v < info.data["effective_from"]:
                raise ValueError("effective_to 须 >= effective_from")
        return v

    @field_validator("target_allocation_ratio")
    @classmethod
    def target_allocation_must_be_shared(cls, v):
        if v is not None and abs(v - 1.0) > 1e-9:
            raise ValueError("当前仅支持共同承接店铺目标，目标分配比例必须为100%")
        return v


class EmployeeShopAssignmentResponse(BaseModel):
    """归属响应"""

    id: int
    year_month: str
    employee_code: str
    employee_name: Optional[str] = None
    platform_code: str
    shop_id: str
    shop_name: Optional[str] = None
    commission_ratio: Optional[float] = None
    target_allocation_ratio: float = 1.0
    target_allocation_ratio_source: str = "manual"
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    status: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# ================================================================
# 员工店铺归属 · 批量操作
# ================================================================
#
# 批量只是「同一个动作重复多次」的加速器，**不改变业务模型**：
# 一行仍然是人 × 平台 × 店 × 月 × 提成比，仍然没有「角色」。


class EmployeeShopAssignmentBatchItem(BaseModel):
    """批量条目：人 × 平台 × 店 × 提成比。"""

    model_config = ConfigDict(extra="ignore")

    employee_code: str = Field(..., min_length=1, max_length=64)
    platform_code: str = Field(..., min_length=1, max_length=32)
    shop_id: str = Field(..., min_length=1, max_length=256)
    commission_ratio: Optional[float] = Field(
        None, ge=0, le=1, description="该店该员工的提成比例（NULL = 不参与分配）"
    )


class EmployeeShopAssignmentBatchRequest(BaseModel):
    """批量归属请求。

    ``mode``：

    * ``create`` —— ``items`` 是待新建的归属（``assignment_ids`` 忽略）；
    * ``update`` —— ``assignment_ids`` 是要改的归属，``items`` 给新的提成比例；
    * ``delete`` —— ``assignment_ids`` 是要删的归属（``items`` 忽略）。
    """

    model_config = ConfigDict(extra="ignore")

    year_month: str = Field(
        ..., pattern=r"^\d{4}-\d{2}$", description="适用月份 YYYY-MM"
    )
    mode: Literal["create", "update", "delete"] = Field(..., description="批量动作")
    items: List[EmployeeShopAssignmentBatchItem] = Field(
        default_factory=list, description="待新建 / 待更新的归属条目"
    )
    assignment_ids: List[int] = Field(
        default_factory=list, description="待更新 / 待删除的归属记录 ID"
    )


class EmployeeShopAssignmentBatchSucceededItem(BaseModel):
    """批量成功项：回填 ``id`` 与实际写入值。"""

    id: Optional[int] = Field(None, description="归属记录 ID（删除项也是删除前的 ID）")
    action: str = Field(..., description="本次动作：create/update/delete")
    year_month: str
    employee_code: str
    employee_name: Optional[str] = None
    platform_code: str
    shop_id: str
    shop_name: Optional[str] = None
    commission_ratio: Optional[float] = None
    status: Optional[str] = None


class EmployeeShopAssignmentBatchFailedItem(BaseModel):
    """批量失败项：可读标识 + 失败原因。"""

    target: str = Field(..., description="店铺/员工的可读标识")
    reason: str = Field(..., description="失败原因")


class EmployeeShopAssignmentBatchSummary(BaseModel):
    """批量结果计数。"""

    total: int = Field(..., description="本次处理的条目总数")
    succeeded: int = Field(..., description="成功条数")
    failed: int = Field(..., description="失败条数")


class EmployeeShopAssignmentBatchData(BaseModel):
    """批量归属结果。"""

    succeeded: List[EmployeeShopAssignmentBatchSucceededItem] = Field(
        default_factory=list
    )
    failed: List[EmployeeShopAssignmentBatchFailedItem] = Field(default_factory=list)
    summary: EmployeeShopAssignmentBatchSummary


class CopyFromPrevMonthBody(BaseModel):
    """复制上月配置请求"""

    year_month: str = Field(
        ...,
        pattern=r"^\d{4}-\d{2}$",
        description="目标月份 YYYY-MM（将上月配置复制到该月）",
    )


class ShopCommissionConfigUpdate(BaseModel):
    year_month: str = Field(
        ...,
        pattern=r"^\d{4}-\d{2}$",
        description="适用月份 YYYY-MM",
    )
    """店铺可分配净利润率更新"""

    allocatable_profit_rate: float = Field(
        ..., ge=0, le=1, description="可分配净利润率 0-1，如 0.8 表示 80%"
    )


class CommissionEstimateOverride(BaseModel):
    """试算覆盖项：一条「员工 × 店铺」的**待保存**配置。

    页面上的可分配率与归属提成比是人工配置（唯一真源在
    ``a_class.shop_commission_config`` / ``a_class.employee_shop_assignments``）。
    运营改了还没保存时，后端读不到新值，所以由页面把**待保存的值**传上来，
    由后端按唯一口径算钱。

    ⚠️ 这里只传**输入**，不含金额 —— 金额一律由后端
    (:mod:`backend.services.commission_caliber`) 算，前端不得自己乘。
    """

    employee_code: str = Field(..., min_length=1, max_length=64)
    platform_code: str = Field(..., min_length=1, max_length=32)
    shop_id: str = Field(..., min_length=1, max_length=256)
    commission_ratio: float = Field(
        ..., ge=0, le=1, description="该员工在该店的归属提成比 0-1"
    )
    allocatable_profit_rate: float = Field(
        ..., ge=0, le=1, description="该店的可分配利润率 0-1（页面上还没保存的值）"
    )


class CommissionEstimateRequest(BaseModel):
    """试算请求：把「改了还没保存」的归属配置交给后端算一遍。"""

    year_month: str = Field(
        ..., pattern=r"^\d{4}-\d{2}$", description="目标月份 YYYY-MM"
    )
    overrides: list[CommissionEstimateOverride] = Field(
        default_factory=list, description="待试算的归属配置行"
    )


class CommissionEstimateRowResponse(BaseModel):
    """试算结果行：后端算出来的钱（前端只渲染，不复刻）。"""

    employee_code: str
    platform_code: str
    shop_id: str
    profit_basis_amount: float = 0.0
    allocatable_profit_rate: float = 0.0
    commission_ratio: float = 0.0
    allocatable_profit_amount: float = 0.0
    estimated_commission: float = 0.0
    # 费用管理该店当月成本是否已录。False ⇒ 成本按 0 计算，经营利润偏高。
    cost_recorded: bool = False
    commission_zero_reason: Optional[str] = None


class CommissionEstimateResponse(BaseModel):
    """试算结果。"""

    year_month: str
    rows: list[CommissionEstimateRowResponse] = Field(default_factory=list)


class CommissionEstimateApiResponse(BaseModel):
    """试算接口的 **HTTP 响应外壳**（``success`` + ``data``）。

    为什么单独一层
    ------------
    路由返回的是统一响应格式 ``{"success": true, "data": {...}}``，
    而 :class:`CommissionEstimateResponse` 描述的是 ``data`` 的内容。
    两者缺一不可：只有 ``data`` 那一层时，接口在 OpenAPI 里**没有响应契约**
    （``CommissionEstimate*Response`` 会变成从不生效的悬空定义），
    前端与后端就没有一份可对照的「这个接口到底返回什么」。
    """

    success: bool = True
    data: CommissionEstimateResponse


class EmployeePerformanceAdjustmentCreate(BaseModel):
    year_month: str = Field(
        ..., pattern=r"^\d{4}-\d{2}$", description="适用月份 YYYY-MM"
    )
    employee_code: str = Field(..., min_length=1, max_length=64)
    adjustment_type: str = Field(..., min_length=1, max_length=32)
    score_delta: float = Field(
        ..., ge=-100, le=100, description="绩效分增减值，可正可负"
    )
    source: Optional[str] = Field(None, max_length=64)
    reason: Optional[str] = Field(None, max_length=512)


class EmployeePerformanceAdjustmentUpdate(BaseModel):
    adjustment_type: Optional[str] = Field(None, min_length=1, max_length=32)
    score_delta: Optional[float] = Field(None, ge=-100, le=100)
    source: Optional[str] = Field(None, max_length=64)
    reason: Optional[str] = Field(None, max_length=512)
    status: Optional[str] = Field(None, pattern="^(active|inactive)$")


class EmployeePerformanceAdjustmentResponse(BaseModel):
    id: int
    employee_code: str
    employee_name: Optional[str] = None
    year_month: str
    adjustment_type: str
    score_delta: float
    source: Optional[str] = None
    reason: Optional[str] = None
    status: str
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class EmployeePerformanceInputCreate(BaseModel):
    year_month: str = Field(
        ..., pattern=r"^\d{4}-\d{2}$", description="适用月份 YYYY-MM"
    )
    employee_code: str = Field(..., min_length=1, max_length=64)
    metric_code: str = Field(..., min_length=1, max_length=64)
    metric_name: Optional[str] = Field(None, max_length=128)
    metric_direction: str = Field(
        ..., pattern="^(up|down|higher_better|lower_better|manual_score)$"
    )
    target_value: float = Field(0, ge=0)
    achieved_value: Optional[float] = Field(None, ge=0)
    max_score: float = Field(..., ge=0, le=100)
    manual_score_enabled: bool = False
    manual_score_value: Optional[float] = Field(None, ge=0, le=100)
    source: Optional[str] = Field(None, max_length=64)
    reason: Optional[str] = Field(None, max_length=512)


class EmployeePerformanceInputUpdate(BaseModel):
    metric_name: Optional[str] = Field(None, max_length=128)
    metric_direction: Optional[str] = Field(
        None, pattern="^(up|down|higher_better|lower_better|manual_score)$"
    )
    target_value: Optional[float] = Field(None, ge=0)
    achieved_value: Optional[float] = Field(None, ge=0)
    max_score: Optional[float] = Field(None, ge=0, le=100)
    manual_score_enabled: Optional[bool] = None
    manual_score_value: Optional[float] = Field(None, ge=0, le=100)
    source: Optional[str] = Field(None, max_length=64)
    reason: Optional[str] = Field(None, max_length=512)
    status: Optional[str] = Field(None, pattern="^(active|inactive)$")


class EmployeePerformanceInputResponse(BaseModel):
    id: int
    employee_code: str
    employee_name: Optional[str] = None
    year_month: str
    metric_code: str
    metric_name: Optional[str] = None
    metric_direction: str
    target_value: float
    achieved_value: Optional[float] = None
    max_score: float
    manual_score_enabled: bool
    manual_score_value: Optional[float] = None
    source: Optional[str] = None
    reason: Optional[str] = None
    status: str
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class PersonalPerformanceWorkbenchMetricInput(BaseModel):
    metric_code: str = Field(..., min_length=1, max_length=64)
    is_enabled: bool = True


class PersonalPerformanceWorkbenchApplyRequest(BaseModel):
    year_month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    expected_plan_version: Optional[int] = Field(default=None, ge=1)
    metrics: List[PersonalPerformanceWorkbenchMetricInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_metric_codes(self):
        metric_codes = [item.metric_code.strip() for item in self.metrics]
        if len(metric_codes) != len(set(metric_codes)):
            raise ValueError("personal metrics cannot repeat")
        return self


class PersonalPerformanceScopeEmployeeInput(BaseModel):
    employee_code: str = Field(..., min_length=1, max_length=64)
    is_included: bool = True
    exclusion_note: Optional[str] = Field(default=None, max_length=512)


class PersonalPerformanceScopeApplyRequest(BaseModel):
    year_month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    expected_plan_version: int = Field(..., ge=1)
    expected_updated_at: Optional[datetime] = None
    employees: List[PersonalPerformanceScopeEmployeeInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_employee_codes(self):
        employee_codes = [item.employee_code.strip() for item in self.employees]
        if len(employee_codes) != len(set(employee_codes)):
            raise ValueError("employees cannot repeat")
        return self


class PersonalPerformanceEntryInput(BaseModel):
    employee_code: str = Field(..., min_length=1, max_length=64)
    metric_code: str = Field(..., min_length=1, max_length=64)
    actual_value: Optional[float] = Field(default=None, ge=0, le=100)
    completed_count: Optional[int] = Field(default=None, ge=0)
    required_count: Optional[int] = Field(default=None, ge=0)
    result: Optional[str] = Field(default=None, pattern=r"^(passed|partial|failed)$")
    note: Optional[str] = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def validate_controlled_input_kind(self):
        has_numeric = self.actual_value is not None
        has_training = (
            self.completed_count is not None or self.required_count is not None
        )
        has_special_task = self.result is not None or self.note is not None
        if sum((has_numeric, has_training, has_special_task)) != 1:
            raise ValueError("exactly one controlled input is required")
        if has_training and (
            self.completed_count is None or self.required_count is None
        ):
            raise ValueError("training counts require both values")
        if has_special_task:
            if self.result is None:
                raise ValueError("special task result is required")
            if self.result in {"partial", "failed"} and not (self.note or "").strip():
                raise ValueError("partial or failed special task requires a note")
        return self


class PersonalPerformanceEntryApplyRequest(BaseModel):
    year_month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    expected_plan_version: int = Field(..., ge=1)
    entries: List[PersonalPerformanceEntryInput] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_entry_keys(self):
        keys = [
            (item.employee_code.strip(), item.metric_code.strip())
            for item in self.entries
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("employee metric entries cannot repeat")
        return self


class PersonalPerformanceMetricResponse(BaseModel):
    metric_code: str
    metric_name: str
    metric_direction: str
    input_kind: str
    sort_key: int = 0
    default_target_value: Optional[float] = None
    unit: Optional[str] = None
    max_score: int = 0
    guidance: Optional[str] = None
    scoring_rule_version: Optional[str] = None


class PersonalPerformanceWorkbenchResponse(BaseModel):
    year_month: str
    calculation_mode: str = "legacy_inputs"
    plan_version: Optional[int] = None
    scope_confirmed: bool = False
    legacy_read_only: bool = False
    has_legacy_records: bool = False
    metrics: List[PersonalPerformanceMetricResponse] = Field(default_factory=list)


class PersonalPerformanceScopeEmployeeResponse(BaseModel):
    employee_code: str
    employee_name: str
    department_name: Optional[str] = None
    position_name: Optional[str] = None
    is_included: bool = True
    exclusion_note: Optional[str] = None
    eligibility_status: str
    blocking_reasons: List[str] = Field(default_factory=list)


class PersonalPerformanceScopeResponse(BaseModel):
    year_month: str
    plan_version: Optional[int] = None
    scope_confirmed: bool = False
    employees: List[PersonalPerformanceScopeEmployeeResponse] = Field(
        default_factory=list
    )


class PersonalPerformanceEntryMetricResponse(BaseModel):
    metric_code: str
    metric_name: str
    input_kind: str
    input_payload: Dict[str, Any] = Field(default_factory=dict)
    target_value: Optional[float] = None
    max_score: int = 0
    auto_score: Optional[int] = None
    status: str
    guidance: Optional[str] = None
    formula: Optional[str] = None


class PersonalPerformanceEntryEmployeeResponse(BaseModel):
    employee_code: str
    employee_name: str
    status: str
    metrics: List[PersonalPerformanceEntryMetricResponse] = Field(default_factory=list)


class PersonalPerformanceEntriesResponse(BaseModel):
    year_month: str
    scope_confirmed: bool
    employees: List[PersonalPerformanceEntryEmployeeResponse] = Field(
        default_factory=list
    )
    completion: Dict[str, int] = Field(default_factory=dict)


class EmployeePerformanceTemplateMetric(BaseModel):
    metric_code: str
    metric_name: str
    metric_direction: str
    target_value: float
    achieved_value: float
    max_score: float
    manual_score_enabled: bool = False
    manual_score_value: Optional[float] = None


class EmployeePerformanceTemplateResponse(BaseModel):
    template_code: str
    template_name: str
    position_name: Optional[str] = None
    recommended: bool = False
    metrics: List[EmployeePerformanceTemplateMetric]


class EmployeePerformanceTemplateApplyRequest(BaseModel):
    employee_code: str = Field(..., min_length=1, max_length=64)
    year_month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    template_code: Optional[str] = Field(None, min_length=1, max_length=64)
    overwrite: bool = False
