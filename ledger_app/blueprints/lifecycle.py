"""lifecycle.py：路由实现（原 routes.py 拆分而来，URL/行为不变）。"""
from ._common import *  # noqa: F401,F403


def _execute_project_end_date_change(
    project: Project, req: ProjectEndDateChangeRequest, actor_id: int
) -> None:
    project.planned_end_date = req.new_end_date
    req.status = "executed"
    req.executed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.executed_by_user_id = int(actor_id)
    _log_project_activity(
        int(project.id),
        "project.end_date_execute",
        f"结束日期变更审批通过：{req.old_end_date} → {req.new_end_date}",
    )


def _execute_project_end(
    project: Project, req: ProjectEndRequest, actor_id: int
) -> None:
    project.status = "completed"
    project.ended_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.status = "executed"
    req.executed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.executed_by_user_id = int(actor_id)
    _log_project_activity(
        int(project.id),
        "project.end_execute",
        "项目完工审批通过，进入财务清算阶段",
    )


def _execute_project_revive(
    project: Project, req: ProjectReviveRequest, actor_id: int
) -> None:
    project.status = "open"
    project.ended_at = None
    project.closed_at = None
    project.terminated_at = None
    project.close_note = None
    req.status = "executed"
    req.executed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.executed_by_user_id = int(actor_id)
    _log_project_activity(
        int(project.id),
        "project.revive_execute",
        "项目复活审批通过，恢复为进行中",
    )


def _execute_project_adjustment(
    project: Project, adj: ProjectExpectedIncomeAdjustment, actor_id: int
) -> None:
    # 追加应收没有单独执行字段，状态改为 executed 即可计入统计。
    adj.status = "executed"
    _log_project_activity(
        int(project.id),
        "project.adjust_execute",
        f"追加应收审批通过：¥{format_cents(int(adj.amount_cents))}"
        + (f"（{adj.note}）" if adj.note else ""),
        detail=f"adjustment_id={adj.id}",
    )


def _execute_project_delete(
    project: Project, req: ProjectDeleteRequest, actor_id: int
) -> None:
    pname = project.name
    pid = int(project.id)
    _log_project_activity(
        pid,
        "project.delete_execute",
        f"删除项目审批通过：「{pname}」（项目 ID {pid}）",
    )
    _do_delete_project(project)



