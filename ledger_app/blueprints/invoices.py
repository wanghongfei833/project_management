"""当前公司的进项/销项发票台账。"""
from __future__ import annotations

from ._common import *  # noqa: F401,F403


def _current_company_or_redirect():
    company = get_active_company()
    if company is None:
        flash("当前账号没有可访问的公司", "danger")
        return None
    if not can_access_company_finance(current_user, int(company.id)):
        flash("只有公司管理员、公司财务或平台管理员可以使用发票台账", "danger")
        return None
    return company


def _invoice_in_company(invoice_id: int, company: Company) -> Invoice | None:
    invoice = db.session.get(Invoice, int(invoice_id))
    if invoice is None or int(invoice.company_id) != int(company.id):
        return None
    return invoice


def _company_projects(company: Company) -> list[Project]:
    query = Project.query
    if company.is_default:
        query = query.filter(
            db.or_(
                Project.company_id == int(company.id),
                Project.company_id.is_(None),
            )
        )
    else:
        query = query.filter(Project.company_id == int(company.id))
    return query.order_by(Project.name.asc()).all()


def _populate_invoice_form(
    form: InvoiceForm, company: Company, projects: list[Project]
) -> None:
    form.project_id.choices = [(0, "不关联具体项目")] + [
        (int(p.id), p.name) for p in projects
    ]


def _ensure_tax_rate_choice(form: InvoiceForm, value) -> str:
    rate = normalize_tax_rate(value)
    rate_text = str(rate.normalize())
    existing = {str(choice) for choice, _ in form.tax_rate.choices}
    if rate_text not in existing:
        form.tax_rate.choices = list(form.tax_rate.choices) + [
            (rate_text, f"{rate * 100:.2f}%")
        ]
    return rate_text


def _invoice_to_form(invoice: Invoice, form: InvoiceForm) -> None:
    form.direction.data = invoice.direction
    form.project_id.data = int(invoice.project_id or 0)
    form.invoice_type.data = invoice.invoice_type
    form.invoice_code.data = invoice.invoice_code or ""
    form.invoice_number.data = invoice.invoice_number
    form.issue_date.data = invoice.issue_date
    form.seller_name.data = invoice.seller_name or ""
    form.seller_tax_no.data = invoice.seller_tax_no or ""
    form.buyer_name.data = invoice.buyer_name or ""
    form.buyer_tax_no.data = invoice.buyer_tax_no or ""
    form.description.data = invoice.description or ""
    price_tax_mode = normalize_price_tax_mode(invoice.price_tax_mode)
    entered_cents = (
        invoice.amount_excl_tax_cents
        if price_tax_mode == "exclusive"
        else invoice.total_cents
    )
    form.total_yuan.data = cents_to_yuan(abs(int(entered_cents or 0)))
    form.price_tax_mode.data = price_tax_mode
    form.is_deductible.data = bool(invoice.is_deductible)
    form.note.data = invoice.note or ""
    form.tax_rate.data = _ensure_tax_rate_choice(form, invoice.tax_rate)


def _apply_invoice_form(
    invoice: Invoice,
    form: InvoiceForm,
    company: Company,
    project: Project | None,
) -> None:
    rate = normalize_tax_rate(form.tax_rate.data)
    entered_cents = abs(yuan_to_cents(form.total_yuan.data))
    price_tax_mode = normalize_price_tax_mode(form.price_tax_mode.data)
    net_cents, tax_cents, total_cents = split_tax_amount(
        entered_cents, rate, price_tax_mode
    )
    invoice.direction = form.direction.data
    invoice.project_id = int(project.id) if project is not None else None
    invoice.invoice_type = form.invoice_type.data
    invoice.invoice_code = (form.invoice_code.data or "").strip() or None
    invoice.invoice_number = form.invoice_number.data.strip()
    invoice.issue_date = form.issue_date.data
    invoice.seller_name = (form.seller_name.data or "").strip() or None
    invoice.seller_tax_no = (form.seller_tax_no.data or "").strip() or None
    invoice.buyer_name = (form.buyer_name.data or "").strip() or None
    invoice.buyer_tax_no = (form.buyer_tax_no.data or "").strip() or None
    if invoice.direction == "output":
        invoice.seller_name = invoice.seller_name or company.name
        invoice.seller_tax_no = invoice.seller_tax_no or company.tax_no
    else:
        invoice.buyer_name = invoice.buyer_name or company.name
        invoice.buyer_tax_no = invoice.buyer_tax_no or company.tax_no
    invoice.description = (form.description.data or "").strip() or None
    invoice.price_tax_mode = price_tax_mode
    invoice.amount_excl_tax_cents = int(net_cents)
    invoice.tax_rate = rate
    invoice.tax_amount_cents = int(tax_cents)
    invoice.total_cents = int(total_cents)
    invoice.is_deductible = bool(form.is_deductible.data)
    invoice.note = (form.note.data or "").strip() or None


