"""公司税费申报与实际缴纳。"""
from __future__ import annotations

from pathlib import Path

from ._common import *  # noqa: F401,F403
from .companies import _finance_company_required, _parse_date_range


def _company_projects_for_tax(company) -> list[Project]:
    return company_projects(int(company.id), company)


def _load_declaration(company, declaration_id: int):
    declaration = db.session.get(
        CompanyTaxDeclaration, int(declaration_id)
    )
    if (
        declaration is None
        or int(declaration.company_id) != int(company.id)
    ):
        abort(404)
    return declaration


@bp.get("/company/tax")
@login_required
def company_tax_page():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    start_date, end_date = _parse_date_range()
    report = company_profit_report(
        company, start_date=start_date, end_date=end_date
    )
    tax_position = company_tax_position(
        company,
        start_date=start_date,
        end_date=end_date,
        report=report,
    )
    declarations = (
        CompanyTaxDeclaration.query.filter(
            CompanyTaxDeclaration.company_id == int(company.id),
            CompanyTaxDeclaration.period_end >= start_date,
            CompanyTaxDeclaration.period_start <= end_date,
        )
        .order_by(
            CompanyTaxDeclaration.period_start.desc(),
            CompanyTaxDeclaration.id.desc(),
        )
        .all()
    )
    payments = (
        CompanyTaxPayment.query.filter(
            CompanyTaxPayment.company_id == int(company.id),
            CompanyTaxPayment.payment_date >= start_date,
            CompanyTaxPayment.payment_date <= end_date,
        )
        .order_by(
            CompanyTaxPayment.payment_date.desc(),
            CompanyTaxPayment.id.desc(),
        )
        .all()
    )
    projects = _company_projects_for_tax(company)
    project_ids = [int(project.id) for project in projects]
    closed_vat_transactions = (
        Transaction.query.filter(
            Transaction.project_id.in_(project_ids),
            Transaction.type == TransactionType.EXPENSE.value,
            Transaction.status == "active",
            Transaction.is_void.is_(False),
            Transaction.settled.is_(True),
            Transaction.payment_status == "closed",
            Transaction.is_vat_payment.is_(True),
            Transaction.occur_date >= start_date,
            Transaction.occur_date <= end_date,
        )
        .order_by(Transaction.occur_date.desc(), Transaction.id.desc())
        .all()
        if project_ids
        else []
    )
    declaration_form = CompanyTaxDeclarationForm()
    declaration_form.project_id.choices = [
        (0, "不归属项目（公司级）")
    ] + [(int(project.id), project.name) for project in projects]
    if request.method == "GET":
        declaration_form.period_start.data = start_date
        declaration_form.period_end.data = end_date
    estimates = {
        TAX_TYPE_VAT: int(report.vat_payable_cents),
        TAX_TYPE_SURTAX: int(report.surtax_cents),
        TAX_TYPE_CIT: int(report.corporate_income_tax_cents),
        TAX_TYPE_DIVIDEND: tax_estimate_for_declaration(
            company,
            start_date,
            end_date,
            TAX_TYPE_DIVIDEND,
        ),
        TAX_TYPE_OTHER: 0,
    }
    return render_template(
        "company_tax.html",
        company=company,
        report=report,
        tax_position=tax_position,
        start_date=start_date,
        end_date=end_date,
        declarations=declarations,
        payments=payments,
        closed_vat_transactions=closed_vat_transactions,
        declaration_form=declaration_form,
        estimates=estimates,
        tax_type_labels=TAX_TYPE_LABELS,
        tax_status_labels=TAX_STATUS_LABELS,
        tax_payment_methods=TAX_PAYMENT_METHODS,
        fund_account_labels=FUND_ACCOUNT_LABELS,
        cents_to_yuan=cents_to_yuan,
        today=date.today(),
    )


