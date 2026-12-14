"""各审批申请的兼容判定入口。

真实规则统一由 ``approval_flow`` 实现：

- ``*_fully_approved``：普通成员是否已全员同意；
- ``*_can_execute``：是否已达到最终通过条件（全员同意或管理审核）。
"""
from __future__ import annotations

from ..models import (
    APPROVAL_PROJECT_ADJUST,
    APPROVAL_PROJECT_DELETE,
    APPROVAL_PROJECT_END,
    APPROVAL_PROJECT_END_DATE,
    APPROVAL_PROJECT_REVIVE,
    APPROVAL_TX_CREATE,
    APPROVAL_TX_DELETE,
    APPROVAL_TX_EDIT,
    ProjectAdjustmentApproval,
    ProjectDeleteRequest,
    ProjectEndDateChangeRequest,
    ProjectEndRequest,
    ProjectExpectedIncomeAdjustment,
    ProjectReviveRequest,
    TransactionCreateRequest,
    TransactionDeleteRequest,
    TransactionEditRequest,
)
from .approval_flow import approval_state


def _open_transaction_edit_request(transaction_id: int) -> TransactionEditRequest | None:
    return (
        TransactionEditRequest.query.filter_by(
            transaction_id=transaction_id, status="open"
        )
        .order_by(TransactionEditRequest.id.desc())
        .first()
    )


def _open_transaction_delete_request(transaction_id: int) -> TransactionDeleteRequest | None:
    return (
        TransactionDeleteRequest.query.filter_by(
            transaction_id=transaction_id, status="open"
        )
        .order_by(TransactionDeleteRequest.id.desc())
        .first()
    )


def _open_transaction_create_request(transaction_id: int) -> TransactionCreateRequest | None:
    return (
        TransactionCreateRequest.query.filter_by(
            transaction_id=transaction_id, status="open"
        )
        .order_by(TransactionCreateRequest.id.desc())
        .first()
    )


def _transaction_delete_fully_approved(req: TransactionDeleteRequest) -> bool:
    return approval_state(APPROVAL_TX_DELETE, req).all_members_approved


def _transaction_delete_can_execute(req: TransactionDeleteRequest | None) -> bool:
    return bool(req) and approval_state(APPROVAL_TX_DELETE, req).is_approved


def _transaction_create_fully_approved(req: TransactionCreateRequest) -> bool:
    return approval_state(APPROVAL_TX_CREATE, req).all_members_approved


def _transaction_create_can_execute(req: TransactionCreateRequest | None) -> bool:
    return bool(req) and approval_state(APPROVAL_TX_CREATE, req).is_approved


def _transaction_edit_fully_approved(req: TransactionEditRequest) -> bool:
    return approval_state(APPROVAL_TX_EDIT, req).all_members_approved


def _transaction_edit_can_execute(req: TransactionEditRequest | None) -> bool:
    return bool(req) and approval_state(APPROVAL_TX_EDIT, req).is_approved


def _open_project_end_date_change_request(
    project_id: int,
) -> ProjectEndDateChangeRequest | None:
    return (
        ProjectEndDateChangeRequest.query.filter_by(
            project_id=project_id, status="open"
        )
        .order_by(ProjectEndDateChangeRequest.id.desc())
        .first()
    )


def _project_end_date_change_fully_approved(
    req: ProjectEndDateChangeRequest,
) -> bool:
    return approval_state(APPROVAL_PROJECT_END_DATE, req).all_members_approved


def _project_end_date_change_can_execute(
    req: ProjectEndDateChangeRequest | None,
) -> bool:
    return bool(req) and approval_state(
        APPROVAL_PROJECT_END_DATE, req
    ).is_approved


def _open_project_end_request(project_id: int) -> ProjectEndRequest | None:
    return (
        ProjectEndRequest.query.filter_by(project_id=project_id, status="open")
        .order_by(ProjectEndRequest.id.desc())
        .first()
    )


def _project_end_fully_approved(req: ProjectEndRequest) -> bool:
    return approval_state(APPROVAL_PROJECT_END, req).all_members_approved


def _project_end_can_execute(req: ProjectEndRequest | None) -> bool:
    return bool(req) and approval_state(APPROVAL_PROJECT_END, req).is_approved


def _open_project_revive_request(project_id: int) -> ProjectReviveRequest | None:
    return (
        ProjectReviveRequest.query.filter_by(project_id=project_id, status="open")
        .order_by(ProjectReviveRequest.id.desc())
        .first()
    )


def _project_revive_fully_approved(req: ProjectReviveRequest) -> bool:
    return approval_state(APPROVAL_PROJECT_REVIVE, req).all_members_approved


def _project_revive_can_execute(req: ProjectReviveRequest | None) -> bool:
    return bool(req) and approval_state(APPROVAL_PROJECT_REVIVE, req).is_approved


def _project_delete_fully_approved(req: ProjectDeleteRequest) -> bool:
    return approval_state(APPROVAL_PROJECT_DELETE, req).all_members_approved


def _project_delete_can_execute(req: ProjectDeleteRequest | None) -> bool:
    return bool(req) and approval_state(APPROVAL_PROJECT_DELETE, req).is_approved


def _adjustment_fully_approved(adj: ProjectExpectedIncomeAdjustment) -> bool:
    return approval_state(APPROVAL_PROJECT_ADJUST, adj).all_members_approved


def _adjustment_can_execute(
    adj: ProjectExpectedIncomeAdjustment | None,
) -> bool:
    return bool(adj) and approval_state(APPROVAL_PROJECT_ADJUST, adj).is_approved


def _approval_user_ids_include_any_admin(user_ids: set[int]) -> bool:
    """兼容旧调用：检查给定审批记录中是否包含管理员。"""
    if not user_ids:
        return False
    from ..extensions import db
    from ..models import Role, User

    return (
        db.session.query(User.id)
        .filter(User.id.in_(user_ids), User.role == Role.ADMIN.value)
        .first()
        is not None
    )


__all__ = [name for name in dir() if not name.startswith("__")]
