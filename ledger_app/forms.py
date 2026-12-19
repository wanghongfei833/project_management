from __future__ import annotations

from datetime import date

from flask_wtf import FlaskForm
from wtforms import (
    BooleanField,
    DateField,
    DecimalField,
    PasswordField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.validators import (
    DataRequired,
    EqualTo,
    Length,
    NumberRange,
    Optional,
    ValidationError,
)
from wtforms import SelectMultipleField

from .project_finance import (
    BROKER_DIR_NET_FROM_BROKER,
    BROKER_DIR_WE_PAY,
    BROKER_MODE_FIXED,
    BROKER_MODE_PERCENT,
)
from .services.fund_pool import FUND_ACCOUNT_LABELS, FUND_TRANSFER_METHODS
from .sms import normalize_phone, is_valid_phone
from .tax_rules import (
    SMALL_SCALE_EXEMPTION_PERIODS,
    TAX_PAYMENT_METHODS,
    TAX_TYPE_CHOICES,
)


class CommaDecimalField(DecimalField):
    """金额输入允许前端千分位逗号，服务端统一清洗后再解析。"""

    def process_formdata(self, valuelist):
        if valuelist:
            valuelist = [
                str(valuelist[0]).replace(",", "").replace("，", "").replace("¥", "").strip()
            ]
        return super().process_formdata(valuelist)


def phone_validator(form, field):
    """校验手机号（允许 +86/空格/横线，存库前统一成 11 位数字）。

    留空是允许的：表示这个人不接收短信提醒（例如 admin 账号、还没定号码的实习生）。
    """
    raw = (field.data or "").strip()
    if not raw:
        return
    if not is_valid_phone(raw):
        raise ValidationError("请输入正确的 11 位手机号")


class LoginForm(FlaskForm):
    username = StringField("用户名", validators=[DataRequired(), Length(max=64)])
    password = PasswordField("密码", validators=[DataRequired(), Length(max=128)])


class ProjectForm(FlaskForm):
    name = StringField("项目名称", validators=[DataRequired(), Length(max=256)])
    leader_user_id = SelectField("负责人", coerce=int, validators=[DataRequired()])
    planned_start_date = DateField("计划开始日期", validators=[DataRequired()])
    planned_end_date = DateField("计划结束日期（终止时间）", validators=[DataRequired()])
    expected_income_yuan = CommaDecimalField(
        "项目合同总金额（元，全额）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0)],
    )
    referral_ratio_percent = DecimalField(
        "中介比例 B（%，占客户合同全额）",
        places=4,
        rounding=None,
        validators=[Optional(), NumberRange(min=0, max=100)],
    )
    broker_fee_mode = SelectField(
        "中介分成方式",
        choices=[
            (BROKER_MODE_PERCENT, "按比例（%）"),
            (BROKER_MODE_FIXED, "固定金额（项目总中介费用）"),
        ],
        validators=[DataRequired()],
    )
    broker_fee_direction = SelectField(
        "中介款项方式",
        choices=[
            # 注意：合同一律填「客户全额」，两种方式的差别只在流水记净额还是全额
            (
                BROKER_DIR_NET_FROM_BROKER,
                "中介先从客户款里扣（我方到账＝净额；合同仍填客户全额）",
            ),
            (
                BROKER_DIR_WE_PAY,
                "客户全额打给我们，我们另付中介（流水记客户全额）",
            ),
        ],
        validators=[DataRequired()],
    )
    broker_fixed_fee_yuan = CommaDecimalField(
        "中介固定费用（元，总额）",
        places=2,
        rounding=None,
        validators=[Optional(), NumberRange(min=0)],
    )
    status = SelectField(
        "状态",
        choices=[
            ("open", "进行中"),
            ("completed", "已完工待清算"),
            ("terminated", "提前终止"),
        ],
        validators=[DataRequired()],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])
    parent_project_id = SelectField("隶属于（父项目）", coerce=int, validators=[Optional()])
    can_dividend = SelectField(
        "允许分红",
        choices=[(1, "是——独立分红，利润归该项目"), (2, "否——利润自动回流到父项目")],
        coerce=int, validators=[DataRequired()],
    )
    member_user_ids = SelectMultipleField("项目成员", coerce=int, validators=[Optional()])


class ProjectEndDateChangeForm(FlaskForm):
    new_end_date = DateField("新的计划结束日期", validators=[DataRequired()])


class ProjectUpdateForm(FlaskForm):
    title = StringField("标题", validators=[Optional(), Length(max=256)])
    body = TextAreaField("详细内容", validators=[DataRequired(), Length(min=1, max=20000)])


