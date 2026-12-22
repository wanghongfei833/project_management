"""发票台账：税额拆分、附件、查重和业务归集。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from flask import current_app, request
from flask_login import current_user

from ..extensions import db
from ..models import (
    Invoice,
    InvoiceAllocation,
    InvoiceAttachment,
    Transaction,
    TransactionType,
)
from ..upload_paths import (
    attachment_display_name,
    attachment_disk_suffix,
    invoice_attachment_relpath,
)
from ..utils import safe_join_upload, sha256_file


INVOICE_DIRECTIONS = {
    "input": "进项发票",
    "output": "销项发票",
}

INVOICE_TYPES = {
    "digital_special": "数电专用发票",
    "digital_general": "数电普通发票",
    "vat_special": "增值税专用发票",
    "vat_general": "增值税普通发票",
    "other": "其他票据",
}

INVOICE_STATUS_LABELS = {
    "pending": "待核验",
    "verified": "已核验",
    "rejected": "已驳回",
    "red_flushed": "已红冲",
    "cancelled": "已作废",
}

INVOICE_STATUS_CLASSES = {
    "pending": "amber",
    "verified": "green",
    "rejected": "gray",
    "red_flushed": "gray",
    "cancelled": "gray",
}

TAX_RATE_CHOICES = [
    ("0", "0%"),
    ("0.01", "1%"),
    ("0.03", "3%"),
    ("0.06", "6%"),
    ("0.09", "9%"),
    ("0.13", "13%"),
]

PRICE_TAX_MODES = {
    "inclusive": "含税金额",
    "exclusive": "不含税金额",
}


def normalize_tax_rate(value) -> Decimal:
    try:
        rate = Decimal(str(value or 0))
    except Exception:
        rate = Decimal("0")
    if rate > Decimal("1"):
        rate = rate / Decimal("100")
    return max(Decimal("0"), min(rate, Decimal("1"))).quantize(
        Decimal("0.0001")
    )


def normalize_price_tax_mode(value) -> str:
    mode = str(value or "inclusive").strip().lower()
    return mode if mode in PRICE_TAX_MODES else "inclusive"


def split_tax_amount(
    amount_cents: int, tax_rate, price_tax_mode="inclusive"
) -> tuple[int, int, int]:
    """按金额口径拆分未税金额、税额和价税合计。"""
    amount = int(amount_cents or 0)
    rate = normalize_tax_rate(tax_rate)
    mode = normalize_price_tax_mode(price_tax_mode)
    if amount == 0:
        return 0, 0, 0
    if amount < 0:
        net, tax, total = split_tax_amount(-amount, rate, mode)
        return -net, -tax, -total
    if mode == "exclusive":
        net = amount
        tax = int(
            (Decimal(net) * rate).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        return net, tax, net + tax
    net = int(
        (Decimal(amount) / (Decimal("1") + rate)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
    tax = amount - net
    return net, tax, amount


def split_gross_amount(
    total_cents: int, tax_rate
) -> tuple[int, int, int]:
    """按价税合计和税率拆分未税金额、税额。"""
    return split_tax_amount(total_cents, tax_rate, "inclusive")


def find_duplicate_invoice(
    company_id: int,
    direction: str,
    invoice_code: str | None,
    invoice_number: str,
    *,
    exclude_id: int | None = None,
) -> Invoice | None:
    code = (invoice_code or "").strip() or None
    number = (invoice_number or "").strip()
    if not number:
        return None
    query = Invoice.query.filter_by(
        company_id=int(company_id),
        direction=direction,
        invoice_number=number,
    )
    if exclude_id:
        query = query.filter(Invoice.id != int(exclude_id))
    for row in query.all():
        if (row.invoice_code or "") == (code or ""):
            return row
    return None


def save_invoice_attachments(
    invoice: Invoice, *, field_name: str = "invoice_files"
) -> int:
    upload_root = current_app.config["UPLOAD_FOLDER"]
    files = request.files.getlist(field_name)
    existing = InvoiceAttachment.query.filter_by(invoice_id=int(invoice.id)).count()
    valid_files = [
        f for f in files if f and getattr(f, "filename", "")
    ]
    if existing + len(valid_files) > 10:
        return 0
    saved = 0
    for file in valid_files:
        display_name = attachment_display_name(file.filename)
        try:
            attachment_disk_suffix(display_name)
        except ValueError:
            continue
        file.stream.seek(0)
        digest = sha256_file(file.stream)
        file.stream.seek(0)
        relpath = invoice_attachment_relpath(
            int(invoice.company_id),
            int(invoice.id),
            digest,
            display_name,
        )
        abs_path = safe_join_upload(upload_root, relpath)
        Path(abs_path).parent.mkdir(parents=True, exist_ok=True)
        file.save(abs_path)
        db.session.add(
            InvoiceAttachment(
                invoice_id=int(invoice.id),
                filename=display_name,
                stored_path=relpath,
                sha256=digest,
                uploaded_by_user_id=(
                    int(current_user.id)
                    if getattr(current_user, "is_authenticated", False)
                    else None
                ),
            )
        )
        saved += 1
    return saved


def invoice_allocated_cents(invoice: Invoice) -> int:
    return int(
        db.session.query(
            db.func.coalesce(db.func.sum(InvoiceAllocation.total_cents), 0)
        )
        .filter(InvoiceAllocation.invoice_id == int(invoice.id))
        .scalar()
        or 0
    )


def create_invoice_allocation(
    invoice: Invoice,
    *,
    total_cents: int,
    transaction: Transaction | None = None,
    project_id: int | None = None,
    outsourcing_item_id: int | None = None,
    note: str | None = None,
    created_by_user_id: int | None = None,
) -> InvoiceAllocation:
    total = int(total_cents)
    if total <= 0:
        raise ValueError("归集金额必须大于 0")
    if invoice.is_red:
        raise ValueError("红冲发票不能继续归集")
    allocated = invoice_allocated_cents(invoice)
    if allocated + total > int(invoice.total_cents or 0):
        raise ValueError("归集金额超过发票价税合计")

    if transaction is not None:
        if transaction.company_id and int(transaction.company_id) != int(invoice.company_id):
            raise ValueError("发票与流水不属于同一公司")
        if invoice.direction == "output" and transaction.type != TransactionType.INCOME.value:
            raise ValueError("销项发票只能关联收入流水")
        if invoice.direction == "input" and transaction.type != TransactionType.EXPENSE.value:
            raise ValueError("进项发票只能关联支出流水")
        project_id = int(transaction.project_id) if transaction.project_id else project_id

    invoice_total = int(invoice.total_cents or 0)
    if invoice_total <= 0:
        net_cents, tax_cents = 0, 0
    else:
        ratio = Decimal(total) / Decimal(invoice_total)
        tax_cents = int(
            (Decimal(int(invoice.tax_amount_cents or 0)) * ratio).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        net_cents = total - tax_cents

    allocation = InvoiceAllocation(
        invoice_id=int(invoice.id),
        project_id=int(project_id) if project_id else None,
        transaction_id=int(transaction.id) if transaction is not None else None,
        outsourcing_item_id=(
            int(outsourcing_item_id) if outsourcing_item_id else None
        ),
        amount_excl_tax_cents=int(net_cents),
        tax_amount_cents=int(tax_cents),
        total_cents=total,
        note=(note or "").strip() or None,
        created_by_user_id=created_by_user_id,
    )
    db.session.add(allocation)
    if transaction is not None:
        transaction.invoice_status = "done"
    return allocation


def recalculate_invoice_allocations(invoice: Invoice) -> int:
    """按发票当前未税/税额重新拆分所有归集记录，保留每笔归集总额。"""
    invoice_total = int(invoice.total_cents or 0)
    invoice_tax = int(invoice.tax_amount_cents or 0)
    changed = 0
    for allocation in invoice.allocations:
        allocation_total = int(allocation.total_cents or 0)
        if invoice_total == 0 or allocation_total == 0:
            tax_cents = 0
        else:
            tax_cents = int(
                (
                    Decimal(invoice_tax)
                    * Decimal(allocation_total)
                    / Decimal(invoice_total)
                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
        net_cents = allocation_total - tax_cents
        if (
            int(allocation.tax_amount_cents or 0) != tax_cents
            or int(allocation.amount_excl_tax_cents or 0) != net_cents
        ):
            allocation.tax_amount_cents = tax_cents
            allocation.amount_excl_tax_cents = net_cents
            changed += 1
    return changed


def valid_invoice_condition():
    """参与管理口径税额计算的发票状态（红票以负数参与）。"""
    return Invoice.status.in_(["pending", "verified", "red_flushed"])


def tax_allocations_by_transaction(
    company_id: int, transaction_ids, *, output_details=None
) -> dict[int, dict[str, int]]:
    ids = {int(tid) for tid in transaction_ids if tid}
    result: dict[int, dict[str, int]] = {
        tid: {
            "input_net": 0,
            "input_tax": 0,
            "input_deductible_tax": 0,
            "input_allocated": 0,
            "output_net": 0,
            "output_tax": 0,
            "output_allocated": 0,
        }
        for tid in ids
    }
    if not ids:
        return result
    rows = (
        db.session.query(InvoiceAllocation, Invoice)
        .join(Invoice, Invoice.id == InvoiceAllocation.invoice_id)
        .filter(
            Invoice.company_id == int(company_id),
            InvoiceAllocation.transaction_id.in_(ids),
            valid_invoice_condition(),
        )
        .all()
    )
    for allocation, invoice in rows:
        tid = int(allocation.transaction_id)
        entry = result.setdefault(
            tid,
            {
                "input_net": 0,
                "input_tax": 0,
                "input_deductible_tax": 0,
                "input_allocated": 0,
                "output_net": 0,
                "output_tax": 0,
                "output_allocated": 0,
            },
        )
        if invoice.direction == "input":
            entry["input_net"] += int(allocation.amount_excl_tax_cents or 0)
            entry["input_tax"] += int(allocation.tax_amount_cents or 0)
            if invoice.is_deductible:
                entry["input_deductible_tax"] += int(
                    allocation.tax_amount_cents or 0
                )
            entry["input_allocated"] += int(allocation.total_cents or 0)
        else:
            if output_details is not None:
                output_details.setdefault(tid, []).append(
                    (allocation.total_cents, invoice.tax_rate, allocation.tax_amount_cents)
                )
            entry["output_net"] += int(allocation.amount_excl_tax_cents or 0)
            entry["output_tax"] += int(allocation.tax_amount_cents or 0)
            entry["output_allocated"] += int(allocation.total_cents or 0)
    return result


__all__ = [name for name in dir() if not name.startswith("__")]
