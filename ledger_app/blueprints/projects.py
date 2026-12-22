"""projects.py：路由实现（原 routes.py 拆分而来，URL/行为不变）。"""
from ..services.company_finance import _round_money
from ..services.sharing import settlement, update_policy, policy, split
from ._common import *  # noqa: F401,F403

from ..services.payments import can_pay_for_project



def _reserve_detail(project, profit, tax, incomes):
    if not tax.total_reserve_cents:
        return [], 0, 0

    linked = {
        income_id for (income_id,) in db.session.query(
            VatPaymentIncomeLink.income_transaction_id
        ).join(Transaction, Transaction.id == VatPaymentIncomeLink.tax_transaction_id)
        .filter(
            Transaction.project_id == project.id,
            Transaction.type == TransactionType.EXPENSE.value,
            Transaction.status == "active",
            Transaction.is_void.is_(False),
            Transaction.is_vat_payment.is_(True),
            Transaction.settled.is_(True),
            Transaction.payment_status == "closed",
        )
    }
    # 优先排除已关联缴款的收入。项目级抵扣及未指定的缴款按时间先后冲减。
    vat_left = min(tax.vat_reserve_cents, max(profit.vat_payable_cents - tax.paid_vat_cents, 0))
    extra_vat = tax.vat_reserve_cents - vat_left
    surtax_left = min(tax.surtax_reserve_cents, max(profit.estimated_surtax_cents - tax.paid_surtax_cents, 0))
    extra_surtax = tax.surtax_reserve_cents - surtax_left
    base_left = profit.surtax_estimate_base_cents
    rows = []
    for income in reversed(incomes):
        if income["tx"].id in linked:
            continue
        vat = min(vat_left, income["output"])
        base = min(base_left, income["output"])
        # 按累计税额之差分配，避免逐笔四舍五入造成分差。
        before = _round_money(base_left * profit.surtax_rate)
        base_left -= base
        after = _round_money(base_left * profit.surtax_rate)
        surtax = min(surtax_left, int(before - after))
        if vat or surtax:
            rows.append(dict(income, vat=vat, base=base, surtax=surtax, full=int(before-after)))
            vat_left -= vat
            surtax_left -= surtax
    return list(reversed(rows)), vat_left + extra_vat, surtax_left + extra_surtax


@bp.get("/projects")
@login_required
def projects_list():
    return redirect(url_for("main.dashboard"))


