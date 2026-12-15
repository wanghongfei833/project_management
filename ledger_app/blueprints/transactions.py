"""transactions.py：路由实现（原 routes.py 拆分而来，URL/行为不变）。"""
from ._common import *  # noqa: F401,F403

from ..services.payments import (
    PAYMENT_APPROVED,
    PAYMENT_PENDING,
    can_pay_for_project,
)


def _sync_paid_amount_after_edit(tx: Transaction) -> None:
    """已付款支出修改金额后同步实付金额，避免利润和账户余额口径分叉。"""
    if (
        tx.type == TransactionType.EXPENSE.value
        and tx.settled
        and tx.payment_status in ("paid", "closed")
        and tx.paid_amount_cents is not None
    ):
        tx.paid_amount_cents = int(tx.amount_cents)


def _execute_transaction_create_request(
    tx: Transaction, req: TransactionCreateRequest, actor_id: int
) -> None:
    tx.status = "active"
    if (
        tx.type == TransactionType.EXPENSE.value
        and tx.payment_status == PAYMENT_PENDING
    ):
        tx.payment_status = PAYMENT_APPROVED
    req.status = "executed"
    req.executed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.executed_by_user_id = int(actor_id)
    _log_project_activity(
        int(tx.project_id),
        "transaction.create_execute",
        f"新增流水 #{tx.id} 审批通过并生效",
        detail=f"request_id={req.id}",
    )


def _execute_transaction_edit_request(
    tx: Transaction, req: TransactionEditRequest, actor_id: int
) -> None:
    tx.type = req.new_type
    tx.amount_cents = int(req.new_amount_cents)
    tx.occur_date = req.new_occur_date
    tx.settled = bool(req.new_settled)
    tx.fund_account = req.new_fund_account
    tx.counterparty = req.new_counterparty
    tx.recipient_user_id = req.new_recipient_user_id
    tx.note = req.new_note
    _sync_paid_amount_after_edit(tx)
    req.status = "executed"
    req.executed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.executed_by_user_id = int(actor_id)
    ntyp = "收入" if req.new_type == TransactionType.INCOME.value else "支出"
    _log_project_activity(
        int(tx.project_id),
        "transaction.edit_execute",
        f"流水 #{tx.id} 修改审批通过：{ntyp} "
        f"¥{format_cents(int(req.new_amount_cents))}，{req.new_occur_date}",
        detail=f"request_id={req.id}",
    )


def _execute_transaction_delete_request(
    tx: Transaction, req: TransactionDeleteRequest, actor_id: int
) -> None:
    tx.is_void = True
    req.status = "executed"
    req.executed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    req.executed_by_user_id = int(actor_id)
    _log_project_activity(
        int(tx.project_id),
        "transaction.delete_execute",
        f"流水 #{tx.id} 删除审批通过并作废",
        detail=f"request_id={req.id}",
    )



