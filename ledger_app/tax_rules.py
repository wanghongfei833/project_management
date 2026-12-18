"""税费规则常量与纯计算辅助函数。"""
from __future__ import annotations

from calendar import monthrange
from datetime import date

TAX_TYPE_VAT = "vat"
TAX_TYPE_SURTAX = "surtax"
TAX_TYPE_CIT = "cit"
TAX_TYPE_DIVIDEND = "dividend"
TAX_TYPE_OTHER = "other"

TAX_TYPE_CHOICES = [
    (TAX_TYPE_VAT, "增值税"),
    (TAX_TYPE_SURTAX, "附加税"),
    (TAX_TYPE_CIT, "企业所得税"),
    (TAX_TYPE_DIVIDEND, "分红个税"),
    (TAX_TYPE_OTHER, "其他税费"),
]

TAX_TYPE_LABELS = dict(TAX_TYPE_CHOICES)

TAX_STATUS_LABELS = {
    "declared": "已申报待缴",
    "partially_paid": "部分缴纳",
    "paid": "已缴清",
    "cancelled": "已取消",
}

TAX_PAYMENT_METHODS = ["银行转账", "三方协议扣款", "现金", "其他"]

SMALL_SCALE_EXEMPTION_PERIODS = {
    "none": "不启用免税额度",
    "month": "按月免税额度",
    "quarter": "按季免税额度",
}


def is_whole_month(start_date: date, end_date: date) -> bool:
    return (
        start_date.day == 1
        and start_date.year == end_date.year
        and start_date.month == end_date.month
        and end_date.day == monthrange(end_date.year, end_date.month)[1]
    )


def is_whole_quarter(start_date: date, end_date: date) -> bool:
    first_month = ((start_date.month - 1) // 3) * 3 + 1
    last_month = first_month + 2
    last_day = monthrange(start_date.year, last_month)[1]
    return (
        start_date.year == end_date.year
        and start_date.month == first_month
        and start_date.day == 1
        and end_date.month == last_month
        and end_date.day == last_day
    )


def small_scale_exemption_applies(
    profile,
    start_date: date,
    end_date: date,
    taxable_sales_cents: int,
) -> bool:
    if getattr(profile, "taxpayer_type", None) != "small_scale":
        return False
    period = getattr(profile, "small_scale_exemption_period", "none") or "none"
    threshold = int(
        getattr(profile, "small_scale_exemption_threshold_cents", 0) or 0
    )
    if period == "none" or threshold <= 0:
        return False
    if int(taxable_sales_cents or 0) > threshold:
        return False
    if period == "month":
        return is_whole_month(start_date, end_date)
    if period == "quarter":
        return is_whole_quarter(start_date, end_date)
    return False


__all__ = [name for name in dir() if not name.startswith("__")]
