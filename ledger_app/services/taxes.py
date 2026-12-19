"""公司税费预留、申报与缴纳口径。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import joinedload

from ..extensions import db
from ..models import (
    CompanyTaxDeclaration,
    CompanyTaxPayment,
    DividendDeclaration,
    Project,
    Transaction,
    TransactionType,
    VatPaymentIncomeLink,
)
from ..tax_rules import (
    TAX_TYPE_CIT,
    TAX_TYPE_DIVIDEND,
    TAX_TYPE_OTHER,
    TAX_TYPE_SURTAX,
    TAX_TYPE_VAT,
)
from .company_finance import (
    _transaction_company_filter,
    company_profit_report,
    project_profit_row,
)


@dataclass(frozen=True)
class CompanyTaxPosition:
    estimated_vat_cents: int
    estimated_surtax_cents: int
    estimated_cit_cents: int
    declared_vat_cents: int
    paid_vat_cents: int
    vat_reserve_cents: int
    declared_surtax_cents: int
    paid_surtax_cents: int
    surtax_reserve_cents: int
    declared_cit_cents: int
    paid_cit_cents: int
    cit_reserve_cents: int
    total_declared_cents: int
    total_paid_cents: int
    total_reserve_cents: int
    vat_exemption_applied: bool


@dataclass(frozen=True)
class ProjectTaxPosition:
    estimated_vat_cents: int
    estimated_surtax_cents: int
    paid_vat_cents: int
    paid_surtax_cents: int
    vat_reserve_cents: int
    surtax_reserve_cents: int
    total_reserve_cents: int
    total_paid_cents: int


def _active_declarations(
    company_id: int,
    start_date: date,
    end_date: date,
) -> list[CompanyTaxDeclaration]:
    return (
        CompanyTaxDeclaration.query.filter(
            CompanyTaxDeclaration.company_id == int(company_id),
            CompanyTaxDeclaration.status != "cancelled",
            CompanyTaxDeclaration.period_end >= start_date,
            CompanyTaxDeclaration.period_start <= end_date,
        )
        .order_by(
            CompanyTaxDeclaration.period_start.desc(),
            CompanyTaxDeclaration.id.desc(),
        )
        .all()
    )


def _payment_total(payment) -> int:
    if payment is None or payment.is_void:
        return 0
    return int(payment.amount_cents or 0)


def closed_vat_payment_breakdown(
    *,
    project_id: int | None = None,
    company=None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[int, int]:
    """已付款且凭证闭环的增值税缴款：返回（增值税, 附加税/城建税）。"""
    query = Transaction.query.filter(
        Transaction.type == TransactionType.EXPENSE.value,
        Transaction.status == "active",
        Transaction.is_void.is_(False),
        Transaction.settled.is_(True),
        Transaction.payment_status == "closed",
        Transaction.is_vat_payment.is_(True),
    )
    if project_id is not None:
        query = query.filter(Transaction.project_id == int(project_id))
    elif company is not None:
        query = query.filter(_transaction_company_filter(company))
    if start_date is not None:
        query = query.filter(Transaction.occur_date >= start_date)
    if end_date is not None:
        query = query.filter(Transaction.occur_date <= end_date)
    vat_total = 0
    surtax_total = 0
    for tx in query.all():
        full_amount = int(
            tx.paid_amount_cents
            if tx.paid_amount_cents is not None
            else tx.amount_cents or 0
        )
        if tx.vat_paid_cents is None:
            # 兼容早期仅登记增值税的流水。
            vat_total += full_amount
        else:
            vat_total += int(tx.vat_paid_cents or 0)
            surtax_total += int(tx.surtax_paid_cents or 0)
    return vat_total, surtax_total


def closed_vat_payment_total(**kwargs) -> int:
    vat_total, _surtax_total = closed_vat_payment_breakdown(**kwargs)
    return vat_total


def vat_payment_income_links_by_transaction(
    transaction_ids,
) -> dict[int, list[VatPaymentIncomeLink]]:
    """按增值税缴款流水 ID 归集其关联的收入流水。"""
    ids = {int(tid) for tid in transaction_ids if tid}
    if not ids:
        return {}
    rows = (
        VatPaymentIncomeLink.query.options(
            joinedload(VatPaymentIncomeLink.income_transaction)
        )
        .filter(VatPaymentIncomeLink.tax_transaction_id.in_(ids))
        .order_by(
            VatPaymentIncomeLink.tax_transaction_id.asc(),
            VatPaymentIncomeLink.income_transaction_id.asc(),
        )
        .all()
    )
    result: dict[int, list[VatPaymentIncomeLink]] = {}
    for row in rows:
        result.setdefault(int(row.tax_transaction_id), []).append(row)
    return result


def company_tax_position(
    company,
    start_date: date,
    end_date: date,
    *,
    report=None,
) -> CompanyTaxPosition:
    report = report or company_profit_report(
        company, start_date=start_date, end_date=end_date
    )
    declarations = _active_declarations(
        int(company.id), start_date, end_date
    )

    declared_by_type: dict[str, int] = {}
    count_by_type: dict[str, int] = {}
    paid_by_type: dict[str, int] = {}
    total_declared = 0
    total_paid = 0
    for declaration in declarations:
        tax_type = declaration.tax_type
        declared = int(declaration.declared_cents or 0)
        declared_by_type[tax_type] = (
            declared_by_type.get(tax_type, 0) + declared
        )
        count_by_type[tax_type] = count_by_type.get(tax_type, 0) + 1
        total_declared += declared
        for payment in declaration.payments:
            amount = _payment_total(payment)
            paid_by_type[tax_type] = paid_by_type.get(tax_type, 0) + amount
            total_paid += amount
    closed_vat_payment, closed_tax_surtax = closed_vat_payment_breakdown(
        company=company,
        start_date=start_date,
        end_date=end_date,
    )
    if closed_vat_payment:
        paid_by_type[TAX_TYPE_VAT] = (
            paid_by_type.get(TAX_TYPE_VAT, 0) + closed_vat_payment
        )
        total_paid += closed_vat_payment
    if closed_tax_surtax:
        paid_by_type[TAX_TYPE_SURTAX] = (
            paid_by_type.get(TAX_TYPE_SURTAX, 0) + closed_tax_surtax
        )
        total_paid += closed_tax_surtax

    estimated_vat = int(report.vat_payable_cents)
    estimated_surtax = int(report.surtax_cents)
    estimated_cit = int(report.corporate_income_tax_cents)

    vat_liability = (
        declared_by_type.get(TAX_TYPE_VAT, 0)
        if count_by_type.get(TAX_TYPE_VAT, 0)
        else estimated_vat
    )
    surtax_liability = (
        declared_by_type.get(TAX_TYPE_SURTAX, 0)
        if count_by_type.get(TAX_TYPE_SURTAX, 0)
        else estimated_surtax
    )
    cit_liability = (
        declared_by_type.get(TAX_TYPE_CIT, 0)
        if count_by_type.get(TAX_TYPE_CIT, 0)
        else estimated_cit
    )
    paid_vat = paid_by_type.get(TAX_TYPE_VAT, 0)
    paid_surtax = paid_by_type.get(TAX_TYPE_SURTAX, 0)
    paid_cit = paid_by_type.get(TAX_TYPE_CIT, 0)
    vat_reserve = max(vat_liability - paid_vat, 0)
    surtax_reserve = max(surtax_liability - paid_surtax, 0)
    cit_reserve = max(cit_liability - paid_cit, 0)
    other_reserve = 0
    for declaration in declarations:
        if declaration.tax_type in (TAX_TYPE_DIVIDEND, TAX_TYPE_OTHER):
            other_reserve += max(int(declaration.remaining_cents), 0)

    return CompanyTaxPosition(
        estimated_vat_cents=estimated_vat,
        estimated_surtax_cents=estimated_surtax,
        estimated_cit_cents=estimated_cit,
        declared_vat_cents=int(declared_by_type.get(TAX_TYPE_VAT, 0)),
        paid_vat_cents=int(paid_vat),
        vat_reserve_cents=int(vat_reserve),
        declared_surtax_cents=int(
            declared_by_type.get(TAX_TYPE_SURTAX, 0)
        ),
        paid_surtax_cents=int(paid_surtax),
        surtax_reserve_cents=int(surtax_reserve),
        declared_cit_cents=int(declared_by_type.get(TAX_TYPE_CIT, 0)),
        paid_cit_cents=int(paid_cit),
        cit_reserve_cents=int(cit_reserve),
        total_declared_cents=int(total_declared),
        total_paid_cents=int(total_paid),
        total_reserve_cents=int(
            vat_reserve + surtax_reserve + cit_reserve + other_reserve
        ),
        vat_exemption_applied=bool(report.vat_exemption_applied),
    )


def project_tax_position(
    project: Project,
    *,
    project_profit=None,
) -> ProjectTaxPosition:
    project_profit = project_profit or project_profit_row(project)
    company_id = int(project.company_id) if project.company_id else 0
    estimated_vat = int(project_profit.vat_payable_cents or 0)
    estimated_surtax = int(project_profit.estimated_surtax_cents or 0)

    declarations = (
        CompanyTaxDeclaration.query.filter(
            CompanyTaxDeclaration.company_id == company_id,
            CompanyTaxDeclaration.project_id == int(project.id),
            CompanyTaxDeclaration.status != "cancelled",
            CompanyTaxDeclaration.tax_type.in_(
                [TAX_TYPE_VAT, TAX_TYPE_SURTAX]
            ),
        ).all()
        if company_id
        else []
    )
    declared_vat = sum(
        int(row.declared_cents or 0)
        for row in declarations
        if row.tax_type == TAX_TYPE_VAT
    )
    declared_surtax = sum(
        int(row.declared_cents or 0)
        for row in declarations
        if row.tax_type == TAX_TYPE_SURTAX
    )
    payments = (
        CompanyTaxPayment.query.join(
            CompanyTaxDeclaration,
            CompanyTaxDeclaration.id == CompanyTaxPayment.declaration_id,
        )
        .filter(
            CompanyTaxPayment.company_id == company_id,
            CompanyTaxPayment.project_id == int(project.id),
            CompanyTaxPayment.is_void.is_(False),
            CompanyTaxDeclaration.status != "cancelled",
        )
        .all()
        if company_id
        else []
    )
    paid_vat = sum(
        int(payment.amount_cents or 0)
        for payment in payments
        if payment.declaration.tax_type == TAX_TYPE_VAT
    )
    closed_vat, closed_surtax = closed_vat_payment_breakdown(
        project_id=int(project.id)
    )
    paid_vat += closed_vat
    paid_surtax = sum(
        int(payment.amount_cents or 0)
        for payment in payments
        if payment.declaration.tax_type == TAX_TYPE_SURTAX
    )
    paid_surtax += closed_surtax
    # 项目口径采用“估算与已申报取较大值”，避免新增收入后仍按旧申报额低估预留。
    vat_liability = max(estimated_vat, declared_vat)
    surtax_liability = max(estimated_surtax, declared_surtax)
    vat_reserve = max(vat_liability - paid_vat, 0)
    surtax_reserve = max(surtax_liability - paid_surtax, 0)
    return ProjectTaxPosition(
        estimated_vat_cents=estimated_vat,
        estimated_surtax_cents=estimated_surtax,
        paid_vat_cents=int(paid_vat),
        paid_surtax_cents=int(paid_surtax),
        vat_reserve_cents=int(vat_reserve),
        surtax_reserve_cents=int(surtax_reserve),
        total_reserve_cents=int(vat_reserve + surtax_reserve),
        total_paid_cents=int(paid_vat + paid_surtax),
    )


def tax_estimate_for_declaration(
    company,
    start_date: date,
    end_date: date,
    tax_type: str,
    *,
    project: Project | None = None,
) -> int:
    if project is not None and tax_type in (TAX_TYPE_VAT, TAX_TYPE_SURTAX):
        project_row = project_profit_row(project)
        if tax_type == TAX_TYPE_VAT:
            return int(project_row.vat_payable_cents)
        return int(project_row.estimated_surtax_cents)
    report = company_profit_report(
        company, start_date=start_date, end_date=end_date
    )
    if tax_type == TAX_TYPE_VAT:
        return int(report.vat_payable_cents)
    if tax_type == TAX_TYPE_SURTAX:
        return int(report.surtax_cents)
    if tax_type == TAX_TYPE_CIT:
        return int(report.corporate_income_tax_cents)
    if tax_type == TAX_TYPE_DIVIDEND:
        declarations = DividendDeclaration.query.filter(
            DividendDeclaration.company_id == int(company.id),
            DividendDeclaration.status != "cancelled",
            DividendDeclaration.period_end >= start_date,
            DividendDeclaration.period_start <= end_date,
        ).all()
        return sum(
            int(payout.tax_cents or 0)
            for declaration in declarations
            for payout in declaration.payouts
            if payout.status != "cancelled"
        )
    return 0


__all__ = [name for name in dir() if not name.startswith("__")]