@bp.post("/company/tax/declarations/new")
@login_required
def company_tax_declaration_new():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    form = CompanyTaxDeclarationForm()
    projects = _company_projects_for_tax(company)
    form.project_id.choices = [(0, "不归属项目（公司级）")] + [
        (int(project.id), project.name) for project in projects
    ]
    if not form.validate_on_submit():
        flash("请检查税费申报信息", "danger")
        return redirect(url_for("main.company_tax_page"))
    start_date = form.period_start.data
    end_date = form.period_end.data
    if start_date > end_date:
        flash("税款所属期开始日期不能晚于结束日期", "danger")
        return redirect(url_for("main.company_tax_page"))
    tax_type = form.tax_type.data
    if tax_type not in TAX_TYPE_LABELS:
        flash("无效的税种", "danger")
        return redirect(url_for("main.company_tax_page"))

    project = None
    if form.project_id.data:
        project = db.session.get(Project, int(form.project_id.data))
        if project is None or int(project.company_id or 0) != int(company.id):
            flash("不能归属到其他公司的项目", "danger")
            return redirect(url_for("main.company_tax_page"))

    duplicate_query = CompanyTaxDeclaration.query.filter(
        CompanyTaxDeclaration.company_id == int(company.id),
        CompanyTaxDeclaration.period_start == start_date,
        CompanyTaxDeclaration.period_end == end_date,
        CompanyTaxDeclaration.tax_type == tax_type,
        CompanyTaxDeclaration.status != "cancelled",
    )
    if project is None:
        duplicate_query = duplicate_query.filter(
            CompanyTaxDeclaration.project_id.is_(None)
        )
    else:
        duplicate_query = duplicate_query.filter(
            CompanyTaxDeclaration.project_id == int(project.id)
        )
    if duplicate_query.first() is not None:
        flash("该期间、税种和归属项目已经存在有效申报记录", "warning")
        return redirect(url_for("main.company_tax_page"))

    estimated_cents = tax_estimate_for_declaration(
        company,
        start_date,
        end_date,
        tax_type,
        project=project,
    )
    declared_cents = (
        yuan_to_cents(form.declared_yuan.data)
        if form.declared_yuan.data is not None
        else int(estimated_cents)
    )
    if declared_cents <= 0:
        flash("申报金额必须大于 0；免税期间无需登记缴款申报", "warning")
        return redirect(url_for("main.company_tax_page"))

    period_label = (form.period_label.data or "").strip() or (
        f"{start_date} 至 {end_date} · "
        f"{TAX_TYPE_LABELS.get(tax_type, tax_type)}"
    )
    declaration = CompanyTaxDeclaration(
        company_id=int(company.id),
        project_id=int(project.id) if project else None,
        period_start=start_date,
        period_end=end_date,
        period_label=period_label[:128],
        tax_type=tax_type,
        estimated_cents=int(estimated_cents),
        declared_cents=int(declared_cents),
        status="declared",
        declaration_date=form.declaration_date.data or date.today(),
        due_date=form.due_date.data,
        note=(form.note.data or "").strip() or None,
        created_by_user_id=int(current_user.id),
    )
    db.session.add(declaration)
    db.session.flush()
    if project is not None:
        _log_project_activity(
            int(project.id),
            "tax.declare",
            f"登记税费申报 #{declaration.id}："
            f"{TAX_TYPE_LABELS.get(tax_type, tax_type)} "
            f"¥{format_cents(declared_cents)}",
            detail=f"tax_declaration_id={declaration.id}",
        )
    db.session.commit()
    flash("税费申报已登记，请在缴款后登记实际缴纳记录", "success")
    return redirect(
        url_for(
            "main.company_tax_page",
            start=start_date.isoformat(),
            end=end_date.isoformat(),
        )
    )


