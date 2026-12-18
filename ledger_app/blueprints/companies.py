"""多公司切换、公司授权、利润、分红和公司间交易。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from ._common import *  # noqa: F401,F403


def _platform_admin_required():
    if not can_manage_company_access(current_user):
        abort(403)


def _active_company_required():
    company = get_active_company()
    if company is None:
        flash("当前账号没有可访问的公司", "danger")
        return None
    return company


def _finance_company_required():
    company = _active_company_required()
    if company is None:
        return None
    if not can_access_company_finance(current_user, int(company.id)):
        flash("只有公司管理员、公司财务或平台管理员可以访问该页面", "danger")
        return None
    return company


def _parse_date_range():
    today = date.today()
    start_raw = (request.args.get("start") or "").strip()
    end_raw = (request.args.get("end") or "").strip()
    try:
        start_date = date.fromisoformat(start_raw)
    except ValueError:
        start_date = date(today.year, 1, 1)
    try:
        end_date = date.fromisoformat(end_raw)
    except ValueError:
        end_date = today
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


def _decimal_percent(value, default="0") -> Decimal:
    try:
        percent = Decimal(str(value or default))
    except Exception:
        percent = Decimal(default)
    return (percent / Decimal("100")).quantize(Decimal("0.0001"))


def _as_rate_percent(value) -> str:
    return str((Decimal(value or 0) * Decimal("100")).quantize(Decimal("0.01")))


@bp.post("/companies/switch")
@login_required
def switch_company():
    company_id = request.form.get("company_id", type=int)
    if not company_id or not user_can_access_company(current_user, company_id):
        abort(403)
    company = db.session.get(Company, int(company_id))
    if company is None or not company.is_active:
        abort(404)
    session["active_company_id"] = int(company.id)
    flash(f"已切换到 {company.name}", "success")
    # 公司切换后固定进入新公司的仪表盘，避免带着旧公司的项目 URL 跳转。
    return redirect(url_for("main.dashboard"))


@bp.get("/admin/companies")
@login_required
def companies_admin():
    _platform_admin_required()
    companies = Company.query.order_by(
        Company.is_default.desc(), Company.sort_order.asc(), Company.id.asc()
    ).all()
    users = User.query.filter_by(is_active=True).order_by(User.username.asc()).all()
    memberships = {
        (int(row.company_id), int(row.user_id)): row
        for row in CompanyUserRole.query.all()
    }
    tax_profiles = {}
    for company in companies:
        tax_profiles[int(company.id)] = tax_profile_for_company(int(company.id))
    return render_template(
        "companies_admin.html",
        companies=companies,
        users=users,
        memberships=memberships,
        tax_profiles=tax_profiles,
        rate_percent=_as_rate_percent,
    )


@bp.post("/admin/companies/<int:company_id>/settings")
@login_required
def company_settings_update(company_id: int):
    _platform_admin_required()
    company = db.session.get(Company, int(company_id))
    if company is None:
        abort(404)
    name = (request.form.get("name") or "").strip()
    short_name = (request.form.get("short_name") or "").strip()
    if not name or not short_name:
        flash("公司名称和简称不能为空", "danger")
        return redirect(url_for("main.companies_admin"))
    duplicate = Company.query.filter(
        Company.name == name, Company.id != company.id
    ).first()
    if duplicate is not None:
        flash("公司名称已存在", "danger")
        return redirect(url_for("main.companies_admin"))
    taxpayer_type = request.form.get("taxpayer_type") or "small_scale"
    if taxpayer_type not in ("small_scale", "general"):
        taxpayer_type = "small_scale"
    default_price_tax_mode = normalize_price_tax_mode(
        request.form.get("default_price_tax_mode") or "inclusive"
    )
    raw_input_vat = request.form.get("input_vat_deductible")
    input_vat_deductible = (
        (raw_input_vat != "0") if raw_input_vat is not None else True
    ) if taxpayer_type == "general" else False
    exemption_period = (
        (request.form.get("small_scale_exemption_period") or "none").strip()
        if taxpayer_type == "small_scale"
        else "none"
    )
    if exemption_period not in ("none", "month", "quarter"):
        exemption_period = "none"
    try:
        exemption_threshold_cents = (
            yuan_to_cents(
                request.form.get("small_scale_exemption_threshold_yuan")
                or 0
            )
            if taxpayer_type == "small_scale"
            else 0
        )
    except Exception:
        exemption_threshold_cents = 0
    company.name = name
    company.short_name = short_name
    company.tax_no = (request.form.get("tax_no") or "").strip() or None
    company.legal_representative = (
        request.form.get("legal_representative") or ""
    ).strip() or None
    company.address = (request.form.get("address") or "").strip() or None
    company.phone = (request.form.get("phone") or "").strip() or None
    company.bank_name = (request.form.get("bank_name") or "").strip() or None
    company.bank_account = (
        request.form.get("bank_account") or ""
    ).strip() or None
    company.taxpayer_type = taxpayer_type

    try:
        effective_from = date.fromisoformat(
            (request.form.get("effective_from") or "").strip()
        )
    except ValueError:
        effective_from = date.today()
    defaults = {
        "default_vat_rate": "13" if taxpayer_type == "general" else "1",
        "corporate_income_tax_rate": "25",
        "surtax_rate": "12",
        "dividend_tax_rate": "20",
        "statutory_reserve_rate": "10",
    }
    rates = {
        key: _decimal_percent(
            request.form.get(f"{key}_percent"), default
        )
        for key, default in defaults.items()
    }
    profile = CompanyTaxProfile.query.filter_by(
        company_id=int(company.id),
        effective_from=effective_from,
    ).first()
    if profile is None:
        profile = CompanyTaxProfile(
            company_id=int(company.id),
            effective_from=effective_from,
        )
        db.session.add(profile)
    profile.taxpayer_type = taxpayer_type
    profile.default_price_tax_mode = default_price_tax_mode
    profile.input_vat_deductible = input_vat_deductible
    profile.small_scale_exemption_period = exemption_period
    profile.small_scale_exemption_threshold_cents = max(
        int(exemption_threshold_cents or 0), 0
    )
    profile.default_vat_rate = rates["default_vat_rate"]
    profile.corporate_income_tax_rate = rates["corporate_income_tax_rate"]
    profile.surtax_rate = rates["surtax_rate"]
    profile.dividend_tax_rate = rates["dividend_tax_rate"]
    profile.statutory_reserve_rate = rates["statutory_reserve_rate"]
    profile.note = (request.form.get("note") or "").strip() or None
    db.session.commit()
    flash("公司信息和税务档案已更新", "success")
    return redirect(url_for("main.companies_admin"))


@bp.post("/admin/companies/<int:company_id>/users/<int:user_id>/access")
@login_required
def company_user_access_update(company_id: int, user_id: int):
    _platform_admin_required()
    company = db.session.get(Company, int(company_id))
    user = db.session.get(User, int(user_id))
    if company is None or user is None:
        abort(404)
    role = (request.form.get("role") or "none").strip()
    if user.username == "admin":
        role = "company_admin"
    existing = CompanyUserRole.query.filter_by(
        company_id=int(company_id), user_id=int(user_id)
    ).first()
    if role == "none":
        if existing is not None:
            db.session.delete(existing)
        db.session.commit()
        flash(f"已取消 {user.username} 对 {company.short_name} 的访问权限", "success")
        return redirect(url_for("main.companies_admin"))
    if role not in ("member", "finance", "company_admin"):
        flash("无效的公司角色", "danger")
        return redirect(url_for("main.companies_admin"))
    if existing is None:
        existing = CompanyUserRole(
            company_id=int(company_id),
            user_id=int(user_id),
        )
        db.session.add(existing)
    existing.role = role
    existing.is_active = True
    db.session.commit()
    flash(f"已更新 {user.username} 对 {company.short_name} 的访问权限", "success")
    return redirect(url_for("main.companies_admin"))


@bp.get("/company/finance")
@login_required
def company_finance_page():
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
    expense_form = CompanyExpenseForm()
    expenses = (
        CompanyExpense.query.filter(
            CompanyExpense.company_id == int(company.id),
            CompanyExpense.occur_date >= start_date,
            CompanyExpense.occur_date <= end_date,
        )
        .order_by(CompanyExpense.occur_date.desc(), CompanyExpense.id.desc())
        .all()
    )
    snapshots = (
        CompanyTaxSnapshot.query.filter_by(company_id=int(company.id))
        .order_by(
            CompanyTaxSnapshot.period_end.desc(),
            CompanyTaxSnapshot.id.desc(),
        )
        .limit(24)
        .all()
    )
    return render_template(
        "company_finance.html",
        company=company,
        report=report,
        tax_position=tax_position,
        start_date=start_date,
        end_date=end_date,
        expense_form=expense_form,
        expenses=expenses,
        snapshots=snapshots,
    )


@bp.post("/company/finance/snapshots")
@login_required
def company_tax_snapshot_create():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    try:
        start_date = date.fromisoformat(
            (request.form.get("start") or "").strip()
        )
        end_date = date.fromisoformat(
            (request.form.get("end") or "").strip()
        )
    except ValueError:
        flash("请选择有效的期间开始和结束日期", "danger")
        return redirect(url_for("main.company_finance_page"))
    if start_date > end_date:
        flash("期间开始日期不能晚于结束日期", "danger")
        return redirect(
            url_for(
                "main.company_finance_page",
                start=end_date.isoformat(),
                end=start_date.isoformat(),
            )
        )
    try:
        snapshot, created = create_company_tax_snapshot(
            company,
            start_date,
            end_date,
            period_label=(request.form.get("period_label") or "").strip()
            or None,
            note=(request.form.get("note") or "").strip() or None,
            created_by_user_id=int(current_user.id),
        )
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("main.company_finance_page"))
    if created:
        db.session.commit()
        flash(
            f"已生成 {snapshot.period_label} 的不可变税务结账快照",
            "success",
        )
    else:
        db.session.rollback()
        flash("该期间已经存在结账快照，历史快照不会重复生成或被覆盖", "info")
    return redirect(
        url_for(
            "main.company_finance_page",
            start=start_date.isoformat(),
            end=end_date.isoformat(),
        )
    )


@bp.post("/company/finance/expenses/new")
@login_required
def company_expense_new():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    form = CompanyExpenseForm()
    if not form.validate_on_submit():
        flash("请检查公司费用信息", "danger")
        return redirect(url_for("main.company_finance_page"))
    expense = CompanyExpense(
        company_id=int(company.id),
        category=form.category.data,
        title=form.title.data.strip(),
        amount_cents=yuan_to_cents(form.amount_yuan.data),
        occur_date=form.occur_date.data,
        settled=bool(form.settled.data),
        note=(form.note.data or "").strip() or None,
        created_by_user_id=int(current_user.id),
    )
    db.session.add(expense)
    db.session.commit()
    flash("公司经营费用已登记", "success")
    return redirect(url_for("main.company_finance_page"))


@bp.post("/company/finance/expenses/<int:expense_id>/delete")
@login_required
def company_expense_delete(expense_id: int):
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    expense = CompanyExpense.query.filter_by(
        id=int(expense_id), company_id=int(company.id)
    ).first()
    if expense is None:
        abort(404)
    db.session.delete(expense)
    db.session.commit()
    flash("公司费用已删除", "success")
    return redirect(url_for("main.company_finance_page"))


@bp.get("/company/dividends")
@login_required
def company_dividends_page():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    start_date, end_date = _parse_date_range()
    report = company_profit_report(
        company, start_date=start_date, end_date=end_date
    )
    shareholders = (
        CompanyShareholder.query.filter_by(company_id=int(company.id))
        .order_by(CompanyShareholder.id.asc())
        .all()
    )
    declarations = (
        DividendDeclaration.query.filter_by(company_id=int(company.id))
        .order_by(DividendDeclaration.id.desc())
        .all()
    )
    payouts = (
        DividendPayout.query.filter_by(company_id=int(company.id))
        .order_by(DividendPayout.status.asc(), DividendPayout.id.desc())
        .all()
    )
    take_home_map: dict[str, dict] = {}
    for payout in payouts:
        if payout.status == "cancelled":
            continue
        row = take_home_map.setdefault(
            payout.recipient_name,
            {
                "recipient_name": payout.recipient_name,
                "gross_cents": 0,
                "tax_cents": 0,
                "net_cents": 0,
                "paid_net_cents": 0,
                "pending_net_cents": 0,
            },
        )
        gross = int(payout.gross_cents or 0)
        tax = int(payout.tax_cents or 0)
        net = int(payout.net_cents or 0)
        row["gross_cents"] += gross
        row["tax_cents"] += tax
        row["net_cents"] += net
        if payout.status == "paid":
            row["paid_net_cents"] += net
        else:
            row["pending_net_cents"] += net
    take_home_rows = sorted(
        take_home_map.values(),
        key=lambda row: (
            -int(row["paid_net_cents"]),
            -int(row["net_cents"]),
            row["recipient_name"],
        ),
    )
    shareholder_form = CompanyShareholderForm()
    shareholder_form.user_id.choices = [(0, "不关联系统账号")] + [
        (int(user.id), user.username)
        for user in company_accessible_users(int(company.id))
    ]
    declaration_form = DividendDeclarationForm()
    if request.method == "GET":
        declaration_form.period_start.data = start_date
        declaration_form.period_end.data = end_date
        declaration_form.period_label.data = f"{start_date} 至 {end_date} 利润分配"
    bonus_form = DividendBonusForm()
    return render_template(
        "company_dividends.html",
        company=company,
        report=report,
        start_date=start_date,
        end_date=end_date,
        shareholders=shareholders,
        declarations=declarations,
        payouts=payouts,
        shareholder_form=shareholder_form,
        declaration_form=declaration_form,
        bonus_form=bonus_form,
        take_home_rows=take_home_rows,
    )


@bp.post("/company/shareholders/new")
@login_required
def company_shareholder_new():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    form = CompanyShareholderForm()
    form.user_id.choices = [(0, "不关联系统账号")] + [
        (int(user.id), user.username)
        for user in company_accessible_users(int(company.id))
    ]
    if not form.validate_on_submit():
        flash("请检查股东信息，持股比例必须在 0~100 之间", "danger")
        return redirect(url_for("main.company_dividends_page"))
    ratio = (Decimal(form.share_ratio_percent.data) / Decimal("100")).quantize(
        Decimal("0.000001")
    )
    current_sum = sum(
        Decimal(row.share_ratio or 0)
        for row in CompanyShareholder.query.filter_by(
            company_id=int(company.id)
        ).all()
        if row.effective_to is None
    )
    if current_sum + ratio > Decimal("1.0001"):
        flash("新增后股东持股比例合计超过 100%，请先调整已有股东比例", "danger")
        return redirect(url_for("main.company_dividends_page"))
    shareholder = CompanyShareholder(
        company_id=int(company.id),
        user_id=int(form.user_id.data or 0) or None,
        name=form.name.data.strip(),
        share_ratio=ratio,
        effective_from=form.effective_from.data,
        effective_to=form.effective_to.data,
        note=(form.note.data or "").strip() or None,
        created_by_user_id=int(current_user.id),
    )
    db.session.add(shareholder)
    db.session.commit()
    flash("股东持股信息已添加", "success")
    return redirect(url_for("main.company_dividends_page"))


@bp.post("/company/shareholders/<int:shareholder_id>/delete")
@login_required
def company_shareholder_delete(shareholder_id: int):
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    shareholder = CompanyShareholder.query.filter_by(
        id=int(shareholder_id), company_id=int(company.id)
    ).first()
    if shareholder is None:
        abort(404)
    db.session.delete(shareholder)
    db.session.commit()
    flash("股东信息已删除", "success")
    return redirect(url_for("main.company_dividends_page"))


@bp.post("/company/dividends/declare")
@login_required
def company_dividend_declare():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    form = DividendDeclarationForm()
    if not form.validate_on_submit():
        flash("请检查分红决议信息", "danger")
        return redirect(url_for("main.company_dividends_page"))
    if form.period_start.data > form.period_end.data:
        flash("利润期间开始日期不能晚于结束日期", "danger")
        return redirect(url_for("main.company_dividends_page"))
    report = company_profit_report(
        company,
        start_date=form.period_start.data,
        end_date=form.period_end.data,
    )
    total_dividend = yuan_to_cents(form.total_dividend_yuan.data)
    if total_dividend > report.remaining_distributable_cents:
        flash(
            f"本次分红超过剩余可分配利润（¥{format_cents(report.remaining_distributable_cents)}）",
            "danger",
        )
        return redirect(
            url_for(
                "main.company_dividends_page",
                start=form.period_start.data.isoformat(),
                end=form.period_end.data.isoformat(),
            )
        )
    shareholders = [
        row
        for row in CompanyShareholder.query.filter_by(
            company_id=int(company.id)
        ).all()
        if (
            row.effective_from <= form.period_end.data
            and (row.effective_to is None or row.effective_to >= form.period_end.data)
        )
    ]
    ratio_sum = sum(Decimal(row.share_ratio or 0) for row in shareholders)
    if not shareholders or abs(ratio_sum - Decimal("1")) > Decimal("0.0001"):
        flash(
            f"当前有效股东持股比例合计为 {ratio_sum * 100:.2f}%，必须先配置为 100% 才能分红",
            "danger",
        )
        return redirect(url_for("main.company_dividends_page"))

    declaration = DividendDeclaration(
        company_id=int(company.id),
        period_start=form.period_start.data,
        period_end=form.period_end.data,
        period_label=form.period_label.data.strip(),
        distributable_profit_cents=int(report.distributable_profit_cents),
        total_dividend_cents=int(total_dividend),
        corporate_income_tax_cents=int(report.corporate_income_tax_cents),
        reserve_cents=int(report.statutory_reserve_cents),
        status="planned",
        note=(form.note.data or "").strip() or None,
        created_by_user_id=int(current_user.id),
    )
    db.session.add(declaration)
    db.session.flush()
    dividend_tax_rate = Decimal(report.tax_profile.dividend_tax_rate or 0)
    allocated = 0
    for index, shareholder in enumerate(shareholders):
        if index == len(shareholders) - 1:
            gross = total_dividend - allocated
        else:
            gross = int(
                (
                    Decimal(total_dividend)
                    * Decimal(shareholder.share_ratio or 0)
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
            allocated += gross
        tax = int(
            (Decimal(gross) * dividend_tax_rate).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        db.session.add(
            DividendPayout(
                declaration_id=int(declaration.id),
                company_id=int(company.id),
                shareholder_id=int(shareholder.id),
                recipient_name=shareholder.name,
                payout_type="shareholder_dividend",
                gross_cents=int(gross),
                tax_cents=int(tax),
                net_cents=int(gross - tax),
                status="planned",
                created_by_user_id=int(current_user.id),
            )
        )
    db.session.commit()
    flash("分红决议已生成，请核对每位股东的税前、代扣税和到手金额", "success")
    return redirect(url_for("main.company_dividends_page"))


@bp.post("/company/dividends/payouts/<int:payout_id>/pay")
@login_required
def company_dividend_payout_pay(payout_id: int):
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    payout = DividendPayout.query.filter_by(
        id=int(payout_id), company_id=int(company.id)
    ).first()
    if payout is None:
        abort(404)
    if payout.status == "paid":
        flash("该笔已经确认发放", "info")
        return redirect(url_for("main.company_dividends_page"))
    file = request.files.get("voucher")
    if file and getattr(file, "filename", ""):
        display_name = attachment_display_name(file.filename)
        try:
            suffix = attachment_disk_suffix(display_name)
        except ValueError as exc:
            flash(str(exc), "warning")
            return redirect(url_for("main.company_dividends_page"))
        file.stream.seek(0)
        digest = sha256_file(file.stream)
        file.stream.seek(0)
        rel = (
            f"companies/{int(company.id)}/dividends/"
            f"dp{int(payout.id)}_{digest[:16]}{suffix}"
        )
        abs_path = safe_join_upload(
            current_app.config["UPLOAD_FOLDER"], rel
        )
        Path(abs_path).parent.mkdir(parents=True, exist_ok=True)
        file.save(abs_path)
        payout.voucher_filename = display_name
        payout.voucher_path = rel
        payout.voucher_sha256 = digest
    payout.status = "paid"
    payout.paid_at = datetime.now(timezone.utc).replace(tzinfo=None)
    payout.paid_by_user_id = int(current_user.id)
    declaration = payout.declaration
    if declaration is not None:
        db.session.flush()
        all_paid = all(row.status == "paid" for row in declaration.payouts)
        declaration.status = "paid" if all_paid else "approved"
        if all_paid and declaration.approved_at is None:
            declaration.approved_at = payout.paid_at
            declaration.approved_by_user_id = int(current_user.id)
    db.session.commit()
    flash("已记录实际发放，股东到手金额台账已更新", "success")
    return redirect(url_for("main.company_dividends_page"))


@bp.post("/company/dividends/bonus")
@login_required
def company_dividend_bonus():
    company = _finance_company_required()
    if company is None:
        return redirect(url_for("main.dashboard"))
    form = DividendBonusForm()
    if not form.validate_on_submit():
        flash("请检查项目提成/奖金发放信息", "danger")
        return redirect(url_for("main.company_dividends_page"))
    gross = yuan_to_cents(form.gross_yuan.data)
    tax = (
        yuan_to_cents(form.tax_yuan.data)
        if form.tax_yuan.data is not None
        else 0
    )
    if tax < 0 or tax > gross:
        flash("代扣税不能超过税前金额", "danger")
        return redirect(url_for("main.company_dividends_page"))
    db.session.add(
        DividendPayout(
            declaration_id=None,
            company_id=int(company.id),
            recipient_name=form.recipient_name.data.strip(),
            payout_type="project_bonus",
            gross_cents=int(gross),
            tax_cents=int(tax),
            net_cents=int(gross - tax),
            status="planned",
            note=(form.note.data or "").strip() or None,
            created_by_user_id=int(current_user.id),
        )
    )
    db.session.commit()
    flash("项目提成/奖金到手记录已创建", "success")
    return redirect(url_for("main.company_dividends_page"))


@bp.get("/company/dividend-vouchers/<int:payout_id>")
@login_required
def company_dividend_voucher(payout_id: int):
    company = _finance_company_required()
    if company is None:
        abort(403)
    payout = DividendPayout.query.filter_by(
        id=int(payout_id), company_id=int(company.id)
    ).first()
    if payout is None or not payout.voucher_path:
        abort(404)
    return send_from_directory(
        current_app.config["UPLOAD_FOLDER"],
        payout.voucher_path,
        as_attachment=False,
    )


@bp.route("/company/intercompany", methods=["GET", "POST"])
@login_required
def company_intercompany_page():
    _platform_admin_required()
    companies = Company.query.filter_by(is_active=True).order_by(
        Company.sort_order.asc(), Company.id.asc()
    ).all()
    projects = Project.query.order_by(Project.name.asc()).all()
    form = IntercompanyTransactionForm()
    form.from_company_id.choices = [(int(c.id), c.name) for c in companies]
    form.to_company_id.choices = [(int(c.id), c.name) for c in companies]
    form.from_project_id.choices = [(0, "不指定项目")] + [
        (int(p.id), f"{p.name}（{p.company.short_name if p.company else '历史项目'}）")
        for p in projects
    ]
    form.to_project_id.choices = [(0, "不指定项目")] + [
        (int(p.id), f"{p.name}（{p.company.short_name if p.company else '历史项目'}）")
        for p in projects
    ]
    if form.validate_on_submit():
        if form.from_company_id.data == form.to_company_id.data:
            flash("付款公司和收款公司不能相同", "danger")
        else:
            from_project = (
                db.session.get(Project, int(form.from_project_id.data))
                if form.from_project_id.data
                else None
            )
            to_project = (
                db.session.get(Project, int(form.to_project_id.data))
                if form.to_project_id.data
                else None
            )
            if from_project and int(from_project.company_id or 0) != int(form.from_company_id.data):
                flash("采购公司项目不属于所选付款公司", "danger")
            elif to_project and int(to_project.company_id or 0) != int(form.to_company_id.data):
                flash("提供公司项目不属于所选收款公司", "danger")
            else:
                record = IntercompanyTransaction(
                    from_company_id=int(form.from_company_id.data),
                    to_company_id=int(form.to_company_id.data),
                    from_project_id=from_project.id if from_project else None,
                    to_project_id=to_project.id if to_project else None,
                    title=form.title.data.strip(),
                    amount_cents=yuan_to_cents(form.amount_yuan.data),
                    occur_date=form.occur_date.data,
                    status=form.status.data,
                    note=(form.note.data or "").strip() or None,
                    created_by_user_id=int(current_user.id),
                )
                db.session.add(record)
                db.session.commit()
                flash("公司间交易已登记", "success")
                return redirect(url_for("main.company_intercompany_page"))
    records = IntercompanyTransaction.query.order_by(
        IntercompanyTransaction.occur_date.desc(),
        IntercompanyTransaction.id.desc(),
    ).all()
    return render_template(
        "company_intercompany.html",
        companies=companies,
        records=records,
        form=form,
    )


@bp.post("/company/intercompany/<int:record_id>/cancel")
@login_required
def company_intercompany_cancel(record_id: int):
    _platform_admin_required()
    record = db.session.get(IntercompanyTransaction, int(record_id))
    if record is None:
        abort(404)
    record.status = "cancelled"
    db.session.commit()
    flash("公司间交易已取消，不再参与集团合并抵消", "success")
    return redirect(url_for("main.company_intercompany_page"))


@bp.get("/companies/group")
@login_required
def company_group_report():
    _platform_admin_required()
    start_date, end_date = _parse_date_range()
    companies = Company.query.filter_by(is_active=True).order_by(
        Company.sort_order.asc(), Company.id.asc()
    ).all()
    reports = [
        company_profit_report(
            company, start_date=start_date, end_date=end_date
        )
        for company in companies
    ]
    records = (
        IntercompanyTransaction.query.filter(
            IntercompanyTransaction.status == "settled",
            IntercompanyTransaction.occur_date >= start_date,
            IntercompanyTransaction.occur_date <= end_date,
        )
        .order_by(
            IntercompanyTransaction.occur_date.desc(),
            IntercompanyTransaction.id.desc(),
        )
        .all()
    )
    intercompany_total = sum(int(row.amount_cents or 0) for row in records)
    totals = {
        "gross_revenue": sum(r.gross_revenue_cents for r in reports) - intercompany_total,
        "revenue_ex_vat": sum(r.revenue_ex_vat_cents for r in reports) - intercompany_total,
        "gross_cost": sum(r.gross_cost_cents for r in reports) - intercompany_total,
        "cost_ex_vat": sum(r.cost_ex_vat_cents for r in reports) - intercompany_total,
        "profit_before_cit": sum(r.profit_before_cit_cents for r in reports),
        "net_profit": sum(r.net_profit_cents for r in reports),
        "distributable_profit": sum(r.distributable_profit_cents for r in reports),
        "cash_profit": sum(r.cash_profit_cents for r in reports),
        "intercompany_total": intercompany_total,
    }
    return render_template(
        "company_group.html",
        companies=companies,
        reports=reports,
        records=records,
        totals=totals,
        start_date=start_date,
        end_date=end_date,
    )