@bp.get("/company/invoices")
@login_required
def invoices_list():
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    projects = _company_projects(company)

    query = Invoice.query.filter_by(company_id=int(company.id))
    direction = (request.args.get("direction") or "").strip()
    status = (request.args.get("status") or "").strip()
    project_id = request.args.get("project_id", type=int)
    q = (request.args.get("q") or "").strip()
    if direction in ("input", "output"):
        query = query.filter(Invoice.direction == direction)
    if status in INVOICE_STATUS_LABELS:
        query = query.filter(Invoice.status == status)
    if project_id:
        query = query.filter(Invoice.project_id == int(project_id))
    if q:
        like = f"%{q}%"
        query = query.filter(
            db.or_(
                Invoice.invoice_number.like(like),
                Invoice.invoice_code.like(like),
                Invoice.seller_name.like(like),
                Invoice.buyer_name.like(like),
                Invoice.description.like(like),
            )
        )
    invoices = query.order_by(
        Invoice.issue_date.desc(), Invoice.id.desc()
    ).all()
    valid = [
        inv
        for inv in invoices
        if inv.status in ("pending", "verified", "red_flushed")
    ]
    summary = {
        "output_total": sum(
            int(inv.total_cents or 0)
            for inv in valid
            if inv.direction == "output"
        ),
        "input_total": sum(
            int(inv.total_cents or 0)
            for inv in valid
            if inv.direction == "input"
        ),
        "input_deductible_tax": sum(
            int(inv.tax_amount_cents or 0)
            for inv in valid
            if inv.direction == "input" and inv.is_deductible
        ),
        "pending_count": sum(1 for inv in invoices if inv.status == "pending"),
    }
    project_ids = [int(p.id) for p in projects]
    pending_tx_query = Transaction.query.filter(
        Transaction.invoice_status.in_(["pending_input", "pending_output"]),
        Transaction.is_void.is_(False),
    )
    if company.is_default:
        pending_tx_query = pending_tx_query.filter(
            db.or_(
                Transaction.company_id == int(company.id),
                Transaction.company_id.is_(None),
            )
        )
    else:
        pending_tx_query = pending_tx_query.filter(
            Transaction.company_id == int(company.id)
        )
    pending_invoice_transactions = (
        pending_tx_query.filter(Transaction.project_id.in_(project_ids))
        .order_by(Transaction.occur_date.desc(), Transaction.id.desc())
        .all()
        if project_ids
        else []
    )
    return render_template(
        "invoices_list.html",
        company=company,
        invoices=invoices,
        projects=projects,
        summary=summary,
        filters={
            "direction": direction,
            "status": status,
            "project_id": project_id,
            "q": q,
        },
        direction_labels=INVOICE_DIRECTIONS,
        type_labels=INVOICE_TYPES,
        status_labels=INVOICE_STATUS_LABELS,
        status_classes=INVOICE_STATUS_CLASSES,
        pending_invoice_transactions=pending_invoice_transactions,
        cents_to_yuan=cents_to_yuan,
    )


