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
