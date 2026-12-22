"""项目现金、预留和累计收益分配。金额一律为分。"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from ..extensions import db
from ..models import (ProjectSharing, ProjectMember, ProjectDividendDistribution,
                      Transaction, User, Role)
from .fund_pool import project_fund_balances
from .outsourcing import project_outsourcing_summary
from .taxes import project_tax_position
from .company_finance import project_profit_row


def policy(pid):
    rule = db.session.get(ProjectSharing, pid) if pid else None
    return dict(mode=rule.mode, weights=rule.weights) if rule else dict(mode="equal", weights={})


def update_policy(pid, ids, data):
    mode = data.get("share_mode")
    if not mode:
        return
    if mode not in ("equal", "custom"):
        raise ValueError("分配模式无效")
    weights = {}
    for user in User.query.filter(User.id.in_(ids)).all():
        if user.role == Role.ADMIN.value or user.username.lower() == "admin":
            continue
        key = str(user.id)
        if data.get("skip_"+key):
            weights[key] = 0
        elif mode == "equal":
            weights[key] = 1
        else:
            try:
                n = Decimal(data.get("ratio_"+key) or "0") * 100
                if not n.is_finite() or not 0 < n <= 10000 or n != int(n):
                    raise ValueError
                weights[key] = int(n)
            except (InvalidOperation, ValueError):
                raise ValueError("参与人比例须大于零，最多两位小数")
    if mode == "custom" and sum(weights.values()) != 10000:
        raise ValueError("自定义比例合计必须为 100%")
    db.session.merge(ProjectSharing(project_id=pid, mode=mode, weights=weights))


def split(amount, weights):
    """最大余数法，按稳定的成员顺序补分。"""
    total = sum(weights.values())
    if not total:
        return {}
    out = {k: amount*w//total for k,w in weights.items()}
    order = sorted(weights, key=lambda k: -(amount*weights[k] % total))
    for k in order[:amount-sum(out.values())]:
        out[k] += 1
    return out


def paid_by_member(pid):
    d = ProjectDividendDistribution
    return dict(db.session.query(d.recipient_user_id, db.func.sum(d.amount_cents))
                .outerjoin(Transaction, Transaction.id == d.transaction_id)
                .filter(d.project_id == pid, db.or_(d.transaction_id.is_(None),
                       db.and_(Transaction.status == "active", Transaction.settled.is_(True),
                               Transaction.is_void.is_(False))))
                .group_by(d.recipient_user_id).all())


@dataclass
class Settlement:
    members: list
    weights: dict
    paid: dict
    due: dict
    public: int
    pool: int
    safe: int
    reserve: int
    tax: int
    funds: object
    outsourcing: object
    shortfall: int
    targets: dict


def settlement(p, tax=None, funds=None, outsourcing=None):
    funds = funds or project_fund_balances({p.id})
    tax = tax or project_tax_position(p, project_profit=project_profit_row(p))
    outsourcing = outsourcing or project_outsourcing_summary(p.id, include_available_expenses=False)
    # 转款申请未结算时已包含在 outstanding，不再另扣 pending。
    reserve = sum(row.outstanding_cents for row in outsourcing.items
                  if row.is_included_in_totals and not (
                      row.item.linked_child_project_id and row.item.child_collects))
    available = funds.total_cents - tax.total_reserve_cents - reserve
    from ..dividends import dividend_metrics
    from ..project_finance import build_project_finance
    from .subcontracts import base_project_receivable_cents, project_received_cents
    finance = build_project_finance(p, expected_total_cents=base_project_receivable_cents(p.id),
                                    received_settled_income_bank_cents=project_received_cents(p.id))
    limit = dividend_metrics(p.id, received_net_cents=finance["received_net_cents"]).remaining_cents
    safe = max(0, min(available, limit))
    public = min(safe, max(0, funds.public_cents-tax.total_reserve_cents-reserve))
    rule = policy(p.id)
    people = (User.query.join(ProjectMember, ProjectMember.user_id == User.id)
              .filter(ProjectMember.project_id == p.id, User.role != Role.ADMIN.value)
              .order_by(User.username, User.id).all())
    weights = {u.id: rule["weights"].get(str(u.id), int(rule["mode"] == "equal"))
               for u in people if u.username.lower() != "admin"}
    members = [u for u in people if weights.get(u.id)]
    weights = {u.id: weights[u.id] for u in members}
    paid = paid_by_member(p.id)
    targets = split(max(0, min(available,limit) + sum(paid.values())), weights)
    gap = {k: max(0, v-paid.get(k,0)) for k,v in targets.items()}
    due = split(min(safe, sum(gap.values())),gap) or {k:0 for k in weights}
    return Settlement(members, weights, paid, due, public, safe-public, safe,
                      reserve, tax.total_reserve_cents, funds, outsourcing,
                      max(0,-available), targets)