@bp.route("/company/invoices/new", methods=["GET", "POST"])
@login_required
def invoices_new():
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    projects = _company_projects(company)
    form = InvoiceForm()
    _populate_invoice_form(form, company, projects)
    if request.method == "GET":
        direction = request.args.get("direction") or "input"
        form.direction.data = direction if direction in ("input", "output") else "input"
        form.issue_date.data = date.today()
        project_id = request.args.get("project_id", type=int) or 0
        form.project_id.data = int(project_id)
        profile = tax_profile_for_company(int(company.id))
        form.tax_rate.data = _ensure_tax_rate_choice(
            form, profile.default_vat_rate
        )
        form.price_tax_mode.data = normalize_price_tax_mode(
            profile.default_price_tax_mode
        )
        if form.direction.data == "output":
            form.seller_name.data = company.name
            form.seller_tax_no.data = company.tax_no or ""
        else:
            form.buyer_name.data = company.name
            form.buyer_tax_no.data = company.tax_no or ""
    if form.validate_on_submit():
        project = (
            db.session.get(Project, int(form.project_id.data))
            if form.project_id.data
            else None
        )
        if project is not None and not project_in_active_company(project):
            flash("不能关联其他公司的项目", "danger")
            return render_template("invoice_form.html", form=form, company=company, invoice=None)
        duplicate = find_duplicate_invoice(
            int(company.id),
            form.direction.data,
            form.invoice_code.data,
            form.invoice_number.data,
        )
        if duplicate is not None:
            flash(
                f"重复发票：同公司已存在{INVOICE_DIRECTIONS.get(duplicate.direction)} {duplicate.invoice_number}",
                "danger",
            )
            return render_template("invoice_form.html", form=form, company=company, invoice=None)
        invoice = Invoice(
            company_id=int(company.id),
            status="pending",
            is_red=False,
            created_by_user_id=int(current_user.id),
        )
        _apply_invoice_form(invoice, form, company, project)
        db.session.add(invoice)
        db.session.flush()
        attached = save_invoice_attachments(invoice)
        if project is not None:
            _log_project_activity(
                int(project.id),
                "invoice.create",
                f"登记{INVOICE_DIRECTIONS.get(invoice.direction)} {invoice.invoice_number}，价税合计 ¥{format_cents(int(invoice.total_cents))}",
                detail=f"invoice_id={invoice.id}",
            )
        db.session.commit()
        flash(
            f"发票已登记" + (f"，上传附件 {attached} 个" if attached else ""),
            "success",
        )
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    return render_template(
        "invoice_form.html",
        form=form,
        company=company,
        invoice=None,
    )


