"""dividend_routes.py：路由实现（原 routes.py 拆分而来，URL/行为不变）。"""
from ..services.sharing import settlement
from ..services.companies import project_in_active_company
from ._common import *  # noqa: F401,F403


def _can_manage_dividend(project) -> bool:
    """管理员或本项目负责人可以办理预领、确认目标与分红。"""
    return is_admin() or int(project.leader_user_id or 0) == int(current_user.id)


@bp.route("/projects/<int:project_id>/dividend", methods=["GET"])
@login_required
def project_dividend_page(project_id: int):
    p = db.session.get(Project, project_id)
    if not p or not project_in_active_company(p):
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if not _can_manage_dividend(p):
        flash("无权限", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))

    if p.status != "open" and not is_project_settling(p):
        flash("当前状态不能结算", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not p.can_dividend:
        flash("该项目未启用独立分红", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    # 计算分红数据
    received_cents = int(
        db.session.query(db.func.coalesce(db.func.sum(Transaction.amount_cents), 0))
        .filter(Transaction.project_id == p.id, Transaction.type == TransactionType.INCOME.value,
                Transaction.settled.is_(True), Transaction.is_void.is_(False), Transaction.status == "active")
        .scalar() or 0
    )
    exp_total = project_expected_total_cents(p.id)
    fin = build_project_finance(p, expected_total_cents=exp_total, received_settled_income_bank_cents=received_cents)
    received_net = fin["received_net_cents"]
    # 分红口径统一走 dividends.dividend_metrics（唯一实现）
    dm = dividend_metrics(p.id, received_net_cents=int(received_net))

    # 分红对象：排除 admin 的项目成员
    plan = settlement(p)
    members = plan.members

    form = ProjectDividendForm()
    member_options = [(f"u:{u.id}", f"{u.username}") for u in members]
    form.recipient_key.choices = [("", "（请选择成员）")] + member_options

    form_data = {
        "project": p,
        "received_net_cents": received_net,
        "paid_cents_excl_div": dm.paid_excl_dividend_cents,
        "dividend_base_cents": dm.base_cents,
        "dividend_paid_cents": dm.paid_cents,
        "dividend_remaining_cents": plan.safe,
        "members": members, "plan": plan,
        "form": form,
    }
    return render_template("project_dividend.html", **form_data, is_admin=is_admin())


@bp.post("/projects/<int:project_id>/dividend")
@login_required
def project_dividend_post(project_id: int):
    p = db.session.get(Project, project_id)
    if not p or not project_in_active_company(p):
        flash("项目不存在", "warning")
        return redirect(url_for("main.projects_list"))
    if not _can_manage_dividend(p):
        flash("无权限", "danger")
        return redirect(url_for("main.project_detail", project_id=project_id))

    if p.status != "open" and not is_project_settling(p):
        flash("当前状态不能结算", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))
    if not p.can_dividend:
        flash("该项目未启用独立分红", "warning")
        return redirect(url_for("main.project_detail", project_id=p.id))

    if request.form.get("action") == "confirm_targets":
        from ..models import SettlementConfirmation
        plan = settlement(p)
        if is_project_settling(p) and plan.weights:
            targets = {str(k): plan.paid.get(k,0)+v for k,v in plan.due.items()}
            db.session.add(SettlementConfirmation(project_id=p.id, targets=targets,
                                                  confirmed_by=current_user.id))
            _log_project_activity(p.id, "dividend.confirm", f"确认累计应得（分） {targets}")
            db.session.commit()
            flash("已确认本次结算目标，尚未登记付款", "success")
        return redirect(request.path)
    advance = p.status == "open"
    if advance and request.form.get("advance") != "yes":
        flash("进行中项目请明确确认预领", "warning")
        return redirect(request.path)
    # 串行化同项目结算，随后重新读取可用额度。
    Project.query.filter_by(id=p.id).update({Project.name: Project.name}, synchronize_session=False)
    db.session.refresh(p)
    if not p.can_dividend or (p.status == "open") != advance or (not advance and not is_project_settling(p)):
        db.session.rollback()
        return redirect(request.path)

    plan = settlement(p)
    members = plan.members

    # 读取前端提交的金额（amount_<user_id>）
    dividend_items = []
    total_amt = 0
    for u in members:
        key = f"amount_{u.id}"
        raw = request.form.get(key, "").strip()
        if raw:
            try:
                amt_cents = yuan_to_cents(raw)
                if amt_cents < 0:
                    raise ValueError
            except Exception:
                flash("分配金额无效", "warning")
                return redirect(request.path)
            if amt_cents > 0:
                dividend_items.append((u, amt_cents))
                total_amt += amt_cents

    if not dividend_items:
        flash("请至少填写一个成员的分红金额", "warning")
        return redirect(url_for("main.project_dividend_page", project_id=p.id))

    div_remaining = plan.safe

    if total_amt > div_remaining:
        flash(f"分红总额超出剩余可分红额度（剩余 ¥{format_cents(div_remaining)}）", "danger")
        return redirect(url_for("main.project_dividend_page", project_id=p.id))

    account = request.form.get("fund_account", "public")
    balances = {"public":plan.funds.public_cents, "pool":plan.funds.pool_cents}
    if account not in balances or total_amt > balances[account]:
        flash("所选账户余额不足，请核对账户或分笔支付", "warning")
        return redirect(request.path)
    label = "阶段预领" if advance else "批量分红"

    # 创建一笔聚合支出流水
    tx = Transaction(
        project_id=p.id,
        company_id=int(p.company_id) if p.company_id else active_company_id(),
        type=TransactionType.EXPENSE.value,
        amount_cents=int(total_amt),
        occur_date=date.today(),
        settled=True,
        fund_account=account, counterparty=label,
        note=f"[DIVIDEND] {label}给 {len(dividend_items)} 人",
        created_by_user_id=current_user.id,
    )
    db.session.add(tx)
    db.session.flush()
    attached_count = _save_transaction_attachments(tx)

    for u, amt in dividend_items:
        db.session.add(ProjectDividendDistribution(
            transaction_id=tx.id,
            project_id=p.id,
            company_id=int(p.company_id) if p.company_id else active_company_id(),
            recipient_user_id=u.id, recipient_name=u.username,
            amount_cents=int(amt), created_by_user_id=current_user.id,
        ))

    member_names = "、".join(u.username for u, _ in dividend_items)
    _log_project_activity(
        int(p.id), "dividend.payout",
        f"{label} {account} ¥{format_cents(int(total_amt))} → {member_names}",
        detail=(
            f"transaction_id={tx.id}；凭证 {attached_count} 个"
            if attached_count
            else f"transaction_id={tx.id}"
        ),
    )
    db.session.commit()
    message = f"{label}完成：¥{format_cents(int(total_amt))} 分给 {len(dividend_items)} 人"
    if attached_count:
        message += f"，已上传 {attached_count} 个凭证"
    flash(message, "success")
    return redirect(url_for("main.project_dividend_page", project_id=p.id))

