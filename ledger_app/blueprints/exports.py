"""exports.py：路由实现（原 routes.py 拆分而来，URL/行为不变）。"""
from ..services.sharing import settlement
from ._common import *  # noqa: F401,F403

from ..services.payments import PAYMENT_LABELS, pending_amount_by_project



@bp.get("/search")
@login_required
def search():
    """全局搜索：流水（备注/对方/收款人/发起人/金额/编号）、凭证文件名、项目名。"""
    q_text = (request.args.get("q") or "").strip()
    txs: list = []
    att_txs: list = []
    projects: list = []
    if q_text:
        like = f"%{q_text}%"
        try:
            amount_cents = yuan_to_cents(
                Decimal(q_text.replace(",", "").replace("¥", "").replace("元", "").strip())
            )
        except Exception:
            amount_cents = None

        conds = [
            db.func.coalesce(Transaction.note, "").like(like),
            db.func.coalesce(Transaction.counterparty, "").like(like),
            Transaction.id == (int(q_text) if q_text.isdigit() else -1),
        ]
        if amount_cents and amount_cents > 0:
            conds.extend([Transaction.amount_cents == amount_cents,Transaction.paid_amount_cents == amount_cents])
        member_ids = db.session.query(User.id).filter(User.username.like(like))
        conds.append(Transaction.recipient_user_id.in_(member_ids))
        conds.append(Transaction.created_by_user_id.in_(member_ids))

        base = Transaction.query.options(
            joinedload(Transaction.project), joinedload(Transaction.recipient_user)
        ).filter(Transaction.project_id.isnot(None), db.or_(*conds))
        base = _apply_transaction_project_access_filter(base)
        txs = base.order_by(Transaction.occur_date.desc(), Transaction.id.desc()).limit(100).all()

        att_ids = [
            int(r[0])
            for r in db.session.query(Attachment.transaction_id)
            .filter(Attachment.filename.like(like))
            .limit(200)
            .all()
        ]
        if att_ids:
            aq = Transaction.query.options(
                joinedload(Transaction.project), joinedload(Transaction.attachments)
            ).filter(Transaction.id.in_(att_ids))
            aq = _apply_transaction_project_access_filter(aq)
            att_txs = aq.order_by(Transaction.occur_date.desc(), Transaction.id.desc()).limit(50).all()

        projects = (
            _accessible_projects_query()
            .filter(Project.name.like(like))
            .order_by(Project.id.desc())
            .limit(50)
            .all()
        )

    return render_template(
        "search.html",
        q=q_text,
        transactions=txs,
        attachment_transactions=att_txs,
        projects=projects,
        total=len(txs) + len(att_txs) + len(projects),
        is_admin=is_admin(),
    )