@bp.route("/projects/new", methods=["GET", "POST"])
@login_required
def projects_new():
    form = ProjectForm()
    active_company = get_active_company()
    if active_company is None:
        flash("当前账号没有可访问的公司，请联系管理员授权", "danger")
        return redirect(url_for("main.dashboard"))
    attach_child_id = request.values.get("attach_child_id", type=int)
    attach_child = (
        db.session.get(Project, int(attach_child_id)) if attach_child_id else None
    )
    if attach_child_id and not is_super_admin():
        flash("只有内置 admin 可以为已有项目新建父项目", "danger")
        return redirect(url_for("main.dashboard"))
    if attach_child_id and attach_child is None:
        flash("待关联的已有项目不存在", "warning")
        return redirect(url_for("main.project_links_admin"))
    if attach_child is not None and not project_in_active_company(attach_child):
        flash("不能跨公司关联项目", "danger")
        return redirect(url_for("main.project_links_admin"))
    if attach_child is not None and active_parent_link(attach_child.id):
        flash("该已有项目已经存在生效中的父项目关联", "warning")
        return redirect(url_for("main.project_links_admin"))
    users = company_accessible_users(int(active_company.id))
    form.member_user_ids.choices = [(u.id, u.username) for u in users]
    form.leader_user_id.choices = [(u.id, u.username) for u in users]
    # 常规创建时只有内置 admin 能直接选择父项目。
    parent_candidates = []
    if is_super_admin() and attach_child is None:
        parent_candidates = [
            item
            for item in company_projects(
                int(active_company.id), active_company
            )
            if item.status == "open"
        ]
    form.parent_project_id.choices = [(0, "（无——独立项目）")] + [(p.id, p.name) for p in parent_candidates]
    # 构建父项目成员映射（用于前端JS分行显示）
    parent_members_map = {
        int(p.id): [int(pm.user_id) for pm in ProjectMember.query.filter_by(project_id=p.id).all()]
        for p in parent_candidates
    }
    admin_user_ids = {
        int(u.id) for u in users if u.role == Role.ADMIN.value
    }
    # 计算父项目成员 ID（用于模板显示分两行）
    def _get_parent_member_ids():
        pid = form.parent_project_id.data
        if pid and pid != 0:
            pp = db.session.get(Project, pid)
            if pp:
                return {int(pm.user_id) for pm in ProjectMember.query.filter_by(project_id=pp.id).all()}
        return set()
    parent_member_ids = _get_parent_member_ids()

    if form.validate_on_submit():
        if form.planned_end_date.data < form.planned_start_date.data:
            flash("计划结束日期不能早于开始日期", "warning")
            return render_template("project_form.html", form=form, is_admin=is_admin(), parent_candidates=parent_candidates, admin_user_ids=admin_user_ids, parent_member_ids=parent_member_ids)

        # 校验项目名称唯一性
        name = form.name.data.strip()
        existing = Project.query.filter_by(name=name).first()
        if existing:
            flash(f"项目名称「{name}」已存在，请换一个名称", "warning")
            return render_template("project_form.html", form=form, is_admin=is_admin(), parent_candidates=parent_candidates, admin_user_ids=admin_user_ids, parent_member_ids=parent_member_ids)

        ratio_percent = form.referral_ratio_percent.data
        ratio = Decimal("0")
        if ratio_percent is not None:
            ratio = (Decimal(str(ratio_percent)) / Decimal("100")).quantize(
                Decimal("0.000001")
            )
        mode = form.broker_fee_mode.data
        direction = form.broker_fee_direction.data
        fixed_yuan = form.broker_fixed_fee_yuan.data or Decimal("0")
        fixed_cents = yuan_to_cents(fixed_yuan) if fixed_yuan > 0 else 0
        if mode == BROKER_MODE_PERCENT:
            fixed_cents = 0
        if (
            mode == BROKER_MODE_PERCENT
            and direction == BROKER_DIR_NET_FROM_BROKER
            and ratio >= Decimal("1")
        ):
            flash("「中介从客户款中扣除」且按比例时，中介比例须小于 100%。", "warning")
            return render_template("project_form.html", form=form, is_admin=is_admin(), parent_candidates=parent_candidates, admin_user_ids=admin_user_ids, parent_member_ids=parent_member_ids)

        parent_id = (
            form.parent_project_id.data
            if is_super_admin() and attach_child is None
            else 0
        )
        if parent_id == 0:
            parent_id = None
        linked = bool(parent_id or attach_child)
        can_div = form.can_dividend.data == 1 if linked else True
        p = Project(
            name=name,
            company_id=int(active_company.id),
            leader_user_id=int(form.leader_user_id.data),
            planned_start_date=form.planned_start_date.data,
            planned_end_date=form.planned_end_date.data,
            expected_income_cents=yuan_to_cents(form.expected_income_yuan.data),
            referral_ratio=ratio,
            broker_fee_mode=mode,
            broker_fee_direction=direction,
            broker_fixed_fee_cents=int(fixed_cents),
            status="open",
            note=form.note.data or None,
            parent_project_id=None,
            can_dividend=can_div,
        )
        # 表单可选「已结束」；统一走 open/ended 两种状态并维护 ended_at
        _apply_project_status(p, form.status.data)
        db.session.add(p)
        db.session.flush()

        member_ids = set(form.member_user_ids.data or [])
        member_ids.update(admin_user_ids)  # admin 必须在项目内
        member_ids.add(current_user.id)  # 创建人必须是成员
        member_ids.add(int(form.leader_user_id.data))  # 负责人必须是成员
        try:
            update_policy(p.id, member_ids, request.form)
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "warning")
            return redirect(request.path)
        for uid in member_ids:
            db.session.add(ProjectMember(project_id=p.id, user_id=int(uid)))
        ensure_project_fund_pool(p)
        if parent_id:
            link = attach_project_link(int(parent_id), int(p.id))
            _log_project_activity(
                int(parent_id),
                "project_link.attach",
                f"隐藏关联新项目：{p.name}",
                detail=f"link_id={link.id};child_project_id={p.id}",
            )
        elif attach_child is not None:
            link = attach_project_link(int(p.id), int(attach_child.id))
            _log_project_activity(
                int(p.id),
                "project_link.attach",
                f"隐藏关联已有项目：{attach_child.name}",
                detail=f"link_id={link.id};child_project_id={attach_child.id}",
            )

        _log_project_activity(
            int(p.id),
            "project.create",
            f"创建项目「{p.name}」",
        )
        db.session.commit()
        flash("项目已创建", "success")
        return redirect(url_for("main.project_detail", project_id=p.id))

    # default
    if request.method == "GET":
        form.referral_ratio_percent.data = Decimal("0")
        form.member_user_ids.data = sorted({current_user.id, *admin_user_ids})
        form.leader_user_id.data = current_user.id
        form.planned_start_date.data = date.today()
        form.planned_end_date.data = date.today()
        form.broker_fee_mode.data = BROKER_MODE_PERCENT
        form.broker_fee_direction.data = BROKER_DIR_WE_PAY
        form.can_dividend.data = 1

    parent_member_ids = set()
    if form.parent_project_id.data and form.parent_project_id.data != 0:
        pp = db.session.get(Project, form.parent_project_id.data)
        if pp:
            parent_member_ids = {int(pm.user_id) for pm in ProjectMember.query.filter_by(project_id=pp.id).all()}

    return render_template(
        "project_form.html",
        form=form,
        is_admin=is_admin(),
        mode="create",
        parent_candidates=parent_candidates,
        admin_user_ids=admin_user_ids,
        parent_member_ids=parent_member_ids,
        parent_members_map_json=json.dumps(parent_members_map, ensure_ascii=False),
    )