@bp.get("/transactions")
@login_required
def transactions_list():
    q = Transaction.query.filter(
        Transaction.is_void.is_(False),
        Transaction.status == "active",
        Transaction.project_id.isnot(None),
    )
    q = _apply_transaction_project_access_filter(q)
    project_id = request.args.get("project_id", type=int)
    if project_id:
        if not is_admin() and not _is_project_member(project_id, current_user.id):
            flash("你不是该项目成员，无权按该项目筛选。", "danger")
            return redirect(url_for("main.transactions_list"))
        q = q.filter(Transaction.project_id == project_id)
    page = request.args.get("page", 1, type=int) or 1
    page = max(page, 1)
    pagination = (
        q.options(joinedload(Transaction.project), joinedload(Transaction.attachments))
        .order_by(Transaction.occur_date.desc(), Transaction.id.desc())
        .paginate(page=page, per_page=25, error_out=False)
    )
    txs = pagination.items
    projects = _accessible_projects_query().order_by(Project.name.asc()).all()

    edit_req_by_tx = {}
    edit_ready_by_tx = {}
    edit_view_by_tx = {}
    member_count_by_project = {}
    if txs:
        ids = [t.id for t in txs]
        reqs = TransactionEditRequest.query.filter(
            TransactionEditRequest.status == "open",
            TransactionEditRequest.transaction_id.in_(ids),
        ).all()
        edit_req_by_tx = {r.transaction_id: r for r in reqs}

        pids = sorted({int(t.project_id) for t in txs if t.project_id})
        if pids:
            rows = (
                db.session.query(Project.id, Project.leader_user_id)
                .filter(Project.id.in_(pids))
                .all()
            )
            leader_by_project = {
                int(pid): (int(leader_id) if leader_id else None)
                for pid, leader_id in rows
            }
            member_count_by_project = {
                int(pid): len(_approval_required_user_ids(int(pid)))
                for pid in pids
            }
            if reqs:
                approval_user_names = {
                    int(user_id): username
                    for user_id, username in db.session.query(
                        User.id, User.username
                    ).all()
                }
                states = build_approval_states(APPROVAL_TX_EDIT, reqs)
                for req in reqs:
                    view = approval_view(
                        states[int(req.id)],
                        viewer_id=int(current_user.id),
                        viewer_is_admin=is_admin(),
                        leader_user_id=leader_by_project.get(
                            int(req.project_id)
                        ),
                        usernames=approval_user_names,
                    )
                    edit_view_by_tx[int(req.transaction_id)] = view
                edit_ready_by_tx = {
                    tid: view.is_approved
                    for tid, view in edit_view_by_tx.items()
                }

    return render_template(
        "transactions_list.html",
        transactions=txs,
        pagination=pagination,
        edit_req_by_tx=edit_req_by_tx,
        edit_ready_by_tx=edit_ready_by_tx,
        edit_view_by_tx=edit_view_by_tx,
        member_count_by_project=member_count_by_project,
        projects=projects,
        current_project_id=project_id,
        fund_account_label=fund_account_label,
        is_admin=is_admin(),
    )


