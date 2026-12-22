"""公司/项目利润、税额测算与可分配利润。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import json

from sqlalchemy import or_

from ..extensions import db
from ..models import (
    Company,
    CompanyExpense,
    CompanyTaxSnapshot,
    CompanyTaxProfile,
    DividendDeclaration,
    DividendPayout,
    Project,
    Role,
    Transaction,
    TransactionType,
)
from .companies import tax_profile_for_company
from .invoices import tax_allocations_by_transaction
from ..tax_rules import small_scale_exemption_applies


def _round_money(value) -> int:
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _effective_surtax_rate(
    company: Company,
    default_rate: Decimal,
    *,
    on_date: date | None = None,
) -> Decimal:
    query = Transaction.query.filter(
        _transaction_company_filter(company),
        Transaction.is_vat_payment.is_(True),
        Transaction.status == "active",
        Transaction.is_void.is_(False),
        Transaction.settled.is_(True),
        Transaction.payment_status == "closed",
        Transaction.vat_paid_cents > 0,
        Transaction.inferred_surtax_rate.isnot(None),
    )
    if on_date is not None:
        query = query.filter(Transaction.occur_date <= on_date)
    latest = (
        query
        .order_by(
            Transaction.occur_date.desc(),
            Transaction.id.desc(),
        )
        .first()
    )
    if latest is not None:
        return Decimal(latest.inferred_surtax_rate or 0)
    return default_rate


@dataclass(frozen=True)
class ProjectProfitRow:
    project: Project
    gross_revenue_cents: int
    revenue_ex_vat_cents: int
    gross_cost_cents: int
    cost_ex_vat_cents: int
    gross_profit_cents: int
    output_tax_cents: int
    input_tax_cents: int
    deductible_input_tax_cents: int
    vat_payable_cents: int
    paid_vat_cents: int
    paid_surtax_cents: int
    remaining_vat_cents: int
    surtax_estimate_base_cents: int
    remaining_surtax_cents: int
    estimated_surtax_cents: int
    cash_profit_cents: int
    operating_profit_cents: int
    uninvoiced_income_cents: int
    uninvoiced_expense_cents: int
    default_vat_rate: Decimal
    surtax_rate: Decimal
    dividend_tax_rate: Decimal
    taxpayer_type: str
    input_vat_deductible: bool
    corporate_rate: Decimal = Decimal(0)

    @property
    def estimated_cit(self):
        return _round_money(max(0,self.operating_profit_cents)*self.corporate_rate)


@dataclass(frozen=True)
class CompanyProfitReport:
    company: Company
    tax_profile: CompanyTaxProfile
    start_date: date
    end_date: date
    project_rows: tuple[ProjectProfitRow, ...]
    gross_revenue_cents: int
    revenue_ex_vat_cents: int
    gross_cost_cents: int
    cost_ex_vat_cents: int
    gross_profit_cents: int
    output_tax_cents: int
    input_tax_cents: int
    deductible_input_tax_cents: int
    vat_payable_cents: int
    input_tax_carryforward_cents: int
    surtax_cents: int
    operating_expense_cents: int
    profit_before_cit_cents: int
    corporate_income_tax_cents: int
    net_profit_cents: int
    statutory_reserve_cents: int
    distributable_profit_cents: int
    cash_received_cents: int
    cash_paid_cents: int
    cash_profit_cents: int
    declared_dividend_cents: int
    paid_dividend_cents: int
    remaining_distributable_cents: int
    vat_exemption_applied: bool


@dataclass(frozen=True)
class EqualDividendRow:
    user_id: int | None
    name: str
    gross_cents: int
    tax_cents: int
    net_cents: int


@dataclass(frozen=True)
class EqualDividendSummary:
    rows: tuple[EqualDividendRow, ...]
    dividend_tax_rate: Decimal
    total_gross_cents: int
    total_tax_cents: int
    total_net_cents: int


@dataclass(frozen=True)
class EqualCashDistributionRow:
    user_id: int | None
    name: str
    public_cents: int
    pool_cents: int
    total_cents: int


@dataclass(frozen=True)
class EqualCashDistributionSummary:
    rows: tuple[EqualCashDistributionRow, ...]
    public_total_cents: int
    pool_total_cents: int
    total_cents: int


def company_projects(company_id: int, company=None) -> list[Project]:
    company = company or db.session.get(Company, int(company_id))
    query = Project.query
    if company is not None and company.is_default:
        query = query.filter(
            or_(
                Project.company_id == int(company.id),
                Project.company_id.is_(None),
            )
        )
    else:
        query = query.filter(Project.company_id == int(company_id))
    return query.order_by(Project.id.desc()).all()


def _transaction_company_filter(company: Company):
    if company.is_default:
        return or_(
            Transaction.company_id == int(company.id),
            Transaction.company_id.is_(None),
        )
    return Transaction.company_id == int(company.id)


def _project_profit_row(
    project: Project,
    transactions: list[Transaction],
    tax_by_tx: dict[int, dict[str, int]],
    *,
    taxpayer_type: str,
    surtax_rate: Decimal,
    default_vat_rate: Decimal,
    dividend_tax_rate: Decimal,
    input_vat_deductible: bool,
    corporate_rate: Decimal = Decimal(0),
    income_taxes=None,
) -> ProjectProfitRow:
    gross_revenue = 0
    revenue_ex_vat = 0
    gross_cost = 0
    cost_ex_vat = 0
    output_tax = 0
    input_tax = 0
    deductible_input_tax = 0
    allocated_output = 0
    allocated_input = 0
    cash_received = 0
    cash_paid = 0
    paid_vat = 0
    paid_vat_with_surtax = 0
    paid_surtax = 0
    allows_input_vat = taxpayer_type == "general" and bool(
        input_vat_deductible
    )

    for tx in transactions:
        tax = tax_by_tx.get(int(tx.id), {})
        is_dividend = (
            tx.type == TransactionType.EXPENSE.value
            and (tx.note or "").startswith("[DIVIDEND]")
        )
        if is_dividend:
            continue
        is_vat_payment = (
            tx.type == TransactionType.EXPENSE.value
            and bool(getattr(tx, "is_vat_payment", False))
        )
        if is_vat_payment:
            # 增值税缴纳减少实际现金；增值税不进入成本，附加税单独核算。
            if tx.settled:
                paid_total = int(
                    tx.paid_amount_cents
                    if tx.paid_amount_cents is not None
                    else tx.amount_cents or 0
                )
                cash_paid += paid_total
                if (
                    tx.payment_status == "closed"
                    and tx.vat_paid_cents is not None
                ):
                    paid_vat += int(tx.vat_paid_cents or 0)
                    paid_vat_with_surtax += int(tx.vat_paid_cents or 0)
                    paid_surtax += int(tx.surtax_paid_cents or 0)
                else:
                    # 兼容仅登记增值税、尚未拆分附加税的历史流水；
                    # 这部分对应的附加税仍应计入剩余估算。
                    paid_vat += paid_total
            continue

        if tx.type == TransactionType.INCOME.value:
            gross = int(tx.amount_cents or 0)
            gross_revenue += gross
            out_alloc = int(tax.get("output_allocated", 0) or 0)
            out_net = int(tax.get("output_net", 0) or 0)
            out_tax = int(tax.get("output_tax", 0) or 0)
            allocated_output += out_alloc
            output_tax += out_tax
            unallocated = max(gross - out_alloc, 0)
            estimated_tax = 0
            if unallocated > 0 and default_vat_rate > 0:
                estimated_tax = unallocated - _round_money(
                    Decimal(unallocated) / (Decimal("1") + default_vat_rate)
                )
                output_tax += estimated_tax
                revenue_ex_vat += out_net + unallocated - estimated_tax
            else:
                revenue_ex_vat += out_net + unallocated
            if income_taxes is not None and out_tax + estimated_tax > 0:
                income_taxes.append(dict(
                    tx=tx,
                    unallocated=unallocated, estimated=estimated_tax,
                    output=out_tax + estimated_tax,
                ))
            if tx.settled:
                cash_received += gross
        elif tx.type == TransactionType.EXPENSE.value:
            paid = (
                int(tx.paid_amount_cents)
                if tx.settled and tx.paid_amount_cents is not None
                else int(tx.amount_cents or 0)
            )
            gross_cost += paid
            in_alloc = int(tax.get("input_allocated", 0) or 0)
            in_net = int(tax.get("input_net", 0) or 0)
            in_tax = int(tax.get("input_tax", 0) or 0)
            in_deductible = (
                int(tax.get("input_deductible_tax", 0) or 0)
                if allows_input_vat
                else 0
            )
            allocated_input += in_alloc
            input_tax += in_tax
            deductible_input_tax += in_deductible
            if allows_input_vat and in_deductible:
                # 可抵扣部分按未税金额，未开票/不可抵扣部分按含税金额。
                cost_ex_vat += in_net + max(paid - in_alloc, 0)
            else:
                cost_ex_vat += paid
            if tx.settled:
                cash_paid += paid

    if taxpayer_type == "general":
        project_vat = max(output_tax - deductible_input_tax, 0)
    else:
        project_vat = max(output_tax, 0)
    remaining_vat = max(project_vat - paid_vat, 0)
    surtax_estimate_base = max(project_vat - paid_vat_with_surtax, 0)
    remaining_surtax = _round_money(
        Decimal(surtax_estimate_base) * surtax_rate
    )
    # 已确认的附加税只扣一次；未被关联缴款覆盖的部分才继续估算。
    estimated_surtax = paid_surtax + remaining_surtax
    gross_profit = revenue_ex_vat - cost_ex_vat
    operating_profit = gross_profit - estimated_surtax
    return ProjectProfitRow(
        project=project,
        gross_revenue_cents=int(gross_revenue),
        revenue_ex_vat_cents=int(revenue_ex_vat),
        gross_cost_cents=int(gross_cost),
        cost_ex_vat_cents=int(cost_ex_vat),
        gross_profit_cents=int(gross_profit),
        output_tax_cents=int(output_tax),
        input_tax_cents=int(input_tax),
        deductible_input_tax_cents=int(deductible_input_tax),
        vat_payable_cents=int(project_vat),
        paid_vat_cents=int(paid_vat),
        paid_surtax_cents=int(paid_surtax),
        remaining_vat_cents=int(remaining_vat),
        surtax_estimate_base_cents=int(surtax_estimate_base),
        remaining_surtax_cents=int(remaining_surtax),
        estimated_surtax_cents=int(estimated_surtax),
        cash_profit_cents=int(cash_received - cash_paid),
        operating_profit_cents=int(operating_profit),
        uninvoiced_income_cents=max(gross_revenue - allocated_output, 0),
        uninvoiced_expense_cents=max(gross_cost - allocated_input, 0),
        default_vat_rate=default_vat_rate,
        surtax_rate=surtax_rate,
        dividend_tax_rate=dividend_tax_rate,
        taxpayer_type=taxpayer_type,
        corporate_rate=corporate_rate,
        input_vat_deductible=allows_input_vat,
    )


def project_profit_row(
    project: Project,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    income_taxes=None,
) -> ProjectProfitRow:
    """按当前公司税务档案实时计算单个项目的税务口径利润。"""
    company = project.company
    if company is None:
        company = Company.query.filter_by(is_default=True).order_by(
            Company.id.asc()
        ).first()
    if company is None:
        raise ValueError("项目未关联公司，无法计算税务口径利润")

    profile_date = end_date or date.today()
    profile = tax_profile_for_company(
        int(company.id), on_date=profile_date
    )
    surtax_rate = _effective_surtax_rate(
        company,
        Decimal(profile.surtax_rate or 0),
        on_date=profile_date,
    )
    query = Transaction.query.filter(
        Transaction.project_id == int(project.id),
        Transaction.status == "active",
        Transaction.is_void.is_(False),
    )
    if start_date is not None:
        query = query.filter(Transaction.occur_date >= start_date)
    if end_date is not None:
        query = query.filter(Transaction.occur_date <= end_date)
    transactions = query.order_by(
        Transaction.occur_date.asc(), Transaction.id.asc()
    ).all()
    output_details = {} if income_taxes is not None else None
    tax_by_tx = tax_allocations_by_transaction(
        int(company.id), [int(tx.id) for tx in transactions],
        output_details=output_details,
    )
    profit = _project_profit_row(
        project,
        transactions,
        tax_by_tx,
        income_taxes=income_taxes,
        taxpayer_type=profile.taxpayer_type or company.taxpayer_type,
        surtax_rate=surtax_rate,
        corporate_rate=Decimal(profile.corporate_income_tax_rate or 0),
        default_vat_rate=Decimal(profile.default_vat_rate or 0),
        dividend_tax_rate=Decimal(profile.dividend_tax_rate or 0),
        input_vat_deductible=bool(
            profile.input_vat_deductible
            and (profile.taxpayer_type or company.taxpayer_type) == "general"
        ),
    )
    if income_taxes is not None:
        for income in income_taxes:
            income["invoices"] = output_details.get(income["tx"].id, [])
    return profit


def company_profit_report(
    company: Company,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> CompanyProfitReport:
    today = date.today()
    start_date = start_date or date(today.year, 1, 1)
    end_date = end_date or today
    profile = tax_profile_for_company(
        int(company.id), on_date=end_date
    )
    taxpayer_type = profile.taxpayer_type or company.taxpayer_type
    surtax_rate = _effective_surtax_rate(
        company,
        Decimal(profile.surtax_rate or 0),
        on_date=end_date,
    )
    default_vat_rate = Decimal(profile.default_vat_rate or 0)
    cit_rate = Decimal(profile.corporate_income_tax_rate or 0)
    reserve_rate = Decimal(profile.statutory_reserve_rate or 0)
    dividend_tax_rate = Decimal(profile.dividend_tax_rate or 0)
    input_vat_deductible = bool(
        profile.input_vat_deductible and taxpayer_type == "general"
    )

    projects = company_projects(int(company.id), company)
    project_ids = [int(project.id) for project in projects]
    project_rows: list[ProjectProfitRow] = []
    transactions: list[Transaction] = []
    if project_ids:
        transactions = (
            Transaction.query.filter(
                Transaction.project_id.in_(project_ids),
                Transaction.status == "active",
                Transaction.is_void.is_(False),
                Transaction.occur_date >= start_date,
                Transaction.occur_date <= end_date,
                _transaction_company_filter(company),
            )
            .order_by(Transaction.occur_date.asc(), Transaction.id.asc())
            .all()
        )
    tx_by_project: dict[int, list[Transaction]] = {}
    for tx in transactions:
        tx_by_project.setdefault(int(tx.project_id), []).append(tx)
    tax_by_tx = tax_allocations_by_transaction(
        int(company.id), [int(tx.id) for tx in transactions]
    )
    for project in projects:
        project_rows.append(
            _project_profit_row(
                project,
                tx_by_project.get(int(project.id), []),
                tax_by_tx,
                taxpayer_type=taxpayer_type,
                surtax_rate=surtax_rate,
                corporate_rate=cit_rate,
                default_vat_rate=default_vat_rate,
                dividend_tax_rate=dividend_tax_rate,
                input_vat_deductible=input_vat_deductible,
            )
        )

    operating_expenses = int(
        db.session.query(
            db.func.coalesce(db.func.sum(CompanyExpense.amount_cents), 0)
        )
        .filter(
            CompanyExpense.company_id == int(company.id),
            CompanyExpense.occur_date >= start_date,
            CompanyExpense.occur_date <= end_date,
        )
        .scalar()
        or 0
    )

    gross_revenue = sum(row.gross_revenue_cents for row in project_rows)
    revenue_ex_vat = sum(row.revenue_ex_vat_cents for row in project_rows)
    gross_cost = sum(row.gross_cost_cents for row in project_rows)
    cost_ex_vat = sum(row.cost_ex_vat_cents for row in project_rows)
    output_tax = sum(row.output_tax_cents for row in project_rows)
    input_tax = sum(row.input_tax_cents for row in project_rows)
    deductible_input = sum(
        row.deductible_input_tax_cents for row in project_rows
    )
    vat_exemption_applied = small_scale_exemption_applies(
        profile, start_date, end_date, revenue_ex_vat
    )
    if vat_exemption_applied:
        vat_payable = 0
        input_tax_carryforward = 0
        surtax = 0
        project_rows = [
            replace(
                row,
                vat_payable_cents=0,
                estimated_surtax_cents=0,
                operating_profit_cents=int(row.gross_profit_cents),
            )
            for row in project_rows
        ]
    elif taxpayer_type == "general":
        vat_payable = max(output_tax - deductible_input, 0)
        input_tax_carryforward = max(deductible_input - output_tax, 0)
        surtax = _round_money(Decimal(vat_payable) * surtax_rate)
    else:
        vat_payable = max(output_tax, 0)
        input_tax_carryforward = 0
        surtax = _round_money(Decimal(vat_payable) * surtax_rate)
    profit_before_cit = revenue_ex_vat - cost_ex_vat - surtax - operating_expenses
    cit = _round_money(
        Decimal(max(profit_before_cit, 0)) * cit_rate
    )
    net_profit = profit_before_cit - cit
    reserve = _round_money(
        Decimal(max(net_profit, 0)) * reserve_rate
    )
    distributable = max(net_profit - reserve, 0)

    declaration_rows = DividendDeclaration.query.filter(
        DividendDeclaration.company_id == int(company.id),
        DividendDeclaration.status != "cancelled",
        DividendDeclaration.period_end >= start_date,
        DividendDeclaration.period_start <= end_date,
    ).all()
    declared = sum(int(row.total_dividend_cents or 0) for row in declaration_rows)
    payouts = (
        DividendPayout.query.filter(
            DividendPayout.company_id == int(company.id),
            DividendPayout.status == "paid",
            DividendPayout.payout_type == "shareholder_dividend",
        )
        .all()
    )
    paid = sum(int(row.gross_cents or 0) for row in payouts)

    return CompanyProfitReport(
        company=company,
        tax_profile=profile,
        start_date=start_date,
        end_date=end_date,
        project_rows=tuple(project_rows),
        gross_revenue_cents=int(gross_revenue),
        revenue_ex_vat_cents=int(revenue_ex_vat),
        gross_cost_cents=int(gross_cost),
        cost_ex_vat_cents=int(cost_ex_vat),
        gross_profit_cents=int(revenue_ex_vat - cost_ex_vat),
        output_tax_cents=int(output_tax),
        input_tax_cents=int(input_tax),
        deductible_input_tax_cents=int(deductible_input),
        vat_payable_cents=int(vat_payable),
        input_tax_carryforward_cents=int(input_tax_carryforward),
        surtax_cents=int(surtax),
        operating_expense_cents=int(operating_expenses),
        profit_before_cit_cents=int(profit_before_cit),
        corporate_income_tax_cents=int(cit),
        net_profit_cents=int(net_profit),
        statutory_reserve_cents=int(reserve),
        distributable_profit_cents=int(distributable),
        cash_received_cents=sum(
            int(tx.paid_amount_cents if tx.paid_amount_cents is not None else tx.amount_cents)
            for tx in transactions
            if tx.type == TransactionType.INCOME.value and tx.settled
        ),
        cash_paid_cents=sum(
            int(tx.paid_amount_cents if tx.paid_amount_cents is not None else tx.amount_cents)
            for tx in transactions
            if tx.type == TransactionType.EXPENSE.value
            and tx.settled
            and not (tx.note or "").startswith("[DIVIDEND]")
        ),
        cash_profit_cents=sum(
            int(tx.paid_amount_cents if tx.paid_amount_cents is not None else tx.amount_cents)
            * (1 if tx.type == TransactionType.INCOME.value else -1)
            for tx in transactions
            if tx.settled
            and not (
                tx.type == TransactionType.EXPENSE.value
                and (tx.note or "").startswith("[DIVIDEND]")
            )
        ),
        declared_dividend_cents=int(declared),
        paid_dividend_cents=int(paid),
        remaining_distributable_cents=max(
            int(distributable) - int(declared), 0
        ),
        vat_exemption_applied=vat_exemption_applied,
    )


def equal_dividend_estimate(
    members,
    profit_cents: int,
    dividend_tax_rate,
) -> EqualDividendSummary:
    """按项目成员均分营业利润；排除 admin，并逐人计算分红个税。"""
    eligible = sorted(
        [
            member
            for member in members
            if getattr(member, "role", None) != Role.ADMIN.value
            and (getattr(member, "username", None) or "").lower() != "admin"
        ],
        key=lambda member: (getattr(member, "username", "") or "").lower(),
    )
    rate = Decimal(str(dividend_tax_rate or 0))
    rate = max(Decimal("0"), min(rate, Decimal("1")))
    total = max(int(profit_cents or 0), 0)
    if not eligible:
        return EqualDividendSummary(
            rows=(),
            dividend_tax_rate=rate,
            total_gross_cents=0,
            total_tax_cents=0,
            total_net_cents=0,
        )

    base_cents, remainder = divmod(total, len(eligible))
    rows: list[EqualDividendRow] = []
    for index, member in enumerate(eligible):
        # 除不尽时按排序依次补 1 分，确保每人合计与均分基数完全一致。
        gross = base_cents + (1 if index < remainder else 0)
        tax = _round_money(Decimal(gross) * rate)
        rows.append(
            EqualDividendRow(
                user_id=int(getattr(member, "id", 0) or 0) or None,
                name=getattr(member, "username", "") or "",
                gross_cents=int(gross),
                tax_cents=int(tax),
                net_cents=int(gross - tax),
            )
        )
    return EqualDividendSummary(
        rows=tuple(rows),
        dividend_tax_rate=rate,
        total_gross_cents=sum(row.gross_cents for row in rows),
        total_tax_cents=sum(row.tax_cents for row in rows),
        total_net_cents=sum(row.net_cents for row in rows),
    )


def _equal_cents(total_cents: int, count: int) -> list[int]:
    if count <= 0:
        return []
    base, remainder = divmod(max(int(total_cents or 0), 0), count)
    return [
        base + (1 if index < remainder else 0)
        for index in range(count)
    ]


def equal_cash_distribution_estimate(
    members,
    public_cents: int,
    pool_cents: int,
    due=None,
) -> EqualCashDistributionSummary:
    """资金池直接均分；公户金额应先由调用方扣除税费预留。"""
    eligible = sorted(
        [
            member
            for member in members
            if getattr(member, "role", None) != Role.ADMIN.value
            and (getattr(member, "username", None) or "").lower() != "admin"
        ],
        key=lambda member: (getattr(member, "username", "") or "").lower(),
    )
    public_shares = _equal_cents(public_cents, len(eligible))
    pool_shares = _equal_cents(pool_cents, len(eligible))
    if due is not None:
        from .sharing import split
        pub = split(min(public_cents, sum(due.values())), due)
        public_shares = [pub.get(u.id, 0) for u in eligible]
        pool_shares = [due[u.id]-pub.get(u.id, 0) for u in eligible]
    rows = [
        EqualCashDistributionRow(
            user_id=int(getattr(member, "id", 0) or 0) or None,
            name=getattr(member, "username", "") or "",
            public_cents=int(public_shares[index]),
            pool_cents=int(pool_shares[index]),
            total_cents=int(
                public_shares[index] + pool_shares[index]
            ),
        )
        for index, member in enumerate(eligible)
    ]
    return EqualCashDistributionSummary(
        rows=tuple(rows),
        public_total_cents=sum(row.public_cents for row in rows),
        pool_total_cents=sum(row.pool_cents for row in rows),
        total_cents=sum(row.total_cents for row in rows),
    )


def company_tax_snapshot_payload(
    report: CompanyProfitReport,
    tax_position=None,
) -> dict:
    profile = report.tax_profile
    payload = {
        "company": {
            "id": int(report.company.id),
            "name": report.company.name,
        },
        "period": {
            "start": report.start_date.isoformat(),
            "end": report.end_date.isoformat(),
        },
        "tax_profile": {
            "taxpayer_type": profile.taxpayer_type,
            "default_vat_rate": str(profile.default_vat_rate or 0),
            "default_price_tax_mode": profile.default_price_tax_mode,
            "input_vat_deductible": bool(
                profile.input_vat_deductible
                and profile.taxpayer_type == "general"
            ),
            "small_scale_exemption_period": (
                profile.small_scale_exemption_period
            ),
            "small_scale_exemption_threshold_cents": int(
                profile.small_scale_exemption_threshold_cents or 0
            ),
            "surtax_rate": str(profile.surtax_rate or 0),
            "corporate_income_tax_rate": str(
                profile.corporate_income_tax_rate or 0
            ),
            "dividend_tax_rate": str(profile.dividend_tax_rate or 0),
            "statutory_reserve_rate": str(
                profile.statutory_reserve_rate or 0
            ),
        },
        "projects": [
            {
                "project_id": int(row.project.id),
                "project_name": row.project.name,
                "gross_revenue_cents": int(row.gross_revenue_cents),
                "revenue_ex_vat_cents": int(row.revenue_ex_vat_cents),
                "gross_cost_cents": int(row.gross_cost_cents),
                "cost_ex_vat_cents": int(row.cost_ex_vat_cents),
                "gross_profit_cents": int(row.gross_profit_cents),
                "output_tax_cents": int(row.output_tax_cents),
                "deductible_input_tax_cents": int(
                    row.deductible_input_tax_cents
                ),
                "vat_payable_cents": int(row.vat_payable_cents),
                "estimated_surtax_cents": int(
                    row.estimated_surtax_cents
                ),
                "operating_profit_cents": int(
                    row.operating_profit_cents
                ),
                "cash_profit_cents": int(row.cash_profit_cents),
                "uninvoiced_income_cents": int(
                    row.uninvoiced_income_cents
                ),
                "uninvoiced_expense_cents": int(
                    row.uninvoiced_expense_cents
                ),
            }
            for row in report.project_rows
        ],
    }
    if tax_position is not None:
        payload["tax_position"] = {
            "declared_cents": int(tax_position.total_declared_cents),
            "paid_cents": int(tax_position.total_paid_cents),
            "reserve_cents": int(tax_position.total_reserve_cents),
            "vat_reserve_cents": int(tax_position.vat_reserve_cents),
            "surtax_reserve_cents": int(
                tax_position.surtax_reserve_cents
            ),
            "cit_reserve_cents": int(tax_position.cit_reserve_cents),
        }
    return payload


def create_company_tax_snapshot(
    company: Company,
    start_date: date,
    end_date: date,
    *,
    period_label: str | None = None,
    note: str | None = None,
    created_by_user_id: int | None = None,
) -> tuple[CompanyTaxSnapshot, bool]:
    """生成不可变期间快照；同一期间重复提交返回已有快照。"""
    if start_date > end_date:
        raise ValueError("期间开始日期不能晚于结束日期")
    existing = CompanyTaxSnapshot.query.filter_by(
        company_id=int(company.id),
        period_start=start_date,
        period_end=end_date,
    ).first()
    if existing is not None:
        return existing, False

    report = company_profit_report(
        company, start_date=start_date, end_date=end_date
    )
    from .taxes import company_tax_position

    tax_position = company_tax_position(
        company,
        start_date=start_date,
        end_date=end_date,
        report=report,
    )
    profile = report.tax_profile
    snapshot = CompanyTaxSnapshot(
        company_id=int(company.id),
        period_start=start_date,
        period_end=end_date,
        period_label=(period_label or f"{start_date} 至 {end_date}").strip(),
        taxpayer_type=profile.taxpayer_type or company.taxpayer_type,
        default_vat_rate=Decimal(profile.default_vat_rate or 0),
        surtax_rate=Decimal(profile.surtax_rate or 0),
        corporate_income_tax_rate=Decimal(
            profile.corporate_income_tax_rate or 0
        ),
        dividend_tax_rate=Decimal(profile.dividend_tax_rate or 0),
        statutory_reserve_rate=Decimal(
            profile.statutory_reserve_rate or 0
        ),
        gross_revenue_cents=int(report.gross_revenue_cents),
        revenue_ex_vat_cents=int(report.revenue_ex_vat_cents),
        gross_cost_cents=int(report.gross_cost_cents),
        cost_ex_vat_cents=int(report.cost_ex_vat_cents),
        gross_profit_cents=int(report.gross_profit_cents),
        output_tax_cents=int(report.output_tax_cents),
        input_tax_cents=int(report.input_tax_cents),
        deductible_input_tax_cents=int(
            report.deductible_input_tax_cents
        ),
        vat_payable_cents=int(report.vat_payable_cents),
        input_tax_carryforward_cents=int(
            report.input_tax_carryforward_cents
        ),
        surtax_cents=int(report.surtax_cents),
        operating_expense_cents=int(report.operating_expense_cents),
        profit_before_cit_cents=int(report.profit_before_cit_cents),
        corporate_income_tax_cents=int(
            report.corporate_income_tax_cents
        ),
        net_profit_cents=int(report.net_profit_cents),
        statutory_reserve_cents=int(report.statutory_reserve_cents),
        distributable_profit_cents=int(
            report.distributable_profit_cents
        ),
        cash_received_cents=int(report.cash_received_cents),
        cash_paid_cents=int(report.cash_paid_cents),
        cash_profit_cents=int(report.cash_profit_cents),
        declared_dividend_cents=int(report.declared_dividend_cents),
        paid_dividend_cents=int(report.paid_dividend_cents),
        remaining_distributable_cents=int(
            report.remaining_distributable_cents
        ),
        detail_json=json.dumps(
            company_tax_snapshot_payload(report, tax_position),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        note=(note or "").strip() or None,
        created_by_user_id=created_by_user_id,
    )
    db.session.add(snapshot)
    db.session.flush()
    return snapshot, True


__all__ = [name for name in dir() if not name.startswith("__")]
