"""transactions.py：路由实现（原 routes.py 拆分而来，URL/行为不变）。"""
from ._common import *  # noqa: F401,F403
from decimal import Decimal, ROUND_HALF_UP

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
    if tx.type != TransactionType.EXPENSE.value:
        tx.is_vat_payment = False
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


def _parse_transaction_invoice_form(
    *,
    project: Project,
    tx_type: str,
    tx_amount_cents: int,
    counterparty: str | None,
) -> tuple[dict | None, str | None, str | None]:
    """解析随收入/支出一起提交的发票信息。返回（数据、流水状态、错误）。"""
    raw_status = (request.form.get("invoice_status") or "none").strip()
    if raw_status not in ("none", "pending", "done"):
        return None, "none", "发票状态无效"
    if tx_type == TransactionType.INCOME.value:
        pending_status = "pending_output"
        direction = "output"
    else:
        pending_status = "pending_input"
        direction = "input"
    if raw_status == "none":
        return None, "none", None
    if raw_status == "pending":
        return None, pending_status, None

    invoice_number = (request.form.get("invoice_number") or "").strip()
    if not invoice_number:
        return None, "none", "选择已开票/已收票时，必须填写发票号码"
    invoice_type = (request.form.get("invoice_type") or "other").strip()
    if invoice_type not in INVOICE_TYPES:
        return None, "none", "发票类型无效"
    invoice_code = (request.form.get("invoice_code") or "").strip() or None
    company_id = int(project.company_id) if project.company_id else active_company_id()
    if company_id:
        duplicate = find_duplicate_invoice(
            company_id, direction, invoice_code, invoice_number
        )
        if duplicate is not None:
            return (
                None,
                "none",
                f"重复发票：当前公司已经登记过发票号码 {invoice_number}",
            )
    try:
        invoice_date = (
            date.fromisoformat((request.form.get("invoice_date") or "").strip())
            if (request.form.get("invoice_date") or "").strip()
            else date.today()
        )
    except ValueError:
        return None, "none", "开票日期格式不正确"
    tax_rate = normalize_tax_rate(request.form.get("invoice_tax_rate") or 0)
    price_tax_mode = normalize_price_tax_mode(
        request.form.get("invoice_price_tax_mode") or "inclusive"
    )
    raw_amount = (request.form.get("invoice_amount_yuan") or "").strip()
    try:
        if raw_amount:
            entered_cents = yuan_to_cents(raw_amount)
        elif price_tax_mode == "exclusive":
            # 留空表示发票完整匹配本笔流水；按价税合计反算不含税开票金额。
            entered_cents = int(
                (
                    Decimal(int(tx_amount_cents))
                    / (Decimal("1") + tax_rate)
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
        else:
            entered_cents = int(tx_amount_cents)
    except Exception:
        return None, "none", "发票金额格式不正确"
    if entered_cents <= 0:
        return None, "none", "发票金额必须大于 0"
    net_cents, tax_cents, total_cents = split_tax_amount(
        entered_cents, tax_rate, price_tax_mode
    )
    if price_tax_mode == "inclusive" and total_cents > int(tx_amount_cents):
        return (
            None,
            "none",
            "本笔流水登记的发票金额不能大于流水金额；如一张发票对应多笔流水，请在发票台账登记后分别归集",
        )
    if price_tax_mode == "exclusive" and net_cents > int(tx_amount_cents):
        return (
            None,
            "none",
            "本笔流水登记的不含税开票金额不能大于流水金额；如一张发票对应多笔流水，请在发票台账登记后分别归集",
        )
    company = db.session.get(Company, company_id) if company_id else None
    if direction == "output":
        seller_name = company.name if company else None
        seller_tax_no = company.tax_no if company else None
        buyer_name = counterparty or "客户"
        buyer_tax_no = None
        deductible = False
    else:
        seller_name = counterparty or "供应商"
        seller_tax_no = None
        buyer_name = company.name if company else None
        buyer_tax_no = company.tax_no if company else None
        deductible = bool(request.form.get("invoice_deductible"))
    return (
        {
            "company_id": company_id,
            "direction": direction,
            "invoice_type": invoice_type,
            "invoice_code": invoice_code,
            "invoice_number": invoice_number,
            "issue_date": invoice_date,
            "seller_name": seller_name,
            "seller_tax_no": seller_tax_no,
            "buyer_name": buyer_name,
            "buyer_tax_no": buyer_tax_no,
            "description": (counterparty or "")[:512] or None,
            "price_tax_mode": price_tax_mode,
            "amount_excl_tax_cents": net_cents,
            "tax_rate": tax_rate,
            "tax_amount_cents": tax_cents,
            "total_cents": total_cents,
            "is_deductible": deductible,
        },
        "done",
        None,
    )


def _create_invoice_for_transaction(
    *,
    tx: Transaction,
    project: Project,
    data: dict,
    outsourcing_item: ProjectOutsourcingItem | None,
) -> tuple[Invoice, int]:
    invoice = Invoice(
        company_id=int(
            data["company_id"]
            or tx.company_id
            or project.company_id
            or active_company_id()
        ),
        project_id=int(project.id),
        outsourcing_item_id=(
            int(outsourcing_item.id)
            if outsourcing_item is not None and data["direction"] == "input"
            else None
        ),
        direction=data["direction"],
        invoice_type=data["invoice_type"],
        invoice_code=data["invoice_code"],
        invoice_number=data["invoice_number"],
        issue_date=data["issue_date"],
        seller_name=data["seller_name"],
        seller_tax_no=data["seller_tax_no"],
        buyer_name=data["buyer_name"],
        buyer_tax_no=data["buyer_tax_no"],
        description=data["description"],
        price_tax_mode=normalize_price_tax_mode(
            data.get("price_tax_mode")
        ),
        amount_excl_tax_cents=int(data["amount_excl_tax_cents"]),
        tax_rate=data["tax_rate"],
        tax_amount_cents=int(data["tax_amount_cents"]),
        total_cents=int(data["total_cents"]),
        is_deductible=bool(data["is_deductible"]),
        status="pending",
        is_red=False,
        created_by_user_id=int(current_user.id),
    )
    db.session.add(invoice)
    db.session.flush()
    attached = save_invoice_attachments(invoice, field_name="invoice_files")
    create_invoice_allocation(
        invoice,
        total_cents=int(data["total_cents"]),
        transaction=tx,
        project_id=int(project.id),
        outsourcing_item_id=(
            int(outsourcing_item.id)
            if outsourcing_item is not None and data["direction"] == "input"
            else None
        ),
        note="随收入/支出登记发票",
        created_by_user_id=int(current_user.id),
    )
    return invoice, attached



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
        company_id = active_company_id()
        profile = (
            tax_profile_for_company(int(company_id))
            if company_id
            else None
        )
        tax_rate_choices = list(INVOICE_TAX_RATE_CHOICES)
        default_tax_rate = "0"
        if profile is not None:
            default_rate = normalize_tax_rate(
                profile.default_vat_rate
            )
            default_tax_rate = str(default_rate.normalize())
            if default_tax_rate not in {str(v) for v, _ in tax_rate_choices}:
                tax_rate_choices.append(
                    (default_tax_rate, f"{default_rate * 100:.2f}%")
                )
        allowed_vat_project_ids = [
            int(p.id)
            for p in projects
            if can_pay_for_project(int(p.id))
        ]
        selected_project_id = int(form.project_id.data or 0)
        return render_template(
            "transaction_form.html",
            form=form,
            is_admin=is_admin(),
            outsourcing_item=outsourcing_item,
            outsourcing_summary=outsourcing_summary,
            outsourcing_counterparty=CP_EXPENSE_OUTSOURCING,
            invoice_tax_rates=tax_rate_choices,
            invoice_default_tax_rate=default_tax_rate,
            invoice_price_tax_modes=INVOICE_PRICE_TAX_MODE_CHOICES,
            invoice_default_price_tax_mode=normalize_price_tax_mode(
                profile.default_price_tax_mode if profile else "inclusive"
            ),
            vat_payment_allowed_project_ids=allowed_vat_project_ids,
            can_mark_vat_payment=(
                selected_project_id in allowed_vat_project_ids
            ),
            invoice_types=[
                (key, label) for key, label in INVOICE_TYPES.items()
            ],
            today=date.today(),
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
        tx_amount_cents = yuan_to_cents(form.amount_yuan.data)
        invoice_counterparty = (
            outsourcing_item.vendor_name
            if outsourcing_item is not None
            else (counterparty or "")
        )
        invoice_data, tx_invoice_status, invoice_error = (
            _parse_transaction_invoice_form(
                project=p,
                tx_type=tx_type,
                tx_amount_cents=int(tx_amount_cents),
                counterparty=invoice_counterparty,
            )
        )
        if invoice_error:
            flash(invoice_error, "danger")
            return _render_form()
        if is_workflow_expense:
            tx_settled = False
            payment_status = PAYMENT_PENDING
        else:
            tx_settled = bool(form.settled.data)
            payment_status = None
        is_vat_payment = (
            bool(form.is_vat_payment.data)
            and tx_type == TransactionType.EXPENSE.value
        )
        if is_vat_payment and not can_pay_for_project(int(p.id)):
            flash(
                "只有项目负责人、公司财务或管理员可以将支出标记为增值税缴纳",
                "danger",
            )
            return _render_form()
        recipient_uid = int(form.recipient_user_id.data or 0)
        note_value = (form.note.data or "").strip()
        if outsourcing_item is not None and not note_value:
            note_value = (
                f"外包转款：{outsourcing_item.title}"
                f"（{outsourcing_item.vendor_name}）"
            )
        tx = Transaction(
            project_id=pid,
            company_id=(
                int(p.company_id)
                if p.company_id
                else active_company_id()
            ),
            status=tx_status, type=tx_type,
            amount_cents=int(tx_amount_cents),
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
            invoice_status=tx_invoice_status or "none",
            is_vat_payment=is_vat_payment,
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
                    company_id=int(tx.company_id or 0) or None,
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
            + ("（增值税缴纳，付款并补齐凭证后自动冲减税费预留）" if is_vat_payment else "")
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
        if invoice_data is not None:
            created_invoice, invoice_attached = _create_invoice_for_transaction(
                tx=tx,
                project=p,
                data=invoice_data,
                outsourcing_item=outsourcing_item,
            )
            _log_project_activity(
                pid,
                "invoice.create",
                f"随流水登记发票 {created_invoice.invoice_number}："
                f"{INVOICE_DIRECTIONS.get(created_invoice.direction)} "
                f"¥{format_cents(int(created_invoice.total_cents))}",
                detail=f"invoice_id={created_invoice.id};transaction_id={tx.id}",
            )
        else:
            created_invoice = None
            invoice_attached = 0
        db.session.commit()
        if outsourcing_item is not None:
            flash(
                "已提交外包转款申请；审批通过并完成财务打款后，才计入外包已转出。"
                + (
                    f" 已登记发票 {created_invoice.invoice_number}。"
                    if created_invoice is not None
                    else ""
                ),
                "success",
            )
        else:
            flash(
                "已提交付款申请，待项目成员全部普通同意或负责人/管理员审核通过后，"
                "进入财务打款。"
                if is_workflow_expense
                else "已提交新增流水申请，待项目成员全部普通同意或负责人/管理员审核通过后生效。"
                + (
                    f" 已登记发票 {created_invoice.invoice_number}。"
                    if created_invoice is not None
                    else ""
                ),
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