@bp.route("/company/invoices/<int:invoice_id>/edit", methods=["GET", "POST"])
@login_required
def invoice_edit(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    if invoice.is_red or invoice.status in ("cancelled", "red_flushed"):
        flash("红冲、已作废或已红冲销的发票不能直接修改", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    if invoice.status == "verified" and not is_admin():
        flash(
            "已核验发票只有 admin 可以直接修正；"
            "其他账号请红冲后重新登记",
            "warning",
        )
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    projects = _company_projects(company)
    form = InvoiceForm()
    _populate_invoice_form(form, company, projects)
    if request.method == "GET":
        _invoice_to_form(invoice, form)
    if form.validate_on_submit():
        if invoice.allocations and form.direction.data != invoice.direction:
            flash("发票已有业务归集，不能修改进项/销项方向；请先解除归集", "danger")
            return render_template(
                "invoice_form.html",
                form=form,
                company=company,
                invoice=invoice,
            )
        project = (
            db.session.get(Project, int(form.project_id.data))
            if form.project_id.data
            else None
        )
        if project is not None and not project_in_active_company(project):
            flash("不能关联其他公司的项目", "danger")
            return render_template("invoice_form.html", form=form, company=company, invoice=invoice)
        duplicate = find_duplicate_invoice(
            int(company.id),
            form.direction.data,
            form.invoice_code.data,
            form.invoice_number.data,
            exclude_id=int(invoice.id),
        )
        if duplicate is not None:
            flash(f"重复发票：已存在 {duplicate.invoice_number}", "danger")
            return render_template("invoice_form.html", form=form, company=company, invoice=invoice)
        allocated_total = abs(invoice_allocated_cents(invoice))
        _net, _tax, new_total = split_tax_amount(
            abs(yuan_to_cents(form.total_yuan.data)),
            normalize_tax_rate(form.tax_rate.data),
            normalize_price_tax_mode(form.price_tax_mode.data),
        )
        new_total = abs(new_total)
        if allocated_total > new_total:
            flash(
                f"已有归集金额 ¥{format_cents(allocated_total)}，"
                f"不能把发票总金额改小到 ¥{format_cents(new_total)}；"
                "请先解除部分归集",
                "danger",
            )
            return render_template(
                "invoice_form.html",
                form=form,
                company=company,
                invoice=invoice,
            )
        was_verified = invoice.status == "verified"
        _apply_invoice_form(invoice, form, company, project)
        changed_allocations = recalculate_invoice_allocations(invoice)
        if was_verified and project is not None:
            _log_project_activity(
                int(project.id),
                "invoice.admin_edit",
                f"admin 修正已核验发票 {invoice.invoice_number}："
                f"税率 {float(invoice.tax_rate) * 100:.2f}%，"
                f"税额 ¥{format_cents(int(invoice.tax_amount_cents))}，"
                f"同步重算 {changed_allocations} 条归集",
                detail=f"invoice_id={invoice.id}",
            )
        attached = save_invoice_attachments(invoice)
        db.session.commit()
        flash(
            "发票已更新" + (f"，新增附件 {attached} 个" if attached else ""),
            "success",
        )
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    return render_template(
        "invoice_form.html",
        form=form,
        company=company,
        invoice=invoice,
    )


@bp.get("/company/invoices/<int:invoice_id>")
@login_required
def invoice_detail(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    projects = _company_projects(company)
    project_ids = [int(p.id) for p in projects]
    tx_query = Transaction.query.filter(
        Transaction.company_id == int(company.id),
        Transaction.status == "active",
        Transaction.is_void.is_(False),
    )
    if invoice.direction == "input":
        tx_query = tx_query.filter(Transaction.type == "expense")
    else:
        tx_query = tx_query.filter(Transaction.type == "income")
    if project_ids:
        tx_query = tx_query.filter(Transaction.project_id.in_(project_ids))
    else:
        tx_query = tx_query.filter(False)
    transactions = tx_query.order_by(
        Transaction.occur_date.desc(), Transaction.id.desc()
    ).all()
    outsourcing_items = ProjectOutsourcingItem.query.filter(
        ProjectOutsourcingItem.company_id == int(company.id)
    ).order_by(ProjectOutsourcingItem.id.desc()).all()

    allocation_form = InvoiceAllocationForm()
    allocation_form.project_id.choices = [(0, "不指定项目")] + [
        (int(p.id), p.name) for p in projects
    ]
    allocation_form.transaction_id.choices = [(0, "不关联流水，仅归集项目")] + [
        (
            int(tx.id),
            f"#{tx.id} · {tx.occur_date} · ¥{format_cents(int(tx.amount_cents))} · {tx.counterparty or '无对方'}",
        )
        for tx in transactions
    ]
    allocation_form.outsourcing_item_id.choices = [(0, "不关联外包项")] + [
        (int(item.id), item.title) for item in outsourcing_items
    ]
    allocated_cents = invoice_allocated_cents(invoice)
    remaining_allocatable = max(
        int(invoice.total_cents or 0) - int(allocated_cents), 0
    )
    return render_template(
        "invoice_detail.html",
        company=company,
        invoice=invoice,
        allocation_form=allocation_form,
        allocated_cents=allocated_cents,
        remaining_allocatable=remaining_allocatable if not invoice.is_red else 0,
        projects=projects,
        transactions=transactions,
        outsourcing_items=outsourcing_items,
        direction_labels=INVOICE_DIRECTIONS,
        type_labels=INVOICE_TYPES,
        status_labels=INVOICE_STATUS_LABELS,
        status_classes=INVOICE_STATUS_CLASSES,
        cents_to_yuan=cents_to_yuan,
    )


@bp.post("/company/invoices/<int:invoice_id>/verify")
@login_required
def invoice_verify(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    if invoice.status == "cancelled":
        flash("已作废发票不能核验", "warning")
    else:
        invoice.status = "verified"
        invoice.verified_by_user_id = int(current_user.id)
        invoice.verified_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.commit()
        flash("发票已核验", "success")
    return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))


@bp.post("/company/invoices/<int:invoice_id>/reject")
@login_required
def invoice_reject(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    if invoice.status == "red_flushed":
        flash("已红冲发票不能再驳回", "warning")
    else:
        invoice.status = "rejected"
        db.session.commit()
        flash("发票已驳回", "success")
    return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))


@bp.post("/company/invoices/<int:invoice_id>/cancel")
@login_required
def invoice_cancel(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    if invoice.allocations:
        flash("发票已有业务归集，不能直接作废；请先解除归集或做红冲", "warning")
    else:
        invoice.status = "cancelled"
        db.session.commit()
        flash("发票已作废", "success")
    return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))


