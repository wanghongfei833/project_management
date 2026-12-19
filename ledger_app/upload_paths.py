"""凭证在磁盘上的相对路径与原始文件名（支持中文等非 ASCII 展示名）。"""

from __future__ import annotations

import re
from pathlib import Path

# 磁盘文件后缀白名单（小写）；其余归为 .bin，避免奇怪扩展名
ALLOWED_SUFFIXES = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".bmp",
        ".pdf",
        ".ofd",
        ".xml",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".zip",
        ".rar",
        ".7z",
        ".txt",
        ".csv",
        ".md",
    }
)


def attachment_display_name(upload_filename: str | None) -> str:
    """用于界面与下载展示的文件名，保留 Unicode，去掉路径与非法字符。"""
    if not upload_filename:
        return "file"
    name = Path(str(upload_filename)).name.replace("\x00", "").strip()
    if not name or name in (".", ".."):
        return "file"
    return name[:250]


def attachment_disk_suffix(display_name: str) -> str:
    suf = Path(display_name).suffix.lower()
    if suf in ALLOWED_SUFFIXES:
        return suf
    # 不在白名单内的后缀一律拒绝
    raise ValueError(f"不允许上传 {suf} 格式的文件")


def transaction_attachment_relpath(
    project_id: int, transaction_id: int, digest_hex: str, display_name: str
) -> str:
    suffix = attachment_disk_suffix(display_name)
    d = digest_hex[:16]
    return f"projects/{int(project_id)}/t{int(transaction_id)}_{d}{suffix}"


def project_update_attachment_relpath(
    project_id: int, update_id: int, digest_hex: str, display_name: str
) -> str:
    suffix = attachment_disk_suffix(display_name)
    d = digest_hex[:16]
    return f"projects/{int(project_id)}/updates/u{int(update_id)}_{d}{suffix}"


def fund_transfer_attachment_relpath(
    project_id: int, transfer_id: int, digest_hex: str, display_name: str
) -> str:
    suffix = attachment_disk_suffix(display_name)
    d = digest_hex[:16]
    return f"projects/{int(project_id)}/fund-transfers/ft{int(transfer_id)}_{d}{suffix}"


def invoice_attachment_relpath(
    company_id: int, invoice_id: int, digest_hex: str, display_name: str
) -> str:
    suffix = attachment_disk_suffix(display_name)
    d = digest_hex[:16]
    return (
        f"companies/{int(company_id)}/invoices/"
        f"i{int(invoice_id)}_{d}{suffix}"
    )


def tax_payment_voucher_relpath(
    company_id: int, payment_id: int, digest_hex: str, display_name: str
) -> str:
    suffix = attachment_disk_suffix(display_name)
    d = digest_hex[:16]
    return (
        f"companies/{int(company_id)}/tax/"
        f"p{int(payment_id)}_{d}{suffix}"
    )


def pending_invoice_edit_relpath(
    company_id: int, request_id: int, digest_hex: str, display_name: str
) -> str:
    suffix = attachment_disk_suffix(display_name)
    d = digest_hex[:16]
    return (
        f"companies/{int(company_id)}/pending-invoice-edits/"
        f"e{int(request_id)}_{d}{suffix}"
    )
