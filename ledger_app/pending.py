"""「待我处理」审批事项汇总。

所有审批申请统一遵循：

- 普通成员在自己的待办中点击「普通同意」，全员同意后自动生效；
- 项目负责人/管理员可点击独立的「负责人/管理员审核通过」立即生效；
- 负责人/管理员先点过普通同意后，只要流程未完成，管理审核入口仍然保留；
- admin 不计入普通成员人数。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from flask import url_for
from sqlalchemy import and_, or_

from .extensions import db
from .models import (
    APPROVAL_PROJECT_ADJUST,
    APPROVAL_PROJECT_DELETE,
    APPROVAL_PROJECT_END,
    APPROVAL_PROJECT_END_DATE,
    APPROVAL_PROJECT_REVIVE,
    APPROVAL_TX_CREATE,
    APPROVAL_TX_DELETE,
    APPROVAL_TX_EDIT,
    Project,
    ProjectDeleteRequest,
    ProjectEndDateChangeRequest,
    ProjectEndRequest,
    ProjectExpectedIncomeAdjustment,
    ProjectMember,
    ProjectReviveRequest,
    Role,
    Transaction,
    TransactionCreateRequest,
    TransactionDeleteRequest,
    TransactionEditRequest,
    TransactionType,
    User,
)
from .services.approval_flow import (
    ApprovalView,
    approval_view,
    build_approval_states,
)
from .services.companies import get_active_company
from .services.fund_pool import fund_account_label
from .utils import format_cents


def _url(endpoint: str, **values) -> str:
    """生成站内链接；定时任务等无请求上下文时返回空串。"""
    try:
        return url_for(endpoint, **values)
    except RuntimeError:
        return ""


@dataclass(frozen=True)
class PendingItem:
    kind: str
    label: str
    project_id: int
    project_name: str
    summary: str
    requester: str
    requester_id: int | None
    created_at: datetime | None
    approve_url: str
    detail_url: str
    approved_by_me: bool
    approved_count: int
    required_count: int
    can_ordinary_vote: bool
    can_override: bool
    override_approved: bool
    override_label: str
    override_button_label: str
    all_members_approved: bool
    approved_names: tuple[str, ...]
    pending_names: tuple[str, ...]
    override_username: str

    @property
    def has_action(self) -> bool:
        return bool(self.can_ordinary_vote or self.can_override)

    @property
    def total_count(self) -> int:
        return int(self.required_count)

    @property
    def is_approved(self) -> bool:
        return bool(self.override_approved or self.all_members_approved)

    @property
    def status_label(self) -> str:
        return "审核已通过" if self.is_approved else "审核中 · 尚未通过"


def _type_label(tx_type: str) -> str:
    return "收入" if tx_type == TransactionType.INCOME.value else "支出"


def _fmt_date(value) -> str:
    return value.strftime("%Y-%m-%d") if value else "—"


def _project_detail_url(
    project_id: int, anchor: str, **query: int | str
) -> str:
    return _url(
        "main.project_detail",
        project_id=int(project_id),
        _anchor=anchor,
        **query,
    )


def _transaction_page(tx: Transaction, *, per_page: int = 40) -> int:
    """计算流水在项目详情分页中的页码，确保修改/删除待办能直接定位到该行。"""
    if not tx.project_id:
        return 1
    before_count = Transaction.query.filter(
        Transaction.project_id == int(tx.project_id),
        Transaction.is_void.is_(False),
        Transaction.status == "active",
        or_(
            Transaction.occur_date > tx.occur_date,
            and_(
                Transaction.occur_date == tx.occur_date,
                Transaction.id > tx.id,
            ),
        ),
    ).count()
    return before_count // per_page + 1


def _usernames(user_ids) -> dict[int, str]:
    ids = {int(i) for i in user_ids if i}
    if not ids:
        return {}
    rows = db.session.query(User.id, User.username).filter(User.id.in_(ids)).all()
    return {int(uid): name for uid, name in rows}


def _member_project_ids(user_id: int) -> set[int]:
    query = (
        db.session.query(ProjectMember.project_id)
        .join(Project, Project.id == ProjectMember.project_id)
        .filter(ProjectMember.user_id == user_id)
    )
    active_company = get_active_company()
    if active_company is not None:
        if active_company.is_default:
            query = query.filter(
                or_(
                    Project.company_id == int(active_company.id),
                    Project.company_id.is_(None),
                )
            )
        else:
            query = query.filter(Project.company_id == int(active_company.id))
    rows = query.all()
    return {int(r[0]) for r in rows}


def _view_fields(view: ApprovalView) -> dict:
    return {
        "approved_by_me": view.approved_by_me,
        "approved_count": view.approved_count,
        "required_count": view.total_count,
        "can_ordinary_vote": view.can_ordinary_vote,
        "can_override": view.can_override,
        "override_approved": view.override_approved,
        "override_label": view.override_label,
        "override_button_label": view.override_button_label,
        "all_members_approved": view.all_members_approved,
        "approved_names": view.approved_names,
        "pending_names": view.pending_names,
        "override_username": view.override_username,
    }


def pending_items_for_user(user_id: int, *, is_admin_user: bool) -> list[PendingItem]:
    """返回当前用户可处理的审批，以及自己已参与、仍在等待的审批。"""
    uid = int(user_id)
    approval_user_names = {
        int(user_id_): username
        for user_id_, username in db.session.query(
            User.id, User.username
        ).all()
    }
    active_company = get_active_company()
    project_query = db.session.query(Project.id, Project.leader_user_id)
    if active_company is not None:
        if active_company.is_default:
            project_query = project_query.filter(
                or_(
                    Project.company_id == int(active_company.id),
                    Project.company_id.is_(None),
                )
            )
        else:
            project_query = project_query.filter(
                Project.company_id == int(active_company.id)
            )
    leaders = {
        int(pid): (int(lid) if lid else None)
        for pid, lid in project_query.all()
    }
    company_project_ids = set(leaders)
    leader_pids = {pid for pid, lid in leaders.items() if lid == uid}
    my_project_ids = (
        company_project_ids
        if is_admin_user
        else (_member_project_ids(uid) | leader_pids)
    )

    def in_scope(project_id) -> bool:
        return int(project_id) in my_project_ids

    def view_for(request_type: str, req, project_id: int, states) -> ApprovalView:
        return approval_view(
            states[int(req.id)],
            viewer_id=uid,
            viewer_is_admin=is_admin_user,
            leader_user_id=leaders.get(int(project_id)),
            usernames=approval_user_names,
        )

    items: list[PendingItem] = []

    # ---- 1. 新增流水 ----
    rows = (
        db.session.query(Transaction, TransactionCreateRequest, Project)
        .join(
            TransactionCreateRequest,
            TransactionCreateRequest.transaction_id == Transaction.id,
        )
        .join(Project, Project.id == Transaction.project_id)
        .filter(
            TransactionCreateRequest.status == "open",
            Transaction.is_void.is_(False),
            Transaction.status == "pending",
        )
        .all()
    )
    rows = [r for r in rows if in_scope(r[2].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_TX_CREATE, [r[1] for r in rows]
        )
        names = _usernames({r[1].created_by_user_id for r in rows})
        for tx, req, project in rows:
            view = view_for(APPROVAL_TX_CREATE, req, project.id, states)
            items.append(
                PendingItem(
                    kind="tx_create",
                    label="新增流水",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary=(
                        f"#{tx.id} {_type_label(tx.type)} "
                        f"¥{format_cents(tx.amount_cents)}，{_fmt_date(tx.occur_date)}"
                        f" · {fund_account_label(tx.fund_account)}"
                    ),
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.transactions_create_approve",
                        transaction_id=tx.id,
                    ),
                    detail_url=_project_detail_url(
                        project.id, f"pending-tx-{tx.id}"
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 2. 修改流水 ----
    rows = (
        db.session.query(TransactionEditRequest, Transaction, Project)
        .join(Transaction, Transaction.id == TransactionEditRequest.transaction_id)
        .join(Project, Project.id == TransactionEditRequest.project_id)
        .filter(
            TransactionEditRequest.status == "open",
            Transaction.is_void.is_(False),
        )
        .all()
    )
    rows = [r for r in rows if in_scope(r[2].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_TX_EDIT, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for req, tx, project in rows:
            view = view_for(APPROVAL_TX_EDIT, req, project.id, states)
            items.append(
                PendingItem(
                    kind="tx_edit",
                    label="修改流水",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary=(
                        f"#{tx.id} {_type_label(tx.type)} "
                        f"¥{format_cents(tx.amount_cents)} → "
                        f"{_type_label(req.new_type)} ¥{format_cents(req.new_amount_cents)}，"
                        f"{_fmt_date(req.new_occur_date)}"
                        f" · {fund_account_label(req.new_fund_account)}"
                    ),
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.transactions_edit_approve",
                        transaction_id=tx.id,
                    ),
                    detail_url=_project_detail_url(
                        project.id,
                        f"transaction-{tx.id}",
                        tx_page=_transaction_page(tx),
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 3. 删除流水 ----
    rows = (
        db.session.query(TransactionDeleteRequest, Transaction, Project)
        .join(
            Transaction,
            Transaction.id == TransactionDeleteRequest.transaction_id,
        )
        .join(Project, Project.id == TransactionDeleteRequest.project_id)
        .filter(
            TransactionDeleteRequest.status == "open",
            Transaction.is_void.is_(False),
        )
        .all()
    )
    rows = [r for r in rows if in_scope(r[2].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_TX_DELETE, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for req, tx, project in rows:
            view = view_for(APPROVAL_TX_DELETE, req, project.id, states)
            items.append(
                PendingItem(
                    kind="tx_delete",
                    label="删除流水",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary=(
                        f"#{tx.id} {_type_label(tx.type)} "
                        f"¥{format_cents(tx.amount_cents)}，{_fmt_date(tx.occur_date)}"
                        f" · {fund_account_label(tx.fund_account)}"
                    ),
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.transactions_delete_approve",
                        transaction_id=tx.id,
                    ),
                    detail_url=_project_detail_url(
                        project.id,
                        f"transaction-{tx.id}",
                        tx_page=_transaction_page(tx),
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 4. 追加应收 ----
    rows = (
        db.session.query(ProjectExpectedIncomeAdjustment, Project)
        .join(
            Project,
            Project.id == ProjectExpectedIncomeAdjustment.project_id,
        )
        .filter(ProjectExpectedIncomeAdjustment.status == "pending")
        .all()
    )
    rows = [r for r in rows if in_scope(r[1].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_PROJECT_ADJUST, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for adj, project in rows:
            view = view_for(
                APPROVAL_PROJECT_ADJUST, adj, project.id, states
            )
            note = f"（{adj.note}）" if adj.note else ""
            items.append(
                PendingItem(
                    kind="adjust",
                    label="追加应收",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary=f"追加 ¥{format_cents(adj.amount_cents)}{note}",
                    requester=names.get(int(adj.created_by_user_id or 0), "—"),
                    requester_id=int(adj.created_by_user_id or 0),
                    created_at=adj.created_at,
                    approve_url=_url(
                        "main.project_adjust_approve",
                        project_id=project.id,
                        adjustment_id=adj.id,
                    ),
                    detail_url=_project_detail_url(
                        project.id, f"adjustment-{adj.id}"
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 5. 项目完工 ----
    rows = (
        db.session.query(ProjectEndRequest, Project)
        .join(Project, Project.id == ProjectEndRequest.project_id)
        .filter(ProjectEndRequest.status == "open")
        .all()
    )
    rows = [r for r in rows if in_scope(r[1].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_PROJECT_END, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for req, project in rows:
            view = view_for(APPROVAL_PROJECT_END, req, project.id, states)
            items.append(
                PendingItem(
                    kind="project_end",
                    label="项目完工",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary="完工后进入财务清算",
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.project_end_approve", project_id=project.id
                    ),
                    detail_url=_project_detail_url(
                        project.id, "project-end-request"
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 6. 项目复活 ----
    rows = (
        db.session.query(ProjectReviveRequest, Project)
        .join(Project, Project.id == ProjectReviveRequest.project_id)
        .filter(ProjectReviveRequest.status == "open")
        .all()
    )
    rows = [r for r in rows if in_scope(r[1].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_PROJECT_REVIVE, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for req, project in rows:
            view = view_for(
                APPROVAL_PROJECT_REVIVE, req, project.id, states
            )
            items.append(
                PendingItem(
                    kind="project_revive",
                    label="项目复活",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary="复活后恢复为进行中",
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.project_revive_approve", project_id=project.id
                    ),
                    detail_url=_project_detail_url(
                        project.id, "project-revive-request"
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 7. 删除项目 ----
    rows = (
        db.session.query(ProjectDeleteRequest, Project)
        .join(Project, Project.id == ProjectDeleteRequest.project_id)
        .filter(ProjectDeleteRequest.status == "open")
        .all()
    )
    rows = [r for r in rows if in_scope(r[1].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_PROJECT_DELETE, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for req, project in rows:
            view = view_for(
                APPROVAL_PROJECT_DELETE, req, project.id, states
            )
            items.append(
                PendingItem(
                    kind="project_delete",
                    label="删除项目",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary="删除项目及其全部流水与凭证（不可恢复）",
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.projects_delete_approve", project_id=project.id
                    ),
                    detail_url=_project_detail_url(
                        project.id, "project-delete-request"
                    ),
                    **_view_fields(view),
                )
            )

    # ---- 8. 计划结束日期变更 ----
    rows = (
        db.session.query(ProjectEndDateChangeRequest, Project)
        .join(
            Project,
            Project.id == ProjectEndDateChangeRequest.project_id,
        )
        .filter(ProjectEndDateChangeRequest.status == "open")
        .all()
    )
    rows = [r for r in rows if in_scope(r[1].id)]
    if rows:
        states = build_approval_states(
            APPROVAL_PROJECT_END_DATE, [r[0] for r in rows]
        )
        names = _usernames({r[0].created_by_user_id for r in rows})
        for req, project in rows:
            view = view_for(
                APPROVAL_PROJECT_END_DATE, req, project.id, states
            )
            items.append(
                PendingItem(
                    kind="project_end_date",
                    label="结束日期变更",
                    project_id=int(project.id),
                    project_name=project.name,
                    summary=(
                        f"{_fmt_date(req.old_end_date)} → {_fmt_date(req.new_end_date)}"
                    ),
                    requester=names.get(int(req.created_by_user_id or 0), "—"),
                    requester_id=int(req.created_by_user_id or 0),
                    created_at=req.created_at,
                    approve_url=_url(
                        "main.project_end_date_change_approve",
                        project_id=project.id,
                    ),
                    detail_url=_project_detail_url(
                        project.id, "endDateModal"
                    ),
                    **_view_fields(view),
                )
            )

    # 只展示：我能投票、我能管理审核、我已投票等待、或我发起的申请。
    items = [
        it
        for it in items
        if (
            is_admin_user
            or it.has_action
            or it.approved_by_me
            or it.requester_id == uid
            or it.project_id in leader_pids
        )
    ]
    items.sort(
        key=lambda i: (i.created_at is not None, i.created_at or datetime.min),
        reverse=True,
    )
    return items
