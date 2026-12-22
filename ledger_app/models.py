from __future__ import annotations

from datetime import datetime, date
from enum import Enum

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db, login_manager


class Role(str, Enum):
    ADMIN = "admin"
    VIEWER = "viewer"


APPROVAL_TX_CREATE = "tx_create"
APPROVAL_TX_EDIT = "tx_edit"
APPROVAL_TX_DELETE = "tx_delete"
APPROVAL_PROJECT_ADJUST = "project_adjust"
APPROVAL_PROJECT_END = "project_end"
APPROVAL_PROJECT_REVIVE = "project_revive"
APPROVAL_PROJECT_DELETE = "project_delete"
APPROVAL_PROJECT_END_DATE = "project_end_date"

APPROVAL_REQUEST_TYPES = (
    APPROVAL_TX_CREATE,
    APPROVAL_TX_EDIT,
    APPROVAL_TX_DELETE,
    APPROVAL_PROJECT_ADJUST,
    APPROVAL_PROJECT_END,
    APPROVAL_PROJECT_REVIVE,
    APPROVAL_PROJECT_DELETE,
    APPROVAL_PROJECT_END_DATE,
)


class Company(db.Model):
    """公司经营主体 / 账套。所有项目、发票和利润数据按公司隔离。"""

    __tablename__ = "companies"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(256), unique=True, nullable=False)
    short_name = db.Column(db.String(128), nullable=False)
    tax_no = db.Column(db.String(64), nullable=True)
    legal_representative = db.Column(db.String(128), nullable=True)
    address = db.Column(db.String(512), nullable=True)
    phone = db.Column(db.String(64), nullable=True)
    bank_name = db.Column(db.String(256), nullable=True)
    bank_account = db.Column(db.String(128), nullable=True)
    taxpayer_type = db.Column(
        db.String(16), nullable=False, default="small_scale"
    )  # small_scale / general
    is_default = db.Column(db.Boolean, nullable=False, default=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    memberships = db.relationship(
        "CompanyUserRole",
        back_populates="company",
        cascade="all, delete-orphan",
    )
    tax_profiles = db.relationship(
        "CompanyTaxProfile",
        back_populates="company",
        cascade="all, delete-orphan",
    )


class CompanyTaxProfile(db.Model):
    """公司税务口径，按生效日期保存，切换纳税人身份不改历史。"""

    __tablename__ = "company_tax_profiles"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    taxpayer_type = db.Column(
        db.String(16), nullable=False, default="small_scale"
    )
    default_vat_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0
    )
    default_price_tax_mode = db.Column(
        db.String(16),
        nullable=False,
        default="inclusive",
        server_default="inclusive",
    )
    input_vat_deductible = db.Column(
        db.Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    small_scale_exemption_period = db.Column(
        db.String(16),
        nullable=False,
        default="none",
        server_default="none",
    )
    small_scale_exemption_threshold_cents = db.Column(
        db.BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    corporate_income_tax_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.25
    )
    surtax_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.12
    )
    dividend_tax_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.20
    )
    statutory_reserve_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.10
    )
    effective_from = db.Column(db.Date, nullable=False, default=date.today)
    effective_to = db.Column(db.Date, nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", back_populates="tax_profiles")


class CompanyUserRole(db.Model):
    """用户对公司的访问权限；同一用户可在不同公司拥有不同角色。"""

    __tablename__ = "company_user_roles"

    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    role = db.Column(
        db.String(24), nullable=False, default="member"
    )  # company_admin / finance / member
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", back_populates="memberships")
    user = db.relationship("User")


class User(db.Model, UserMixin):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    # 手机号：用于待办超时短信提醒（admin 在用户管理里维护）
    phone = db.Column(db.String(32), nullable=True)
    role = db.Column(db.String(16), nullable=False, default=Role.VIEWER.value)
    # 财务：可以执行打款、确认到账（管理员默认拥有财务权限）
    is_finance = db.Column(db.Boolean, nullable=False, default=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    shareholder_link = db.relationship(
        "UserShareholderLink", back_populates="user", uselist=False
    )

    def set_password(self, password: str):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class SmsNotification(db.Model):
    """短信发送记录：按人聚合，一个人一次发送算一条。

    明细拆分见 SmsNotificationProject，用于「某个项目给谁发过多少条短信」的溯源。
    """

    __tablename__ = "sms_notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    username = db.Column(db.String(64), nullable=True)  # 发送时的用户名快照
    phone = db.Column(db.String(32), nullable=False)  # 发送时的号码快照
    pending_count = db.Column(db.Integer, nullable=False, default=0)
    content = db.Column(db.Text, nullable=True)  # 实际发送的短信正文
    status = db.Column(db.String(16), nullable=False, default="sent", index=True)  # sent/failed/skipped
    provider = db.Column(db.String(32), nullable=False, default="aliyun")
    template_code = db.Column(db.String(64), nullable=True)
    request_id = db.Column(db.String(64), nullable=True)  # 阿里云 BizId
    error = db.Column(db.Text, nullable=True)
    trigger = db.Column(db.String(16), nullable=False, default="auto", index=True)  # auto/manual/test
    # 这条短信对应的「业务日期」（如日志提醒的当天），用于按天去重；待办提醒为空
    alert_date = db.Column(db.Date, nullable=True, index=True)
    # 运营商投递回执（阿里云 QuerySendDetails，事后同步）
    delivery_status = db.Column(db.String(16), nullable=True, index=True)  # 成功/失败/等待回执
    delivery_error = db.Column(db.String(64), nullable=True)
    delivered_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    user = db.relationship("User", foreign_keys=[user_id])
    projects = db.relationship(
        "SmsNotificationProject",
        back_populates="notification",
        cascade="all, delete-orphan",
    )


class SmsNotificationProject(db.Model):
    """一条短信涉及的项目拆分（本项目当时有多少条待办）。"""

    __tablename__ = "sms_notification_projects"

    id = db.Column(db.Integer, primary_key=True)
    notification_id = db.Column(
        db.Integer,
        db.ForeignKey("sms_notifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(db.Integer, nullable=True, index=True)
    project_name = db.Column(db.String(256), nullable=True)
    item_count = db.Column(db.Integer, nullable=False, default=0)

    notification = db.relationship("SmsNotification", back_populates="projects")


@login_manager.user_loader
def load_user(user_id: str):
    try:
        uid = int(user_id)
    except ValueError:
        return None
    return db.session.get(User, uid)


class Shareholder(db.Model):
    __tablename__ = "shareholders"

    id = db.Column(db.Integer, primary_key=True)
    display_name = db.Column(db.String(128), unique=True, nullable=False)
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    periods = db.relationship("ShareholdingPeriod", back_populates="shareholder")
    user_link = db.relationship(
        "UserShareholderLink", back_populates="shareholder", uselist=False
    )


class UserShareholderLink(db.Model):
    __tablename__ = "user_shareholder_links"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    shareholder_id = db.Column(
        db.Integer, db.ForeignKey("shareholders.id"), primary_key=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship("User", back_populates="shareholder_link")
    shareholder = db.relationship("Shareholder", back_populates="user_link")


class ShareholdingPeriod(db.Model):
    __tablename__ = "shareholding_periods"

    id = db.Column(db.Integer, primary_key=True)
    shareholder_id = db.Column(
        db.Integer, db.ForeignKey("shareholders.id"), nullable=False, index=True
    )
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=True)  # null means ongoing
    ratio = db.Column(db.Numeric(10, 6), nullable=False)  # 0~1

    shareholder = db.relationship("Shareholder", back_populates="periods")


class ProjectStatus(str, Enum):
    OPEN = "open"
    COMPLETED = "completed"
    TERMINATED = "terminated"
    CLOSED = "closed"
    LEGACY_ENDED = "ended"


class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    name = db.Column(db.String(256), unique=True, nullable=False)
    expected_income_cents = db.Column(db.BigInteger, nullable=False, default=0)
    referral_ratio = db.Column(db.Numeric(10, 6), nullable=False, default=0)  # 0~1
    # 中介：percent=按比例；fixed=固定总费用（与 broker_fixed_fee_cents 配合）
    broker_fee_mode = db.Column(db.String(16), nullable=False, default="percent")
    # net_from_broker=中介从客户款扣后再付我方（流水为净额）；we_pay_separate=我方另付/分成（流水为全额）
    broker_fee_direction = db.Column(db.String(32), nullable=False, default="we_pay_separate")
    broker_fixed_fee_cents = db.Column(db.BigInteger, nullable=False, default=0)
    status = db.Column(db.String(16), nullable=False, default=ProjectStatus.OPEN.value)
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    ended_at = db.Column(db.DateTime, nullable=True)
    closed_at = db.Column(db.DateTime, nullable=True)
    terminated_at = db.Column(db.DateTime, nullable=True)
    close_note = db.Column(db.Text, nullable=True)
    parent_project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True, index=True)
    can_dividend = db.Column(db.Boolean, nullable=False, default=True)

    leader_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    planned_start_date = db.Column(db.Date, nullable=True)
    planned_end_date = db.Column(db.Date, nullable=True)

    transactions = db.relationship("Transaction", back_populates="project")
    parent_project = db.relationship("Project", remote_side=[id], back_populates="sub_projects")
    sub_projects = db.relationship("Project", back_populates="parent_project")
    adjustments = db.relationship("ProjectExpectedIncomeAdjustment", back_populates="project")
    members = db.relationship("ProjectMember", back_populates="project")
    leader = db.relationship("User", foreign_keys=[leader_user_id])
    company = db.relationship("Company", foreign_keys=[company_id])
    updates = db.relationship("ProjectUpdate", back_populates="project")
    dividend_distributions = db.relationship(
        "ProjectDividendDistribution", back_populates="project"
    )
    activity_logs = db.relationship("ProjectActivityLog", back_populates="project")
    fund_pool = db.relationship(
        "ProjectFundPool",
        back_populates="project",
        uselist=False,
        cascade="all, delete-orphan",
    )
    fund_transfers = db.relationship(
        "FundTransfer",
        back_populates="project",
        cascade="all, delete-orphan",
    )


class ProjectActivityLog(db.Model):
    """项目维度的操作审计日志（与「进展记录」分离，偏系统事件）。"""

    __tablename__ = "project_activity_logs"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    action = db.Column(db.String(64), nullable=False, index=True)
    summary = db.Column(db.String(512), nullable=False)
    detail = db.Column(db.Text, nullable=True)
    actor_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project", back_populates="activity_logs")
    actor = db.relationship("User", foreign_keys=[actor_user_id])


class ProjectDividendDistribution(db.Model):
    """分红划出记录（会对应一笔支出流水）。"""

    __tablename__ = "project_dividend_distributions"

    id = db.Column(db.Integer, primary_key=True)
    transaction_id = db.Column(
        db.Integer, db.ForeignKey("transactions.id", ondelete="CASCADE"), nullable=True, index=True
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    recipient_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    recipient_name = db.Column(db.String(128), nullable=True)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    project = db.relationship("Project", back_populates="dividend_distributions")
    company = db.relationship("Company", foreign_keys=[company_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    recipient_user = db.relationship("User", foreign_keys=[recipient_user_id])
    transaction = db.relationship("Transaction")


class ProjectDividendRecipient(db.Model):
    """某项目可分红对象（名字），用于下拉复用。"""

    __tablename__ = "project_dividend_recipients"

    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    name = db.Column(db.String(128), primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    project = db.relationship("Project")
    created_by = db.relationship("User")


class ProjectAdjustmentApproval(db.Model):
    """项目应收追加的审批记录。"""
    __tablename__ = "project_adjustment_approvals"

    id = db.Column(db.Integer, primary_key=True)
    adjustment_id = db.Column(
        db.Integer,
        db.ForeignKey("project_expected_income_adjustments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    adjustment = db.relationship("ProjectExpectedIncomeAdjustment", back_populates="approvals")
    user = db.relationship("User")


class ProjectExpectedIncomeAdjustment(db.Model):
    __tablename__ = "project_expected_income_adjustments"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id"), nullable=False, index=True
    )
    amount_cents = db.Column(db.BigInteger, nullable=False)  # positive to add expected income
    note = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(16), nullable=False, default="active")  # active/pending/executed/cancelled
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project", back_populates="adjustments")
    approvals = db.relationship("ProjectAdjustmentApproval", back_populates="adjustment")


class ProjectMember(db.Model):
    __tablename__ = "project_members"

    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id"), primary_key=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project", back_populates="members")
    user = db.relationship("User")


class ApprovalRequestVoter(db.Model):
    """审批发起时冻结的普通审批人名单。

    普通审批人 = 项目内启用中的非 admin 成员。发起人不自动同意，
    因此也会保留在这张表中，后续需要自己点击一次「普通同意」。
    """

    __tablename__ = "approval_request_voters"

    request_type = db.Column(db.String(32), primary_key=True)
    request_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class ApprovalRequestOverride(db.Model):
    """负责人或管理员的管理审核记录。

    管理审核与普通同意分表保存，因此同一个人可以先点「普通同意」，
    之后即使普通流程仍未完成，也仍可另行点击「负责人/管理员审核通过」。
    """

    __tablename__ = "approval_request_overrides"

    request_type = db.Column(db.String(32), primary_key=True)
    request_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    approver_role = db.Column(db.String(16), nullable=False)  # leader / admin
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class ProjectLogRule(db.Model):
    """项目日志撰写规则：某人需要按指定星期（1=周一 … 7=周日）写日志。

    weekdays 存成 "1,3,5" 这样的 CSV；七个都选就是「每天」。
    """

    __tablename__ = "project_log_rules"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    weekdays = db.Column(db.String(32), nullable=False, default="1,2,3,4,5,6,7")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project")
    user = db.relationship("User", foreign_keys=[user_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class ProjectDeleteRequest(db.Model):
    __tablename__ = "project_delete_requests"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id"), nullable=False, index=True
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    approvals = db.relationship("ProjectDeleteApproval", back_populates="request")


class ProjectDeleteApproval(db.Model):
    __tablename__ = "project_delete_approvals"

    request_id = db.Column(
        db.Integer, db.ForeignKey("project_delete_requests.id"), primary_key=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("ProjectDeleteRequest", back_populates="approvals")
    user = db.relationship("User")


class ProjectEndDateChangeRequest(db.Model):
    __tablename__ = "project_end_date_change_requests"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled

    old_end_date = db.Column(db.Date, nullable=False)
    new_end_date = db.Column(db.Date, nullable=False)

    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    project = db.relationship("Project")
    approvals = db.relationship("ProjectEndDateChangeApproval", back_populates="request")


class ProjectEndDateChangeApproval(db.Model):
    __tablename__ = "project_end_date_change_approvals"

    request_id = db.Column(
        db.Integer,
        db.ForeignKey("project_end_date_change_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("ProjectEndDateChangeRequest", back_populates="approvals")
    user = db.relationship("User")


class ProjectEndRequest(db.Model):
    """项目终止申请。"""
    __tablename__ = "project_end_requests"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    project = db.relationship("Project")
    approvals = db.relationship("ProjectEndApproval", back_populates="request")


class ProjectEndApproval(db.Model):
    """项目终止的审批记录。"""
    __tablename__ = "project_end_approvals"

    request_id = db.Column(
        db.Integer,
        db.ForeignKey("project_end_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("ProjectEndRequest", back_populates="approvals")
    user = db.relationship("User")


class ProjectReviveRequest(db.Model):
    """项目复活申请。"""
    __tablename__ = "project_revive_requests"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    project = db.relationship("Project")
    approvals = db.relationship("ProjectReviveApproval", back_populates="request")


class ProjectReviveApproval(db.Model):
    """项目复活的审批记录。"""
    __tablename__ = "project_revive_approvals"

    request_id = db.Column(
        db.Integer,
        db.ForeignKey("project_revive_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("ProjectReviveRequest", back_populates="approvals")
    user = db.relationship("User")


class ProjectUpdate(db.Model):
    __tablename__ = "project_updates"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    body = db.Column(db.Text, nullable=False)
    title = db.Column(db.String(256), nullable=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project", back_populates="updates")
    attachments = db.relationship("ProjectUpdateAttachment", back_populates="update")
    author = db.relationship("User", foreign_keys=[created_by_user_id])


class ProjectUpdateAttachment(db.Model):
    __tablename__ = "project_update_attachments"

    id = db.Column(db.Integer, primary_key=True)
    update_id = db.Column(
        db.Integer, db.ForeignKey("project_updates.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename = db.Column(db.String(256), nullable=False)
    stored_path = db.Column(db.String(512), nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    update = db.relationship("ProjectUpdate", back_populates="attachments")


class TransactionType(str, Enum):
    INCOME = "income"
    EXPENSE = "expense"


class FundAccount(str, Enum):
    PUBLIC = "public"
    POOL = "pool"


class Transaction(db.Model):
    __tablename__ = "transactions"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status = db.Column(db.String(16), nullable=False, default="active", index=True)  # active/pending
    type = db.Column(db.String(16), nullable=False, index=True)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    occur_date = db.Column(db.Date, nullable=False, default=date.today)
    settled = db.Column(db.Boolean, nullable=False, default=True)
    # 资金实际所在账户：public=对公账户，pool=项目资金池
    fund_account = db.Column(
        db.String(16),
        nullable=False,
        default=FundAccount.PUBLIC.value,
        server_default=FundAccount.PUBLIC.value,
        index=True,
    )
    counterparty = db.Column(db.String(256), nullable=True)
    recipient_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    note = db.Column(db.Text, nullable=True)
    is_void = db.Column(db.Boolean, nullable=False, default=False)
    # 付款闭环（仅支出/到账确认使用）：pending→approved→paid→closed；rejected 驳回
    payment_status = db.Column(db.String(16), nullable=True, index=True)
    paid_amount_cents = db.Column(db.BigInteger, nullable=True)  # 实付金额（可能≠申请金额）
    paid_at = db.Column(db.DateTime, nullable=True)             # 付款/到账时间
    paid_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    payment_method = db.Column(db.String(32), nullable=True)    # 转账/现金/微信/支付宝…
    closed_at = db.Column(db.DateTime, nullable=True)           # 回单齐全、闭环时间
    reject_reason = db.Column(db.String(255), nullable=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    invoice_status = db.Column(
        db.String(24), nullable=False, default="none", index=True
    )  # none / pending_input / pending_output / done
    is_vat_payment = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        server_default="0",
        index=True,
    )
    vat_paid_cents = db.Column(db.BigInteger, nullable=True)
    surtax_paid_cents = db.Column(db.BigInteger, nullable=True)
    inferred_surtax_rate = db.Column(
        db.Numeric(8, 4), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project", back_populates="transactions")
    company = db.relationship("Company", foreign_keys=[company_id])
    attachments = db.relationship("Attachment", back_populates="transaction")
    edit_requests = db.relationship("TransactionEditRequest", back_populates="transaction")
    delete_requests = db.relationship("TransactionDeleteRequest", back_populates="transaction")
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    recipient_user = db.relationship("User", foreign_keys=[recipient_user_id])
    paid_by = db.relationship("User", foreign_keys=[paid_by_user_id])


class VatPaymentIncomeLink(db.Model):
    """增值税缴款流水与对应收入流水的关联。"""

    __tablename__ = "vat_payment_income_links"
    __table_args__ = (
        db.UniqueConstraint(
            "tax_transaction_id",
            "income_transaction_id",
            name="uq_vat_payment_income_link",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    tax_transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    income_transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    income_gross_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    output_vat_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(
        db.DateTime, nullable=False, default=datetime.utcnow
    )

    tax_transaction = db.relationship(
        "Transaction", foreign_keys=[tax_transaction_id]
    )
    income_transaction = db.relationship(
        "Transaction", foreign_keys=[income_transaction_id]
    )
    created_by = db.relationship(
        "User", foreign_keys=[created_by_user_id]
    )


class TransactionEditRequest(db.Model):
    __tablename__ = "transaction_edit_requests"

    id = db.Column(db.Integer, primary_key=True)
    transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled

    new_type = db.Column(db.String(16), nullable=False)
    new_amount_cents = db.Column(db.BigInteger, nullable=False)
    new_occur_date = db.Column(db.Date, nullable=False)
    new_settled = db.Column(db.Boolean, nullable=False)
    new_fund_account = db.Column(
        db.String(16),
        nullable=False,
        default=FundAccount.PUBLIC.value,
        server_default=FundAccount.PUBLIC.value,
    )
    new_counterparty = db.Column(db.String(256), nullable=True)
    new_recipient_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    new_note = db.Column(db.Text, nullable=True)
    new_invoice_status = db.Column(db.String(24), nullable=True)
    new_invoice_payload = db.Column(db.Text, nullable=True)

    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    transaction = db.relationship("Transaction", back_populates="edit_requests")
    project = db.relationship("Project")
    approvals = db.relationship("TransactionEditApproval", back_populates="request")


class ProjectFundPool(db.Model):
    """项目虚拟资金池：钱由保管人代管，但仍属于项目可用资金。"""

    __tablename__ = "project_fund_pools"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    name = db.Column(db.String(128), nullable=False, default="项目资金池")
    custodian_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True, index=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    project = db.relationship("Project", back_populates="fund_pool")
    custodian = db.relationship("User", foreign_keys=[custodian_user_id])
    transfers = db.relationship("FundTransfer", back_populates="pool")


class FundTransfer(db.Model):
    """项目内部的公户/资金池划转，不计收入、支出或利润。"""

    __tablename__ = "fund_transfers"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    pool_id = db.Column(
        db.Integer,
        db.ForeignKey("project_fund_pools.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_account = db.Column(db.String(16), nullable=False)
    to_account = db.Column(db.String(16), nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    occur_date = db.Column(db.Date, nullable=False, default=date.today)
    method = db.Column(db.String(32), nullable=False, default="银行转账")
    note = db.Column(db.Text, nullable=True)
    is_void = db.Column(db.Boolean, nullable=False, default=False)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    project = db.relationship("Project", back_populates="fund_transfers")
    pool = db.relationship("ProjectFundPool", back_populates="transfers")
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    attachments = db.relationship(
        "FundTransferAttachment",
        back_populates="transfer",
        cascade="all, delete-orphan",
    )


class FundTransferAttachment(db.Model):
    __tablename__ = "fund_transfer_attachments"

    id = db.Column(db.Integer, primary_key=True)
    transfer_id = db.Column(
        db.Integer,
        db.ForeignKey("fund_transfers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    filename = db.Column(db.String(256), nullable=False)
    stored_path = db.Column(db.String(512), nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    uploaded_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )

    transfer = db.relationship("FundTransfer", back_populates="attachments")
    uploaded_by = db.relationship("User", foreign_keys=[uploaded_by_user_id])


class ProjectLink(db.Model):
    """仅内置 admin 可见的项目关联；子项目侧不知道父项目存在。"""

    __tablename__ = "project_links"

    id = db.Column(db.Integer, primary_key=True)
    parent_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    child_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = db.Column(db.String(16), nullable=False, default="active", index=True)
    start_date = db.Column(db.Date, nullable=False, default=date.today)
    end_date = db.Column(db.Date, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    ended_at = db.Column(db.DateTime, nullable=True)

    parent_project = db.relationship("Project", foreign_keys=[parent_project_id])
    child_project = db.relationship("Project", foreign_keys=[child_project_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class ProjectSubcontractSettlement(db.Model):
    """主项目向分包项目付款的内部结算，两侧账目严格隔离。"""

    __tablename__ = "project_subcontract_settlements"

    id = db.Column(db.Integer, primary_key=True)
    parent_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    child_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    child_transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    amount_cents = db.Column(db.BigInteger, nullable=False)
    status = db.Column(
        db.String(24), nullable=False, default="pending_payment", index=True
    )
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    paid_at = db.Column(db.DateTime, nullable=True)
    received_at = db.Column(db.DateTime, nullable=True)

    parent_project = db.relationship(
        "Project", foreign_keys=[parent_project_id]
    )
    child_project = db.relationship("Project", foreign_keys=[child_project_id])
    parent_transaction = db.relationship(
        "Transaction", foreign_keys=[parent_transaction_id]
    )
    child_transaction = db.relationship(
        "Transaction", foreign_keys=[child_transaction_id]
    )
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class ProjectOutsourcingItem(db.Model):
    """项目外包项：约定外包内容、外包方和合同金额。"""

    __tablename__ = "project_outsourcing_items"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title = db.Column(db.String(256), nullable=False)
    vendor_name = db.Column(db.String(256), nullable=False)
    linked_child_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    child_collects = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    # 手工外包项使用该金额；关联子项目时实时读取子项目合同金额。
    contract_amount_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    status = db.Column(
        db.String(16), nullable=False, default="active", index=True
    )  # active / completed / cancelled
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    project = db.relationship("Project", foreign_keys=[project_id])
    company = db.relationship("Company", foreign_keys=[company_id])
    linked_child_project = db.relationship(
        "Project", foreign_keys=[linked_child_project_id]
    )
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    payments = db.relationship(
        "ProjectOutsourcingPayment",
        back_populates="outsourcing",
        cascade="all, delete-orphan",
    )


class ProjectOutsourcingPayment(db.Model):
    """外包项与项目真实支出流水的关联。

    转款金额、审批、打款状态和凭证全部以关联的 Transaction 为准，
    这里只保存归集关系，避免形成第二套资金账。
    """

    __tablename__ = "project_outsourcing_payments"

    id = db.Column(db.Integer, primary_key=True)
    outsourcing_id = db.Column(
        db.Integer,
        db.ForeignKey("project_outsourcing_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    linked_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    linked_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    outsourcing = db.relationship(
        "ProjectOutsourcingItem", back_populates="payments"
    )
    project = db.relationship("Project", foreign_keys=[project_id])
    company = db.relationship("Company", foreign_keys=[company_id])
    transaction = db.relationship("Transaction")
    linked_by = db.relationship("User", foreign_keys=[linked_by_user_id])


class Invoice(db.Model):
    """进项 / 销项发票台账。"""

    __tablename__ = "invoices"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outsourcing_item_id = db.Column(
        db.Integer,
        db.ForeignKey("project_outsourcing_items.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    direction = db.Column(
        db.String(16), nullable=False, index=True
    )  # input / output
    invoice_type = db.Column(
        db.String(32), nullable=False, default="other", index=True
    )
    invoice_code = db.Column(db.String(64), nullable=True, index=True)
    invoice_number = db.Column(db.String(64), nullable=False, index=True)
    issue_date = db.Column(db.Date, nullable=False, default=date.today, index=True)
    seller_name = db.Column(db.String(256), nullable=True)
    seller_tax_no = db.Column(db.String(64), nullable=True)
    buyer_name = db.Column(db.String(256), nullable=True)
    buyer_tax_no = db.Column(db.String(64), nullable=True)
    description = db.Column(db.String(512), nullable=True)
    # inclusive：录入金额为价税合计；exclusive：录入金额为不含税金额。
    price_tax_mode = db.Column(
        db.String(16),
        nullable=False,
        default="inclusive",
        server_default="inclusive",
        index=True,
    )
    amount_excl_tax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    tax_rate = db.Column(db.Numeric(8, 4), nullable=False, default=0)
    tax_amount_cents = db.Column(db.BigInteger, nullable=False, default=0)
    total_cents = db.Column(db.BigInteger, nullable=False, default=0)
    is_deductible = db.Column(db.Boolean, nullable=False, default=True)
    status = db.Column(
        db.String(24), nullable=False, default="pending", index=True
    )  # pending / verified / rejected / red_flushed / cancelled
    is_red = db.Column(db.Boolean, nullable=False, default=False)
    original_invoice_id = db.Column(
        db.Integer,
        db.ForeignKey("invoices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    verified_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    verified_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    project = db.relationship("Project", foreign_keys=[project_id])
    outsourcing_item = db.relationship(
        "ProjectOutsourcingItem", foreign_keys=[outsourcing_item_id]
    )
    original_invoice = db.relationship(
        "Invoice", remote_side=[id], foreign_keys=[original_invoice_id]
    )
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    verified_by = db.relationship("User", foreign_keys=[verified_by_user_id])
    attachments = db.relationship(
        "InvoiceAttachment",
        back_populates="invoice",
        cascade="all, delete-orphan",
    )
    allocations = db.relationship(
        "InvoiceAllocation",
        back_populates="invoice",
        cascade="all, delete-orphan",
    )


class InvoiceAttachment(db.Model):
    __tablename__ = "invoice_attachments"

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(
        db.Integer,
        db.ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    filename = db.Column(db.String(256), nullable=False)
    stored_path = db.Column(db.String(512), nullable=False)
    sha256 = db.Column(db.String(64), nullable=False, index=True)
    uploaded_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    uploaded_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    invoice = db.relationship("Invoice", back_populates="attachments")
    uploaded_by = db.relationship("User", foreign_keys=[uploaded_by_user_id])


class InvoiceAllocation(db.Model):
    """发票与项目、收入/支出流水、外包项的金额归集。"""

    __tablename__ = "invoice_allocations"

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(
        db.Integer,
        db.ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outsourcing_item_id = db.Column(
        db.Integer,
        db.ForeignKey("project_outsourcing_items.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    amount_excl_tax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    tax_amount_cents = db.Column(db.BigInteger, nullable=False, default=0)
    total_cents = db.Column(db.BigInteger, nullable=False, default=0)
    note = db.Column(db.String(512), nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    invoice = db.relationship("Invoice", back_populates="allocations")
    project = db.relationship("Project", foreign_keys=[project_id])
    transaction = db.relationship("Transaction", foreign_keys=[transaction_id])
    outsourcing_item = db.relationship(
        "ProjectOutsourcingItem", foreign_keys=[outsourcing_item_id]
    )
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class CompanyExpense(db.Model):
    """公司层面经营费用，用于公司利润表（房租、工资、管理费等）。"""

    __tablename__ = "company_expenses"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category = db.Column(db.String(64), nullable=False, default="管理费")
    title = db.Column(db.String(256), nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    occur_date = db.Column(db.Date, nullable=False, default=date.today, index=True)
    settled = db.Column(db.Boolean, nullable=False, default=True)
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class CompanyShareholder(db.Model):
    """公司股东与持股比例，可按生效日期保存。"""

    __tablename__ = "company_shareholders"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    name = db.Column(db.String(128), nullable=False)
    share_ratio = db.Column(db.Numeric(10, 6), nullable=False)
    effective_from = db.Column(db.Date, nullable=False, default=date.today)
    effective_to = db.Column(db.Date, nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    user = db.relationship("User", foreign_keys=[user_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class DividendDeclaration(db.Model):
    """公司股东分红决议。"""

    __tablename__ = "dividend_declarations"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    period_label = db.Column(db.String(128), nullable=False)
    distributable_profit_cents = db.Column(db.BigInteger, nullable=False, default=0)
    total_dividend_cents = db.Column(db.BigInteger, nullable=False, default=0)
    corporate_income_tax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    reserve_cents = db.Column(db.BigInteger, nullable=False, default=0)
    status = db.Column(
        db.String(16), nullable=False, default="planned", index=True
    )  # planned / approved / paid / cancelled
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    approved_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    approved_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_user_id])
    payouts = db.relationship(
        "DividendPayout",
        back_populates="declaration",
        cascade="all, delete-orphan",
    )


class DividendPayout(db.Model):
    __tablename__ = "dividend_payouts"

    id = db.Column(db.Integer, primary_key=True)
    declaration_id = db.Column(
        db.Integer,
        db.ForeignKey("dividend_declarations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    shareholder_id = db.Column(
        db.Integer,
        db.ForeignKey("company_shareholders.id", ondelete="SET NULL"),
        nullable=True,
    )
    recipient_name = db.Column(db.String(128), nullable=False)
    payout_type = db.Column(
        db.String(24), nullable=False, default="shareholder_dividend"
    )  # shareholder_dividend / project_bonus
    gross_cents = db.Column(db.BigInteger, nullable=False)
    tax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    net_cents = db.Column(db.BigInteger, nullable=False)
    status = db.Column(
        db.String(16), nullable=False, default="planned", index=True
    )  # planned / paid / cancelled
    paid_at = db.Column(db.DateTime, nullable=True)
    paid_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    voucher_filename = db.Column(db.String(256), nullable=True)
    voucher_path = db.Column(db.String(512), nullable=True)
    voucher_sha256 = db.Column(db.String(64), nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    declaration = db.relationship("DividendDeclaration", back_populates="payouts")
    company = db.relationship("Company", foreign_keys=[company_id])
    shareholder = db.relationship(
        "CompanyShareholder", foreign_keys=[shareholder_id]
    )
    paid_by = db.relationship("User", foreign_keys=[paid_by_user_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class CompanyTaxSnapshot(db.Model):
    """公司税务期间结账快照。生成后不随新流水或税率变化而改变。"""

    __tablename__ = "company_tax_snapshots"
    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "period_start",
            "period_end",
            name="uq_company_tax_snapshots_period",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    period_start = db.Column(db.Date, nullable=False, index=True)
    period_end = db.Column(db.Date, nullable=False, index=True)
    period_label = db.Column(db.String(128), nullable=False)

    taxpayer_type = db.Column(
        db.String(16), nullable=False, default="small_scale"
    )
    default_vat_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0
    )
    surtax_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.12
    )
    corporate_income_tax_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.25
    )
    dividend_tax_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.20
    )
    statutory_reserve_rate = db.Column(
        db.Numeric(8, 4), nullable=False, default=0.10
    )

    gross_revenue_cents = db.Column(db.BigInteger, nullable=False, default=0)
    revenue_ex_vat_cents = db.Column(db.BigInteger, nullable=False, default=0)
    gross_cost_cents = db.Column(db.BigInteger, nullable=False, default=0)
    cost_ex_vat_cents = db.Column(db.BigInteger, nullable=False, default=0)
    gross_profit_cents = db.Column(db.BigInteger, nullable=False, default=0)
    output_tax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    input_tax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    deductible_input_tax_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    vat_payable_cents = db.Column(db.BigInteger, nullable=False, default=0)
    input_tax_carryforward_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    surtax_cents = db.Column(db.BigInteger, nullable=False, default=0)
    operating_expense_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    profit_before_cit_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    corporate_income_tax_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    net_profit_cents = db.Column(db.BigInteger, nullable=False, default=0)
    statutory_reserve_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    distributable_profit_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    cash_received_cents = db.Column(db.BigInteger, nullable=False, default=0)
    cash_paid_cents = db.Column(db.BigInteger, nullable=False, default=0)
    cash_profit_cents = db.Column(db.BigInteger, nullable=False, default=0)
    declared_dividend_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    paid_dividend_cents = db.Column(db.BigInteger, nullable=False, default=0)
    remaining_distributable_cents = db.Column(
        db.BigInteger, nullable=False, default=0
    )
    detail_json = db.Column(db.Text, nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    company = db.relationship("Company", foreign_keys=[company_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class CompanyTaxDeclaration(db.Model):
    """公司税费申报记录。实际缴纳通过 CompanyTaxPayment 单独登记。"""

    __tablename__ = "company_tax_declarations"

    id = db.Column(db.Integer, primary_key=True)
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    period_start = db.Column(db.Date, nullable=False, index=True)
    period_end = db.Column(db.Date, nullable=False, index=True)
    period_label = db.Column(db.String(128), nullable=False)
    tax_type = db.Column(
        db.String(24), nullable=False, default="vat", index=True
    )
    estimated_cents = db.Column(db.BigInteger, nullable=False, default=0)
    declared_cents = db.Column(db.BigInteger, nullable=False, default=0)
    status = db.Column(
        db.String(20), nullable=False, default="declared", index=True
    )
    declaration_date = db.Column(db.Date, nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    company = db.relationship("Company", foreign_keys=[company_id])
    project = db.relationship("Project", foreign_keys=[project_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    payments = db.relationship(
        "CompanyTaxPayment",
        back_populates="declaration",
        cascade="all, delete-orphan",
    )

    @property
    def paid_total_cents(self) -> int:
        return sum(
            int(payment.amount_cents or 0)
            for payment in self.payments
            if not payment.is_void
        )

    @property
    def remaining_cents(self) -> int:
        return max(int(self.declared_cents or 0) - self.paid_total_cents, 0)


class CompanyTaxPayment(db.Model):
    """实际税费缴纳记录，可归属项目并扣减对应资金账户。"""

    __tablename__ = "company_tax_payments"

    id = db.Column(db.Integer, primary_key=True)
    declaration_id = db.Column(
        db.Integer,
        db.ForeignKey("company_tax_declarations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    amount_cents = db.Column(db.BigInteger, nullable=False)
    payment_date = db.Column(
        db.Date, nullable=False, default=date.today, index=True
    )
    fund_account = db.Column(
        db.String(16),
        nullable=False,
        default=FundAccount.PUBLIC.value,
        server_default=FundAccount.PUBLIC.value,
    )
    payment_method = db.Column(
        db.String(32), nullable=False, default="银行转账"
    )
    voucher_filename = db.Column(db.String(256), nullable=True)
    voucher_path = db.Column(db.String(512), nullable=True)
    voucher_sha256 = db.Column(db.String(64), nullable=True)
    is_void = db.Column(db.Boolean, nullable=False, default=False)
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    declaration = db.relationship(
        "CompanyTaxDeclaration", back_populates="payments"
    )
    company = db.relationship("Company", foreign_keys=[company_id])
    project = db.relationship("Project", foreign_keys=[project_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class IntercompanyTransaction(db.Model):
    """公司间转包/关联交易，仅用于集团合并抵消，不自动生成双方银行流水。"""

    __tablename__ = "intercompany_transactions"

    id = db.Column(db.Integer, primary_key=True)
    from_company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    to_company_id = db.Column(
        db.Integer,
        db.ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    to_project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title = db.Column(db.String(256), nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    occur_date = db.Column(db.Date, nullable=False, default=date.today, index=True)
    status = db.Column(
        db.String(16), nullable=False, default="settled", index=True
    )  # planned / settled / cancelled
    note = db.Column(db.Text, nullable=True)
    created_by_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    from_company = db.relationship(
        "Company", foreign_keys=[from_company_id]
    )
    to_company = db.relationship("Company", foreign_keys=[to_company_id])
    from_project = db.relationship("Project", foreign_keys=[from_project_id])
    to_project = db.relationship("Project", foreign_keys=[to_project_id])
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class TransactionEditApproval(db.Model):
    __tablename__ = "transaction_edit_approvals"

    request_id = db.Column(
        db.Integer,
        db.ForeignKey("transaction_edit_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("TransactionEditRequest", back_populates="approvals")
    user = db.relationship("User")


class TransactionDeleteRequest(db.Model):
    __tablename__ = "transaction_delete_requests"

    id = db.Column(db.Integer, primary_key=True)
    transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled

    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    transaction = db.relationship("Transaction", back_populates="delete_requests")
    project = db.relationship("Project")
    approvals = db.relationship("TransactionDeleteApproval", back_populates="request")


class TransactionDeleteApproval(db.Model):
    __tablename__ = "transaction_delete_approvals"

    request_id = db.Column(
        db.Integer,
        db.ForeignKey("transaction_delete_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("TransactionDeleteRequest", back_populates="approvals")
    user = db.relationship("User")


class TransactionCreateRequest(db.Model):
    __tablename__ = "transaction_create_requests"

    id = db.Column(db.Integer, primary_key=True)
    transaction_id = db.Column(
        db.Integer,
        db.ForeignKey("transactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = db.Column(db.String(16), nullable=False, default="open")  # open/executed/cancelled

    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    executed_at = db.Column(db.DateTime, nullable=True)
    executed_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    transaction = db.relationship("Transaction")
    project = db.relationship("Project")
    approvals = db.relationship("TransactionCreateApproval", back_populates="request")


class TransactionCreateApproval(db.Model):
    __tablename__ = "transaction_create_approvals"

    request_id = db.Column(
        db.Integer,
        db.ForeignKey("transaction_create_requests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    approved_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    request = db.relationship("TransactionCreateRequest", back_populates="approvals")
    user = db.relationship("User")


class Attachment(db.Model):
    __tablename__ = "attachments"

    id = db.Column(db.Integer, primary_key=True)
    transaction_id = db.Column(
        db.Integer, db.ForeignKey("transactions.id"), nullable=False, index=True
    )
    filename = db.Column(db.String(256), nullable=False)
    stored_path = db.Column(db.String(512), nullable=False)
    sha256 = db.Column(db.String(64), nullable=False)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    transaction = db.relationship("Transaction", back_populates="attachments")


class ProjectSharing(db.Model):
    __tablename__ = "project_sharing"
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    mode = db.Column(db.String(12), nullable=False)
    weights = db.Column(db.JSON, nullable=False)


class SubmittedOperation(db.Model):
    __tablename__ = "submitted_operations"
    token = db.Column(db.String(64), primary_key=True)


class SettlementConfirmation(db.Model):
    __tablename__ = "settlement_confirmations"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    targets = db.Column(db.JSON, nullable=False)
    confirmed_by = db.Column(db.Integer)
    confirmed_at = db.Column(db.DateTime, default=datetime.utcnow)
