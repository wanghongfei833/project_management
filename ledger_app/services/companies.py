"""多公司主体：公司切换、访问权限和税务档案。"""
from __future__ import annotations

from datetime import date

from flask import has_request_context, session
from flask_login import current_user

from ..extensions import db
from ..models import (
    Company,
    CompanyTaxProfile,
    CompanyUserRole,
    Role,
    User,
)


DEFAULT_COMPANY_NAME = "成都星瞳科技有限责任公司"
SECOND_COMPANY_NAME = "成都泽言材料有限责任公司"


def _user_is_platform_admin(user) -> bool:
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "role", None) == Role.ADMIN.value
    )


def get_or_create_default_company() -> Company:
    company = (
        Company.query.filter_by(is_default=True)
        .order_by(Company.id.asc())
        .first()
    )
    if company is None:
        company = Company.query.order_by(Company.id.asc()).first()
    if company is not None:
        return company

    now = date.today()
    company = Company(
        name=DEFAULT_COMPANY_NAME,
        short_name="成都星瞳",
        taxpayer_type="small_scale",
        is_default=True,
        is_active=True,
        sort_order=0,
    )
    db.session.add(company)
    db.session.flush()
    db.session.add(
        CompanyTaxProfile(
            company_id=int(company.id),
            taxpayer_type="small_scale",
            default_vat_rate=0.01,
            input_vat_deductible=False,
            small_scale_exemption_period="none",
            small_scale_exemption_threshold_cents=0,
            corporate_income_tax_rate=0.25,
            surtax_rate=0.12,
            dividend_tax_rate=0.20,
            statutory_reserve_rate=0.10,
            effective_from=date(2026, 1, 1),
            note="系统默认公司税务档案",
        )
    )
    db.session.flush()
    return company


def accessible_companies(user=None) -> list[Company]:
    if user is None:
        if not has_request_context() or not getattr(
            current_user, "is_authenticated", False
        ):
            company = get_or_create_default_company()
            return [company] if company else []
        user = current_user

    if _user_is_platform_admin(user):
        return (
            Company.query.filter_by(is_active=True)
            .order_by(Company.is_default.desc(), Company.sort_order.asc(), Company.id.asc())
            .all()
        )

    return (
        Company.query.join(
            CompanyUserRole,
            CompanyUserRole.company_id == Company.id,
        )
        .filter(
            CompanyUserRole.user_id == int(user.id),
            CompanyUserRole.is_active.is_(True),
            Company.is_active.is_(True),
        )
        .order_by(Company.is_default.desc(), Company.sort_order.asc(), Company.id.asc())
        .all()
    )


def user_can_access_company(user, company_id: int) -> bool:
    if _user_is_platform_admin(user):
        return (
            Company.query.filter_by(
                id=int(company_id), is_active=True
            ).first()
            is not None
        )
    return (
        CompanyUserRole.query.join(
            Company, Company.id == CompanyUserRole.company_id
        )
        .filter(
            CompanyUserRole.user_id == int(user.id),
            CompanyUserRole.company_id == int(company_id),
            CompanyUserRole.is_active.is_(True),
            Company.is_active.is_(True),
        )
        .first()
        is not None
    )


def company_accessible_users(company_id: int) -> list[User]:
    users = (
        User.query.join(
            CompanyUserRole,
            CompanyUserRole.user_id == User.id,
        )
        .filter(
            CompanyUserRole.company_id == int(company_id),
            CompanyUserRole.is_active.is_(True),
            User.is_active.is_(True),
        )
        .order_by(User.username.asc())
        .all()
    )
    existing_ids = {int(user.id) for user in users}
    platform_admins = (
        User.query.filter(
            User.is_active.is_(True),
            User.role == Role.ADMIN.value,
        )
        .order_by(User.username.asc())
        .all()
    )
    for admin_user in platform_admins:
        if int(admin_user.id) not in existing_ids:
            users.append(admin_user)
    return sorted(users, key=lambda user: user.username)


def user_company_role(user, company_id: int) -> str | None:
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if _user_is_platform_admin(user):
        return "company_admin"
    row = CompanyUserRole.query.filter_by(
        user_id=int(user.id),
        company_id=int(company_id),
        is_active=True,
    ).first()
    return row.role if row else None