@bp.route("/transactions/new", methods=["GET", "POST"])
@login_required
def transactions_new():
    form = TransactionForm()
    outsourcing_id = request.values.get("outsourcing_id", type=int)
    outsourcing_item = (
        db.session.get(ProjectOutsourcingItem, int(outsourcing_id))
        if outsourcing_id
        else None
    )
    if outsourcing_id and outsourcing_item is None:
        flash("外包项不存在", "warning")
        return redirect(url_for("main.projects_list"))

    projects = _accessible_projects_query().filter(Project.status != "closed").order_by(Project.name.asc()).all()
    allowed_ids = {int(p.id) for p in projects}
    if outsourcing_item is not None:
        outsourcing_project = db.session.get(
            Project, int(outsourcing_item.project_id)
        )
        if not can_pay_for_project(int(outsourcing_item.project_id)):
            flash("只有项目负责人、管理员或财务可以发起外包转款", "danger")
            return redirect(url_for("main.projects_list"))
        if (
            outsourcing_project is None
            or outsourcing_project.status == "closed"
            or outsourcing_item.status != "active"
        ):
            flash(
                "该外包项当前不可发起转款：需要项目未关闭且外包项处于进行中",
                "warning",
            )
            return redirect(
                url_for(
                    "main.project_outsourcing_page",
                    project_id=int(outsourcing_item.project_id),
                    _anchor=f"outsourcing-{outsourcing_item.id}",
                )
            )
        if int(outsourcing_project.id) not in allowed_ids:
            projects.append(outsourcing_project)
            allowed_ids.add(int(outsourcing_project.id))

    if not projects:
        flash("暂无可登记流水的项目：请先加入某项目或由管理员创建项目。", "warning")
        return redirect(url_for("main.projects_list"))
    form.project_id.choices = [(p.id, p.name) for p in projects]
    default_pid = request.args.get("project_id", type=int)
    if outsourcing_item is not None:
        default_pid = int(outsourcing_item.project_id)
    if request.method == "GET":
        if outsourcing_item is not None:
            form.project_id.data = int(outsourcing_item.project_id)
        elif default_pid and default_pid in allowed_ids:
            form.project_id.data = int(default_pid)
        else:
            form.project_id.data = int(projects[0].id)
    sel_pid = form.project_id.data or default_pid or (projects[0].id if projects else None)
    _set_counterparty_choices(form, sel_pid)
    if request.method == "GET" and outsourcing_item is not None:
        form.type.data = TransactionType.EXPENSE.value
        form.fund_account.data = FundAccount.PUBLIC.value
        form.counterparty.data = CP_EXPENSE_OUTSOURCING
        form.settled.data = False
        form.note.data = (
            f"外包转款：{outsourcing_item.title}"
            f"（{outsourcing_item.vendor_name}）"
        )

    outsourcing_summary = (
        summarize_outsourcing_item(outsourcing_item)
        if outsourcing_item is not None
        else None
    )
    return_url = (
        url_for(
            "main.project_outsourcing_page",
            project_id=int(outsourcing_item.project_id),
            _anchor=f"outsourcing-{outsourcing_item.id}",
        )
        if outsourcing_item is not None
        else url_for("main.dashboard")
    )

    def _render_form():
        return render_template(
            "transaction_form.html",
            form=form,
            is_admin=is_admin(),
            outsourcing_item=outsourcing_item,
            outsourcing_summary=outsourcing_summary,
            outsourcing_counterparty=CP_EXPENSE_OUTSOURCING,
            return_url=return_url,
        )

    if form.validate_on_submit():
        if outsourcing_item is not None:
            if (
                form.type.data != TransactionType.EXPENSE.value
                or int(form.project_id.data or 0)
                != int(outsourcing_item.project_id)
            ):
                flash("外包转款必须是当前项目的支出流水", "danger")
                return _render_form()
            pid = int(outsourcing_item.project_id)
            tx_type = TransactionType.EXPENSE.value
            counterparty = CP_EXPENSE_OUTSOURCING
        else:
            pid = int(form.project_id.data)
            if pid not in allowed_ids:
                flash("所选项目不在你的可访问范围内。", "danger")
                return _render_form()
            if not is_admin() and not _is_project_member(pid, current_user.id):
                flash("你不是该项目成员，不能在该项目下登记流水。", "danger")
                return _render_form()
            tx_type = form.type.data
            counterparty = form.counterparty.data or None

        p = db.session.get(Project, pid)
        if not p:
            flash("所选项目不存在", "warning")
            return _render_form()
        if not _check_project_not_ended(p):
            return _render_form()

        # 所有支出都必须经过：项目审批 → 财务打款 → 上传回单闭环。
        is_workflow_expense = tx_type == TransactionType.EXPENSE.value
        # 任何账号发起的事项都先进入待审批，不自动记发起人同意。
        tx_status = "pending"
        if is_workflow_expense:
            tx_settled = False
            payment_status = PAYMENT_PENDING
        else:
            tx_settled = bool(form.settled.data)
            payment_status = None
        recipient_uid = int(form.recipient_user_id.data or 0)
        note_value = (form.note.data or "").strip()
        if outsourcing_item is not None and not note_value:
            note_value = (
                f"外包转款：{outsourcing_item.title}"
                f"（{outsourcing_item.vendor_name}）"
            )
        tx = Transaction(
            project_id=pid, status=tx_status, type=tx_type,
            amount_cents=yuan_to_cents(form.amount_yuan.data),
            occur_date=form.occur_date.data, settled=tx_settled,
            fund_account=form.fund_account.data,
            payment_status=payment_status,
            counterparty=counterparty,
            recipient_user_id=(
                recipient_uid
                if counterparty == CP_EXPENSE_MEMBER and recipient_uid > 0
                else None
            ),
            note=note_value or None, created_by_user_id=current_user.id,
        )
        db.session.add(tx)
        db.session.flush()
        added = _save_transaction_attachments(tx)
        typ = "收入" if tx.type == TransactionType.INCOME.value else "支出"
        creq = TransactionCreateRequest(
            transaction_id=tx.id,
            project_id=pid,
            status="open",
            created_by_user_id=current_user.id,
        )
        db.session.add(creq)
        db.session.flush()
        ensure_request_voters(APPROVAL_TX_CREATE, creq)
        if outsourcing_item is not None:
            db.session.add(
                ProjectOutsourcingPayment(
                    outsourcing_id=int(outsourcing_item.id),
                    project_id=pid,
                    transaction_id=int(tx.id),
                    linked_by_user_id=int(current_user.id),
                )
            )
        _log_project_activity(
            pid,
            "transaction.create_request",
            f"发起新增流水 #{tx.id} 审批：{typ} ¥{format_cents(int(tx.amount_cents))}，"
            f"日期 {tx.occur_date}，{fund_account_label(tx.fund_account)}"
            + ("（付款申请：审批通过后待财务打款）" if is_workflow_expense else "")
            + (f"，附件 {added} 个" if added else ""),
            detail=f"request_id={creq.id}",
        )
        if outsourcing_item is not None:
            _log_project_activity(
                pid,
                "outsourcing.payment_request",
                f"为外包项「{outsourcing_item.title}」发起转款申请 ¥{format_cents(int(tx.amount_cents))}",
                detail=(
                    f"outsourcing_id={outsourcing_item.id};"
                    f"transaction_id={tx.id};request_id={creq.id}"
                ),
            )
        db.session.commit()
        if outsourcing_item is not None:
            flash(
                "已提交外包转款申请；审批通过并完成财务打款后，才计入外包已转出。",
                "success",
            )
        else:
            flash(
                "已提交付款申请，待项目成员全部普通同意或负责人/管理员审核通过后，"
                "进入财务打款。"
                if is_workflow_expense
                else "已提交新增流水申请，待项目成员全部普通同意或负责人/管理员审核通过后生效。",
                "success",
            )
        if outsourcing_item is not None:
            return redirect(
                url_for(
                    "main.project_outsourcing_page",
                    project_id=pid,
                    _anchor=f"outsourcing-{outsourcing_item.id}",
                )
            )
        return redirect(url_for("main.project_detail", project_id=pid))
    return _render_form()


