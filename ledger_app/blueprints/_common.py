from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import json

from sqlalchemy.orm import joinedload

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db
from ..utils import format_cents
from ..project_finance import (
    BROKER_DIR_NET_FROM_BROKER,
    BROKER_DIR_WE_PAY,
    BROKER_MODE_FIXED,
    BROKER_MODE_PERCENT,
    build_project_finance,
    expense_cash_expr,
    referral_ratio_dec,
    running_settled_cash_balance_by_transaction_id,
)
from ..forms import (
    ChangePasswordForm,
    CompanyExpenseForm,
    CompanyShareholderForm,
    CompanyTaxDeclarationForm,
    CompanyTaxPaymentForm,
    CompanyTaxProfileForm,
    CP_EXPENSE_BROKER,
    CP_EXPENSE_MEMBER,
    CP_EXPENSE_OTHER,
    CP_EXPENSE_OUTSOURCING,
    CP_EXPENSE_REFUND,
    CP_EXPENSE_REIMBURSE,
    CP_EXPENSE_SUPPLIER,
    CP_INCOME_OTHER,
    CP_INCOME_OWNER,
    EXPENSE_CP_CHOICES,
    FundPoolSettingsForm,
    FundTransferForm,
    INCOME_CP_CHOICES,
    INVOICE_PRICE_TAX_MODE_CHOICES,
    INVOICE_TAX_RATE_CHOICES,
    IntercompanyTransactionForm,
    InvoiceAllocationForm,
    InvoiceForm,
    LoginForm,
    ProjectAdjustmentForm,
    ProjectDividendForm,
    ProjectEndDateChangeForm,
    ProjectForm,
    ProjectOutsourcingForm,
    ProjectUpdateForm,
    TransactionEditForm,
    TransactionForm,
    UserCreateForm,
    UserEditForm,
    DividendDeclarationForm,
    DividendBonusForm,
)
from ..models import (
    ApprovalRequestOverride,
    ApprovalRequestVoter,
    Attachment,
    Company,
    CompanyExpense,
    CompanyShareholder,
    CompanyTaxDeclaration,
    CompanyTaxPayment,
    CompanyTaxSnapshot,
    CompanyTaxProfile,
    CompanyUserRole,
    DividendDeclaration,
    DividendPayout,
    FundAccount,
    FundTransfer,
    FundTransferAttachment,
    IntercompanyTransaction,
    Invoice,
    InvoiceAllocation,
    InvoiceAttachment,
    Project,
    ProjectActivityLog,
    ProjectAdjustmentApproval,
    ProjectExpectedIncomeAdjustment,
    ProjectMember,
    ProjectDeleteApproval,
    ProjectDeleteRequest,
    ProjectLogRule,
    ProjectLink,
    ProjectOutsourcingItem,
    ProjectOutsourcingPayment,
    ProjectDividendDistribution,
    ProjectDividendRecipient,
    ProjectEndApproval,
    ProjectEndDateChangeApproval,
    ProjectEndDateChangeRequest,
    ProjectEndRequest,
    ProjectFundPool,
    ProjectReviveApproval,
    ProjectReviveRequest,
    ProjectUpdate,
    ProjectUpdateAttachment,
    Role,
    SmsNotification,
    SmsNotificationProject,
    Transaction,
    TransactionCreateApproval,
    TransactionCreateRequest,
    TransactionDeleteApproval,
    TransactionDeleteRequest,
    TransactionEditApproval,
    TransactionEditRequest,
    TransactionType,
    User,
    VatPaymentIncomeLink,
)
from ..upload_paths import (
    attachment_disk_suffix,
    attachment_display_name,
    invoice_attachment_relpath,
    pending_invoice_edit_relpath,
    project_update_attachment_relpath,
    tax_payment_voucher_relpath,
    transaction_attachment_relpath,
)
from ..pending import pending_items_for_user
from ..dividends import dividend_metrics
from ..sms_delivery import sync_delivery_status
from ..log_rules import (
    TZ_OFFSET,
    WEEKDAY_LABELS,
    pending_log_tasks_for_user,
    rules_for_project,
    weekdays_label,
    weekdays_to_csv,
)
from ..sms import ERROR_HINTS, error_hint, is_valid_phone, normalize_phone
from ..sms_alerts import send_pending_alerts, send_test_sms, sms_status
from ..utils import safe_join_upload, sha256_file

# 服务层：跨模块共享逻辑（权限 / 审批判定 / 项目口径 / 金额工具 / 附件）
from ..services.access import *  # noqa: F401,F403
from ..services.companies import *  # noqa: F401,F403
from ..services.company_finance import *  # noqa: F401,F403
from ..services.approval_flow import *  # noqa: F401,F403
from ..services.approvals import *  # noqa: F401,F403
from ..services.projects import *  # noqa: F401,F403
from ..services.money import *  # noqa: F401,F403
from ..services.attachments import *  # noqa: F401,F403
from ..services.fund_pool import *  # noqa: F401,F403
from ..services.invoices import *  # noqa: F401,F403
from ..services.taxes import *  # noqa: F401,F403
from ..services.subcontracts import *  # noqa: F401,F403
from ..services.outsourcing import *  # noqa: F401,F403
from ..tax_rules import *  # noqa: F401,F403

# 蓝图对象：所有路由都注册在名为 main 的蓝图里，url_for('main.xxx') 保持不变
from . import bp  # noqa: E402,F401


DEFAULT_NEW_USER_PASSWORD = "123456!"


def _flash_approval_vote_blocked(result) -> bool:
    """统一输出审批动作未记录时的提示；已成功记录返回 False。"""
    if result.code == "already_final":
        flash("该申请已经完成审批，无需重复操作", "info")
        return True
    if result.code == "already_voted":
        flash(
            "你已普通同意；若普通流程仍未完成，仍可点击负责人/管理员审核通过。",
            "info",
        )
        return True
    if result.code == "not_allowed" and result.mode == "override":
        flash("只有项目负责人或管理员可以使用管理审核。", "danger")
        return True
    if result.code == "not_allowed":
        flash("你不是该申请发起时的普通审批人，不能点击普通同意。", "danger")
        return True
    return False


def _approval_success_message(result) -> str:
    if result.mode == "override":
        return "管理审核已通过，事项立即生效"
    state = result.state
    if state.is_approved:
        return f"全部普通成员已同意（{state.approved_count}/{state.total_count}），事项自动生效"
    return (
        f"已记录普通同意（{state.approved_count}/{state.total_count}），"
        f"还需 {state.remaining_count} 人；负责人/管理员仍可审核通过"
    )


def _approval_actor_role(is_admin_user: bool, is_project_leader: bool) -> str:
    if is_admin_user:
        return "管理员"
    if is_project_leader:
        return "负责人"
    return "普通成员"


__all__ = [n for n in dir() if not n.startswith("__")]