@bp.get("/export/transactions.csv")
@login_required
def export_transactions_csv():
    """导出流水（含作废/待审，用「状态」列区分），权限与列表页一致。"""
    q = Transaction.query.options(
        joinedload(Transaction.project), joinedload(Transaction.created_by)
    ).filter(Transaction.project_id.isnot(None))
    q = _apply_transaction_project_access_filter(q)

    project_id = request.args.get("project_id", type=int)
    if project_id:
        if not is_admin() and not _is_project_member(project_id, current_user.id):
            flash("你不是该项目成员，无权导出该项目", "danger")
            return redirect(url_for("main.transactions_list"))
        q = q.filter(Transaction.project_id == project_id)
    if request.args.get("listed"):
        from ..services.ledger_view import filtered
        q = filtered(q.filter(Transaction.is_void.is_(False), Transaction.status=="active"), request.args)
    start_d, end_d = _export_date_range()
    if start_d:
        q = q.filter(Transaction.occur_date >= start_d)
    if end_d:
        q = q.filter(Transaction.occur_date <= end_d)

    txs = q.order_by(Transaction.occur_date.asc(), Transaction.id.asc()).all()
    rows = []
    for t in txs:
        if t.is_void:
            status = "已作废"
        elif t.status == "pending":
            status = "待审核"
        else:
            status = "已生效"
        rows.append(
            [
                str(t.occur_date),
                (t.project.name if t.project else ""),
                "收入" if t.type == TransactionType.INCOME.value else "支出",
                "%.2f" % (int(t.amount_cents or 0) / 100),
                "%.2f" % ((t.paid_amount_cents if t.paid_amount_cents is not None else t.amount_cents)/100) if t.settled else "",
                ("已付款" if t.settled else "未付款") if t.type=="expense" else ("已到账" if t.settled else "未到账"),
                status,
                t.counterparty or "",
                (t.recipient_user.username if t.recipient_user else ""),
                (t.created_by.username if t.created_by else ""),
                t.note or "",
                str(len(t.attachments)) if t.attachments else "0",
                fund_account_label(t.fund_account),
            ]
        )
    header = [
        "日期", "项目", "类型", "金额(元)", "实收实付(元)", "结算", "状态",
        "对方", "项目人员", "发起人", "备注", "凭证数", "资金账户",
    ]
    return _csv_response(header, rows, f"transactions-{date.today():%Y%m%d}.csv")


@bp.get("/export/projects.csv")
@login_required
def export_projects_csv():
    """导出项目财务汇总（口径与项目详情页/仪表盘一致）。"""
    projects = _accessible_projects_query().order_by(Project.id.asc()).all()
    broker_paid = {
        int(pid): int(total or 0)
        for pid, total in (
            db.session.query(
                Transaction.project_id,
                db.func.coalesce(db.func.sum(expense_cash_expr()), 0),
            )
            .filter(
                Transaction.type == TransactionType.EXPENSE.value,
                Transaction.counterparty == CP_EXPENSE_BROKER,
                Transaction.settled.is_(True),
                Transaction.is_void.is_(False),
                Transaction.status == "active",
                Transaction.project_id.isnot(None),
            )
            .group_by(Transaction.project_id)
            .all()
        )
    }

    rows = []
    pay_unpaid = pending_amount_by_project(expense=True)
    receipt_pending = pending_amount_by_project(expense=False)
    for p in projects:

        def _sum(*filters) -> int:
            return int(
                db.session.query(db.func.coalesce(db.func.sum(Transaction.amount_cents), 0))
                .filter(*filters)
                .scalar()
                or 0
            )

        base = [Transaction.project_id == p.id, Transaction.is_void.is_(False), Transaction.status == "active"]
        received = _sum(*base, Transaction.type == TransactionType.INCOME.value, Transaction.settled.is_(True))
        expense = int(
            db.session.query(
                db.func.coalesce(db.func.sum(expense_cash_expr()), 0)
            )
            .filter(
                *base,
                Transaction.type == TransactionType.EXPENSE.value,
                Transaction.settled.is_(True),
            )
            .scalar()
            or 0
        )
        link_summary = project_link_summary(int(p.id))
        expected_total = int(link_summary.base_receivable_cents)
        fin = build_project_finance(
            p,
            expected_total_cents=expected_total,
            received_settled_income_bank_cents=received,
            broker_paid_cents=broker_paid.get(int(p.id), 0),
        )
        dm = dividend_metrics(int(p.id), received_net_cents=fin["received_net_cents"])
        rows.append(
            [
                p.name,
                project_status_label(p.status),
                "%.2f" % (expected_total / 100),
                "%.2f" % (fin["broker_fee_expected_total_cents"] / 100),
                "%.2f" % (fin["expected_net_cents"] / 100),
                "%.2f" % (fin["received_bank_income_cents"] / 100),
                "%.2f" % (broker_paid.get(int(p.id), 0) / 100),
                "%.2f" % (fin["broker_unpaid_cents"] / 100),
                "%.2f" % (fin["remaining_gross_cents"] / 100),
                "%.2f" % (fin["remaining_net_cash_cents"] / 100),
                "%.2f" % (expense / 100),
                "%.2f" % ((received - expense - fin["broker_unpaid_cents"]) / 100),
                "%.2f" % (dm.paid_cents / 100),
                "%.2f" % (settlement(p).safe / 100),
                "%.2f" % (pay_unpaid.get(int(p.id), 0) / 100),
                "%.2f" % (receipt_pending.get(int(p.id), 0) / 100),
                "%.2f" % (link_summary.total_receivable_cents / 100),
                "%.2f" % (link_summary.total_received_cents / 100),
            ]
        )
    header = [
        "项目", "状态", "应收(含介绍费)", "介绍费", "我方净应收", "已收",
        "已付中介费", "还欠中介费", "剩余应收", "未收净额(我方)",
        "支出", "收支结余扣未付中介费", "已分红", "剩余可分红",
        "待打款", "待补回单", "含直接关联应收（勿累加）", "含直接关联已收（勿累加）",
    ]
    return _csv_response(header, rows, f"projects-{date.today():%Y%m%d}.csv")