@bp.route("/transactions/<int:transaction_id>/edit", methods=["GET", "POST"])
@login_required
def transactions_edit(transaction_id: int):
    tx = (
        db.session.query(Transaction)
        .options(joinedload(Transaction.attachments))
        .filter_by(id=transaction_id)
        .first()
    )
    if not tx or tx.is_void:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    p = db.session.get(Project, int(tx.project_id))
    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=int(tx.project_id)))

    if not _is_project_member(int(tx.project_id), current_user.id):
        flash("你不是该项目成员：请先在项目成员里添加你的账号，再发起修改申请", "warning")
        return redirect(url_for("main.project_detail", project_id=int(tx.project_id)))

    if _open_transaction_edit_request(tx.id):
        flash("该流水已有待审批的修改申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    form = TransactionEditForm()
    outsourcing_link = ProjectOutsourcingPayment.query.filter_by(
        transaction_id=int(tx.id)
    ).first()
    # 设置对方选项（含当前值，保证旧数据可编辑）
    _set_counterparty_choices(form, int(tx.project_id))
    old_cp = tx.counterparty or ""
    if old_cp and old_cp not in [c[0] for c in form.counterparty.choices]:
        form.counterparty.choices = [(old_cp, f"{old_cp}（原值）")] + form.counterparty.choices
    form.recipient_user_id.choices = [(0, "（不指定）")] + [
        (u.id, u.username) for u in
        db.session.query(User).join(ProjectMember, ProjectMember.user_id == User.id)
        .filter(ProjectMember.project_id == int(tx.project_id))
        .order_by(User.username.asc()).all()
    ]
    if request.method == "GET":
        form.type.data = tx.type
        form.amount_yuan.data = cents_to_yuan(int(tx.amount_cents))
        form.occur_date.data = tx.occur_date
        form.settled.data = bool(tx.settled)
        form.fund_account.data = tx.fund_account or FundAccount.PUBLIC.value
        form.counterparty.data = old_cp
        form.recipient_user_id.data = tx.recipient_user_id or 0
        form.note.data = tx.note or ""

    if form.validate_on_submit():
        if (
            outsourcing_link is not None
            and form.type.data != TransactionType.EXPENSE.value
        ):
            flash(
                "该流水已归集到外包项，不能修改为收入；如不再属于外包款，请先到外包账务中解除关联",
                "danger",
            )
            return render_template(
                "transaction_edit.html",
                form=form,
                transaction=tx,
                project=p,
                is_admin=is_admin(),
                outsourcing_link=outsourcing_link,
            )
        # 保护分红流水标记：编辑时自动保留 [DIVIDEND] 前缀
        raw_note = form.note.data or None
        if raw_note and (tx.note or "").startswith("[DIVIDEND]") and not raw_note.startswith("[DIVIDEND]"):
            raw_note = f"[DIVIDEND] {raw_note}"
        recipient_uid = int(form.recipient_user_id.data or 0)
        req = TransactionEditRequest(
            transaction_id=tx.id,
            project_id=int(tx.project_id),
            status="open",
            new_type=form.type.data,
            new_amount_cents=yuan_to_cents(form.amount_yuan.data),
            new_occur_date=form.occur_date.data,
            new_settled=bool(form.settled.data),
            new_fund_account=form.fund_account.data,
            new_counterparty=form.counterparty.data or None,
            new_recipient_user_id=(
                recipient_uid
                if form.counterparty.data == CP_EXPENSE_MEMBER and recipient_uid > 0
                else None
            ),
            new_note=raw_note,
            created_by_user_id=current_user.id,
        )
        db.session.add(req)
        db.session.flush()
        ensure_request_voters(APPROVAL_TX_EDIT, req)
        removed = _apply_transaction_attachment_deletes(
            tx, request.form.getlist("delete_attachment_ids")
        )
        added = _save_transaction_attachments(tx)
        ntyp = "收入" if req.new_type == TransactionType.INCOME.value else "支出"
        _log_project_activity(
            int(tx.project_id),
            "transaction.edit_request",
            f"发起流水 #{tx.id} 修改申请 → {ntyp} ¥{format_cents(int(req.new_amount_cents))}，{req.new_occur_date}"
            + (f"；追加凭证 {added} 个" if added else "")
            + (f"；移除凭证 {removed} 个" if removed else ""),
            detail=f"request_id={req.id}",
        )
        db.session.flush()
        msg = "已提交流水修改申请，待项目成员全部普通同意或负责人/管理员审核通过后生效。"
        if added:
            msg += f" 已追加 {added} 个凭证。"
        if removed:
            msg += f" 已移除 {removed} 个凭证。"
        db.session.commit()
        flash(msg, "success")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    p = db.session.get(Project, int(tx.project_id))
    return render_template(
        "transaction_edit.html",
        form=form,
        transaction=tx,
        project=p,
        is_admin=is_admin(),
        outsourcing_link=outsourcing_link,
    )


@bp.post("/transactions/<int:transaction_id>/edit-approve")
@login_required
def transactions_edit_approve(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    req = _open_transaction_edit_request(tx.id)
    if not req:
        flash("没有待审批的修改申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    leader_id = _project_leader_user_id(int(tx.project_id))
    result = record_approval_vote(
        APPROVAL_TX_EDIT,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(tx.project_id),
        (
            "transaction.edit_override"
            if result.mode == "override"
            else "transaction.edit_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过流水 #{tx.id} 的修改申请"
            if result.mode == "override"
            else f"{current_user.username} 普通同意流水 #{tx.id} 的修改申请"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
        detail=f"request_id={req.id}",
    )
    if result.state.is_approved:
        _execute_transaction_edit_request(tx, req, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/edit-execute")
@login_required
def transactions_edit_execute(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    if not (is_admin() or _is_project_leader(current_user.id, int(tx.project_id))):
        flash("只有项目负责人或管理员可以执行修改", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req = _open_transaction_edit_request(tx.id)
    if not req:
        flash("没有待审批的修改申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not _transaction_edit_can_execute(req):
        flash(
            "修改申请尚未通过：需全部普通成员同意，或由负责人/管理员完成管理审核。",
            "warning",
        )
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    _execute_transaction_edit_request(tx, req, current_user.id)
    db.session.commit()
    flash("流水修改已生效", "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/edit-cancel")
@login_required
def transactions_edit_cancel(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    req = _open_transaction_edit_request(tx.id)
    if not req:
        flash("没有待审批的修改申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该申请", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req.status = "cancelled"
    _log_project_activity(
        int(tx.project_id),
        "transaction.edit_cancel",
        f"取消流水 #{tx.id} 的修改申请",
        detail=f"request_id={req.id}",
    )
    db.session.commit()
    flash("已取消流水修改申请", "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/delete-request")
@login_required
def transactions_delete_request(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))
    if getattr(tx, "status", "active") != "active":
        flash("该流水尚未审核生效，无法删除。", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not (is_admin() or _is_project_member(int(tx.project_id), current_user.id)):
        flash("你不是该项目成员，无法发起删除申请", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    p = db.session.get(Project, int(tx.project_id))
    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=int(tx.project_id)))

    if _open_transaction_delete_request(tx.id):
        flash("该流水已有待审批的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req = TransactionDeleteRequest(
        transaction_id=tx.id,
        project_id=int(tx.project_id),
        status="open",
        created_by_user_id=current_user.id,
    )
    db.session.add(req)
    db.session.flush()
    ensure_request_voters(APPROVAL_TX_DELETE, req)
    _log_project_activity(
        int(tx.project_id),
        "transaction.delete_request",
        f"发起流水 #{tx.id} 删除申请",
        detail=f"request_id={req.id}",
    )
    db.session.commit()
    flash(
        "已提交删除申请，待项目成员全部普通同意或负责人/管理员审核通过后删除。",
        "success",
    )
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/delete-approve")
@login_required
def transactions_delete_approve(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    req = _open_transaction_delete_request(tx.id)
    if not req:
        flash("没有待审批的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    leader_id = _project_leader_user_id(int(tx.project_id))
    result = record_approval_vote(
        APPROVAL_TX_DELETE,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(tx.project_id),
        (
            "transaction.delete_override"
            if result.mode == "override"
            else "transaction.delete_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过删除流水 #{tx.id}"
            if result.mode == "override"
            else f"{current_user.username} 普通同意删除流水 #{tx.id}"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
        detail=f"request_id={req.id}",
    )
    if result.state.is_approved:
        _execute_transaction_delete_request(tx, req, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/delete-execute")
@login_required
def transactions_delete_execute(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    if not (is_admin() or _is_project_leader(current_user.id, int(tx.project_id))):
        flash("只有项目负责人或管理员可以执行删除", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req = _open_transaction_delete_request(tx.id)
    if not req:
        flash("没有待审批的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not _transaction_delete_can_execute(req):
        flash(
            "删除申请尚未通过：需全部普通成员同意，或由负责人/管理员完成管理审核。",
            "warning",
        )
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    _execute_transaction_delete_request(tx, req, current_user.id)
    db.session.commit()
    flash("流水已删除（已作废）", "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/delete-cancel")
@login_required
def transactions_delete_cancel(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))

    req = _open_transaction_delete_request(tx.id)
    if not req:
        flash("没有待审批的删除申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该删除申请", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req.status = "cancelled"
    _log_project_activity(
        int(tx.project_id),
        "transaction.delete_cancel",
        f"取消流水 #{tx.id} 的删除申请",
        detail=f"request_id={req.id}",
    )
    db.session.commit()
    flash("已取消删除申请", "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/create-approve")
@login_required
def transactions_create_approve(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))
    if getattr(tx, "status", "active") != "pending":
        flash("该流水不处于待审核状态", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req = _open_transaction_create_request(tx.id)
    if not req:
        flash("没有待审批的新增申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    leader_id = _project_leader_user_id(int(tx.project_id))
    result = record_approval_vote(
        APPROVAL_TX_CREATE,
        req,
        user=current_user,
        requested_mode=request.form.get("approval_mode"),
        leader_user_id=leader_id,
    )
    if _flash_approval_vote_blocked(result):
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    role_label = _approval_actor_role(
        is_admin(), leader_id is not None and int(leader_id) == int(current_user.id)
    )
    _log_project_activity(
        int(tx.project_id),
        (
            "transaction.create_override"
            if result.mode == "override"
            else "transaction.create_approve"
        ),
        (
            f"{current_user.username} 以{role_label}身份审核通过新增流水 #{tx.id}"
            if result.mode == "override"
            else f"{current_user.username} 普通同意新增流水 #{tx.id}"
            f"（{result.state.approved_count}/{result.state.total_count}）"
        ),
        detail=f"request_id={req.id}",
    )
    if result.state.is_approved:
        _execute_transaction_create_request(tx, req, current_user.id)
    db.session.commit()
    flash(_approval_success_message(result), "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/create-execute")
@login_required
def transactions_create_execute(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))
    if getattr(tx, "status", "active") != "pending":
        flash("该流水不处于待审核状态", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not (is_admin() or _is_project_leader(current_user.id, int(tx.project_id))):
        flash("只有项目负责人或管理员可以执行", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req = _open_transaction_create_request(tx.id)
    if not req:
        flash("没有待审批的新增申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not _transaction_create_can_execute(req):
        flash(
            "新增申请尚未通过：需全部普通成员同意，或由负责人/管理员完成管理审核。",
            "warning",
        )
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    _execute_transaction_create_request(tx, req, current_user.id)
    db.session.commit()
    flash("新增流水已生效", "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))


@bp.post("/transactions/<int:transaction_id>/create-cancel")
@login_required
def transactions_create_cancel(transaction_id: int):
    tx = db.session.get(Transaction, transaction_id)
    if not tx or tx.is_void or not tx.project_id:
        flash("流水不存在", "warning")
        return redirect(url_for("main.transactions_list"))
    if getattr(tx, "status", "active") != "pending":
        flash("该流水不处于待审核状态", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req = _open_transaction_create_request(tx.id)
    if not req:
        flash("没有待审批的新增申请", "warning")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    if not (is_admin() or req.created_by_user_id == current_user.id):
        flash("无权限取消该新增申请", "danger")
        return redirect(url_for("main.project_detail", project_id=tx.project_id))

    req.status = "cancelled"
    # 取消新增：将该待审核流水作废，避免进入统计/列表
    tx.is_void = True
    _log_project_activity(
        int(tx.project_id),
        "transaction.create_cancel",
        f"取消新增流水 #{tx.id} 申请",
        detail=f"request_id={req.id}",
    )
    db.session.commit()
    flash("已取消新增申请", "success")
    return redirect(url_for("main.project_detail", project_id=tx.project_id))