class ProjectDividendForm(FlaskForm):
    recipient_key = SelectField(
        "分红对象", coerce=str, validators=[Optional()], validate_choice=False
    )
    new_recipient_name = StringField(
        "新增分红对象",
        validators=[Optional(), Length(max=128)],
        render_kw={"placeholder": "输入后将加入下拉"},
    )
    amount_yuan = CommaDecimalField(
        "本次分红金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


# 对方选项常量
CP_INCOME_OWNER = "业主[甲方]"
CP_INCOME_OTHER = "其他（收入）"
CP_EXPENSE_MEMBER = "项目人员"
CP_EXPENSE_REIMBURSE = "报销款"
CP_EXPENSE_BROKER = "中介费"
CP_EXPENSE_SUPPLIER = "供应商"
CP_EXPENSE_OUTSOURCING = "外包款"
CP_EXPENSE_REFUND = "业主退款"
CP_EXPENSE_OTHER = "其他"

INCOME_CP_CHOICES = [
    (CP_INCOME_OWNER, "业主[甲方]"),
    (CP_INCOME_OTHER, "其他（备注必填）"),
]

EXPENSE_CP_CHOICES = [
    (CP_EXPENSE_MEMBER, "项目人员（选人）"),
    (CP_EXPENSE_REIMBURSE, "报销款"),
    (CP_EXPENSE_BROKER, "中介费"),
    (CP_EXPENSE_SUPPLIER, "供应商"),
    (CP_EXPENSE_OUTSOURCING, "外包款"),
    (CP_EXPENSE_REFUND, "业主退款"),
    (CP_EXPENSE_OTHER, "其他"),
]


class TransactionForm(FlaskForm):
    type = SelectField(
        "类型", choices=[("income", "收入"), ("expense", "支出")], validators=[DataRequired()]
    )
    project_id = SelectField(
        "所属项目",
        coerce=int,
        validators=[
            DataRequired(message="必须选择项目"),
            NumberRange(min=1, message="必须选择有效项目"),
        ],
    )
    amount_yuan = CommaDecimalField(
        "金额（元）", places=2, rounding=None, validators=[DataRequired(), NumberRange(min=0.01)]
    )
    occur_date = DateField("发生日期", default=date.today, validators=[DataRequired()])
    settled = BooleanField("已到账/已付款", default=True)
    is_vat_payment = BooleanField(
        "增值税缴纳",
        default=False,
        false_values=(False, "false", "", "0"),
    )
    fund_account = SelectField(
        "到账/付款账户",
        choices=[(key, label) for key, label in FUND_ACCOUNT_LABELS.items()],
        default="public",
        validators=[DataRequired()],
    )
    counterparty = SelectField("对方", coerce=str, validators=[DataRequired()], choices=[], validate_choice=False)
    recipient_user_id = SelectField("项目人员", coerce=int, validators=[Optional()], choices=[], validate_choice=False)
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class TransactionEditForm(FlaskForm):
    type = SelectField(
        "类型", choices=[("income", "收入"), ("expense", "支出")], validators=[DataRequired()]
    )
    amount_yuan = CommaDecimalField(
        "金额（元）", places=2, rounding=None, validators=[DataRequired(), NumberRange(min=0.01)]
    )
    occur_date = DateField("发生日期", default=date.today, validators=[DataRequired()])
    settled = BooleanField("已到账/已付款", default=True)
    fund_account = SelectField(
        "到账/付款账户",
        choices=[(key, label) for key, label in FUND_ACCOUNT_LABELS.items()],
        default="public",
        validators=[DataRequired()],
    )
    counterparty = SelectField("对方", coerce=str, validators=[DataRequired()], choices=[], validate_choice=False)
    recipient_user_id = SelectField("项目人员", coerce=int, validators=[Optional()], choices=[], validate_choice=False)
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class ProjectOutsourcingForm(FlaskForm):
    title = StringField(
        "外包内容",
        validators=[DataRequired(), Length(min=1, max=256)],
    )
    vendor_name = StringField(
        "外包方",
        validators=[DataRequired(), Length(min=1, max=256)],
        render_kw={"placeholder": "外包个人或公司名称"},
    )
    linked_child_project_id = SelectField(
        "关联子项目（可选）",
        coerce=int,
        default=0,
        choices=[],
        validate_choice=False,
    )
    contract_amount_yuan = CommaDecimalField(
        "外包合同金额（元）",
        places=2,
        rounding=None,
        validators=[Optional(), NumberRange(min=0.01)],
    )
    status = SelectField(
        "状态",
        choices=[
            ("active", "进行中"),
            ("completed", "已完成"),
            ("cancelled", "已取消"),
        ],
        default="active",
        validators=[DataRequired()],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


INVOICE_TAX_RATE_CHOICES = [
    ("0", "0%"),
    ("0.01", "1%"),
    ("0.03", "3%"),
    ("0.06", "6%"),
    ("0.09", "9%"),
    ("0.13", "13%"),
]

INVOICE_PRICE_TAX_MODE_CHOICES = [
    ("inclusive", "含税金额（价税合计）"),
    ("exclusive", "不含税金额（税额另加）"),
]


class InvoiceForm(FlaskForm):
    direction = SelectField(
        "发票方向",
        choices=[("input", "进项发票（收到）"), ("output", "销项发票（开出）")],
        validators=[DataRequired()],
    )
    project_id = SelectField(
        "关联项目（可选）", coerce=int, default=0, choices=[]
    )
    invoice_type = SelectField(
        "发票类型",
        choices=[
            ("digital_special", "数电专用发票"),
            ("digital_general", "数电普通发票"),
            ("vat_special", "增值税专用发票"),
            ("vat_general", "增值税普通发票"),
            ("other", "其他票据"),
        ],
        validators=[DataRequired()],
    )
    invoice_code = StringField(
        "发票代码", validators=[Optional(), Length(max=64)]
    )
    invoice_number = StringField(
        "发票号码",
        validators=[DataRequired(), Length(max=64)],
        render_kw={"placeholder": "数电票可直接填写 20 位号码"},
    )
    issue_date = DateField(
        "开票日期", default=date.today, validators=[DataRequired()]
    )
    seller_name = StringField(
        "销售方名称", validators=[Optional(), Length(max=256)]
    )
    seller_tax_no = StringField(
        "销售方税号", validators=[Optional(), Length(max=64)]
    )
    buyer_name = StringField(
        "购买方名称", validators=[Optional(), Length(max=256)]
    )
    buyer_tax_no = StringField(
        "购买方税号", validators=[Optional(), Length(max=64)]
    )
    description = StringField(
        "项目/服务摘要", validators=[Optional(), Length(max=512)]
    )
    total_yuan = CommaDecimalField(
        "开票金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    price_tax_mode = SelectField(
        "金额口径",
        choices=INVOICE_PRICE_TAX_MODE_CHOICES,
        default="inclusive",
        validators=[DataRequired()],
    )
    tax_rate = SelectField(
        "税率",
        choices=INVOICE_TAX_RATE_CHOICES,
        default="0.06",
        validators=[DataRequired()],
    )
    is_deductible = BooleanField("进项可抵扣", default=True)
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class InvoiceAllocationForm(FlaskForm):
    transaction_id = SelectField(
        "关联流水", coerce=int, default=0, choices=[]
    )
    project_id = SelectField(
        "关联项目", coerce=int, default=0, choices=[]
    )
    outsourcing_item_id = SelectField(
        "关联外包项", coerce=int, default=0, choices=[]
    )
    total_yuan = CommaDecimalField(
        "本次归集金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    note = StringField("备注", validators=[Optional(), Length(max=512)])


class CompanyTaxProfileForm(FlaskForm):
    name = StringField(
        "公司名称", validators=[DataRequired(), Length(max=256)]
    )
    short_name = StringField(
        "公司简称", validators=[DataRequired(), Length(max=128)]
    )
    tax_no = StringField("税号", validators=[Optional(), Length(max=64)])
    legal_representative = StringField(
        "法定代表人", validators=[Optional(), Length(max=128)]
    )
    address = StringField("地址", validators=[Optional(), Length(max=512)])
    phone = StringField("电话", validators=[Optional(), Length(max=64)])
    bank_name = StringField("开户行", validators=[Optional(), Length(max=256)])
    bank_account = StringField(
        "银行账号", validators=[Optional(), Length(max=128)]
    )
    taxpayer_type = SelectField(
        "纳税人类型",
        choices=[("small_scale", "小规模纳税人"), ("general", "一般纳税人")],
        validators=[DataRequired()],
    )
    default_vat_rate_percent = DecimalField(
        "默认增值税率（%）",
        places=2,
        validators=[Optional(), NumberRange(min=0, max=100)],
    )
    input_vat_deductible = SelectField(
        "进项税抵扣",
        choices=[
            ("1", "允许抵扣进项税"),
            ("0", "不可抵扣进项税"),
        ],
        default="1",
        validators=[DataRequired()],
    )
    small_scale_exemption_period = SelectField(
        "小规模免税周期",
        choices=list(SMALL_SCALE_EXEMPTION_PERIODS.items()),
        default="none",
        validators=[DataRequired()],
    )
    small_scale_exemption_threshold_yuan = CommaDecimalField(
        "小规模免税额度（元）",
        places=2,
        rounding=None,
        validators=[Optional(), NumberRange(min=0)],
    )
    corporate_income_tax_rate_percent = DecimalField(
        "企业所得税率（%）",
        places=2,
        validators=[Optional(), NumberRange(min=0, max=100)],
    )
    surtax_rate_percent = DecimalField(
        "附加税合计率（%）",
        places=2,
        validators=[Optional(), NumberRange(min=0, max=100)],
    )
    dividend_tax_rate_percent = DecimalField(
        "分红个税率（%）",
        places=2,
        validators=[Optional(), NumberRange(min=0, max=100)],
    )
    statutory_reserve_rate_percent = DecimalField(
        "法定盈余公积率（%）",
        places=2,
        validators=[Optional(), NumberRange(min=0, max=100)],
    )
    effective_from = DateField(
        "生效日期", default=date.today, validators=[DataRequired()]
    )
    note = TextAreaField("说明", validators=[Optional(), Length(max=2000)])


class CompanyExpenseForm(FlaskForm):
    category = SelectField(
        "费用类别",
        choices=[
            ("管理费", "管理费"),
            ("工资社保", "工资社保"),
            ("房租物业", "房租物业"),
            ("服务器/软件", "服务器/软件"),
            ("差旅", "差旅"),
            ("税费", "税费"),
            ("其他", "其他"),
        ],
        validators=[DataRequired()],
    )
    title = StringField(
        "费用说明", validators=[DataRequired(), Length(max=256)]
    )
    amount_yuan = CommaDecimalField(
        "金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    occur_date = DateField(
        "发生日期", default=date.today, validators=[DataRequired()]
    )
    settled = BooleanField("已支付", default=True)
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class CompanyTaxDeclarationForm(FlaskForm):
    period_start = DateField(
        "税款所属期开始", validators=[DataRequired()]
    )
    period_end = DateField(
        "税款所属期结束", validators=[DataRequired()]
    )
    period_label = StringField(
        "期间说明", validators=[Optional(), Length(max=128)]
    )
    tax_type = SelectField(
        "税种",
        choices=TAX_TYPE_CHOICES,
        validators=[DataRequired()],
    )
    project_id = SelectField(
        "归属项目（可选）",
        coerce=int,
        default=0,
        choices=[],
    )
    declared_yuan = CommaDecimalField(
        "申报金额（元，留空按系统估算）",
        places=2,
        rounding=None,
        validators=[Optional(), NumberRange(min=0)],
    )
    declaration_date = DateField(
        "申报日期", default=date.today, validators=[DataRequired()]
    )
    due_date = DateField("缴款期限", validators=[Optional()])
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class CompanyTaxPaymentForm(FlaskForm):
    payment_date = DateField(
        "缴纳日期", default=date.today, validators=[DataRequired()]
    )
    amount_yuan = CommaDecimalField(
        "本次缴纳金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    fund_account = SelectField(
        "付款账户",
        choices=[
            ("public", FUND_ACCOUNT_LABELS["public"]),
            ("pool", FUND_ACCOUNT_LABELS["pool"]),
        ],
        default="public",
        validators=[DataRequired()],
    )
    payment_method = SelectField(
        "缴纳方式",
        choices=[(item, item) for item in TAX_PAYMENT_METHODS],
        default="银行转账",
        validators=[DataRequired()],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class CompanyShareholderForm(FlaskForm):
    name = StringField(
        "股东姓名", validators=[DataRequired(), Length(max=128)]
    )
    user_id = SelectField(
        "关联系统账号（可选）", coerce=int, default=0, choices=[]
    )
    share_ratio_percent = DecimalField(
        "持股比例（%）",
        places=4,
        validators=[DataRequired(), NumberRange(min=0, max=100)],
    )
    effective_from = DateField(
        "生效日期", default=date.today, validators=[DataRequired()]
    )
    effective_to = DateField("结束日期", validators=[Optional()])
    note = StringField("备注", validators=[Optional(), Length(max=256)])


class DividendDeclarationForm(FlaskForm):
    period_start = DateField(
        "利润期间开始", validators=[DataRequired()]
    )
    period_end = DateField("利润期间结束", validators=[DataRequired()])
    period_label = StringField(
        "期间说明", validators=[DataRequired(), Length(max=128)]
    )
    total_dividend_yuan = CommaDecimalField(
        "本次分红总额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class DividendBonusForm(FlaskForm):
    recipient_name = StringField(
        "领取人", validators=[DataRequired(), Length(max=128)]
    )
    gross_yuan = CommaDecimalField(
        "税前金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    tax_yuan = CommaDecimalField(
        "代扣税/税费（元）",
        places=2,
        rounding=None,
        validators=[Optional(), NumberRange(min=0)],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class IntercompanyTransactionForm(FlaskForm):
    from_company_id = SelectField(
        "付款/采购公司", coerce=int, validators=[DataRequired()]
    )
    to_company_id = SelectField(
        "收款/提供公司", coerce=int, validators=[DataRequired()]
    )
    from_project_id = SelectField(
        "采购公司项目（可选）", coerce=int, default=0, choices=[]
    )
    to_project_id = SelectField(
        "提供公司项目（可选）", coerce=int, default=0, choices=[]
    )
    title = StringField(
        "关联交易内容", validators=[DataRequired(), Length(max=256)]
    )
    amount_yuan = CommaDecimalField(
        "金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    occur_date = DateField(
        "发生日期", default=date.today, validators=[DataRequired()]
    )
    status = SelectField(
        "状态",
        choices=[("planned", "计划中"), ("settled", "已结算"), ("cancelled", "已取消")],
        default="settled",
        validators=[DataRequired()],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class FundTransferForm(FlaskForm):
    direction = SelectField(
        "划转方向",
        choices=[
            ("to_pool", "对公账户 → 项目资金池"),
            ("from_pool", "项目资金池 → 对公账户"),
        ],
        default="to_pool",
        validators=[DataRequired()],
    )
    amount_yuan = CommaDecimalField(
        "划转金额（元）",
        places=2,
        rounding=None,
        validators=[DataRequired(), NumberRange(min=0.01)],
    )
    occur_date = DateField("划转日期", default=date.today, validators=[DataRequired()])
    method = SelectField(
        "划转方式",
        choices=[(m, m) for m in FUND_TRANSFER_METHODS],
        default="银行转账",
        validators=[DataRequired()],
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class FundPoolSettingsForm(FlaskForm):
    name = StringField("资金池名称", validators=[Optional(), Length(max=128)])
    custodian_user_id = SelectField(
        "资金池保管人", coerce=int, validators=[DataRequired()]
    )


class ProjectAdjustmentForm(FlaskForm):
    amount_yuan = CommaDecimalField(
        "追加应收（元）", places=2, rounding=None, validators=[DataRequired(), NumberRange(min=0.01)]
    )
    note = TextAreaField("备注", validators=[Optional(), Length(max=2000)])


class UserCreateForm(FlaskForm):
    username = StringField("用户名", validators=[DataRequired(), Length(min=2, max=64)])
    phone = StringField(
        "手机号（可留空）",
        validators=[Optional(), phone_validator],
        render_kw={"placeholder": "11 位手机号；留空＝该用户不收短信提醒"},
    )
    role = SelectField(
        "角色",
        choices=[("viewer", "只读"), ("admin", "管理员")],
        validators=[DataRequired()],
    )
    is_active = BooleanField("启用", default=True)
    password = PasswordField(
        "初始密码（可留空）",
        validators=[Optional(), Length(min=6, max=128)],
    )


class UserEditForm(FlaskForm):
    phone = StringField(
        "手机号（可留空）",
        validators=[Optional(), phone_validator],
        render_kw={"placeholder": "11 位手机号；留空＝该用户不收短信提醒"},
    )
    role = SelectField(
        "角色",
        choices=[("viewer", "只读"), ("admin", "管理员")],
        validators=[DataRequired()],
    )
    is_active = BooleanField("启用", default=True)
    is_finance = BooleanField("财务（可打款、确认到账）", default=False)


class ChangePasswordForm(FlaskForm):
    current_password = PasswordField("当前密码", validators=[DataRequired(), Length(max=128)])
    new_password = PasswordField("新密码", validators=[DataRequired(), Length(min=6, max=128)])
    new_password2 = PasswordField(
        "确认新密码",
        validators=[DataRequired(), EqualTo("new_password", message="两次输入的新密码不一致")],
    )