@bp.route("/projects/<int:project_id>/edit", methods=["GET", "POST"])
@login_required
def projects_edit(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    leader_edit = not is_admin()
    if leader_edit and (
        p.leader_user_id != current_user.id or not _can_view_project(current_user.id, p.id)
    ):
        flash("无权限", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))
    if p.status == "closed":
        flash("项目已清算关闭，资料为只读状态", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    form = ProjectForm()
    if leader_edit:
        users = [current_user]
        if request.method == "POST":
            data = request.form.copy()
            data["leader_user_id"] = str(current_user.id)
            data["status"] = "completed" if p.status == "ended" else p.status
            data["can_dividend"] = "1" if p.can_dividend else "2"
            data["parent_project_id"] = "0"
            data.poplist("member_user_ids")
            form = ProjectForm(formdata=data)
    else:
        users = company_accessible_users(int(p.company_id)) if p.company_id else User.query.filter_by(is_active=True).order_by(User.username.asc()).all()
    form.member_user_ids.choices = [(u.id, u.username) for u in users]
    form.leader_user_id.choices = [(u.id, u.username) for u in users]
    parent_candidates = []
    parent_members_map = {}
    admin_user_ids = {
        int(u.id) for u in users if u.role == Role.ADMIN.value
    }
    # 设置父项目下拉选项（必须在 validate_on_submit 之前）
    form.parent_project_id.choices = [(0, "（无——独立项目）")] + [(pp.id, pp.name) for pp in parent_candidates]
    parent_member_ids = set()

    if request.method == "GET":
        form.name.data = p.name
        form.leader_user_id.data = int(p.leader_user_id) if p.leader_user_id else current_user.id
        form.planned_start_date.data = p.planned_start_date or date.today()
        form.planned_end_date.data = p.planned_end_date or date.today()
        form.expected_income_yuan.data = cents_to_yuan(int(p.expected_income_cents))
        form.referral_ratio_percent.data = (
            (Decimal(p.referral_ratio or 0) * Decimal("100")).quantize(Decimal("0.0001"))
        )
        form.broker_fee_mode.data = getattr(p, "broker_fee_mode", None) or BROKER_MODE_PERCENT
        form.broker_fee_direction.data = (
            getattr(p, "broker_fee_direction", None) or BROKER_DIR_WE_PAY
        )
        if (getattr(p, "broker_fee_mode", None) or BROKER_MODE_PERCENT) == BROKER_MODE_PERCENT:
            form.broker_fixed_fee_yuan.data = Decimal("0")
        else:
            form.broker_fixed_fee_yuan.data = cents_to_yuan(
                int(getattr(p, "broker_fixed_fee_cents", 0) or 0)
            )
        form.status.data = (
            "completed" if p.status == "ended" else p.status
        )
        form.note.data = p.note or ""
        form.parent_project_id.data = 0
        form.can_dividend.data = 1 if p.can_dividend else 0
        current_members = ProjectMember.query.filter_by(project_id=p.id).all()
        form.member_user_ids.data = [m.user_id for m in current_members]

    if form.validate_on_submit():
        ratio_percent = form.referral_ratio_percent.data
        ratio = Decimal("0")
        if ratio_percent is not None:
            ratio = (Decimal(str(ratio_percent)) / Decimal("100")).quantize(
                Decimal("0.000001")
            )
        mode = form.broker_fee_mode.data
        direction = form.broker_fee_direction.data
        fixed_yuan = form.broker_fixed_fee_yuan.data or Decimal("0")
        fixed_cents = yuan_to_cents(fixed_yuan) if fixed_yuan > 0 else 0
        if mode == BROKER_MODE_PERCENT:
            fixed_cents = 0

        # 校验项目名称唯一性（排除自身）
        name = form.name.data.strip()
        existing = Project.query.filter(Project.name == name, Project.id != p.id).first()
        if existing:
            flash(f"项目名称「{name}」已存在，请换一个名称", "warning")
            return render_template("project_form.html", form=form, is_admin=is_admin(), mode="edit", project=p,
                                   parent_candidates=parent_candidates, admin_user_ids=admin_user_ids, parent_member_ids=parent_member_ids)
        if (
            mode == BROKER_MODE_PERCENT
            and direction == BROKER_DIR_NET_FROM_BROKER
            and ratio >= Decimal("1")
        ):
            flash("「中介从客户款中扣除」且按比例时，中介比例须小于 100%。", "warning")
            return render_template(
                "project_form.html",
                form=form,
                is_admin=is_admin(),
                mode="edit",
                project=p,
            )

        old_leader_id = p.leader_user_id
        p.name = name
        p.expected_income_cents = yuan_to_cents(form.expected_income_yuan.data)
        p.referral_ratio = ratio
        p.broker_fee_mode = mode
        p.broker_fee_direction = direction
        p.broker_fixed_fee_cents = int(fixed_cents)
        p.note = form.note.data or None
        if leader_edit:
            _log_project_activity(p.id, "project.update", "负责人编辑项目资料")
            db.session.commit()
            flash("项目已更新", "success")
            return redirect(url_for("main.project_detail", project_id=p.id))

        p.leader_user_id = int(form.leader_user_id.data)
        _apply_project_status(p, form.status.data)
        p.can_dividend = form.can_dividend.data == 1

        new_member_ids = set(form.member_user_ids.data or [])
        new_member_ids.update(admin_user_ids)  # admin 不可移出项目
        new_member_ids.add(current_user.id)
        new_member_ids.add(int(p.leader_user_id))
        try:
            update_policy(p.id, new_member_ids, request.form)
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "warning")
            return redirect(request.path)
        db.session.flush()
        existing = ProjectMember.query.filter_by(project_id=p.id).all()
        existing_ids = {m.user_id for m in existing}
        for m in existing:
            if m.user_id not in new_member_ids:
                db.session.delete(m)
        for uid in new_member_ids:
            if uid not in existing_ids:
                db.session.add(ProjectMember(project_id=p.id, user_id=int(uid)))
        fund_pool = ensure_project_fund_pool(p)
        if not fund_pool.custodian_user_id or int(fund_pool.custodian_user_id) == int(
            old_leader_id or 0
        ):
            fund_pool.custodian_user_id = int(p.leader_user_id)

        _log_project_activity(
            int(p.id),
            "project.update",
            f"编辑项目资料，分配设置 {policy(p.id)}",
        )
        db.session.commit()
        flash("项目已更新", "success")
        return redirect(url_for("main.project_detail", project_id=p.id))

    return render_template(
        "project_form.html",
        form=form,
        is_admin=is_admin(),
        mode="edit",
        project=p,
        parent_candidates=parent_candidates,
        admin_user_ids=admin_user_ids,
        parent_member_ids=parent_member_ids,
        parent_members_map_json=json.dumps(parent_members_map, ensure_ascii=False),
    )


@bp.post("/projects/<int:project_id>/delete")
@login_required
def projects_delete(project_id: int):
    flash("删除流程已升级：请在项目页发起删除申请，由全体普通成员同意或负责人/管理员管理审核后执行删除。", "info")
    return redirect(url_for("main.project_detail", project_id=project_id))