@bp.post("/company/tax/declarations/<int:declaration_id>/pay")
@login_required
def company_tax_declaration_pay(declaration_id: int):
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    declaration = _load_declaration(company, declaration_id)
    if declaration.status in ("paid", "cancelled"):
        flash("该申报已缴清或已取消，不能继续登记缴纳", "warning")
        return redirect(url_for("main.company_tax_page"))
    form = CompanyTaxPaymentForm()
    if not form.validate_on_submit():
        flash("请检查税费缴纳信息", "danger")
        return redirect(url_for("main.company_tax_page"))
    amount_cents = yuan_to_cents(form.amount_yuan.data)
    remaining = int(declaration.remaining_cents)
    if amount_cents <= 0 or amount_cents > remaining:
        flash(
            f"本次缴纳金额必须大于 0 且不能超过待缴金额 "
            f"¥{format_cents(remaining)}",
            "danger",
        )
        return redirect(url_for("main.company_tax_page"))
    if (
        declaration.project_id is None
        and form.fund_account.data == FundAccount.POOL.value
    ):
        flash("未归属项目的公司级税费不能从项目资金池缴纳，请选择对公账户", "danger")
        return redirect(url_for("main.company_tax_page"))

    file_info = None
    upload = request.files.get("voucher")
    if upload and getattr(upload, "filename", ""):
        display_name = attachment_display_name(upload.filename)
        try:
            suffix = attachment_disk_suffix(display_name)
        except ValueError as exc:
            flash(str(exc), "warning")
            return redirect(url_for("main.company_tax_page"))
        upload.stream.seek(0)
        digest = sha256_file(upload.stream)
        upload.stream.seek(0)
        file_info = (upload, display_name, suffix, digest)

    payment = CompanyTaxPayment(
        declaration_id=int(declaration.id),
        company_id=int(company.id),
        project_id=(
            int(declaration.project_id)
            if declaration.project_id
            else None
        ),
        amount_cents=int(amount_cents),
        payment_date=form.payment_date.data,
        fund_account=form.fund_account.data,
        payment_method=(form.payment_method.data or "银行转账")[:32],
        note=(form.note.data or "").strip() or None,
        created_by_user_id=int(current_user.id),
    )
    paid_before = int(declaration.declared_cents or 0) - int(remaining)
    db.session.add(payment)
    db.session.flush()
    if file_info is not None:
        upload, display_name, _suffix, digest = file_info
        rel = tax_payment_voucher_relpath(
            int(company.id),
            int(payment.id),
            digest,
            display_name,
        )
        abs_path = safe_join_upload(
            current_app.config["UPLOAD_FOLDER"], rel
        )
        Path(abs_path).parent.mkdir(parents=True, exist_ok=True)
        upload.save(abs_path)
        payment.voucher_filename = display_name
        payment.voucher_path = rel
        payment.voucher_sha256 = digest

    paid_after = paid_before + int(amount_cents)
    declaration.status = (
        "paid" if paid_after >= int(declaration.declared_cents) else "partially_paid"
    )
    declaration.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if declaration.project_id:
        _log_project_activity(
            int(declaration.project_id),
            "tax.payment",
            f"登记税费缴纳 #{payment.id}："
            f"{TAX_TYPE_LABELS.get(declaration.tax_type, declaration.tax_type)} "
            f"¥{format_cents(amount_cents)}，"
            f"付款账户 {fund_account_label(payment.fund_account)}",
            detail=f"tax_declaration_id={declaration.id};tax_payment_id={payment.id}",
        )
    db.session.commit()
    remaining_after = max(
        int(declaration.declared_cents or 0) - paid_after, 0
    )
    flash(
        f"税费缴纳已登记 ¥{format_cents(amount_cents)}，"
        f"当前剩余待缴 ¥{format_cents(remaining_after)}",
        "success",
    )
    return redirect(
        url_for(
            "main.company_tax_page",
            start=declaration.period_start.isoformat(),
            end=declaration.period_end.isoformat(),
        )
    )


@bp.post("/company/tax/declarations/<int:declaration_id>/cancel")
@login_required
def company_tax_declaration_cancel(declaration_id: int):
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    declaration = _load_declaration(company, declaration_id)
    if declaration.status == "cancelled":
        flash("该申报已经取消", "info")
    elif declaration.paid_total_cents > 0:
        flash("已有实际缴纳记录的申报不能取消", "warning")
    else:
        declaration.status = "cancelled"
        declaration.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.commit()
        flash("未缴款申报已取消，不再计入税费预留", "success")
    return redirect(url_for("main.company_tax_page"))


@bp.get("/company/tax/payments/<int:payment_id>/voucher")
@login_required
def company_tax_payment_voucher(payment_id: int):
    company = _finance_company_required()
    if company is None:
        abort(403)
    payment = CompanyTaxPayment.query.filter_by(
        id=int(payment_id), company_id=int(company.id)
    ).first()
    if payment is None or not payment.voucher_path:
        abort(404)
    return send_from_directory(
        current_app.config["UPLOAD_FOLDER"],
        payment.voucher_path,
        as_attachment=False,
    )