@bp.get("/export/payments.csv")
@login_required
def export_payments_csv():
    """付款台账：申请 → 审批 → 打款 → 回单 全链路。"""
    q = Transaction.query.options(
        joinedload(Transaction.project),
        joinedload(Transaction.created_by),
        joinedload(Transaction.paid_by),
        joinedload(Transaction.attachments),
    ).filter(
        Transaction.project_id.isnot(None),
        Transaction.payment_status.isnot(None),
    )
    q = _apply_transaction_project_access_filter(q)
    rows = []
    for tx in q.order_by(Transaction.created_at.desc(), Transaction.id.desc()).all():
        rows.append(
            [
                tx.project.name if tx.project else "",
                "收入" if tx.type == TransactionType.INCOME.value else "支出",
                tx.counterparty or "",
                "%.2f" % (int(tx.amount_cents or 0) / 100),
                PAYMENT_LABELS.get(tx.payment_status, tx.payment_status or ""),
                "%.2f" % ((int(tx.paid_amount_cents) if tx.paid_amount_cents is not None else 0) / 100),
                tx.payment_method or "",
                tx.paid_at.strftime("%Y-%m-%d %H:%M") if tx.paid_at else "",
                tx.paid_by.username if tx.paid_by else "",
                tx.closed_at.strftime("%Y-%m-%d %H:%M") if tx.closed_at else "",
                str(len(tx.attachments)),
                tx.created_by.username if tx.created_by else "",
                tx.created_at.strftime("%Y-%m-%d %H:%M") if tx.created_at else "",
                (tx.reject_reason or ""),
                (tx.note or "").replace("\n", " "),
            ]
        )
    header = [
        "项目", "类型", "用途/对方", "申请金额", "闭环状态", "实付金额",
        "付款方式", "付款时间", "付款人", "闭环时间", "回单数",
        "报销人", "申请时间", "驳回原因", "备注",
    ]
    return _csv_response(header, rows, f"payments-{date.today():%Y%m%d}.csv")


