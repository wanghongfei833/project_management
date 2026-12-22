from decimal import InvalidOperation
from ..extensions import db
from ..models import Transaction as T, User
from ..project_finance import expense_cash_expr
from .money import yuan_to_cents, _parse_iso_date


def filtered(q, args):
    for key,col in (("kind",T.type),("account",T.fund_account)):
        if args.get(key):
            q=q.filter(col==args[key])
    state=args.get("state")
    if state in ("paid","pending"):
        q=q.filter(T.settled.is_(state=="paid"))
    if args.get("proof") in ("yes","no"):
        q=q.filter(T.attachments.any() if args["proof"]=="yes" else ~T.attachments.any())
    for key in ("start","end"):
        day=_parse_iso_date(args.get(key))
        if day:
            q=q.filter(T.occur_date>=day if key=="start" else T.occur_date<=day)
    for key in ("low","high"):
        if args.get(key):
            try:
                val=yuan_to_cents(args[key])
            except (ValueError,OverflowError,InvalidOperation):
                return q.filter(False)
            if abs(val)>2**63-1:
                return q.filter(False)
            q=q.filter(expense_cash_expr()>=val if key=="low" else expense_cash_expr()<=val)
    term=args.get("term","").strip()
    if term:
        name=User.username.contains(term,autoescape=True)
        q=q.filter(db.or_(T.note.contains(term,autoescape=True),T.counterparty.contains(term,autoescape=True),
                          T.recipient_user.has(name),T.created_by.has(name),db.cast(T.id,db.String)==term))
    return q


def summary(q):
    totals=dict(q.filter(T.settled.is_(True)).with_entities(T.type,db.func.sum(expense_cash_expr())).group_by(T.type).all())
    return totals.get("income",0), totals.get("expense",0)