@bp.route("/projects/<int:project_id>/progress", methods=["GET"])
@login_required
def project_progress(project_id: int):
    return redirect(url_for("main.project_logs", project_id=project_id))


@bp.route("/projects/<int:project_id>/logs", methods=["GET"])
@login_required
def project_logs(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if not is_admin() and not _can_view_project(int(current_user.id), project_id):
        flash("无权查看", "danger")
        return redirect(url_for("main.projects_list"))

    log_id = request.args.get("log_id", type=int)
    all_logs = (
        ProjectUpdate.query.options(joinedload(ProjectUpdate.author))
        .filter_by(project_id=p.id)
        .order_by(ProjectUpdate.created_at.desc())
        .all()
    )
    current_log = None
    if log_id:
        current_log = next((l for l in all_logs if l.id == log_id), None)
    elif all_logs:
        current_log = all_logs[0]
    if current_log:
        # Eager load attachments for the selected log
        current_log = ProjectUpdate.query.options(
            joinedload(ProjectUpdate.author), joinedload(ProjectUpdate.attachments)
        ).filter_by(id=current_log.id).first()

    return render_template("project_logs.html",
                          project=p, all_logs=all_logs, current_log=current_log, is_admin=is_admin())


@bp.route("/projects/<int:project_id>/logs/new", methods=["GET", "POST"])
@login_required
def project_logs_new(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not _is_project_member(p.id, current_user.id):
        flash("你不是该项目成员", "danger")
        return redirect(url_for("main.projects_list"))

    form = ProjectUpdateForm()
    if form.validate_on_submit():
        u = ProjectUpdate(
            project_id=p.id,
            title=form.title.data or None,
            body=form.body.data,
            created_by_user_id=current_user.id,
        )
        db.session.add(u)
        db.session.flush()
        n_att = _save_project_update_attachments(u)
        db.session.commit()
        return redirect(url_for("main.project_logs", project_id=p.id, log_id=u.id))

    return render_template("project_logs_new.html", project=p, form=form, is_admin=is_admin())


@bp.post("/projects/<int:project_id>/log-rules/add")
@login_required
def project_log_rule_add(project_id: int):
    """新增/更新一条日志撰写规则（同一个人重复 add 视为改频率）。"""
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not _can_manage_log_rules(p):
        flash("无权限设置日志撰写规则", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    user_id = request.form.get("user_id", type=int)
    day_set = {
        int(d)
        for d in request.form.getlist("weekdays")
        if str(d).strip().isdigit() and 1 <= int(d) <= 7
    }
    member_ids = _project_member_user_ids(p.id)
    if not user_id or int(user_id) not in member_ids:
        flash("请选择该项目的成员", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not day_set:
        flash("请至少选择一个星期（周一~周日）", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    u = db.session.get(User, int(user_id))
    rule = ProjectLogRule.query.filter_by(project_id=p.id, user_id=int(user_id)).first()
    is_new = rule is None
    if rule is None:
        rule = ProjectLogRule(
            project_id=p.id,
            user_id=int(user_id),
            created_by_user_id=current_user.id,
        )
        db.session.add(rule)
    rule.weekdays = weekdays_to_csv(day_set)
    rule.is_active = True

    label = weekdays_label(rule.weekdays)
    _log_project_activity(
        int(p.id),
        "project.log_rule",
        f"{'新增' if is_new else '修改'}日志撰写规则：{(u.username if u else user_id)} → {label}",
    )
    db.session.commit()
    flash(f"已{'添加' if is_new else '更新'}日志撰写规则：{(u.username if u else user_id)} {label}", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.post("/projects/<int:project_id>/log-rules/<int:rule_id>/delete")
@login_required
def project_log_rule_delete(project_id: int, rule_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not _can_manage_log_rules(p):
        flash("无权限设置日志撰写规则", "danger")
        return redirect(url_for("main.project_detail", project_id=p.id))

    rule = db.session.get(ProjectLogRule, rule_id)
    if not rule or int(rule.project_id) != int(p.id):
        flash("规则不存在", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    username = rule.user.username if rule.user else rule.user_id
    db.session.delete(rule)
    _log_project_activity(
        int(p.id), "project.log_rule", f"删除日志撰写规则：{username}"
    )
    db.session.commit()
    flash(f"已删除 {username} 的日志撰写规则", "success")
    return redirect(url_for("main.project_detail", project_id=p.id))


@bp.route("/projects/<int:project_id>/updates", methods=["POST"])
@login_required
def project_update_post(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if not _check_project_not_ended(p):
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not _is_project_member(p.id, current_user.id):
        flash("你不是该项目成员，无法提交进展", "danger")
        return redirect(url_for("main.projects_list"))

    form = ProjectUpdateForm()
    if not form.validate_on_submit():
        flash("进展内容不合法", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    u = ProjectUpdate(
        project_id=p.id,
        title=form.title.data or None,
        body=form.body.data,
        created_by_user_id=current_user.id,
    )
    db.session.add(u)
    db.session.flush()
    n_att = _save_project_update_attachments(u)
    db.session.commit()
    flash("进展已提交", "success")
    return redirect(url_for("main.project_progress", project_id=p.id))


@bp.get("/projects/<int:project_id>")
@login_required
def project_detail(project_id: int):
    p = db.session.get(Project, project_id)
    if not p:
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))

    if not is_admin() and not _can_view_project(int(current_user.id), project_id):
        flash("你不是该项目成员，无权查看。", "danger")
        return redirect(url_for("main.projects_list"))

    # 隐藏关联只影响管理员可见的应收汇总，不授予账目访问权。
    link_summary = project_link_summary(int(p.id))
    is_parent = bool(link_summary.children)
    query_pid_filter = Transaction.project_id == p.id
    fund_project_ids = {int(p.id)}
    ensure_project_fund_pool(p, commit=True)
    can_manage_outsourcing = can_pay_for_project(int(p.id))
    outsourcing_summary = (
        project_outsourcing_summary(
            int(p.id), include_available_expenses=False
        )
        if can_manage_outsourcing
        else None
    )
    approval_user_names = {
        int(user_id): username
        for user_id, username in db.session.query(User.id, User.username).all()
    }
    project_invoices = (
        Invoice.query.filter(
            db.or_(
                Invoice.project_id == int(p.id),
                Invoice.allocations.any(
                    InvoiceAllocation.project_id == int(p.id)
                ),
            )
        ).all()
        if can_manage_outsourcing
        else []
    )
    valid_project_invoices = [
        inv
        for inv in project_invoices
        if inv.status in ("pending", "verified", "red_flushed")
    ]
    project_invoice_summary = {
        "output_total": sum(
            int(inv.total_cents or 0)
            for inv in valid_project_invoices
            if inv.direction == "output"
        ),
        "input_total": sum(
            int(inv.total_cents or 0)
            for inv in valid_project_invoices
            if inv.direction == "input"
        ),
        "input_tax": sum(
            int(inv.tax_amount_cents or 0)
            for inv in valid_project_invoices
            if inv.direction == "input" and inv.is_deductible
        ),
        "pending_count": sum(
            1 for inv in project_invoices if inv.status == "pending"
        ),
    }
    pending_invoice_tx_count = (
        Transaction.query.filter(
            Transaction.project_id == int(p.id),
            Transaction.is_void.is_(False),
            Transaction.invoice_status.in_(["pending_input", "pending_output"]),
        ).count()
        if can_manage_outsourcing
        else 0
    )

    tx_page = request.args.get("tx_page", 1, type=int) or 1
    tx_page = max(tx_page, 1)
    tx_pagination = (
        Transaction.query.options(joinedload(Transaction.attachments), joinedload(Transaction.created_by), joinedload(Transaction.recipient_user))
        .filter(query_pid_filter)
        .filter(Transaction.is_void.is_(False), Transaction.status == "active")
        .order_by(Transaction.occur_date.desc(), Transaction.id.desc())
        .paginate(page=tx_page, per_page=40, error_out=False)
    )
    txs = tx_pagination.items

    pending_txs = (
        Transaction.query.options(joinedload(Transaction.attachments), joinedload(Transaction.created_by), joinedload(Transaction.recipient_user))
        .filter(query_pid_filter)
        .filter(Transaction.is_void.is_(False), Transaction.status == "pending")
        .order_by(Transaction.created_at.desc(), Transaction.id.desc())
        .all()
    )
    vat_links_by_tx = vat_payment_income_links_by_transaction(
        [
            int(tx.id)
            for tx in [*txs, *pending_txs]
            if tx.is_vat_payment
        ]
    )
    open_edit_reqs = (
        TransactionEditRequest.query.filter_by(status="open")
        .join(Transaction, Transaction.id == TransactionEditRequest.transaction_id)
        .filter(query_pid_filter)
        .order_by(TransactionEditRequest.id.desc())
        .all()
    )
    edit_req_by_tx = {r.transaction_id: r for r in open_edit_reqs}
    edit_states = build_approval_states(
        APPROVAL_TX_EDIT, open_edit_reqs
    )
    edit_view_by_tx = {
        int(tid): approval_view(
            edit_states[int(req.id)],
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        for tid, req in edit_req_by_tx.items()
    }
    edit_ready_by_tx = {
        tid: view.all_members_approved
        for tid, view in edit_view_by_tx.items()
    }
    edit_can_execute_by_tx = {
        tid: view.is_approved for tid, view in edit_view_by_tx.items()
    }

    open_delete_reqs = (
        TransactionDeleteRequest.query.filter_by(status="open")
        .join(Transaction, Transaction.id == TransactionDeleteRequest.transaction_id)
        .filter(query_pid_filter)
        .order_by(TransactionDeleteRequest.id.desc())
        .all()
    )
    delete_req_by_tx = {r.transaction_id: r for r in open_delete_reqs}
    delete_states = build_approval_states(
        APPROVAL_TX_DELETE, open_delete_reqs
    )
    delete_view_by_tx = {
        int(tid): approval_view(
            delete_states[int(req.id)],
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        for tid, req in delete_req_by_tx.items()
    }
    delete_ready_by_tx = {
        tid: view.all_members_approved
        for tid, view in delete_view_by_tx.items()
    }
    delete_can_execute_by_tx = {
        tid: view.is_approved for tid, view in delete_view_by_tx.items()
    }

    pending_create_req_by_tx: dict[int, TransactionCreateRequest] = {}
    create_ready_by_tx: dict[int, bool] = {}
    create_can_execute_by_tx: dict[int, bool] = {}
    create_view_by_tx = {}
    if pending_txs:
        pending_ids = [int(t.id) for t in pending_txs]
        open_creqs = (
            TransactionCreateRequest.query.filter(
                TransactionCreateRequest.transaction_id.in_(pending_ids),
                TransactionCreateRequest.status == "open",
            )
            .order_by(TransactionCreateRequest.id.desc())
            .all()
        )
        pending_create_req_by_tx = {int(r.transaction_id): r for r in open_creqs}
        create_states = build_approval_states(
            APPROVAL_TX_CREATE, open_creqs
        )
        create_view_by_tx = {
            int(tid): approval_view(
                create_states[int(req.id)],
                viewer_id=int(current_user.id),
                viewer_is_admin=is_admin(),
                leader_user_id=p.leader_user_id,
                usernames=approval_user_names,
            )
            for tid, req in pending_create_req_by_tx.items()
        }
        create_ready_by_tx = {
            tid: view.all_members_approved
            for tid, view in create_view_by_tx.items()
        }
        create_can_execute_by_tx = {
            tid: view.is_approved
            for tid, view in create_view_by_tx.items()
        }
    adjustments = (
        ProjectExpectedIncomeAdjustment.query.options(joinedload(ProjectExpectedIncomeAdjustment.approvals))
        .filter(ProjectExpectedIncomeAdjustment.project_id == p.id)
        .order_by(ProjectExpectedIncomeAdjustment.created_at.desc())
        .all()
    )
    adjustment_states = build_approval_states(
        APPROVAL_PROJECT_ADJUST,
        [adj for adj in adjustments if adj.status == "pending"],
    )
    adjustment_view_by_id = {
        int(adj.id): approval_view(
            adjustment_states[int(adj.id)],
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        for adj in adjustments
        if adj.status == "pending"
    }
    adjustment_ready_by_id = {
        int(adj.id): adjustment_view_by_id[int(adj.id)].all_members_approved
        for adj in adjustments
        if adj.status == "pending"
    }
    members = (
        db.session.query(User)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .filter(ProjectMember.project_id == p.id)
        .order_by(User.username.asc())
        .all()
    )
    fund_pool_form = FundPoolSettingsForm()
    fund_pool_form.custodian_user_id.choices = [
        (int(u.id), u.username) for u in members
    ]
    fund_pool = ensure_project_fund_pool(p)
    if request.method == "GET":
        fund_pool_form.name.data = fund_pool.name
        fund_pool_form.custodian_user_id.data = int(
            fund_pool.custodian_user_id or p.leader_user_id or 0
        )
    fund_transfer_form = FundTransferForm()
    fund_balances = project_fund_balances(fund_project_ids)
    fund_transfers = (
        FundTransfer.query.options(
            joinedload(FundTransfer.attachments),
            joinedload(FundTransfer.created_by),
            joinedload(FundTransfer.project),
        )
        .filter(
            FundTransfer.project_id.in_(fund_project_ids),
            FundTransfer.is_void.is_(False),
        )
        .order_by(FundTransfer.occur_date.desc(), FundTransfer.id.desc())
        .limit(50)
        .all()
    )
    # 项目人员显示：过滤掉非负责人的管理员（admin不参与实际工作）
    leader_id = int(p.leader_user_id or 0)
    display_members = [u for u in members if u.role != Role.ADMIN.value or u.id == leader_id]
    delete_req = (
        ProjectDeleteRequest.query.filter_by(project_id=p.id, status="open")
        .order_by(ProjectDeleteRequest.id.desc())
        .first()
    )
    delete_view = (
        approval_view_for_request(
            APPROVAL_PROJECT_DELETE,
            delete_req,
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        if delete_req
        else None
    )
    approved_user_ids = set(delete_view.approved_ids) if delete_view else set()
    delete_ready = bool(delete_view and delete_view.all_members_approved)

    received_cents = int(
        db.session.query(db.func.coalesce(db.func.sum(Transaction.amount_cents), 0))
        .filter(
            query_pid_filter,
            Transaction.type == TransactionType.INCOME.value,
            Transaction.settled.is_(True),
            Transaction.is_void.is_(False),
            Transaction.status == "active",
        )
        .scalar()
        or 0
    )
    paid_cents_all = int(
        db.session.query(db.func.coalesce(db.func.sum(expense_cash_expr()), 0))
        .filter(
            query_pid_filter,
            Transaction.type == TransactionType.EXPENSE.value,
            Transaction.settled.is_(True),
            Transaction.is_void.is_(False),
            Transaction.status == "active",
        )
        .scalar()
        or 0
    )
    dividend_expense_cents = int(
        db.session.query(db.func.coalesce(db.func.sum(expense_cash_expr()), 0))
        .filter(
            query_pid_filter,
            Transaction.type == TransactionType.EXPENSE.value,
            Transaction.settled.is_(True),
            Transaction.is_void.is_(False),
            Transaction.status == "active",
            db.func.coalesce(Transaction.note, "").like("[DIVIDEND]%"),
        )
        .scalar()
        or 0
    )
    paid_cents = int(paid_cents_all)
    # 实际已支付的中介费（支出流水，对方=中介费）：算「未收净额」要用它
    broker_paid_cents = int(
        db.session.query(db.func.coalesce(db.func.sum(expense_cash_expr()), 0))
        .filter(
            query_pid_filter,
            Transaction.type == TransactionType.EXPENSE.value,
            Transaction.counterparty == CP_EXPENSE_BROKER,
            Transaction.settled.is_(True),
            Transaction.is_void.is_(False),
            Transaction.status == "active",
        )
        .scalar()
        or 0
    )
    expected_total_cents = int(link_summary.total_receivable_cents)
    income_taxes = []
    project_profit = project_profit_row(p, income_taxes=income_taxes)
    project_tax = project_tax_position(p, project_profit=project_profit)
    plan = settlement(p, project_tax, fund_balances, outsourcing_summary)
    public_distributable_cents = plan.public
    pool_distributable_cents = plan.pool
    public_tax_shortfall_cents = max(0, plan.tax-fund_balances.public_cents)
    equal_distribution = equal_cash_distribution_estimate(
        plan.members, plan.public, plan.pool, plan.due,
    )
    finance = build_project_finance(
        p,
        expected_total_cents=expected_total_cents,
        received_settled_income_bank_cents=int(received_cents),
        broker_paid_cents=broker_paid_cents,
    )
    balance_after_by_tx_id = running_settled_cash_balance_by_transaction_id(p.id)
    expected_net_cents = finance["expected_net_cents"]
    received_net_cents = finance["received_net_cents"]
    remaining_gross_cents = finance["remaining_gross_cents"]
    remaining_net_cents = finance["remaining_net_cents"]
    remaining_net_cash_cents = finance["remaining_net_cash_cents"]
    broker_unpaid_cents = finance["broker_unpaid_cents"]
    broker_fee_expected_total_cents = finance["broker_fee_expected_total_cents"]
    broker_estimated_cents = finance["broker_estimated_on_received_cents"]
    if is_parent:
        remaining_gross_cents = int(link_summary.total_outstanding_cents)
        remaining_net_cash_cents = max(
            remaining_gross_cents - int(broker_unpaid_cents), 0
        )

    profit_realized_cents = int(received_net_cents) - int(paid_cents)
    profit_if_fully_collected_cents = int(expected_net_cents) - int(paid_cents)
    # 分红口径统一走 dividends.dividend_metrics（唯一实现）
    dm = dividend_metrics(p.id, received_net_cents=int(received_net_cents))
    dividend_base_cents = dm.base_cents
    dividend_paid_total_cents = dm.paid_cents
    dividend_remaining_cents = dm.remaining_cents
    dividend_rows = (
        ProjectDividendDistribution.query.filter_by(project_id=p.id)
        .order_by(ProjectDividendDistribution.created_at.desc())
        .limit(20)
        .all()
    )

    # Dividend recipients dropdown (project members first, exclude admin)
    admin_ids = _admin_user_ids()
    member_options = [(f"u:{u.id}", f"{u.username}") for u in members if u.id not in admin_ids]
    saved_names = (
        ProjectDividendRecipient.query.filter_by(project_id=p.id)
        .order_by(ProjectDividendRecipient.name.asc())
        .all()
    )
    name_options = [(f"n:{r.name}", r.name) for r in saved_names]

    leader = db.session.get(User, int(p.leader_user_id)) if p.leader_user_id else None

    today = date.today()
    start_d = p.planned_start_date or today
    end_d = p.planned_end_date or start_d
    days_total = max((end_d - start_d).days, 0) + 1
    if today <= start_d:
        days_elapsed = 0
    elif today >= end_d:
        days_elapsed = days_total
    else:
        days_elapsed = (today - start_d).days + 1
    progress_pct = int((Decimal(days_elapsed) / Decimal(days_total) * Decimal("100")).quantize(Decimal("1"))) if days_total > 0 else 0
    progress_pct = max(0, min(100, progress_pct))
    days_left = (end_d - today).days
    overdue_days = max(0, (today - end_d).days)

    end_change_req = _open_project_end_date_change_request(p.id)
    end_change_view = (
        approval_view_for_request(
            APPROVAL_PROJECT_END_DATE,
            end_change_req,
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        if end_change_req
        else None
    )
    end_change_approved_ids = (
        set(end_change_view.approved_ids) if end_change_view else set()
    )
    end_change_ready = bool(
        end_change_view and end_change_view.all_members_approved
    )
    end_change_can_execute = bool(
        end_change_view and end_change_view.is_approved
    )
    delete_can_execute = bool(delete_view and delete_view.is_approved)

    end_change_form = ProjectEndDateChangeForm()
    if end_change_req and request.method == "GET":
        end_change_form.new_end_date.data = end_change_req.new_end_date

    # 终止项目申请
    end_req = _open_project_end_request(p.id)
    end_view = (
        approval_view_for_request(
            APPROVAL_PROJECT_END,
            end_req,
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        if end_req
        else None
    )
    end_approved_ids = set(end_view.approved_ids) if end_view else set()
    end_ready = bool(end_view and end_view.all_members_approved)
    end_can_execute = bool(end_view and end_view.is_approved)

    # 复活项目申请
    end_revive_req = (
        ProjectReviveRequest.query.filter_by(project_id=p.id, status="open")
        .order_by(ProjectReviveRequest.id.desc())
        .first()
    )
    end_revive_view = (
        approval_view_for_request(
            APPROVAL_PROJECT_REVIVE,
            end_revive_req,
            viewer_id=int(current_user.id),
            viewer_is_admin=is_admin(),
            leader_user_id=p.leader_user_id,
            usernames=approval_user_names,
        )
        if end_revive_req
        else None
    )
    end_revive_ready = bool(
        end_revive_view and end_revive_view.all_members_approved
    )

    project_updates = (
        ProjectUpdate.query.options(joinedload(ProjectUpdate.attachments), joinedload(ProjectUpdate.author))
        .filter_by(project_id=p.id)
        .order_by(ProjectUpdate.created_at.desc())
        .limit(50)
        .all()
    )
    update_form = ProjectUpdateForm()
    dividend_form = ProjectDividendForm()
    dividend_form.recipient_key.choices = [("", "（请选择）")] + member_options + name_options

    activity_logs_query = ProjectActivityLog.query.options(
        joinedload(ProjectActivityLog.actor)
    ).filter(ProjectActivityLog.project_id == p.id)
    if not can_manage_outsourcing:
        activity_logs_query = activity_logs_query.filter(
            ~ProjectActivityLog.action.like("outsourcing.%"),
            ~ProjectActivityLog.action.like("invoice.%"),
        )
    activity_logs = (
        activity_logs_query.order_by(ProjectActivityLog.created_at.desc())
        .limit(200)
        .all()
    )

    # 构建用户ID→名称映射（用于显示项目人员姓名）
    user_name_map = approval_user_names

    child_visible_ids = {
        int(row.child.id)
        for row in link_summary.children
        if is_admin() or _is_project_member(int(row.child.id), int(current_user.id))
    }
    project_is_open = p.status == "open"
    project_is_settling = p.status in ("completed", "terminated", "ended")
    project_is_closed = p.status == "closed"
    closure_check = (
        project_closure_check(p)
        if project_is_settling and is_admin()
        else None
    )

    return render_template(
        "project_detail.html",
        project=p,
        project_status_label=project_status_label(p.status),
        project_is_open=project_is_open,
        project_is_settling=project_is_settling,
        project_is_closed=project_is_closed,
        closure_check=closure_check,
        leader=leader,
        today=today,
        child_visible_ids=child_visible_ids,
        is_parent=is_parent,
        days_total=int(days_total),
        days_elapsed=int(days_elapsed),
        days_left=int(days_left),
        overdue_days=int(overdue_days),
        progress_pct=int(progress_pct),
        end_change_req=end_change_req,
        end_change_approved_ids=end_change_approved_ids,
        end_change_ready=end_change_ready,
        end_change_can_execute=end_change_can_execute,
        end_change_view=end_change_view,
        end_change_form=end_change_form,
        end_req=end_req,
        end_approved_ids=end_approved_ids,
        end_ready=end_ready,
        end_can_execute=end_can_execute,
        end_view=end_view,
        end_revive_req=end_revive_req,
        end_revive_ready=end_revive_ready,
        end_revive_view=end_revive_view,
        project_updates=project_updates,
        update_form=update_form,
        log_rule_rows=[
            {"rule": r, "label": weekdays_label(r.weekdays)}
            for r in rules_for_project(int(p.id))
        ],
        log_rule_members=display_members,
        weekday_options=[(d, WEEKDAY_LABELS[d]) for d in range(1, 8)],
        can_manage_log_rules=_can_manage_log_rules(p),
        transactions=txs,
        vat_links_by_tx=vat_links_by_tx,
        pending_transactions=pending_txs,
        create_req_by_tx=pending_create_req_by_tx,
        create_ready_by_tx=create_ready_by_tx,
        create_can_execute_by_tx=create_can_execute_by_tx,
        create_view_by_tx=create_view_by_tx,
        edit_req_by_tx=edit_req_by_tx,
        edit_ready_by_tx=edit_ready_by_tx,
        edit_can_execute_by_tx=edit_can_execute_by_tx,
        edit_view_by_tx=edit_view_by_tx,
        delete_req_by_tx=delete_req_by_tx,
        delete_ready_by_tx=delete_ready_by_tx,
        delete_can_execute_by_tx=delete_can_execute_by_tx,
        delete_view_by_tx=delete_view_by_tx,
        user_name_map=user_name_map,
        adjustments=adjustments,
        adjustment_ready_by_id=adjustment_ready_by_id,
        adjustment_view_by_id=adjustment_view_by_id,
        members=members,
        display_members=display_members,
        delete_req=delete_req,
        approved_user_ids=approved_user_ids,
        approval_required_count=(
            delete_view.total_count if delete_view else 0
        ),
        delete_ready=delete_ready,
        delete_can_execute=delete_can_execute,
        delete_view=delete_view,
        received_cents=int(received_cents),
        paid_cents=int(paid_cents),
        vat_payment_cash_cents=int(
            project_profit.paid_vat_cents
            + project_profit.paid_surtax_cents
        ),
        other_cash_paid_cents=max(
            int(paid_cents)
            - int(project_profit.gross_cost_cents)
            - int(project_profit.paid_vat_cents)
            - int(project_profit.paid_surtax_cents),
            0,
        ),
        expected_total_cents=int(expected_total_cents),
        expected_net_cents=int(expected_net_cents),
        received_net_cents=int(received_net_cents),
        remaining_gross_cents=int(remaining_gross_cents),
        remaining_net_cents=int(remaining_net_cents),
        remaining_net_cash_cents=int(remaining_net_cash_cents),
        broker_unpaid_cents=int(broker_unpaid_cents),
        broker_fee_expected_total_cents=int(broker_fee_expected_total_cents),
        broker_estimated_cents=int(broker_estimated_cents),
        broker_paid_cents=int(broker_paid_cents),
        finance=finance,
        project_profit=project_profit,
        project_tax=project_tax,
        reserve_detail=_reserve_detail(p, project_profit, project_tax, income_taxes),
        plan=plan, equal_distribution=equal_distribution,
        public_distributable_cents=int(public_distributable_cents),
        pool_distributable_cents=int(pool_distributable_cents),
        cash_distribution_total_cents=int(
            public_distributable_cents + pool_distributable_cents
        ),
        public_tax_shortfall_cents=int(public_tax_shortfall_cents),
        balance_after_by_tx_id=balance_after_by_tx_id,
        profit_realized_cents=int(profit_realized_cents),
        profit_if_fully_collected_cents=int(profit_if_fully_collected_cents),
        dividend_base_cents=int(dividend_base_cents),
        dividend_paid_total_cents=int(dividend_paid_total_cents),
        dividend_remaining_cents=int(dividend_remaining_cents),
        dividend_rows=dividend_rows,
        dividend_form=dividend_form,
        dividend_expense_cents=int(dividend_expense_cents),
        tx_pagination=tx_pagination,
        activity_logs=activity_logs,
        fund_pool=fund_pool,
        fund_pool_form=fund_pool_form,
        fund_transfer_form=fund_transfer_form,
        fund_transfers=fund_transfers,
        link_summary=link_summary,
        public_balance_cents=int(fund_balances.public_cents),
        pool_balance_cents=int(fund_balances.pool_cents),
        available_fund_cents=int(fund_balances.total_cents),
        tax_reserve_cents=int(project_tax.total_reserve_cents),
        available_after_tax_cents=int(
            fund_balances.total_cents - project_tax.total_reserve_cents
        ),
        can_manage_fund_pool=can_pay_for_project(int(p.id)),
        can_manage_outsourcing=can_manage_outsourcing,
        outsourcing_summary=outsourcing_summary,
        project_invoice_summary=project_invoice_summary,
        pending_invoice_tx_count=pending_invoice_tx_count,
        fund_account_label=fund_account_label,
        is_admin=is_admin(),
    )

