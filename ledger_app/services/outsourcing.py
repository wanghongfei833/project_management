"""项目外包账务：外包合同、实际转出与未转出统计。

资金事实统一以 ``Transaction`` 为准：

- 外包项只保存合同约定；
- 每次外包转款关联一笔真实支出流水；
- 只有已批准、已实际结算且未作废的支出才计入“已转出”；
- 审批中、待打款流水单独计入“流程中待付款”；
- 关联子项目的外包项实时读取子项目合同金额，不写死。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import (
    Project,
    ProjectLink,
    ProjectOutsourcingItem,
    ProjectOutsourcingPayment,
    Transaction,
    TransactionType,
)
from .subcontracts import base_project_receivable_cents


OUTSOURCING_STATUS_LABELS = {
    "active": "进行中",
    "completed": "已完成",
    "cancelled": "已取消",
}


@dataclass(frozen=True)
class OutsourcingPaymentRow:
    payment: ProjectOutsourcingPayment
    transaction: Transaction
    status_code: str
    status_label: str
    status_class: str
    is_counted: bool
    requested_cents: int
    paid_cents: int

    @property
    def display_cents(self) -> int:
        return self.paid_cents if self.is_counted else self.requested_cents


@dataclass(frozen=True)
class OutsourcingItemSummary:
    item: ProjectOutsourcingItem
    contract_cents: int
    transferred_cents: int
    outstanding_cents: int
    overpaid_cents: int
    pending_cents: int
    progress_pct: int
    contract_is_dynamic: bool
    payments: tuple[OutsourcingPaymentRow, ...]

    @property
    def status_label(self) -> str:
        return OUTSOURCING_STATUS_LABELS.get(self.item.status, self.item.status)

    @property
    def is_included_in_totals(self) -> bool:
        return self.item.status != "cancelled"


@dataclass(frozen=True)
class OutsourcingSummary:
    project: Project
    items: tuple[OutsourcingItemSummary, ...]
    total_contract_cents: int
    total_transferred_cents: int
    total_outstanding_cents: int
    total_overpaid_cents: int
    total_pending_cents: int
    active_count: int
    unpaid_count: int
    available_expenses: tuple[Transaction, ...]


def outsourcing_payment_status(
    tx: Transaction,
) -> tuple[str, str, str]:
    """返回（状态码、展示文字、颜色类别）。"""
    if tx.type != TransactionType.EXPENSE.value:
        return "invalid", "非支出流水", "gray"
    if tx.is_void:
        if tx.payment_status == "rejected":
            return "rejected", "已驳回", "gray"
        return "cancelled", "已取消", "gray"
    if tx.status == "pending":
        return "approval", "审批中", "amber"
    if tx.settled:
        if tx.payment_status == "closed":
            return "closed", "已闭环", "green"
        if tx.payment_status == "paid":
            return "receipt_pending", "待补回单", "blue"
        return "paid", "已付款", "green"
    if tx.payment_status == "approved":
        return "waiting_payment", "待打款", "amber"
    if tx.payment_status == "pending":
        return "waiting_approval", "待审批", "amber"
    return "unpaid", "待付款", "amber"


def _payment_row(payment: ProjectOutsourcingPayment) -> OutsourcingPaymentRow:
    tx = payment.transaction
    status_code, status_label, status_class = outsourcing_payment_status(tx)
    valid_expense = (
        tx.type == TransactionType.EXPENSE.value
        and tx.status == "active"
        and not tx.is_void
    )
    is_counted = bool(valid_expense and tx.settled)
    requested_cents = max(int(tx.amount_cents or 0), 0)
    if is_counted:
        paid_cents = max(
            int(
                tx.paid_amount_cents
                if tx.paid_amount_cents is not None
                else tx.amount_cents
            ),
            0,
        )
    else:
        paid_cents = 0
    return OutsourcingPaymentRow(
        payment=payment,
        transaction=tx,
        status_code=status_code,
        status_label=status_label,
        status_class=status_class,
        is_counted=is_counted,
        requested_cents=requested_cents,
        paid_cents=paid_cents,
    )


def effective_outsourcing_contract_cents(item: ProjectOutsourcingItem) -> int:
    if item.linked_child_project_id:
        child = item.linked_child_project or db.session.get(
            Project, int(item.linked_child_project_id)
        )
        if child is not None:
            return max(base_project_receivable_cents(int(child.id)), 0)
    return max(int(item.contract_amount_cents or 0), 0)


def summarize_outsourcing_item(
    item: ProjectOutsourcingItem,
    payment_rows: list[OutsourcingPaymentRow] | None = None,
) -> OutsourcingItemSummary:
    if payment_rows is None:
        payments = (
            ProjectOutsourcingPayment.query.options(
                joinedload(ProjectOutsourcingPayment.transaction)
            )
            .filter_by(outsourcing_id=int(item.id))
            .order_by(
                ProjectOutsourcingPayment.linked_at.desc(),
                ProjectOutsourcingPayment.id.desc(),
            )
            .all()
        )
        payment_rows = [_payment_row(payment) for payment in payments]
    else:
        payment_rows = sorted(
            payment_rows,
            key=lambda row: (
                row.payment.linked_at,
                row.payment.id,
            ),
            reverse=True,
        )

    contract_cents = effective_outsourcing_contract_cents(item)
    transferred_cents = sum(
        row.paid_cents for row in payment_rows if row.is_counted
    )
    pending_cents = sum(
        row.requested_cents
        for row in payment_rows
        if (
            row.transaction.type == TransactionType.EXPENSE.value
            and not row.transaction.is_void
            and not row.is_counted
        )
    )
    remaining = contract_cents - transferred_cents
    outstanding_cents = max(remaining, 0)
    overpaid_cents = max(-remaining, 0)
    if contract_cents > 0:
        progress_pct = min(
            int(round(transferred_cents * 100 / contract_cents)), 100
        )
    else:
        progress_pct = 100 if transferred_cents > 0 else 0

    return OutsourcingItemSummary(
        item=item,
        contract_cents=contract_cents,
        transferred_cents=transferred_cents,
        outstanding_cents=outstanding_cents,
        overpaid_cents=overpaid_cents,
        pending_cents=pending_cents,
        progress_pct=max(0, progress_pct),
        contract_is_dynamic=bool(item.linked_child_project_id),
        payments=tuple(payment_rows),
    )


def available_expenses_for_outsourcing(
    project_id: int, *, limit: int = 300
) -> list[Transaction]:
    linked_ids = [
        int(row[0])
        for row in db.session.query(ProjectOutsourcingPayment.transaction_id)
        .filter(ProjectOutsourcingPayment.project_id == int(project_id))
        .all()
    ]
    query = Transaction.query.filter(
        Transaction.project_id == int(project_id),
        Transaction.type == TransactionType.EXPENSE.value,
        Transaction.status == "active",
        Transaction.is_void.is_(False),
    )
    if linked_ids:
        query = query.filter(~Transaction.id.in_(linked_ids))
    return (
        query.order_by(Transaction.occur_date.desc(), Transaction.id.desc())
        .limit(int(limit))
        .all()
    )


def linked_child_candidates_for_outsourcing(
    project_id: int, *, include_child_id: int | None = None
) -> list[Project]:
    links = (
        ProjectLink.query.filter_by(
            parent_project_id=int(project_id),
            status="active",
        )
        .order_by(ProjectLink.id.asc())
        .all()
    )
    child_ids = {int(link.child_project_id) for link in links}
    if include_child_id and int(include_child_id) not in child_ids:
        child_ids.add(int(include_child_id))
    if not child_ids:
        return []
    return (
        Project.query.filter(Project.id.in_(child_ids))
        .order_by(Project.name.asc())
        .all()
    )


def project_outsourcing_summary(
    project_id: int, *, include_available_expenses: bool = True
) -> OutsourcingSummary | None:
    project = db.session.get(Project, int(project_id))
    if project is None:
        return None
    items = (
        ProjectOutsourcingItem.query.filter_by(project_id=int(project_id))
        .order_by(ProjectOutsourcingItem.id.desc())
        .all()
    )
    payments = (
        ProjectOutsourcingPayment.query.options(
            joinedload(ProjectOutsourcingPayment.transaction)
        )
        .filter_by(project_id=int(project_id))
        .order_by(
            ProjectOutsourcingPayment.linked_at.desc(),
            ProjectOutsourcingPayment.id.desc(),
        )
        .all()
    )
    payments_by_item: dict[int, list[OutsourcingPaymentRow]] = {}
    for payment in payments:
        payments_by_item.setdefault(int(payment.outsourcing_id), []).append(
            _payment_row(payment)
        )

    status_order = {"active": 0, "completed": 1, "cancelled": 2}
    items.sort(
        key=lambda item: (
            status_order.get(item.status, 9),
            -int(item.id),
        )
    )
    item_summaries = tuple(
        summarize_outsourcing_item(
            item,
            payments_by_item.get(int(item.id), []),
        )
        for item in items
    )
    included = [
        summary
        for summary in item_summaries
        if summary.is_included_in_totals
    ]
    return OutsourcingSummary(
        project=project,
        items=item_summaries,
        total_contract_cents=sum(item.contract_cents for item in included),
        total_transferred_cents=sum(
            item.transferred_cents for item in included
        ),
        total_outstanding_cents=sum(
            item.outstanding_cents for item in included
        ),
        total_overpaid_cents=sum(item.overpaid_cents for item in included),
        total_pending_cents=sum(item.pending_cents for item in included),
        active_count=sum(
            1 for item in item_summaries if item.item.status == "active"
        ),
        unpaid_count=sum(
            1 for item in included if item.outstanding_cents > 0
        ),
        available_expenses=(
            tuple(available_expenses_for_outsourcing(int(project_id)))
            if include_available_expenses
            else ()
        ),
    )


__all__ = [name for name in dir() if not name.startswith("__")]
