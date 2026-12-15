"""统一审批引擎：普通成员投票 + 负责人/管理员管理审核。

规则：

- 每个审批申请在发起时生成一份普通审批人快照；
- 普通审批人 = 项目内启用中的非 admin 成员（包含项目负责人）；
- 发起人不自动同意，必须和其他成员一样点击一次「普通同意」；
- 全部普通审批人同意后，申请自动生效；
- 项目负责人或管理员可单独点击「负责人/管理员审核通过」，立即生效；
- 管理审核记录与普通同意记录独立保存，同一个人先普通同意后仍可管理审核。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Iterable

from ..extensions import db
from ..models import (
    APPROVAL_PROJECT_ADJUST,
    APPROVAL_PROJECT_DELETE,
    APPROVAL_PROJECT_END,
    APPROVAL_PROJECT_END_DATE,
    APPROVAL_PROJECT_REVIVE,
    APPROVAL_TX_CREATE,
    APPROVAL_TX_DELETE,
    APPROVAL_TX_EDIT,
    ApprovalRequestOverride,
    ApprovalRequestVoter,
    ProjectAdjustmentApproval,
    ProjectDeleteApproval,
    ProjectEndApproval,
    ProjectEndDateChangeApproval,
    ProjectMember,
    ProjectReviveApproval,
    Role,
    TransactionCreateApproval,
    TransactionDeleteApproval,
    TransactionEditApproval,
    User,
)


@dataclass(frozen=True)
class _ApprovalSpec:
    approval_model: type
    key_attribute: str


_APPROVAL_SPECS: dict[str, _ApprovalSpec] = {
    APPROVAL_TX_CREATE: _ApprovalSpec(TransactionCreateApproval, "request_id"),
    APPROVAL_TX_EDIT: _ApprovalSpec(TransactionEditApproval, "request_id"),
    APPROVAL_TX_DELETE: _ApprovalSpec(TransactionDeleteApproval, "request_id"),
    APPROVAL_PROJECT_ADJUST: _ApprovalSpec(
        ProjectAdjustmentApproval, "adjustment_id"
    ),
    APPROVAL_PROJECT_END: _ApprovalSpec(ProjectEndApproval, "request_id"),
    APPROVAL_PROJECT_REVIVE: _ApprovalSpec(ProjectReviveApproval, "request_id"),
    APPROVAL_PROJECT_DELETE: _ApprovalSpec(ProjectDeleteApproval, "request_id"),
    APPROVAL_PROJECT_END_DATE: _ApprovalSpec(
        ProjectEndDateChangeApproval, "request_id"
    ),
}


@dataclass(frozen=True)
class ApprovalState:
    request_type: str
    request_id: int
    voter_ids: frozenset[int]
    approved_ids: frozenset[int]
    overrides: tuple[ApprovalRequestOverride, ...] = ()

    @property
    def total_count(self) -> int:
        return len(self.voter_ids)

    @property
    def approved_count(self) -> int:
        return len(self.approved_ids)

    @property
    def remaining_count(self) -> int:
        return max(self.total_count - self.approved_count, 0)

    @property
    def all_members_approved(self) -> bool:
        # 项目内没有普通成员时，不能由 0 人自动通过；仍需管理审核。
        return bool(self.voter_ids) and self.voter_ids.issubset(self.approved_ids)

    @property
    def override(self) -> ApprovalRequestOverride | None:
        return self.overrides[0] if self.overrides else None

    @property
    def override_approved(self) -> bool:
        return bool(self.overrides)

    @property
    def is_approved(self) -> bool:
        return self.all_members_approved or self.override_approved


@dataclass(frozen=True)
class ApprovalView:
    """传给页面的只读审批视图（针对当前登录用户）。"""

    request_id: int
    voter_ids: frozenset[int]
    approved_ids: frozenset[int]
    approved_count: int
    total_count: int
    remaining_count: int
    all_members_approved: bool
    override_approved: bool
    override_label: str
    is_approved: bool
    approved_by_me: bool
    can_ordinary_vote: bool
    can_override: bool
    override_role_code: str
    override_button_label: str
    approved_names: tuple[str, ...] = ()
    pending_names: tuple[str, ...] = ()
    override_username: str = ""

    @property
    def status_label(self) -> str:
        return "审核已通过" if self.is_approved else "审核中 · 尚未通过"


@dataclass(frozen=True)
class ApprovalVoteResult:
    code: str
    mode: str
    state: ApprovalState


def _spec(request_type: str) -> _ApprovalSpec:
    try:
        return _APPROVAL_SPECS[request_type]
    except KeyError as exc:
        raise ValueError(f"未知审批类型：{request_type}") from exc


def _request_id(request: Any) -> int:
    value = getattr(request, "id", None)
    if value is None:
        raise ValueError("审批申请尚未写入数据库，缺少 id")
    return int(value)


def _is_admin_user(user: Any) -> bool:
    return getattr(user, "role", None) == Role.ADMIN.value


def _eligible_voter_ids(project_id: int) -> set[int]:
    rows = (
        db.session.query(User.id)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .filter(
            ProjectMember.project_id == int(project_id),
            User.is_active.is_(True),
            User.role != Role.ADMIN.value,
        )
        .distinct()
        .all()
    )
    return {int(row[0]) for row in rows}


def ensure_request_voters(request_type: str, request: Any) -> frozenset[int]:
    """确保申请已有审批人快照；已有快照时不再随成员变化重算。"""
    rid = _request_id(request)
    existing = {
        int(row[0])
        for row in db.session.query(ApprovalRequestVoter.user_id)
        .filter(
            ApprovalRequestVoter.request_type == request_type,
            ApprovalRequestVoter.request_id == rid,
        )
        .all()
    }
    if existing:
        return frozenset(existing)

    voter_ids = _eligible_voter_ids(int(request.project_id))
    for uid in sorted(voter_ids):
        db.session.add(
            ApprovalRequestVoter(
                request_type=request_type,
                request_id=rid,
                user_id=uid,
            )
        )
    if voter_ids:
        db.session.flush()
    return frozenset(voter_ids)


def _approval_user_ids(request_type: str, request_id: int) -> set[int]:
    spec = _spec(request_type)
    key_col = getattr(spec.approval_model, spec.key_attribute)
    rows = (
        db.session.query(spec.approval_model.user_id)
        .filter(key_col == int(request_id))
        .all()
    )
    return {int(row[0]) for row in rows}


def approval_state(request_type: str, request: Any) -> ApprovalState:
    rid = _request_id(request)
    voter_ids = ensure_request_voters(request_type, request)
    raw_approved = _approval_user_ids(request_type, rid)
    overrides = tuple(
        ApprovalRequestOverride.query.filter_by(
            request_type=request_type,
            request_id=rid,
        )
        .order_by(ApprovalRequestOverride.approved_at.asc())
        .all()
    )
    return ApprovalState(
        request_type=request_type,
        request_id=rid,
        voter_ids=voter_ids,
        approved_ids=frozenset(raw_approved & set(voter_ids)),
        overrides=overrides,
    )


def build_approval_states(
    request_type: str, requests: Iterable[Any]
) -> dict[int, ApprovalState]:
    """批量读取申请审批状态，避免项目详情页逐行查询。"""
    items = list(requests)
    if not items:
        return {}

    for request in items:
        ensure_request_voters(request_type, request)

    ids = [_request_id(request) for request in items]
    voter_rows = (
        db.session.query(
            ApprovalRequestVoter.request_id,
            ApprovalRequestVoter.user_id,
        )
        .filter(
            ApprovalRequestVoter.request_type == request_type,
            ApprovalRequestVoter.request_id.in_(ids),
        )
        .all()
    )
    voters_by_request: dict[int, set[int]] = {}
    for rid, user_id in voter_rows:
        voters_by_request.setdefault(int(rid), set()).add(int(user_id))

    spec = _spec(request_type)
    key_col = getattr(spec.approval_model, spec.key_attribute)
    approval_rows = (
        db.session.query(key_col, spec.approval_model.user_id)
        .filter(key_col.in_(ids))
        .all()
    )
    approvals_by_request: dict[int, set[int]] = {}
    for rid, user_id in approval_rows:
        approvals_by_request.setdefault(int(rid), set()).add(int(user_id))

    override_rows = ApprovalRequestOverride.query.filter(
        ApprovalRequestOverride.request_type == request_type,
        ApprovalRequestOverride.request_id.in_(ids),
    ).all()
    overrides_by_request: dict[int, list[ApprovalRequestOverride]] = {}
    for row in override_rows:
        overrides_by_request.setdefault(int(row.request_id), []).append(row)
    for rows in overrides_by_request.values():
        rows.sort(key=lambda row: (row.approved_at, row.user_id))

    states: dict[int, ApprovalState] = {}
    for request in items:
        rid = _request_id(request)
        voter_ids = frozenset(voters_by_request.get(rid, set()))
        approved_ids = frozenset(
            approvals_by_request.get(rid, set()) & set(voter_ids)
        )
        states[rid] = ApprovalState(
            request_type=request_type,
            request_id=rid,
            voter_ids=voter_ids,
            approved_ids=approved_ids,
            overrides=tuple(overrides_by_request.get(rid, ())),
        )
    return states


def approval_view(
    state: ApprovalState,
    *,
    viewer_id: int | None,
    viewer_is_admin: bool = False,
    leader_user_id: int | None = None,
    usernames: Mapping[int, str] | None = None,
    include_names: bool = True,
) -> ApprovalView:
    uid = int(viewer_id) if viewer_id else None
    leader_id = int(leader_user_id) if leader_user_id else None
    approved_by_me = uid is not None and uid in state.approved_ids
    is_leader = uid is not None and leader_id == uid
    is_admin_viewer = bool(viewer_is_admin)

    override = state.override
    if override:
        override_label = (
            "管理员审核通过"
            if override.approver_role == "admin"
            else "负责人审核通过"
        )
    else:
        override_label = ""

    if is_admin_viewer:
        override_role_code = "admin"
        override_button_label = "管理员审核通过"
    elif is_leader:
        override_role_code = "leader"
        override_button_label = "负责人审核通过"
    else:
        override_role_code = ""
        override_button_label = ""

    name_map = {
        int(user_id): str(name)
        for user_id, name in (usernames or {}).items()
    }
    if include_names:
        needed_ids = set(state.voter_ids)
        if override and override.user_id is not None:
            needed_ids.add(int(override.user_id))
        missing_ids = needed_ids - set(name_map)
        if missing_ids:
            for user_id, username in (
                db.session.query(User.id, User.username)
                .filter(User.id.in_(missing_ids))
                .all()
            ):
                name_map[int(user_id)] = username

    if include_names:
        voter_ids_ordered = sorted(
            state.voter_ids,
            key=lambda user_id: (
                name_map.get(int(user_id), f"用户#{user_id}"),
                int(user_id),
            ),
        )
        approved_names = tuple(
            name_map.get(int(user_id), f"用户#{user_id}")
            for user_id in voter_ids_ordered
            if int(user_id) in state.approved_ids
        )
        pending_names = tuple(
            name_map.get(int(user_id), f"用户#{user_id}")
            for user_id in voter_ids_ordered
            if int(user_id) not in state.approved_ids
        )
        override_username = (
            name_map.get(
                int(override.user_id),
                f"用户#{int(override.user_id)}",
            )
            if override and override.user_id is not None
            else ""
        )
    else:
        approved_names = ()
        pending_names = ()
        override_username = ""

    return ApprovalView(
        request_id=state.request_id,
        voter_ids=state.voter_ids,
        approved_ids=state.approved_ids,
        approved_count=state.approved_count,
        total_count=state.total_count,
        remaining_count=state.remaining_count,
        all_members_approved=state.all_members_approved,
        override_approved=state.override_approved,
        override_label=override_label,
        is_approved=state.is_approved,
        approved_by_me=approved_by_me,
        can_ordinary_vote=(
            not state.is_approved
            and uid is not None
            and uid in state.voter_ids
            and not approved_by_me
        ),
        can_override=(
            not state.is_approved and (is_admin_viewer or is_leader)
        ),
        override_role_code=override_role_code,
        override_button_label=override_button_label,
        approved_names=approved_names,
        pending_names=pending_names,
        override_username=override_username,
    )


def approval_view_for_request(
    request_type: str,
    request: Any,
    *,
    viewer_id: int | None,
    viewer_is_admin: bool = False,
    leader_user_id: int | None = None,
    usernames: Mapping[int, str] | None = None,
    include_names: bool = True,
) -> ApprovalView:
    return approval_view(
        approval_state(request_type, request),
        viewer_id=viewer_id,
        viewer_is_admin=viewer_is_admin,
        leader_user_id=leader_user_id,
        usernames=usernames,
        include_names=include_names,
    )


def resolve_vote_mode(
    request_type: str,
    request: Any,
    *,
    viewer_id: int,
    requested_mode: str | None,
    viewer_is_admin: bool = False,
    leader_user_id: int | None = None,
) -> str:
    """解析投票模式；缺省时兼容旧接口：能普通投票则普通，否则尝试管理审核。"""
    mode = (requested_mode or "").strip().lower()
    if mode in {"ordinary", "override"}:
        return mode
    view = approval_view_for_request(
        request_type,
        request,
        viewer_id=viewer_id,
        viewer_is_admin=viewer_is_admin,
        leader_user_id=leader_user_id,
        include_names=False,
    )
    if view.can_ordinary_vote:
        return "ordinary"
    if view.can_override:
        return "override"
    return "ordinary"


def record_approval_vote(
    request_type: str,
    request: Any,
    *,
    user: User,
    requested_mode: str | None,
    leader_user_id: int | None = None,
) -> ApprovalVoteResult:
    """记录普通同意或管理审核，不负责业务执行与 commit。"""
    uid = int(user.id)
    admin_user = _is_admin_user(user)
    mode = resolve_vote_mode(
        request_type,
        request,
        viewer_id=uid,
        requested_mode=requested_mode,
        viewer_is_admin=admin_user,
        leader_user_id=leader_user_id,
    )
    state = approval_state(request_type, request)
    view = approval_view(
        state,
        viewer_id=uid,
        viewer_is_admin=admin_user,
        leader_user_id=leader_user_id,
        include_names=False,
    )

    if state.is_approved:
        return ApprovalVoteResult("already_final", mode, state)

    if mode == "override":
        if not view.can_override:
            return ApprovalVoteResult("not_allowed", mode, state)
        db.session.add(
            ApprovalRequestOverride(
                request_type=request_type,
                request_id=_request_id(request),
                user_id=uid,
                approver_role=view.override_role_code,
            )
        )
        db.session.flush()
        return ApprovalVoteResult(
            "recorded_override", mode, approval_state(request_type, request)
        )

    if not view.can_ordinary_vote:
        if view.approved_by_me:
            return ApprovalVoteResult("already_voted", mode, state)
        return ApprovalVoteResult("not_allowed", mode, state)

    spec = _spec(request_type)
    db.session.add(
        spec.approval_model(
            **{
                spec.key_attribute: _request_id(request),
                "user_id": uid,
            }
        )
    )
    db.session.flush()
    return ApprovalVoteResult(
        "recorded_ordinary", mode, approval_state(request_type, request)
    )


__all__ = [
    "ApprovalState",
    "ApprovalView",
    "ApprovalVoteResult",
    "approval_state",
    "approval_view",
    "approval_view_for_request",
    "build_approval_states",
    "ensure_request_voters",
    "record_approval_vote",
    "resolve_vote_mode",
]