def can_manage_company(user, company_id: int) -> bool:
    role = user_company_role(user, company_id)
    return role in ("company_admin", "finance") or bool(
        getattr(user, "is_finance", False) and role is not None
    )


def can_access_company_finance(user, company_id: int) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if not user_can_access_company(user, company_id):
        return False
    if _user_is_platform_admin(user) or bool(getattr(user, "is_finance", False)):
        return True
    return user_company_role(user, company_id) in (
        "company_admin",
        "finance",
    )


def can_manage_company_access(user) -> bool:
    return _user_is_platform_admin(user)


def get_active_company() -> Company | None:
    if not has_request_context():
        return get_or_create_default_company()
    user = current_user if getattr(current_user, "is_authenticated", False) else None
    companies = accessible_companies(user)
    if not companies:
        return None

    allowed = {int(company.id) for company in companies}
    selected = session.get("active_company_id")
    try:
        selected_id = int(selected) if selected is not None else None
    except (TypeError, ValueError):
        selected_id = None
    if selected_id not in allowed:
        selected_id = int(companies[0].id)
        session["active_company_id"] = selected_id
    return next(
        company for company in companies if int(company.id) == selected_id
    )


def active_company_id() -> int | None:
    company = get_active_company()
    return int(company.id) if company is not None else None


def project_company_id(project) -> int | None:
    if project is None:
        return None
    return int(project.company_id) if project.company_id else None


def project_in_active_company(project) -> bool:
    if project is None:
        return False
    active_id = active_company_id()
    if active_id is None:
        return True
    project_company = project_company_id(project)
    if project_company is None:
        active_company = get_active_company()
        return bool(active_company and active_company.is_default)
    return project_company == active_id


def transaction_company_id(tx) -> int | None:
    if tx is None:
        return None
    if getattr(tx, "company_id", None):
        return int(tx.company_id)
    project = getattr(tx, "project", None)
    if project is not None:
        return project_company_id(project)
    return None


def transaction_in_active_company(tx) -> bool:
    if tx is None:
        return False
    active_id = active_company_id()
    if active_id is None:
        return True
    tx_company = transaction_company_id(tx)
    if tx_company is None:
        active_company = get_active_company()
        return bool(active_company and active_company.is_default)
    return tx_company == active_id


def tax_profile_for_company(
    company_id: int, *, on_date: date | None = None
) -> CompanyTaxProfile:
    target_date = on_date or date.today()
    profiles = (
        CompanyTaxProfile.query.filter_by(company_id=int(company_id))
        .order_by(
            CompanyTaxProfile.effective_from.desc(),
            CompanyTaxProfile.id.desc(),
        )
        .all()
    )
    for profile in profiles:
        if profile.effective_from and profile.effective_from > target_date:
            continue
        if profile.effective_to and profile.effective_to < target_date:
            continue
        return profile
    if profiles:
        return profiles[-1]
    company = db.session.get(Company, int(company_id))
    profile = CompanyTaxProfile(
        company_id=int(company_id),
        taxpayer_type=(
            company.taxpayer_type if company is not None else "small_scale"
        ),
        default_vat_rate=0.13 if company and company.taxpayer_type == "general" else 0.01,
        input_vat_deductible=bool(
            company and company.taxpayer_type == "general"
        ),
        small_scale_exemption_period="none",
        small_scale_exemption_threshold_cents=0,
        corporate_income_tax_rate=0.25,
        surtax_rate=0.12,
        dividend_tax_rate=0.20,
        statutory_reserve_rate=0.10,
        effective_from=date(2026, 1, 1),
        note="系统自动补齐默认税务档案",
    )
    db.session.add(profile)
    db.session.flush()
    return profile


def ensure_company_for_legacy_project(project, *, commit: bool = False) -> Company:
    company = get_or_create_default_company()
    if project is not None and not project.company_id:
        project.company_id = int(company.id)
        if commit:
            db.session.commit()
    return company


__all__ = [name for name in dir() if not name.startswith("__")]