@bp.post("/company/invoices/<int:invoice_id>/red-flush")
@login_required
def invoice_red_flush(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    if invoice.is_red:
        flash("红冲发票不能再次红冲", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    if invoice.status != "verified":
        flash("只有已核验发票可以生成红字发票", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    if invoice.status == "red_flushed":
        flash("该发票已经红冲", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    red_number = (request.form.get("red_invoice_number") or "").strip()
    if not red_number:
        flash("请填写红字发票号码", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    if find_duplicate_invoice(
        int(company.id), invoice.direction, None, red_number
    ):
        flash("红字发票号码已存在", "danger")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    try:
        red_date = date.fromisoformat(
            (request.form.get("red_issue_date") or "").strip()
        )
    except ValueError:
        red_date = date.today()
    red = Invoice(
        company_id=int(company.id),
        project_id=invoice.project_id,
        outsourcing_item_id=invoice.outsourcing_item_id,
        direction=invoice.direction,
        invoice_type=invoice.invoice_type,
        invoice_code=None,
        invoice_number=red_number,
        issue_date=red_date,
        seller_name=invoice.seller_name,
        seller_tax_no=invoice.seller_tax_no,
        buyer_name=invoice.buyer_name,
        buyer_tax_no=invoice.buyer_tax_no,
        description=f"红冲原发票 {invoice.invoice_number}",
        amount_excl_tax_cents=-int(invoice.amount_excl_tax_cents or 0),
        price_tax_mode=normalize_price_tax_mode(invoice.price_tax_mode),
        tax_rate=invoice.tax_rate,
        tax_amount_cents=-int(invoice.tax_amount_cents or 0),
        total_cents=-int(invoice.total_cents or 0),
        is_deductible=invoice.is_deductible,
        status="verified",
        is_red=True,
        original_invoice_id=int(invoice.id),
        note=(request.form.get("red_note") or "").strip() or None,
        created_by_user_id=int(current_user.id),
        verified_by_user_id=int(current_user.id),
        verified_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.session.add(red)
    db.session.flush()
    for allocation in invoice.allocations:
        db.session.add(
            InvoiceAllocation(
                invoice_id=int(red.id),
                project_id=allocation.project_id,
                transaction_id=allocation.transaction_id,
                outsourcing_item_id=allocation.outsourcing_item_id,
                amount_excl_tax_cents=-int(allocation.amount_excl_tax_cents or 0),
                tax_amount_cents=-int(allocation.tax_amount_cents or 0),
                total_cents=-int(allocation.total_cents or 0),
                note=f"红冲原归集 #{allocation.id}",
                created_by_user_id=int(current_user.id),
            )
        )
    invoice.status = "red_flushed"
    db.session.commit()
    flash("红字发票已生成，原发票保留并标记为已红冲", "success")
    return redirect(url_for("main.invoice_detail", invoice_id=red.id))


@bp.post("/company/invoices/<int:invoice_id>/allocations")
@login_required
def invoice_allocation_add(invoice_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    if invoice.is_red or invoice.status in ("rejected", "cancelled"):
        flash("当前状态不能新增归集", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    form = InvoiceAllocationForm()
    projects = _company_projects(company)
    form.project_id.choices = [(0, "不指定项目")] + [
        (int(p.id), p.name) for p in projects
    ]
    tx_query = Transaction.query.filter(
        Transaction.company_id == int(company.id),
        Transaction.status == "active",
        Transaction.is_void.is_(False),
    )
    tx_query = tx_query.filter(
        Transaction.type
        == ("expense" if invoice.direction == "input" else "income")
    )
    project_ids = [int(p.id) for p in projects]
    transactions = (
        tx_query.filter(Transaction.project_id.in_(project_ids))
        .order_by(Transaction.occur_date.desc(), Transaction.id.desc())
        .all()
        if project_ids
        else []
    )
    form.transaction_id.choices = [(0, "不关联流水")] + [
        (
            int(tx.id),
            f"#{tx.id} · {tx.occur_date} · ¥{format_cents(int(tx.amount_cents))}",
        )
        for tx in transactions
    ]
    outsourcing_items = ProjectOutsourcingItem.query.filter(
        ProjectOutsourcingItem.company_id == int(company.id)
    ).order_by(ProjectOutsourcingItem.id.desc()).all()
    form.outsourcing_item_id.choices = [(0, "不关联外包项")] + [
        (int(item.id), item.title) for item in outsourcing_items
    ]
    if not form.validate_on_submit():
        flash("请检查归集金额和选项", "danger")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    tx = (
        db.session.get(Transaction, int(form.transaction_id.data))
        if form.transaction_id.data
        else None
    )
    project = (
        db.session.get(Project, int(form.project_id.data))
        if form.project_id.data
        else None
    )
    outsourcing = (
        db.session.get(ProjectOutsourcingItem, int(form.outsourcing_item_id.data))
        if form.outsourcing_item_id.data
        else None
    )
    if project is not None and not project_in_active_company(project):
        flash("不能归集到其他公司的项目", "danger")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    if tx is not None and not transaction_in_active_company(tx):
        flash("不能归集到其他公司的流水", "danger")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    if outsourcing is not None and (
        outsourcing.company_id != int(company.id)
        or not project_in_active_company(
            db.session.get(Project, int(outsourcing.project_id))
        )
    ):
        flash("不能归集到其他公司的外包项", "danger")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    total_cents = yuan_to_cents(form.total_yuan.data)
    try:
        allocation = create_invoice_allocation(
            invoice,
            total_cents=total_cents,
            transaction=tx,
            project_id=int(project.id) if project else None,
            outsourcing_item_id=int(outsourcing.id) if outsourcing else None,
            note=form.note.data,
            created_by_user_id=int(current_user.id),
        )
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    project_id = allocation.project_id
    if project_id:
        _log_project_activity(
            int(project_id),
            "invoice.allocate",
            f"发票 {invoice.invoice_number} 归集 ¥{format_cents(total_cents)}",
            detail=f"invoice_id={invoice.id};allocation_id={allocation.id}",
        )
    db.session.commit()
    flash("发票业务归集已保存", "success")
    return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))


@bp.post(
    "/company/invoices/<int:invoice_id>/allocations/<int:allocation_id>/delete"
)
@login_required
def invoice_allocation_delete(invoice_id: int, allocation_id: int):
    company = _current_company_or_redirect()
    if company is None:
        return redirect(url_for("main.dashboard"))
    invoice = _invoice_in_company(invoice_id, company)
    if invoice is None:
        abort(404)
    allocation = InvoiceAllocation.query.filter_by(
        id=int(allocation_id), invoice_id=int(invoice.id)
    ).first()
    if allocation is None:
        flash("归集记录不存在", "warning")
        return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))
    tx = allocation.transaction
    db.session.delete(allocation)
    db.session.flush()
    if tx is not None:
        remaining = (
            db.session.query(
                db.func.count(InvoiceAllocation.id)
            )
            .filter(
                InvoiceAllocation.transaction_id == int(tx.id),
                InvoiceAllocation.invoice_id != int(invoice.id),
            )
            .scalar()
            or 0
        )
        if int(remaining) == 0:
            tx.invoice_status = (
                "pending_input"
                if tx.type == TransactionType.EXPENSE.value
                else "pending_output"
            )
    db.session.commit()
    flash("归集记录已解除", "success")
    return redirect(url_for("main.invoice_detail", invoice_id=invoice.id))


@bp.get("/company/invoice-files/<path:filename>")
@login_required
def invoice_file(filename: str):
    company = _current_company_or_redirect()
    if company is None:
        abort(403)
    attachment = InvoiceAttachment.query.filter_by(stored_path=filename).first()
    if (
        attachment is None
        or attachment.invoice is None
        or int(attachment.invoice.company_id) != int(company.id)
    ):
        abort(404)
    return send_from_directory(
        current_app.config["UPLOAD_FOLDER"],
        attachment.stored_path,
        as_attachment=False,
    )