@bp.get("/earnings")
@login_required
def personal_earnings():
    from ..services.companies import accessible_companies
    from ..services.projects import is_project_settling
    from ..models import SettlementConfirmation
    companies = accessible_companies()
    selected = request.args.get("company_id",type=int)
    scope = [c for c in companies if not selected or selected==c.id]
    allowed = Project.company_id.in_([c.id for c in scope])
    if any(c.is_default for c in scope):
        allowed = db.or_(allowed, Project.company_id.is_(None))
    admin = is_admin()
    target = request.args.get("user_id",type=int) if admin else current_user.id
    legacy_range = any(k in request.args for k in ("start","end","all","include_open"))
    basis = request.args.get("basis","ended" if legacy_range else "paid")
    view = request.args.get("view","actual")
    start,end = _earnings_range_from_request(request.args)
    include_open = request.args.get("include_open")=="1"
    users = User.query.filter(User.is_active.is_(True), User.role!=Role.ADMIN.value,
                              User.username!="admin")
    if not admin:
        users = users.filter(User.id==current_user.id)
    people = users.order_by(User.username).all()
    rows = []
    plans = {}
    opened = set()
    for u in people:
        if target and u.id!=target:
            continue
        totals, months, entries = {}, {}, []
        def record(project, when, amount, kind, txid):
            if basis=="ended":
                if project.ended_at is None:
                    if not include_open:
                        return
                    opened.add(project.id)
                    day = None
                else:
                    day = (project.ended_at+TZ_OFFSET).date()
            else:
                day = when
            if day and ((start and day<start) or (end and day>end)):
                return
            bucket=totals.setdefault(project.id,dict(project_name=project.name,payment=0,dividend=0,details=[]))
            bucket[kind]+=amount
            bucket["details"].append((when,txid,amount))
            month=when.strftime("%Y-%m")
            months[month]=months.get(month,0)+amount
        tx=Transaction
        payments = (db.session.query(tx,Project).join(Project,Project.id==tx.project_id)
            .filter(allowed,tx.recipient_user_id==u.id,tx.status=="active",tx.is_void.is_(False),
                    tx.settled.is_(True),tx.type=="expense"))
        for t,p in payments:
            day=(t.paid_at+TZ_OFFSET).date() if t.paid_at else t.occur_date
            record(p,day,t.paid_amount_cents if t.paid_amount_cents is not None else t.amount_cents,"payment",t.id)
        d=ProjectDividendDistribution
        dividends=(db.session.query(d,Project,tx).select_from(d).join(Project,Project.id==d.project_id)
                   .outerjoin(tx,tx.id==d.transaction_id).filter(allowed,d.recipient_user_id==u.id,
                   db.or_(d.transaction_id.is_(None),db.and_(tx.is_void.is_(False),tx.status=="active",tx.settled.is_(True)))))
        for item,p,t in dividends:
            when=(t.paid_at if t and t.paid_at else item.created_at)
            record(p,(when+TZ_OFFSET).date(),item.amount_cents,"dividend",item.transaction_id)
        if view in ("expected","due"):
            for p in Project.query.join(ProjectMember,ProjectMember.project_id==Project.id).filter(
                    allowed,ProjectMember.user_id==u.id,Project.can_dividend.is_(True),Project.status!="closed"):
                if p.id not in plans:
                    plans[p.id]=(settlement(p), SettlementConfirmation.query.filter_by(project_id=p.id)
                                 .order_by(SettlementConfirmation.id.desc()).first())
                plan,confirmed=plans[p.id]
                paid=plan.paid.get(u.id,0)
                if view=="due":
                    if not confirmed or not is_project_settling(p) or str(u.id) not in confirmed.targets:
                        continue
                    amount=confirmed.targets[str(u.id)]
                else:
                    if u.id not in plan.targets:
                        continue
                    amount=plan.targets[u.id]
                entries.append(dict(name=p.name,amount=amount,paid=paid,left=max(0,amount-paid)))
        pd=list(totals.values())
        tp=sum(r["payment"] for r in pd)
        td=sum(r["dividend"] for r in pd)
        rows.append(dict(user=u,projects=pd,total_payment=tp,total_dividend=td,grand_total=tp+td,
                         entries=entries,months=sorted(months.items()),peak=max([1,*months.values()])))
    return render_template("personal_earnings.html",rows=rows,people=people,is_admin=admin,
        start=start.isoformat() if start else "", end=end.isoformat() if end else "",
        ranged=bool(start or end), include_open_projects=include_open,
        included_open_project_count=len(opened), selected_user_id=target,view=view,basis=basis,
        selected_company=selected, companies=companies)