@bp.route("/projects/<int:project_id>/end-date-change", methods=["GET", "POST"])
@login_required
def project_end_date_change(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if not _check_project_open(p):
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not _is_project_member(p.id, current_user.id):
        flash("你不是该项目成员，无法发起/处理结束日期变更", "danger")
        return redirect(url_for("main.projects_list"))

    if _open_project_end_date_change_request(p.id):
        flash("已存在待审批的结束日期变更申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    form = ProjectEndDateChangeForm()
    if form.validate_on_submit():
        old_end = p.planned_end_date or date.today()
        new_end = form.new_end_date.data
        if new_end == old_end:
            flash("新结束日期与当前一致", "info")
            return redirect(url_for("main.project_detail", project_id=p.id))
        if new_end < (p.planned_start_date or old_end):
            flash("新结束日期不能早于计划开始日期", "warning")
            return redirect(url_for("main.project_detail", project_id=p.id))

        req = ProjectEndDateChangeRequest(
            project_id=p.id,
            status="open",
            old_end_date=old_end,
            new_end_date=new_end,
            created_by_user_id=current_user.id,
        )
        db.session.add(req)
        db.session.flush()
        ensure_request_voters(APPROVAL_PROJECT_END_DATE, req)
        _log_project_activity(
            int(p.id),
            "project.end_date_request",
            f"发起计划结束日期变更：{old_end} → {new_end}",
        )
        db.session.commit()
        flash(
            "已提交结束日期变更申请，待项目成员全部普通同意或负责人/管理员审核通过后生效",
            "success",
        )
        return redirect(url_for("main.project_detail", project_id=p.id))

    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/end-date-change-approve")
@login_required
def project_end_date_change_approve(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_end_date_change_request(p.id)
    if not req:
        flash("没有待审批的结束日期变更申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    leader_id = _project_leader_user_id(int(p.id))
    result = record_approval_vote(
        APPROVAL_PROJECT_END_DATE,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=p.id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(p.id),
        (
            "project.end_date_override"
            if result.mode == "override"
            else "project.end_date_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过结束日期变更"
            if result.mode == "override"
            else f"{current_user.username} 普通同意结束日期变更"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
    )
    if result.state.is_approved:
        _execute_project_end_date_change(p, req, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/end-date-change-execute")
@login_required
def project_end_date_change_execute(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_end_date_change_request(p.id)
    if not req:
        flash("没有待审批的结束日期变更申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not (is_admin() or _is_project_leader(current_user.id, p.id)):
        flash("只有项目负责人或管理员可以执行审批通过的变更", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not _project_end_date_change_can_execute(req):
        flash(
            "结束日期变更申请尚未通过：需全部普通成员同意，或由负责人/管理员完成管理审核。",
            "warning",
        )
        return redirect(url_for("main.project_detail", project_id=p.id))

    _execute_project_end_date_change(p, req, current_user.id)
    db.session.commit()
    flash("结束日期已更新", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/end-date-change-cancel")
@login_required
def project_end_date_change_cancel(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_end_date_change_request(p.id)
    if not req:
        flash("没有待审批的结束日期变更申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该申请", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    req.status = "cancelled"
    _log_project_activity(
        int(p.id),
        "project.end_date_cancel",
        f"取消结束日期变更申请（原拟 {req.old_end_date} → {req.new_end_date}）",
    )
    db.session.commit()
    flash("已取消结束日期变更申请", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/end-request")
@login_required
def project_end_request(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if p.status != "open":
        flash("只有进行中的项目可以申请完工", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not _is_project_member(p.id, current_user.id):
        flash("你不是该项目成员，无法发起完工申请", "danger")
        return redirect(url_for("main.projects_list"))

    if _open_project_end_request(p.id):
        flash("已存在待审批的终止申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    req = ProjectEndRequest(
        project_id=p.id,
        status="open",
        created_by_user_id=current_user.id,
    )
    db.session.add(req)
    db.session.flush()
    ensure_request_voters(APPROVAL_PROJECT_END, req)
    _log_project_activity(
        int(p.id),
        "project.end_request",
        f"发起项目完工申请",
    )
    db.session.commit()
    flash(
        "已提交项目完工申请，待项目成员全部普通同意或负责人/管理员审核通过后进入财务清算",
        "success",
    )
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/end-approve")
@login_required
def project_end_approve(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_end_request(p.id)
    if not req:
        flash("没有待审批的终止申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    leader_id = _project_leader_user_id(int(p.id))
    result = record_approval_vote(
        APPROVAL_PROJECT_END,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=p.id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(p.id),
        (
            "project.end_override"
            if result.mode == "override"
            else "project.end_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过项目完工"
            if result.mode == "override"
            else f"{current_user.username} 普通同意项目完工"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
    )
    if result.state.is_approved:
        _execute_project_end(p, req, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/end-cancel")
@login_required
def project_end_cancel(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_end_request(p.id)
    if not req:
        flash("没有待审批的终止申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该申请", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    req.status = "cancelled"
    _log_project_activity(
        int(p.id),
        "project.end_cancel",
        "取消项目完工申请",
    )
    db.session.commit()
    flash("已取消项目完工申请", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/terminate")
@login_required
def project_terminate(project_id: int):
    if not is_admin():
        flash("只有管理员可以提前终止项目", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if p.status == "closed":
        flash("项目已清算关闭，不能再次终止", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    p.status = "terminated"
    p.ended_at = p.ended_at or now
    p.terminated_at = now
    p.closed_at = None
    p.close_note = None
    _log_project_activity(
        int(p.id), "project.terminate", "管理员将项目标记为提前终止，进入财务清算"
    )
    db.session.commit()
    flash("项目已标记为提前终止，仍需完成财务清算后才能最终关闭", "warning")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/close")
@login_required
def project_close(project_id: int):
    if not is_admin():
        flash("只有管理员可以执行最终清算关闭", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if p.status not in ("completed", "terminated", "ended"):
        flash("只有已完工待清算或提前终止的项目可以最终关闭", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    closure = project_closure_check(p)
    if not closure.can_close:
        flash("暂不能关闭项目：" + "；".join(closure.errors), "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    p.status = "closed"
    p.closed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    p.close_note = (request.form.get("close_note") or "").strip() or None
    _log_project_activity(
        int(p.id),
        "project.close",
        "项目已完成财务清算并关闭",
        detail=(
            "；".join(closure.warnings) + (f"；说明：{p.close_note}" if p.close_note else "")
            if closure.warnings
            else p.close_note
        ),
    )
    db.session.commit()
    flash("项目已完成财务清算并关闭，当前为只读状态", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/revive-request")
@login_required
def project_revive_request(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if p.status not in ("completed", "terminated", "ended"):
        flash("只有已完工待清算或提前终止的项目才能申请恢复", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not _is_project_member(p.id, current_user.id):
        flash("你不是该项目成员，无法发起复活申请", "danger")
        return redirect(url_for("main.projects_list"))

    if _open_project_revive_request(p.id):
        flash("已存在待审批的复活申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    req = ProjectReviveRequest(
        project_id=p.id, status="open", created_by_user_id=current_user.id,
    )
    db.session.add(req)
    db.session.flush()
    ensure_request_voters(APPROVAL_PROJECT_REVIVE, req)
    _log_project_activity(int(p.id), "project.revive_request", "发起复活项目申请")
    db.session.commit()
    flash(
        "已提交复活项目申请，待项目成员全部普通同意或负责人/管理员审核通过后恢复为进行中",
        "success",
    )
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/revive-approve")
@login_required
def project_revive_approve(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_revive_request(p.id)
    if not req:
        flash("没有待审批的复活申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    leader_id = _project_leader_user_id(int(p.id))
    result = record_approval_vote(
        APPROVAL_PROJECT_REVIVE,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=p.id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(p.id),
        (
            "project.revive_override"
            if result.mode == "override"
            else "project.revive_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过项目复活"
            if result.mode == "override"
            else f"{current_user.username} 普通同意项目复活"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
    )
    if result.state.is_approved:
        _execute_project_revive(p, req, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/revive-cancel")
@login_required
def project_revive_cancel(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    req = _open_project_revive_request(p.id)
    if not req:
        flash("没有待审批的复活申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该申请", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    req.status = "cancelled"
    _log_project_activity(int(p.id), "project.revive_cancel", "取消复活项目申请")
    db.session.commit()
    flash("已取消复活项目申请", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/delete-request")
@login_required
def projects_delete_request(project_id: int):
    if not is_admin():
        flash("无权限", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))

    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=project_id))

    if active_parent_link(int(p.id)) is not None:
        flash("该项目存在生效中的隐藏父关联，请先由内置 admin 结束关联后再删除", "warning")
        return redirect(url_for("main.project_detail", project_id=project_id))

    linked_outsourcing = (
        ProjectOutsourcingItem.query.filter(
            ProjectOutsourcingItem.linked_child_project_id == int(p.id),
            ProjectOutsourcingItem.status != "cancelled",
        )
        .first()
    )
    if linked_outsourcing is not None:
        parent = db.session.get(
            Project, int(linked_outsourcing.project_id)
        )
        parent_name = parent.name if parent else f"项目#{linked_outsourcing.project_id}"
        flash(
            f"该项目仍被「{parent_name}」的外包项引用，请先由父项目取消或解除外包关联后再删除",
            "warning",
        )
        return redirect(url_for("main.project_detail", project_id=project_id))

    # 禁止删除仍有生效隐藏关联子项目的父项目
    active_subs = [
        link.child_project
        for link in active_child_links(int(p.id))
        if link.child_project and link.child_project.status != "ended"
    ]
    if active_subs:
        names = "、".join(sub.name for sub in active_subs)
        flash(f"该项目有未终止的子项目（{names}），请先终止所有子项目后再删除父项目", "warning")
        return redirect(url_for("main.project_detail", project_id=project_id))

    existing = ProjectDeleteRequest.query.filter_by(project_id=p.id, status="open").first()
    if existing:
        flash("已存在待处理的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    req = ProjectDeleteRequest(
        project_id=p.id, created_by_user_id=current_user.id, status="open"
    )
    db.session.add(req)
    db.session.flush()
    ensure_request_voters(APPROVAL_PROJECT_DELETE, req)
    _log_project_activity(
        int(p.id),
        "project.delete_request",
        "发起「删除项目」申请",
    )
    db.session.commit()
    flash(
        "已发起删除申请，待项目成员全部普通同意或负责人/管理员审核通过后执行",
        "success",
    )
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/delete-approve")
@login_required
def projects_delete_approve(project_id: int):
    req = ProjectDeleteRequest.query.filter_by(project_id=project_id, status="open").first()
    if not req:
        flash("没有待处理的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=project_id))

    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在，申请已失效", "warning")
        return redirect(url_for("main.projects_list"))

    leader_id = _project_leader_user_id(int(p.id))
    result = record_approval_vote(
        APPROVAL_PROJECT_DELETE,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=project_id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(project_id),
        (
            "project.delete_override"
            if result.mode == "override"
            else "project.delete_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过删除项目"
            if result.mode == "override"
            else f"{current_user.username} 普通同意删除项目"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
    )
    if result.state.is_approved:
        _execute_project_delete(p, req, current_user.id)
        db.session.commit()
        flash("删除项目已审核通过并执行", "success")
        return redirect(url_for("main.projects_list"))

    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=project_id))


@bp.post("/projects/<int:project_id>/delete-cancel")
@login_required
def projects_delete_cancel(project_id: int):
    p = db.session.get(Project, project_id)
    req = ProjectDeleteRequest.query.filter_by(
        project_id=project_id, status="open"
    ).first()
    if not p or not req:
        flash("没有待处理的删除申请", "warning")
        return redirect(
            url_for("main.project_detail", project_id=project_id)
            if p
            else url_for("main.projects_list")
        )
    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该删除申请", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))

    req.status = "cancelled"
    _log_project_activity(
        int(project_id),
        "project.delete_cancel",
        f"{current_user.username} 取消删除项目申请",
    )
    db.session.commit()
    flash("已取消删除项目申请", "success")
    return redirect(url_for("main.project_detail", project_id=project_id))


def _do_delete_project(p: Project) -> None:
    """执行项目删除的完整清理逻辑（不 commit，由调用方 commit）。"""
    pid = int(p.id)
    upload_root = current_app.config["UPLOAD_FOLDER"]

    # 记录日志（调用方应已在之前记录）

    txs = Transaction.query.filter_by(project_id=pid).all()
    tx_ids = [t.id for t in txs]
    members = ProjectMember.query.filter_by(project_id=pid).all()

    # 外包关联先清理，避免删除支出流水时形成悬空归集记录。
    db.session.query(ProjectOutsourcingPayment).filter(
        ProjectOutsourcingPayment.project_id == pid
    ).delete(synchronize_session=False)
    db.session.query(ProjectOutsourcingItem).filter(
        ProjectOutsourcingItem.project_id == pid
    ).delete(synchronize_session=False)

    # 通用审批快照/管理审核表是多态表，需要按申请类型与项目内申请 ID 一并清理。
    flow_request_ids = {
        APPROVAL_TX_CREATE: [
            int(row[0])
            for row in db.session.query(TransactionCreateRequest.id)
            .filter(TransactionCreateRequest.project_id == pid)
            .all()
        ],
        APPROVAL_TX_EDIT: [
            int(row[0])
            for row in db.session.query(TransactionEditRequest.id)
            .filter(TransactionEditRequest.project_id == pid)
            .all()
        ],
        APPROVAL_TX_DELETE: [
            int(row[0])
            for row in db.session.query(TransactionDeleteRequest.id)
            .filter(TransactionDeleteRequest.project_id == pid)
            .all()
        ],
        APPROVAL_PROJECT_ADJUST: [
            int(row[0])
            for row in db.session.query(ProjectExpectedIncomeAdjustment.id)
            .filter(ProjectExpectedIncomeAdjustment.project_id == pid)
            .all()
        ],
        APPROVAL_PROJECT_END: [
            int(row[0])
            for row in db.session.query(ProjectEndRequest.id)
            .filter(ProjectEndRequest.project_id == pid)
            .all()
        ],
        APPROVAL_PROJECT_REVIVE: [
            int(row[0])
            for row in db.session.query(ProjectReviveRequest.id)
            .filter(ProjectReviveRequest.project_id == pid)
            .all()
        ],
        APPROVAL_PROJECT_DELETE: [
            int(row[0])
            for row in db.session.query(ProjectDeleteRequest.id)
            .filter(ProjectDeleteRequest.project_id == pid)
            .all()
        ],
        APPROVAL_PROJECT_END_DATE: [
            int(row[0])
            for row in db.session.query(ProjectEndDateChangeRequest.id)
            .filter(ProjectEndDateChangeRequest.project_id == pid)
            .all()
        ],
    }
    for request_type, request_ids in flow_request_ids.items():
        if not request_ids:
            continue
        db.session.query(ApprovalRequestVoter).filter(
            ApprovalRequestVoter.request_type == request_type,
            ApprovalRequestVoter.request_id.in_(request_ids),
        ).delete(synchronize_session=False)
        db.session.query(ApprovalRequestOverride).filter(
            ApprovalRequestOverride.request_type == request_type,
            ApprovalRequestOverride.request_id.in_(request_ids),
        ).delete(synchronize_session=False)

    # 先清理所有审批申请及其旧版审批记录，再删除流水/调整/项目，避免外键冲突。
    workflow_models = {
        APPROVAL_TX_CREATE: (
            TransactionCreateRequest,
            TransactionCreateApproval,
            "request_id",
        ),
        APPROVAL_TX_EDIT: (
            TransactionEditRequest,
            TransactionEditApproval,
            "request_id",
        ),
        APPROVAL_TX_DELETE: (
            TransactionDeleteRequest,
            TransactionDeleteApproval,
            "request_id",
        ),
        APPROVAL_PROJECT_ADJUST: (
            ProjectExpectedIncomeAdjustment,
            ProjectAdjustmentApproval,
            "adjustment_id",
        ),
        APPROVAL_PROJECT_END: (
            ProjectEndRequest,
            ProjectEndApproval,
            "request_id",
        ),
        APPROVAL_PROJECT_REVIVE: (
            ProjectReviveRequest,
            ProjectReviveApproval,
            "request_id",
        ),
        APPROVAL_PROJECT_DELETE: (
            ProjectDeleteRequest,
            ProjectDeleteApproval,
            "request_id",
        ),
        APPROVAL_PROJECT_END_DATE: (
            ProjectEndDateChangeRequest,
            ProjectEndDateChangeApproval,
            "request_id",
        ),
    }
    for request_type, request_ids in flow_request_ids.items():
        if not request_ids:
            continue
        request_model, approval_model, key_attribute = workflow_models[request_type]
        approval_key = getattr(approval_model, key_attribute)
        db.session.query(approval_model).filter(
            approval_key.in_(request_ids)
        ).delete(synchronize_session=False)
        db.session.query(request_model).filter(
            request_model.id.in_(request_ids)
        ).delete(synchronize_session=False)

    # Delete transaction edit workflow first
    if tx_ids:
        edit_req_ids = [
            int(r[0])
            for r in db.session.query(TransactionEditRequest.id)
            .filter(TransactionEditRequest.transaction_id.in_(tx_ids))
            .all()
        ]
        if edit_req_ids:
            db.session.query(TransactionEditApproval).filter(
                TransactionEditApproval.request_id.in_(edit_req_ids)
            ).delete(synchronize_session=False)
            db.session.query(TransactionEditRequest).filter(
                TransactionEditRequest.id.in_(edit_req_ids)
            ).delete(synchronize_session=False)

        proj_edit_req_ids = [
            int(r[0])
            for r in db.session.query(TransactionEditRequest.id)
            .filter(TransactionEditRequest.project_id == pid)
            .all()
        ]
        if proj_edit_req_ids:
            db.session.query(TransactionEditApproval).filter(
                TransactionEditApproval.request_id.in_(proj_edit_req_ids)
            ).delete(synchronize_session=False)
            db.session.query(TransactionEditRequest).filter(
                TransactionEditRequest.id.in_(proj_edit_req_ids)
            ).delete(synchronize_session=False)

    # Delete project end-date change workflow
    end_req_ids = [
        int(r[0])
        for r in db.session.query(ProjectEndDateChangeRequest.id)
        .filter(ProjectEndDateChangeRequest.project_id == pid)
        .all()
    ]
    if end_req_ids:
        db.session.query(ProjectEndDateChangeApproval).filter(
            ProjectEndDateChangeApproval.request_id.in_(end_req_ids)
        ).delete(synchronize_session=False)
        db.session.query(ProjectEndDateChangeRequest).filter(
            ProjectEndDateChangeRequest.id.in_(end_req_ids)
        ).delete(synchronize_session=False)

    # Delete project updates + attachments (files)
    updates = ProjectUpdate.query.filter_by(project_id=pid).all()
    for urow in updates:
        uatts = ProjectUpdateAttachment.query.filter_by(update_id=urow.id).all()
        for ua in uatts:
            try:
                (Path(upload_root) / ua.stored_path).unlink(missing_ok=True)
            except Exception:
                pass
            db.session.delete(ua)
        db.session.delete(urow)

    db.session.query(ProjectDividendDistribution).filter(
        ProjectDividendDistribution.project_id == pid
    ).delete(synchronize_session=False)

    for transfer in FundTransfer.query.filter_by(project_id=pid).all():
        for fat in FundTransferAttachment.query.filter_by(
            transfer_id=transfer.id
        ).all():
            try:
                (Path(upload_root) / fat.stored_path).unlink(missing_ok=True)
            except Exception:
                pass
            db.session.delete(fat)
        db.session.delete(transfer)
    pool = ProjectFundPool.query.filter_by(project_id=pid).first()
    if pool:
        db.session.delete(pool)

    for t in txs:
        atts = Attachment.query.filter_by(transaction_id=t.id).all()
        for a in atts:
            try:
                (Path(upload_root) / a.stored_path).unlink(missing_ok=True)
            except Exception:
                pass
            db.session.delete(a)
        db.session.delete(t)

    adjs = ProjectExpectedIncomeAdjustment.query.filter_by(project_id=pid).all()
    for a in adjs:
        db.session.delete(a)

    for m in members:
        db.session.delete(m)

    # Clean up project delete workflow records
    proj_del_req_ids = [
        int(r[0])
        for r in db.session.query(ProjectDeleteRequest.id)
        .filter(ProjectDeleteRequest.project_id == pid)
        .all()
    ]
    if proj_del_req_ids:
        db.session.query(ProjectDeleteApproval).filter(
            ProjectDeleteApproval.request_id.in_(proj_del_req_ids)
        ).delete(synchronize_session=False)
        db.session.query(ProjectDeleteRequest).filter(
            ProjectDeleteRequest.id.in_(proj_del_req_ids)
        ).delete(synchronize_session=False)

    # Clean up project end/revive workflow records
    for model_cls, approval_cls in [
        (ProjectEndRequest, ProjectEndApproval),
        (ProjectReviveRequest, ProjectReviveApproval),
    ]:
        req_ids = [int(r[0]) for r in db.session.query(model_cls.id).filter(model_cls.project_id == pid).all()]
        if req_ids:
            db.session.query(approval_cls).filter(approval_cls.request_id.in_(req_ids)).delete(synchronize_session=False)
            db.session.query(model_cls).filter(model_cls.id.in_(req_ids)).delete(synchronize_session=False)

    # Clean up adjustment approvals before deleting adjustments
    adj_ids = [int(r[0]) for r in db.session.query(ProjectExpectedIncomeAdjustment.id).filter(ProjectExpectedIncomeAdjustment.project_id == pid).all()]
    if adj_ids:
        db.session.query(ProjectAdjustmentApproval).filter(
            ProjectAdjustmentApproval.adjustment_id.in_(adj_ids)
        ).delete(synchronize_session=False)

    # Clean up dividend recipients
    db.session.query(ProjectDividendRecipient).filter(
        ProjectDividendRecipient.project_id == pid
    ).delete(synchronize_session=False)

    db.session.delete(p)


@bp.post("/projects/<int:project_id>/delete-execute")
@login_required
def projects_delete_execute(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=p.id))

    req = ProjectDeleteRequest.query.filter_by(project_id=p.id, status="open").first()
    if not req:
        flash("没有待处理的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not _project_delete_can_execute(req):
        flash(
            "删除申请尚未通过：需全部普通成员同意，或由负责人/管理员完成管理审核。",
            "warning",
        )
        return redirect(url_for("main.project_detail", project_id=p.id))

    _execute_project_delete(p, req, current_user.id)
    db.session.commit()
    flash("项目已删除", "success")
    return redirect(url_for("main.projects_list"))


@bp.route("/projects/<int:project_id>/adjust", methods=["GET", "POST"])
@login_required
def project_adjust(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=project_id))
    if not is_admin() and not _is_project_member(p.id, current_user.id):
        flash("你不是该项目成员，无权限", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))

    form = ProjectAdjustmentForm()
    if form.validate_on_submit():
        adj = ProjectExpectedIncomeAdjustment(
            project_id=p.id,
            amount_cents=yuan_to_cents(form.amount_yuan.data),
            note=form.note.data or None,
            status="pending",
            created_by_user_id=current_user.id,
        )
        db.session.add(adj)
        db.session.flush()
        ensure_request_voters(APPROVAL_PROJECT_ADJUST, adj)
        _log_project_activity(
            int(p.id),
            "project.adjust_request",
            f"发起追加应收 ¥{format_cents(int(adj.amount_cents))} 申请"
            + (f"（{adj.note}）" if adj.note else ""),
            detail=f"adjustment_id={adj.id}",
        )
        db.session.commit()
        flash(
            "已提交追加应收申请，待项目成员全部普通同意或负责人/管理员审核通过后生效",
            "success",
        )
        return redirect(url_for("main.project_detail", project_id=p.id))

    return render_template("project_adjust.html", project=p, form=form, is_admin=is_admin())


@bp.post("/projects/<int:project_id>/adjust-approve/<int:adjustment_id>")
@login_required
def project_adjust_approve(project_id: int, adjustment_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    adj = db.session.get(ProjectExpectedIncomeAdjustment, adjustment_id)
    if not adj or int(adj.project_id) != int(p.id) or adj.status != "pending":
        flash("该追加申请不存在或已处理", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    leader_id = _project_leader_user_id(int(p.id))
    result = record_approval_vote(
        APPROVAL_PROJECT_ADJUST,
        adj,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=p.id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(p.id),
        (
            "project.adjust_override"
            if result.mode == "override"
            else "project.adjust_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过追加应收"
            if result.mode == "override"
            else f"{current_user.username} 普通同意追加应收"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
        detail=f"adjustment_id={adj.id}",
    )
    if result.state.is_approved:
        _execute_project_adjustment(p, adj, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/adjust-cancel/<int:adjustment_id>")
@login_required
def project_adjust_cancel(project_id: int, adjustment_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    adj = db.session.get(ProjectExpectedIncomeAdjustment, adjustment_id)
    if not adj or int(adj.project_id) != int(p.id) or adj.status != "pending":
        flash("该追加申请不存在或已处理", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if not (is_admin() or adj.created_by_user_id == current_user.id):
        flash("无权限取消该申请", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    adj.status = "cancelled"
    _log_project_activity(
        int(p.id),
        "project.adjust_cancel",
        f"取消追加应收 ¥{format_cents(int(adj.amount_cents))} 申请",
    )
    db.session.commit()
    flash("已取消追加应收申请", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))

