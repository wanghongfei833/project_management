"""项目口径：应收合计、状态切换、操作日志"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from flask_login import current_user

from ..extensions import db
from ..models import Project, ProjectActivityLog, ProjectExpectedIncomeAdjustment
from ..utils import format_cents

PROJECT_STATUS_OPEN = "open"
PROJECT_STATUS_COMPLETED = "completed"
PROJECT_STATUS_TERMINATED = "terminated"
PROJECT_STATUS_CLOSED = "closed"
PROJECT_STATUS_LEGACY_ENDED = "ended"

PROJECT_ACTIVE_STATUSES = {PROJECT_STATUS_OPEN}
PROJECT_SETTLING_STATUSES = {
    PROJECT_STATUS_COMPLETED,
    PROJECT_STATUS_TERMINATED,
    PROJECT_STATUS_LEGACY_ENDED,
}
PROJECT_READONLY_STATUSES = {PROJECT_STATUS_CLOSED}
PROJECT_STATUS_LABELS = {
    PROJECT_STATUS_OPEN: "进行中",
    PROJECT_STATUS_COMPLETED: "已完工待清算",
    PROJECT_STATUS_TERMINATED: "提前终止",
    PROJECT_STATUS_CLOSED: "已清算关闭",
    PROJECT_STATUS_LEGACY_ENDED: "已完工待清算",
}


def project_status_label(status: str | None) -> str:
    return PROJECT_STATUS_LABELS.get((status or "").strip(), status or "未知")


def is_project_open(project: Project) -> bool:
    return project.status in PROJECT_ACTIVE_STATUSES


def is_project_settling(project: Project) -> bool:
    return project.status in PROJECT_SETTLING_STATUSES


def is_project_closed(project: Project) -> bool:
    return project.status in PROJECT_READONLY_STATUSES


@dataclass
class ProjectClosureCheck:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cash_balance_cents: int = 0
    dividend_remaining_cents: int = 0
    unsettled_receivable_cents: int = 0

    @property
    def can_close(self) -> bool:
        return not self.errors



def _log_project_activity(
    project_id: int,
    action: str,
    summary: str,
    *,
    detail: str | None = None,
    actor_user_id: int | None = None,
) -> None:
    """写入项目操作日志（与 commit 同一事务中调用）。"""
    if not project_id:
        return
    uid = actor_user_id
    if uid is None and getattr(current_user, "is_authenticated", False):
        uid = int(current_user.id)
    db.session.add(
        ProjectActivityLog(
            project_id=int(project_id),
            action=(action or "misc")[:64],
            summary=(summary or "")[:512],
            detail=detail,
            actor_user_id=uid,
        )
    )


def _apply_project_status(p: Project, new_status: str) -> None:
    """应用生命周期状态；最终关闭只允许走带财务校验的关闭流程。"""
    status = (new_status or PROJECT_STATUS_OPEN).strip()
    if status == PROJECT_STATUS_CLOSED:
        status = PROJECT_STATUS_COMPLETED
    if status not in (
        PROJECT_STATUS_OPEN,
        PROJECT_STATUS_COMPLETED,
        PROJECT_STATUS_TERMINATED,
        PROJECT_STATUS_LEGACY_ENDED,
    ):
        status = PROJECT_STATUS_OPEN

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if status == PROJECT_STATUS_OPEN:
        p.ended_at = None
        p.closed_at = None
        p.terminated_at = None
        p.close_note = None
    else:
        if p.ended_at is None:
            p.ended_at = now
        p.closed_at = None
        p.terminated_at = now if status == PROJECT_STATUS_TERMINATED else None
    p.status = status


def project_closure_check(project: Project) -> ProjectClosureCheck:
    """检查项目能否进入最终只读关闭状态。"""
    from ..dividends import dividend_metrics
    from ..forms import CP_EXPENSE_BROKER
    from ..models import (
        ProjectDeleteRequest,
        ProjectEndDateChangeRequest,
        ProjectEndRequest,
        ProjectReviveRequest,
        Transaction,
        TransactionCreateRequest,
        TransactionDeleteRequest,
        TransactionEditRequest,
    )
    from ..project_finance import build_project_finance, expense_cash_expr
    from .fund_pool import project_fund_balances
    from .outsourcing import project_outsourcing_summary
    from .subcontracts import project_link_summary

    check = ProjectClosureCheck()
    pid = int(project.id)

    pending_tx = (
        db.session.query(db.func.count(Transaction.id))
        .filter(
            Transaction.project_id == pid,
            Transaction.status == "pending",
            Transaction.is_void.is_(False),
        )
        .scalar()
        or 0
    )
    if pending_tx:
        check.errors.append(f"还有 {int(pending_tx)} 笔待审核流水")

    unsettled_expense = (
        db.session.query(db.func.count(Transaction.id))
        .filter(
            Transaction.project_id == pid,
            Transaction.type == "expense",
            Transaction.status == "active",
            Transaction.settled.is_(False),
            Transaction.is_void.is_(False),
        )
        .scalar()
        or 0
    )
    if unsettled_expense:
        check.errors.append(f"还有 {int(unsettled_expense)} 笔支出未完成付款闭环")

    open_requests = 0
    for model in (
        TransactionCreateRequest,
        TransactionEditRequest,
        TransactionDeleteRequest,
        ProjectEndDateChangeRequest,
        ProjectEndRequest,
        ProjectReviveRequest,
        ProjectDeleteRequest,
    ):
        open_requests += int(
            db.session.query(db.func.count(model.id))
            .filter(model.project_id == pid, model.status == "open")
            .scalar()
            or 0
        )
    open_adjustments = (
        db.session.query(db.func.count(ProjectExpectedIncomeAdjustment.id))
        .filter(
            ProjectExpectedIncomeAdjustment.project_id == pid,
            ProjectExpectedIncomeAdjustment.status == "pending",
        )
        .scalar()
        or 0
    )
    open_requests += int(open_adjustments)
    if open_requests:
        check.errors.append(f"还有 {open_requests} 项审批中的业务")

    link_summary = project_link_summary(pid)
    received_gross = (
        link_summary.total_received_cents
        if link_summary.children
        else link_summary.base_received_cents
    )
    broker_paid = int(
        db.session.query(
            db.func.coalesce(db.func.sum(expense_cash_expr()), 0)
        )
        .filter(
            Transaction.project_id == pid,
            Transaction.type == "expense",
            Transaction.counterparty == CP_EXPENSE_BROKER,
            Transaction.settled.is_(True),
            Transaction.is_void.is_(False),
            Transaction.status == "active",
        )
        .scalar()
        or 0
    )
    finance = build_project_finance(
        project,
        expected_total_cents=int(link_summary.total_receivable_cents),
        received_settled_income_bank_cents=int(received_gross),
        broker_paid_cents=broker_paid,
    )
    check.unsettled_receivable_cents = int(
        link_summary.total_outstanding_cents
    )
    if check.unsettled_receivable_cents > 0:
        check.warnings.append(
            f"仍有未收应收 ¥{format_cents(check.unsettled_receivable_cents)}，关闭后将按最终清算处理"
        )

    outsourcing = project_outsourcing_summary(
        pid, include_available_expenses=False
    )
    if outsourcing and outsourcing.total_outstanding_cents > 0:
        check.warnings.append(
            f"还有外包款 ¥{format_cents(outsourcing.total_outstanding_cents)} "
            f"尚未转出（{outsourcing.unpaid_count} 个外包项）"
        )

    if project.can_dividend:
        dm = dividend_metrics(
            pid, received_net_cents=int(finance["received_net_cents"])
        )
        from ..services.sharing import settlement
        check.dividend_remaining_cents = settlement(project).safe
        if check.dividend_remaining_cents > 0:
            check.errors.append(
                f"还有分红未完成 ¥{format_cents(check.dividend_remaining_cents)}"
            )

    balances = project_fund_balances([pid])
    check.cash_balance_cents = int(balances.total_cents)
    if check.cash_balance_cents != 0:
        check.errors.append(
            f"项目账户总余额仍为 ¥{format_cents(check.cash_balance_cents)}，需先清算为 0"
        )

    return check


def project_expected_total_cents(project_id: int) -> int:
    base = (
        db.session.query(db.func.coalesce(Project.expected_income_cents, 0))
        .filter(Project.id == project_id)
        .scalar()
        or 0
    )
    extra = (
        db.session.query(
            db.func.coalesce(db.func.sum(ProjectExpectedIncomeAdjustment.amount_cents), 0)
        )
        .filter(
            ProjectExpectedIncomeAdjustment.project_id == project_id,
            ProjectExpectedIncomeAdjustment.status.in_(["active", "executed"]),
        )
        .scalar()
        or 0
    )
    return int(base) + int(extra)


__all__ = [n for n in dir() if not n.startswith("__")]
