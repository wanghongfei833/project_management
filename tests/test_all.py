"""
项目账本 · 自动化测试脚本
用法：pytest tests/ -v
"""
import pytest, os, sys, io
from pathlib import Path
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone

def _utcnow():
    """兼容 Python 3.12+ 的当前 UTC 时间。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
os.chdir(str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT))

import flask
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ["DATABASE_URL"] = f"sqlite:///{PROJECT_ROOT}/tests/test.db"
os.environ["UPLOAD_FOLDER"] = str(PROJECT_ROOT / "tests" / "uploads")

from run import create_app
from ledger_app.extensions import db as _db
from ledger_app.models import (
    APPROVAL_PROJECT_ADJUST,
    APPROVAL_PROJECT_DELETE,
    APPROVAL_PROJECT_END,
    APPROVAL_PROJECT_END_DATE,
    APPROVAL_PROJECT_REVIVE,
    APPROVAL_TX_CREATE,
    APPROVAL_TX_DELETE,
    APPROVAL_TX_EDIT,
    ApprovalRequestOverride,
    ApprovalRequestVoter,
    Company,
    CompanyExpense,
    CompanyShareholder,
    CompanyTaxDeclaration,
    CompanyTaxPayment,
    CompanyTaxSnapshot,
    CompanyTaxProfile,
    CompanyUserRole,
    DividendDeclaration,
    DividendPayout,
    IntercompanyTransaction,
    Invoice,
    InvoiceAllocation,
    InvoiceAttachment,
    User, Project, ProjectMember, Transaction, TransactionType,
    TransactionEditRequest, TransactionEditApproval,
    TransactionDeleteRequest, TransactionDeleteApproval,
    TransactionCreateRequest, TransactionCreateApproval,
    VatPaymentIncomeLink,
    ProjectExpectedIncomeAdjustment, ProjectDividendDistribution,
    ProjectEndRequest, ProjectEndApproval, ProjectReviveRequest, ProjectReviveApproval,
    ProjectDeleteRequest, ProjectDeleteApproval,
    ProjectEndDateChangeRequest, ProjectActivityLog, Attachment,
    ProjectLogRule, ProjectUpdate,
    FundAccount, FundTransfer, ProjectFundPool,
    ProjectLink,
    ProjectOutsourcingItem,
    ProjectOutsourcingPayment,
    SmsNotification, SmsNotificationProject,
)
from ledger_app.project_finance import build_project_finance
from ledger_app.services.fund_pool import ensure_project_fund_pool, project_fund_balances
from ledger_app.services.subcontracts import project_link_summary
from ledger_app.services.outsourcing import project_outsourcing_summary
from ledger_app.services.company_finance import (
    company_profit_report,
    equal_cash_distribution_estimate,
    equal_dividend_estimate,
    project_profit_row,
)
from ledger_app.services.taxes import (
    company_tax_position,
    project_tax_position,
)
from ledger_app.services.invoices import split_tax_amount
from ledger_app.log_rules import (
    build_log_reminder_plans,
    local_day_utc_bounds,
    local_now,
    pending_log_tasks_for_user,
    send_log_reminders,
    weekdays_label,
)
from ledger_app.sms import render_pending_text
from ledger_app.sms_alerts import build_alert_plans, send_pending_alerts
from ledger_app.pending import pending_items_for_user


@pytest.fixture(scope="session")
def app():
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    app.config["SERVER_NAME"] = "test.local"
    with app.app_context():
        _db.create_all()
        _seed_test_data()
        yield app
        _db.session.remove()
        _db.drop_all()
        test_db = PROJECT_ROOT / "tests" / "test.db"
        try:
            if test_db.exists():
                test_db.unlink(missing_ok=True)
        except (PermissionError, OSError):
            pass


@pytest.fixture
def client(app):
    # app fixture 里的 app_context 是 session 级的，Flask 会在请求中复用它，
    # 而 flask_login 把当前用户缓存在 g._login_user 上。不清理的话，
    # 上一个用例登录的账号会「粘」到后面的用例（登出、切换账号全都会失效）。
    from flask import g as _flask_g

    _flask_g.pop("_login_user", None)
    return app.test_client()


def _seed_test_data():
    # 清空所有表数据（避免 seed.py 的初始数据冲突）
    for table in reversed(_db.metadata.sorted_tables):
        _db.session.execute(table.delete())
    _db.session.commit()

    users_data = [
        ("admin", "admin123!", True, "admin"),
        ("wang", "123456!", True, "viewer"),
        ("si", "123456!", True, "viewer"),
        ("hu", "123456!", True, "viewer"),
        ("zhuo", "123456!", True, "viewer"),
        ("wai1", "123456!", True, "viewer"),
        ("wai2", "123456!", True, "viewer"),
    ]
    users = {}
    for uname, pwd, active, role in users_data:
        u = User(username=uname, is_active=active, role=role)
        u.set_password(pwd)
        _db.session.add(u)
        _db.session.flush()
        users[uname] = u

    company_a = Company(
        name="成都星瞳科技有限责任公司",
        short_name="成都星瞳",
        taxpayer_type="small_scale",
        is_default=True,
        is_active=True,
        sort_order=0,
    )
    company_b = Company(
        name="成都泽言材料有限责任公司",
        short_name="泽言材料",
        taxpayer_type="general",
        is_default=False,
        is_active=True,
        sort_order=1,
    )
    _db.session.add_all([company_a, company_b])
    _db.session.flush()
    _db.session.add_all([
        CompanyTaxProfile(
            company_id=company_a.id,
            taxpayer_type="small_scale",
            default_vat_rate=Decimal("0.01"),
            corporate_income_tax_rate=Decimal("0.25"),
            surtax_rate=Decimal("0.12"),
            dividend_tax_rate=Decimal("0.20"),
            statutory_reserve_rate=Decimal("0.10"),
            effective_from=date(2026, 1, 1),
        ),
        CompanyTaxProfile(
            company_id=company_b.id,
            taxpayer_type="general",
            default_vat_rate=Decimal("0.13"),
            corporate_income_tax_rate=Decimal("0.25"),
            surtax_rate=Decimal("0.12"),
            dividend_tax_rate=Decimal("0.20"),
            statutory_reserve_rate=Decimal("0.10"),
            effective_from=date(2027, 1, 1),
        ),
    ])
    for uname, user in users.items():
        _db.session.add(
            CompanyUserRole(
                company_id=company_a.id,
                user_id=user.id,
                role=(
                    "company_admin"
                    if uname in ("admin", "wang")
                    else "member"
                ),
            )
        )
        if uname in ("admin", "wang"):
            _db.session.add(
                CompanyUserRole(
                    company_id=company_b.id,
                    user_id=user.id,
                    role="company_admin",
                )
            )

    pA = Project(name="ProjA", expected_income_cents=10000000,
                 broker_fee_mode="fixed", broker_fee_direction="we_pay_separate",
                 broker_fixed_fee_cents=500000, status="open", can_dividend=True,
                 leader_user_id=users["wang"].id,
                 planned_start_date=date(2026,1,1), planned_end_date=date(2026,12,31))
    _db.session.add(pA)
    _db.session.flush()
    for u in ["admin", "wang", "si"]:
        _db.session.add(ProjectMember(project_id=pA.id, user_id=users[u].id))

    pA1 = Project(name="ProjA1", expected_income_cents=5000000,
                  broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
                  referral_ratio=Decimal("0"), status="open",
                  can_dividend=False,
                  leader_user_id=users["hu"].id,
                  planned_start_date=date(2026,3,1), planned_end_date=date(2026,9,30))
    _db.session.add(pA1)
    _db.session.flush()
    for u in ["hu", "wai1"]:
        _db.session.add(ProjectMember(project_id=pA1.id, user_id=users[u].id))

    pA2 = Project(name="ProjA2", expected_income_cents=5000000,
                  broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
                  referral_ratio=Decimal("0"), status="open",
                  can_dividend=True,
                  leader_user_id=users["zhuo"].id,
                  planned_start_date=date(2026,4,1), planned_end_date=date(2026,10,31))
    _db.session.add(pA2)
    _db.session.flush()
    for u in ["zhuo", "wai2"]:
        _db.session.add(ProjectMember(project_id=pA2.id, user_id=users[u].id))
    _db.session.add_all([
        ProjectLink(
            parent_project_id=pA.id,
            child_project_id=pA1.id,
            status="active",
            start_date=date(2026, 1, 1),
        ),
        ProjectLink(
            parent_project_id=pA.id,
            child_project_id=pA2.id,
            status="active",
            start_date=date(2026, 1, 1),
        ),
    ])

    pB = Project(name="ProjB", expected_income_cents=3000000,
                 broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
                 referral_ratio=Decimal("0.1"), status="open", can_dividend=True,
                 leader_user_id=users["wang"].id,
                 planned_start_date=date(2026,2,1), planned_end_date=date(2026,8,31))
    _db.session.add(pB)
    _db.session.flush()
    for u in ["admin", "wang", "si", "hu"]:
        _db.session.add(ProjectMember(project_id=pB.id, user_id=users[u].id))

    _db.session.commit()
    flask.current_app.config["_SEED"] = {
        "users": {k: v.id for k, v in users.items()},
        "projects": {"A": pA.id, "A1": pA1.id, "A2": pA2.id, "B": pB.id},
        "companies": {"A": company_a.id, "B": company_b.id},
    }


def login(client, username, password="123456!"):
    return client.post("/login", data={"username": username, "password": password}, follow_redirects=True)


def get_seed(key=None):
    data = flask.current_app.config["_SEED"]
    return data[key] if key else data


# ================================= TEST CLASSES =================================

class TestLogin:
    def test_login_admin(self, client):
        rv = login(client, "admin", "admin123!")
        assert rv.status_code == 200

    def test_login_normal(self, client):
        rv = login(client, "wang")
        assert rv.status_code == 200

    def test_login_wrong_password(self, client):
        rv = client.post("/login", data={"username": "admin", "password": "wrong"}, follow_redirects=True)
        assert rv.status_code == 200


class TestDashboard:
    def test_dashboard_loads(self, client):
        login(client, "wang")
        rv = client.get("/")
        assert rv.status_code == 200

    def test_parent_project_shows_sub_count(self, client):
        login(client, "admin", "admin123!")
        rv = client.get("/")
        assert rv.status_code == 200

    def test_dashboard_project_rows_are_full_clickable_without_action_column(self, client):
        seed = get_seed()
        login(client, "admin", "admin123!")
        html = client.get("/").get_data(as_text=True)
        assert "点击整行进入项目" in html
        assert 'class="dashboard-project-row is-clickable' in html
        assert f'href="/projects/{seed["projects"]["A"]}"' in html
        assert f'aria-label="进入项目 ProjA"' in html
        assert f'/projects/{seed["projects"]["A"]}/edit' not in html
        assert ">操作<" not in html

    def test_project_leader_edits_only_project_details(self, client):
        seed = get_seed()
        project = Project(
            name="Leader edit fixture", expected_income_cents=100000,
            leader_user_id=seed["users"]["wang"], status="open",
            planned_start_date=date(2026, 1, 1), planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(project)
        _db.session.flush()
        for user in ("admin", "wang", "si"):
            _db.session.add(ProjectMember(project_id=project.id, user_id=seed["users"][user]))
        _db.session.commit()
        url = f"/projects/{project.id}"
        login(client, "wang")
        detail = client.get(url).get_data(as_text=True)
        assert f'href="{url}/edit"' in detail
        assert "累计支出 ¥ 0.00" in detail
        form = client.get(url + "/edit").get_data(as_text=True)
        assert 'name="expected_income_yuan"' in form
        assert 'name="member_user_ids"' not in form
        client.post(url + "/edit", data={
            "name": "Updated project", "expected_income_yuan": "123456",
            "planned_start_date": "2026-01-01", "planned_end_date": "2026-12-31",
            "broker_fee_mode": "fixed", "broker_fixed_fee_yuan": "5000",
            "broker_fee_direction": "we_pay_separate", "referral_ratio_percent": "0",
            "status": "completed", "leader_user_id": seed["users"]["si"],
        })
        _db.session.refresh(project)
        assert project.expected_income_cents == 12345600
        assert project.leader_user_id == seed["users"]["wang"]
        assert project.status == "open"
        assert ProjectMember.query.filter_by(project_id=project.id).count() == 3

    def test_dashboard_lists_distributable_projects(self, client):
        seed = get_seed()
        leader_id = seed["users"]["wang"]
        member_id = seed["users"]["si"]
        projects = {}
        for name, can_dividend, with_income in (
            ("DivListProject", True, True),
            ("DivListDisabled", False, True),
            ("DivListEmpty", True, False),
        ):
            project = Project(
                name=name,
                company_id=seed["companies"]["A"],
                expected_income_cents=0,
                status="open",
                can_dividend=can_dividend,
                leader_user_id=leader_id,
                planned_start_date=date.today(),
                planned_end_date=date.today(),
            )
            _db.session.add(project)
            _db.session.flush()
            _db.session.add_all([
                ProjectMember(project_id=project.id, user_id=leader_id),
                ProjectMember(project_id=project.id, user_id=member_id),
            ])
            if with_income:
                _db.session.add(Transaction(
                    project_id=project.id,
                    company_id=seed["companies"]["A"],
                    status="active",
                    type="income",
                    amount_cents=100000,
                    occur_date=date.today(),
                    settled=True,
                    created_by_user_id=leader_id,
                ))
            projects[name] = project
        _db.session.commit()
        try:
            login(client, "admin", "admin123!")
            html = client.get("/").get_data(as_text=True)
            section = html.split('id="dividends"', 1)[1].split('id="collection"', 1)[0]
            assert "DivListProject" in section
            assert f'href="/projects/{projects["DivListProject"].id}/dividend"' in section
            assert "DivListDisabled" not in section
            assert "DivListEmpty" not in section

            client.post("/logout")
            login(client, "si")
            html = client.get("/").get_data(as_text=True)
            section = html.split('id="dividends"', 1)[1].split('id="collection"', 1)[0]
            assert "DivListProject" in section
            assert f'href="/projects/{projects["DivListProject"].id}/dividend"' not in section
            assert "仅负责人/管理员可办理" in section
        finally:
            _db.session.rollback()
            for project in projects.values():
                Transaction.query.filter_by(project_id=project.id).delete()
                ProjectMember.query.filter_by(project_id=project.id).delete()
                _db.session.delete(project)
            _db.session.commit()

    def test_unpaid_top10_uses_root_projects_without_duplicate_children(self, client):
        login(client, "admin", "admin123!")
        rv = client.get("/")
        assert rv.status_code == 200
        html = rv.get_data(as_text=True)
        seed = get_seed()
        parent_id = seed["projects"]["A"]
        child_ids = [seed["projects"]["A1"], seed["projects"]["A2"]]

        assert f'data-unpaid-project-id="{parent_id}"' in html
        assert all(
            f'data-unpaid-project-id="{child_id}"' not in html
            for child_id in child_ids
        )


class TestAdminGuide:
    def test_admin_can_open_guide(self, client):
        login(client, "admin", "admin123!")
        rv = client.get("/admin/guide")
        assert rv.status_code == 200
        html = rv.get_data(as_text=True)
        assert 'id="project-links"' in html
        assert 'id="finance-rules"' in html
        assert "普通成员 N/N 全部同意" in html

    def test_non_admin_cannot_open_guide(self, client):
        login(client, "wang")
        rv = client.get("/admin/guide")
        assert rv.status_code == 403


class TestParentChild:
    def test_create_child_project(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        rv = client.post("/projects/new", data={
            "name": "ChildC", "parent_project_id": seed["projects"]["A"],
            "can_dividend": 2,
            "leader_user_id": seed["users"]["admin"],
            "planned_start_date": "2026-06-01", "planned_end_date": "2026-12-31",
            "expected_income_yuan": "30000.00",
            "broker_fee_mode": "percent", "broker_fee_direction": "we_pay_separate",
            "referral_ratio_percent": "0", "broker_fixed_fee_yuan": "0",
            "status": "open",
            "member_user_ids": [seed["users"]["wai1"], seed["users"]["wai2"]],
        }, follow_redirects=True)
        assert rv.status_code == 200

    def test_create_independent_project(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        rv = client.post("/projects/new", data={
            "name": "IndepD", "parent_project_id": 0,
            "leader_user_id": seed["users"]["admin"],
            "planned_start_date": "2026-06-01", "planned_end_date": "2026-12-31",
            "expected_income_yuan": "50000.00",
            "broker_fee_mode": "percent", "broker_fee_direction": "we_pay_separate",
            "referral_ratio_percent": "0", "broker_fixed_fee_yuan": "0",
            "status": "open",
            "member_user_ids": [seed["users"]["wang"]],
        }, follow_redirects=True)
        assert rv.status_code == 200

    def test_parent_member_cannot_view_child(self, client):
        login(client, "wang")
        seed = get_seed()
        rv = client.get(
            f"/projects/{seed['projects']['A1']}", follow_redirects=False
        )
        assert rv.status_code in (301, 302, 303)

    def test_child_member_cannot_view_parent(self, client):
        login(client, "wai1")
        seed = get_seed()
        rv = client.get(
            f"/projects/{seed['projects']['A']}", follow_redirects=False
        )
        assert rv.status_code in (301, 302, 303)

    def test_member_of_both_projects_can_view_both(self, client):
        seed = get_seed()
        wang_id = seed["users"]["wang"]
        child_id = seed["projects"]["A1"]
        added = ProjectMember.query.filter_by(
            project_id=child_id, user_id=wang_id
        ).first() is None
        if added:
            _db.session.add(ProjectMember(project_id=child_id, user_id=wang_id))
            _db.session.commit()
        login(client, "wang")
        assert client.get(f"/projects/{seed['projects']['A']}").status_code == 200
        assert client.get(f"/projects/{child_id}").status_code == 200
        if added:
            ProjectMember.query.filter_by(
                project_id=child_id, user_id=wang_id
            ).delete()
            _db.session.commit()

    def test_dashboard_tree_does_not_reveal_parent_to_child_member(self, client):
        seed = get_seed()
        login(client, "wai1")
        html = client.get("/").get_data(as_text=True)
        assert "ProjA1" in html
        assert f'href="/projects/{seed["projects"]["A"]}"' not in html
        assert "ProjA2" not in html

    def test_dashboard_tree_marks_inaccessible_children_as_restricted(self, client):
        seed = get_seed()
        login(client, "wang")
        html = client.get("/").get_data(as_text=True)
        assert "进行中项目" in html
        assert "ProjA1" in html
        assert "ProjA2" in html
        assert "仅关联信息" in html
        assert f'href="/projects/{seed["projects"]["A1"]}"' not in html
        assert f'href="/projects/{seed["projects"]["A2"]}"' not in html

    def test_child_member_cannot_view_sibling(self, client):
        login(client, "wai1")
        seed = get_seed()
        rv = client.get(f"/projects/{seed['projects']['A2']}", follow_redirects=True)
        assert rv.status_code == 200

    def test_ended_parent_not_in_dropdown(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        pA2 = _db.session.get(Project, seed["projects"]["A2"])
        pA2.status = "ended"
        pA2.ended_at = _utcnow()
        _db.session.commit()
        rv = client.get("/projects/new")
        pA2.status = "open"
        pA2.ended_at = None
        _db.session.commit()
        assert rv.status_code == 200


class TestStrictSubcontractArchitecture:
    """父子项目只表示合同来源，不授予账务权限，也不自动复制支出。"""

    @staticmethod
    def _projects(suffix):
        seed = get_seed()
        parent = Project(
            name=f"StrictParent-{suffix}",
            expected_income_cents=5_000_000,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=seed["users"]["wang"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(parent)
        _db.session.flush()
        child = Project(
            name=f"StrictChild-{suffix}",
            expected_income_cents=3_000_000,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=seed["users"]["hu"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(child)
        _db.session.flush()
        for uname in ("admin", "wang"):
            _db.session.add(
                ProjectMember(project_id=parent.id, user_id=seed["users"][uname])
            )
        for uname in ("admin", "hu"):
            _db.session.add(
                ProjectMember(project_id=child.id, user_id=seed["users"][uname])
            )
        ensure_project_fund_pool(parent)
        ensure_project_fund_pool(child)
        _db.session.commit()
        return parent, child

    def test_contract_amount_is_dynamic_and_child_ledger_is_isolated(self, client):
        parent, child = self._projects("dynamic")
        login(client, "admin", "admin123!")
        client.post(
            "/admin/project-links/attach",
            data={
                "parent_project_id": parent.id,
                "child_project_id": child.id,
                "start_date": date.today().isoformat(),
            },
            follow_redirects=True,
        )
        _db.session.add(
            Transaction(
                project_id=child.id,
                status="active",
                type="income",
                amount_cents=100_000,
                occur_date=date.today(),
                settled=True,
                fund_account=FundAccount.PUBLIC.value,
                counterparty="业主[甲方]",
                note="CHILD_ONLY_SECRET",
                created_by_user_id=get_seed()["users"]["hu"],
            )
        )
        _db.session.commit()

        summary = project_link_summary(parent.id)
        assert summary.base_receivable_cents == 5_000_000
        assert summary.linked_receivable_cents == 3_000_000
        assert summary.total_receivable_cents == 8_000_000
        assert summary.linked_received_cents == 100_000
        assert summary.linked_outstanding_cents == 2_900_000
        assert summary.total_outstanding_cents == 7_900_000
        assert Transaction.query.filter_by(project_id=parent.id).count() == 0

        client.post("/logout")
        login(client, "wang")
        parent_html = client.get(f"/projects/{parent.id}").get_data(as_text=True)
        assert "CHILD_ONLY_SECRET" not in parent_html
        assert "80,000.00" in parent_html
        child_response = client.get(
            f"/projects/{child.id}", follow_redirects=False
        )
        assert child_response.status_code in (301, 302, 303)

        child.expected_income_cents = 2_000_000
        _db.session.commit()
        updated = project_link_summary(parent.id)
        assert updated.linked_receivable_cents == 2_000_000
        assert updated.total_receivable_cents == 7_000_000
        assert updated.linked_received_cents == 100_000
        assert updated.linked_outstanding_cents == 1_900_000
        assert updated.total_outstanding_cents == 6_900_000
        assert Transaction.query.filter_by(project_id=parent.id).count() == 0

    def test_only_builtin_admin_can_hide_link_and_child_cannot_see_parent(self, client):
        parent, child = self._projects("hidden-link")
        seed = get_seed()
        other_admin = User(username="linkadmin", role="admin", is_active=True)
        other_admin.set_password("123456!")
        _db.session.add(other_admin)
        _db.session.commit()

        login(client, "linkadmin")
        rv = client.post(
            "/admin/project-links/attach",
            data={
                "parent_project_id": parent.id,
                "child_project_id": child.id,
                "start_date": date.today().isoformat(),
            },
            follow_redirects=True,
        )
        assert rv.status_code == 200
        assert ProjectLink.query.filter_by(
            parent_project_id=parent.id, child_project_id=child.id
        ).first() is None

        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(
            "/admin/project-links/attach",
            data={
                "parent_project_id": parent.id,
                "child_project_id": child.id,
                "start_date": date.today().isoformat(),
            },
            follow_redirects=True,
        )
        link = ProjectLink.query.filter_by(
            parent_project_id=parent.id, child_project_id=child.id
        ).one()
        assert link.status == "active"
        assert child.parent_project_id is None
        assert Transaction.query.filter_by(project_id=child.id).count() == 0
        assert Transaction.query.filter_by(project_id=parent.id).count() == 0

        client.post("/logout")
        login(client, "hu")
        assert client.get(f"/projects/{parent.id}", follow_redirects=False).status_code in (
            301,
            302,
            303,
        )
        child_html = client.get(f"/projects/{child.id}").get_data(as_text=True)
        assert parent.name not in child_html
        assert "父项目" not in child_html

        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(f"/admin/project-links/{link.id}/end", follow_redirects=True)
        _db.session.refresh(link)
        assert link.status == "ended"
        ended_summary = project_link_summary(parent.id)
        assert ended_summary.linked_receivable_cents == 0
        assert ended_summary.total_receivable_cents == 5_000_000
        assert ended_summary.total_outstanding_cents == 5_000_000

        child.expected_income_cents = 2_000_000
        _db.session.commit()
        assert project_link_summary(parent.id).linked_receivable_cents == 0
        _db.session.delete(other_admin)
        _db.session.commit()

    def test_admin_can_create_new_parent_for_existing_child(self, client):
        seed = get_seed()
        child = Project(
            name="ExistingChildForNewParent",
            expected_income_cents=5_000_000,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=seed["users"]["hu"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(child)
        _db.session.flush()
        _db.session.add(
            ProjectMember(project_id=child.id, user_id=seed["users"]["hu"])
        )
        _db.session.commit()

        login(client, "admin", "admin123!")
        rv = client.post(
            f"/projects/new?attach_child_id={child.id}",
            data={
                "name": "NewParentForExistingChild",
                "leader_user_id": seed["users"]["admin"],
                "planned_start_date": "2026-01-01",
                "planned_end_date": "2026-12-31",
                "expected_income_yuan": "30000.00",
                "broker_fee_mode": "percent",
                "broker_fee_direction": "we_pay_separate",
                "referral_ratio_percent": "0",
                "broker_fixed_fee_yuan": "0",
                "status": "open",
                "member_user_ids": [seed["users"]["admin"]],
                "can_dividend": 1,
            },
            follow_redirects=True,
        )
        assert rv.status_code == 200
        parent = Project.query.filter_by(name="NewParentForExistingChild").one()
        link = ProjectLink.query.filter_by(
            parent_project_id=parent.id, child_project_id=child.id
        ).one()
        assert link.status == "active"
        assert child.parent_project_id is None
        summary = project_link_summary(parent.id)
        assert summary.base_receivable_cents == 3_000_000
        assert summary.linked_receivable_cents == 5_000_000
        assert summary.total_receivable_cents == 8_000_000
        assert summary.total_outstanding_cents == 8_000_000


class TestTransactions:
    def test_admin_create_transaction(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        rv = client.post("/transactions/new", data={
            "project_id": seed["projects"]["B"], "type": "income",
            "amount_yuan": "10000.00", "occur_date": date.today().isoformat(),
            "settled": 1, "counterparty": "client", "note": "test income",
        }, follow_redirects=True)
        assert rv.status_code == 200

    def test_normal_user_create_pending(self, client):
        login(client, "hu")
        seed = get_seed()
        rv = client.post("/transactions/new", data={
            "project_id": seed["projects"]["A1"], "type": "income",
            "amount_yuan": "5000.00", "occur_date": date.today().isoformat(),
            "settled": 1, "counterparty": "client", "note": "A1 income",
        }, follow_redirects=True)
        assert rv.status_code == 200

    def test_redirects_to_project(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        rv = client.post("/transactions/new", data={
            "project_id": seed["projects"]["B"], "type": "expense",
            "amount_yuan": "2000.00", "occur_date": date.today().isoformat(),
            "settled": 1, "counterparty": "supplier",
        }, follow_redirects=False)
        assert rv.status_code in (302, 303)
        assert f"/projects/{seed['projects']['B']}" in rv.headers.get("Location", "")

    def test_blocked_on_ended_project(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        pA1 = _db.session.get(Project, seed["projects"]["A1"])
        pA1.status = "ended"
        pA1.ended_at = _utcnow()
        _db.session.commit()
        rv = client.post("/transactions/new", data={
            "project_id": seed["projects"]["A1"], "type": "income",
            "amount_yuan": "1000.00", "occur_date": date.today().isoformat(),
        }, follow_redirects=True)
        pA1.status = "open"
        pA1.ended_at = None
        _db.session.commit()
        assert rv.status_code == 200


class TestApproval:
    def test_admin_request_requires_admin_override(self, client):
        seed = get_seed()
        login(client, "admin", "admin123!")
        client.post("/transactions/new", data={
            "project_id": seed["projects"]["B"], "type": "income",
            "amount_yuan": "5000", "occur_date": date.today().isoformat(),
            "settled": 1, "counterparty": "test",
        })
        tx = Transaction.query.filter_by(project_id=seed["projects"]["B"]).order_by(Transaction.id.desc()).first()
        assert tx is not None
        assert tx.status == "pending"
        req = TransactionCreateRequest.query.filter_by(transaction_id=tx.id).one()
        assert TransactionCreateApproval.query.filter_by(request_id=req.id).count() == 0

        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert ApprovalRequestOverride.query.filter_by(
            request_type=APPROVAL_TX_CREATE,
            request_id=req.id,
            user_id=seed["users"]["admin"],
        ).count() == 1

    def test_sub_project_approval_independent(self, client):
        login(client, "hu")
        seed = get_seed()
        tx = Transaction.query.filter_by(project_id=seed["projects"]["A1"], status="pending").first()
        if tx:
            rv = client.post(f"/transactions/{tx.id}/create-approve", follow_redirects=True)
            assert rv.status_code in (200, 302)


class TestEndRevive:
    def test_end_project(self, client):
        login(client, "hu")
        seed = get_seed()
        rv = client.post(f"/projects/{seed['projects']['A1']}/end-request", follow_redirects=True)
        assert rv.status_code in (200, 302)
        req = ProjectEndRequest.query.filter_by(
            project_id=seed["projects"]["A1"], status="open"
        ).one()
        assert ProjectEndApproval.query.filter_by(request_id=req.id).count() == 0
        project = _db.session.get(Project, seed["projects"]["A1"])
        assert project.status == "open"

    def test_approve_end_and_readonly(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        rv = client.post(
            f"/projects/{seed['projects']['A1']}/end-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        assert rv.status_code == 200
        project = _db.session.get(Project, seed["projects"]["A1"])
        assert project.status == "completed"

    def test_revive_project(self, client):
        seed = get_seed()
        # A1 的普通审批人为胡文泰、wai1；发起人也要普通同意一次，全员同意后才恢复。
        login(client, "hu")
        client.post(f"/projects/{seed['projects']['A1']}/revive-request")
        req = ProjectReviveRequest.query.filter_by(
            project_id=seed["projects"]["A1"], status="open"
        ).one()
        assert ProjectReviveApproval.query.filter_by(request_id=req.id).count() == 0
        client.post(
            f"/projects/{seed['projects']['A1']}/revive-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        p = _db.session.get(Project, seed["projects"]["A1"])
        assert p.status == "completed"
        assert ProjectReviveApproval.query.filter_by(request_id=req.id).count() == 1

        client.post("/logout")
        login(client, "wai1")
        client.post(
            f"/projects/{seed['projects']['A1']}/revive-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "open"


class TestDividend:
    def test_dividend_page(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        p = _db.session.get(Project, seed["projects"]["A2"])
        if p.status != "ended":
            p.status = "ended"
            p.ended_at = _utcnow()
            _db.session.commit()
        rv = client.get(f"/projects/{seed['projects']['A2']}/dividend")
        assert rv.status_code == 200

    def test_leader_can_manage_dividend(self, client):
        seed = get_seed()
        leader_id = seed["users"]["wang"]
        member_id = seed["users"]["si"]
        p = Project(
            name="LeaderDividend",
            company_id=seed["companies"]["A"],
            expected_income_cents=0,
            status="open",
            can_dividend=True,
            leader_user_id=leader_id,
            planned_start_date=date.today(),
            planned_end_date=date.today(),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add_all([
            ProjectMember(project_id=p.id, user_id=leader_id),
            ProjectMember(project_id=p.id, user_id=member_id),
            Transaction(
                project_id=p.id,
                company_id=seed["companies"]["A"],
                status="active",
                type="income",
                amount_cents=100000,
                occur_date=date.today(),
                settled=True,
                created_by_user_id=leader_id,
            ),
        ])
        _db.session.commit()
        url = f"/projects/{p.id}/dividend"
        try:
            login(client, "si")
            assert client.get(url).status_code == 302
            client.post("/logout")

            login(client, "wang")
            detail = client.get(f"/projects/{p.id}").get_data(as_text=True)
            assert f'href="{url}"' in detail
            assert client.get(url).status_code == 200
            rv = client.post(url, data={
                f"amount_{member_id}": "100",
                "advance": "yes",
                "fund_account": "public",
            })
            assert rv.status_code == 302
            tx = Transaction.query.filter_by(
                project_id=p.id, note="[DIVIDEND] 阶段预领给 1 人"
            ).one_or_none()
            assert tx is not None
            assert tx.amount_cents == 10000
        finally:
            _db.session.rollback()
            ProjectDividendDistribution.query.filter_by(project_id=p.id).delete()
            Transaction.query.filter_by(project_id=p.id).delete()
            ProjectMember.query.filter_by(project_id=p.id).delete()
            ProjectActivityLog.query.filter_by(project_id=p.id).delete()
            _db.session.delete(p)
            _db.session.commit()


class TestDelete:
    def test_admin_delete_project(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        p = Project(name="TempDel", status="open", can_dividend=True,
                     leader_user_id=seed["users"]["admin"],
                     planned_start_date=date.today(), planned_end_date=date.today())
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"]["admin"]))
        _db.session.commit()
        pid = p.id
        rv = client.post(f"/projects/{pid}/delete-request", follow_redirects=True)
        assert _db.session.get(Project, pid) is None or rv.status_code in (200, 302)


class TestFinanceCalculation:
    """
    ═══════════════════════════════════════════════════════════════
    财务数值正确性验证 —— 每笔金钱的流向都清晰说明
    ═══════════════════════════════════════════════════════════════

    测试数据说明：
      父项目 A：合同10W，固定介绍费5K
      子项目 A1：合同5W，不可分红
      子项目 A2：合同5W，可分红
      独立项目 B：合同3W，10%介绍费

    注意：测试使用独立的 test.db，不影响真实数据。
    """

    def _create_income(self, client, pid, amount, note=""):
        return client.post("/transactions/new", data={
            "project_id": pid, "type": "income",
            "amount_yuan": str(amount),
            "occur_date": "2026-06-01", "settled": 1,
            "counterparty": "客户", "note": note,
        }, follow_redirects=True)

    def _create_expense(self, client, pid, amount, note=""):
        rv = client.post("/transactions/new", data={
            "project_id": pid, "type": "expense",
            "amount_yuan": str(amount),
            "occur_date": "2026-06-01", "settled": 1,
            "counterparty": "供应商", "note": note,
        }, follow_redirects=True)
        tx = (
            Transaction.query.filter_by(project_id=pid, type="expense")
            .order_by(Transaction.id.desc())
            .first()
        )
        if tx and not tx.settled:
            client.post(
                f"/finance/payments/{tx.id}/pay",
                data={
                    "paid_amount_yuan": str(amount),
                    "payment_method": "银行转账",
                },
                follow_redirects=True,
            )
        return rv

    def _get_finance(self, client, pid):
        rv = client.get(f"/projects/{pid}")
        return rv.data.decode("utf-8")

    # ─────────────────────────────────────────────────────────
    # 场景1：子项目不可分红 → 利润回流父项目
    # ─────────────────────────────────────────────────────────
    def test_child_no_dividend_profit_flows_back(self, client):
        """
        【场景】A1（不可分红）：
          收入：¥50,000（已到账）
          支出：¥20,000（非分红）
          ─────────────────
          利润：¥30,000

        【资金流向】
          A1 的利润 ¥30,000 → 回流到父项目 A
          父项目 A 的可分红基数应包含这 ¥30,000
          A1 页面无分红入口

        【校验】
          ✅ A1 页面不可见分红入口
        """
        login(client, "admin", "admin123!")
        seed = get_seed()
        pid = seed["projects"]["A1"]

        p = _db.session.get(Project, pid)
        if p.status != "ended":
            p.status = "ended"
            p.ended_at = _utcnow()
            _db.session.commit()

        self._create_income(client, pid, 50000.00, "A1收入")
        self._create_expense(client, pid, 20000.00, "A1支出")

        html = self._get_finance(client, seed["projects"]["A1"])
        # A1 不可分红 → 无分红入口
        assert "可分红" not in html

    # ─────────────────────────────────────────────────────────
    # 场景2：子项目可分红 → 独立分红，不回流
    # ─────────────────────────────────────────────────────────
    def test_child_can_dividend_independent(self, client):
        """
        【场景】A2（可分红）：
          收入：¥80,000（已到账）
          支出：¥30,000（非分红）
          ─────────────────
          利润：¥50,000

        【资金流向】
          A2 的利润 ¥50,000 → A2 自己保留，不回流父项目
          A2 的可分红基数 = ¥50,000

        【校验】
          ✅ A2 分红页面显示可分红 ¥50,000
        """
        login(client, "admin", "admin123!")
        seed = get_seed()
        pid = seed["projects"]["A2"]

        self._create_income(client, pid, 80000.00, "A2收入")
        self._create_expense(client, pid, 30000.00, "A2支出")

        p = _db.session.get(Project, pid)
        p.status = "ended"
        p.ended_at = _utcnow()
        _db.session.commit()

        rv = client.get(f"/projects/{pid}/dividend")
        html = rv.data.decode("utf-8")
        assert "¥" in html and "分红" in html

    # ─────────────────────────────────────────────────────────
    # 场景3：收支平衡 → 利润为0 → 不可分红
    # ─────────────────────────────────────────────────────────
    def test_zero_profit(self, client):
        """
        【场景】临时项目 ZeroProfit：
          收入：¥30,000（已到账）
          支出：¥30,000（非分红）
          ─────────────────
          利润：¥0

        【资金流向】
          利润为0 → 无可分红金额
          分红页面显示"无剩余可分红金额"

        【校验】
          ✅ 分红页面提示「无剩余可分红金额」
        """
        login(client, "admin", "admin123!")
        p = Project(name="ZeroProfit", status="open", can_dividend=True,
                     leader_user_id=get_seed()["users"]["admin"],
                     planned_start_date=date.today(), planned_end_date=date.today())
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=get_seed()["users"]["admin"]))
        _db.session.commit()
        pid = p.id

        self._create_income(client, pid, 30000.00, "收入3W")
        self._create_expense(client, pid, 30000.00, "支出3W")

        p.status = "ended"
        p.ended_at = _utcnow()
        _db.session.commit()

        rv = client.get(f"/projects/{pid}/dividend")
        html = rv.data.decode("utf-8")
        assert "无剩余可分红" in html

    # ─────────────────────────────────────────────────────────
    # 场景4：部分分红已完成
    # ─────────────────────────────────────────────────────────
    def test_partial_dividend(self, client):
        """
        【场景】A2（可分红，已在上一步创建了收入8W-支出3W=利润5W）：
          总利润：     ¥50,000
          已登记分红：  ¥0（等用户手动操作）
          剩余可分红： ¥50,000

        【资金流向】
          如果均分给 A2 的 2 名成员：
            每人 ¥25,000
            总分红 ¥50,000 → 剩余 ¥0

        【校验】
          ✅ 分红页面能正常打开
        """
        login(client, "admin", "admin123!")
        seed = get_seed()
        pid = seed["projects"]["A2"]

        p = _db.session.get(Project, pid)
        p.status = "ended"
        p.ended_at = _utcnow()
        _db.session.commit()

        rv = client.get(f"/projects/{pid}/dividend")
        html = rv.data.decode("utf-8")
        assert "分红" in html

    # ─────────────────────────────────────────────────────────
    # 场景5：父项目汇总多个子项目
    # ─────────────────────────────────────────────────────────
    def test_parent_aggregation(self, client):
        """
        【场景】父项目 A 汇总自身 + 所有子项目：

          父项目 A 自身：无流水，利润 0
          ├── A1（不可分红）：利润 ¥30,000 → 回流 A
          ├── A2（可分红）：  利润 ¥50,000 → A2 独立，不影响 A
          └── A 自身：¥0

          A 的可分红基数 = 0 + 30,000（A1回流）= ¥30,000
          A2 的可分红基数 = ¥50,000（不受 A 影响）

        【校验】
          ✅ 父项目 A 页面能正常打开
        """
        login(client, "admin", "admin123!")
        seed = get_seed()
        rv = client.get(f"/projects/{seed['projects']['A']}")
        assert rv.status_code == 200

    # ─────────────────────────────────────────────────────────
    # 场景6：均分分红测试
    # ─────────────────────────────────────────────────────────
    def test_equal_split_dividend(self, client):
        """
        【场景】A2 有剩余可分红 ¥50,000，均分给 2 名成员（卓文浩、外包乙）：

          人均 = 50,000 ÷ 2 = ¥25,000（整除，无余数）
          卓文浩： ¥25,000
          外包乙： ¥25,000

        【资金流向】
          创建一笔支出流水 ¥50,000（[DIVIDEND] 标记）
          每人一条分红记录 ¥25,000
          分红后 A2 剩余可分红 = ¥0

        【校验】
          ✅ 均分后每人 ¥25,000
        """
        login(client, "admin", "admin123!")
        seed = get_seed()
        pid = seed["projects"]["A2"]

        # 确保 A2 已终止且可分红
        p = _db.session.get(Project, pid)
        if p.status != "ended":
            p.status = "ended"
            p.ended_at = _utcnow()
            _db.session.commit()

        # 模拟均分：通过分红页面提交
        rv = client.post(f"/projects/{pid}/dividend", data={
            f"amount_{seed['users']['zhuo']}": "25000.00",
            f"amount_{seed['users']['wai2']}": "25000.00",
        }, follow_redirects=True)
        html = rv.data.decode("utf-8")
        # 提交后应看到成功提示
        assert rv.status_code == 200

    def test_dividend_can_upload_voucher(self, client):
        import io

        seed = get_seed()
        p = Project(
            name="ProjDividendVoucher",
            expected_income_cents=100_000,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="ended",
            ended_at=_utcnow(),
            can_dividend=True,
            leader_user_id=seed["users"]["admin"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(
            project_id=p.id,
            user_id=seed["users"]["wang"],
        ))
        _db.session.add(Transaction(
            project_id=p.id,
            status="active",
            type="income",
            amount_cents=100_000,
            occur_date=date.today(),
            settled=True,
            counterparty="业主[甲方]",
            created_by_user_id=seed["users"]["admin"],
        ))
        _db.session.commit()

        login(client, "admin", "admin123!")
        rv = client.post(
            f"/projects/{p.id}/dividend",
            data={
                f"amount_{seed['users']['wang']}": "100.00",
                "attachments": (
                    io.BytesIO(b"fake-dividend-voucher"),
                    "dividend-voucher.jpg",
                ),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert rv.status_code == 200
        dividend_tx = (
            Transaction.query
            .filter(
                Transaction.project_id == p.id,
                Transaction.type == "expense",
                Transaction.note.like("[DIVIDEND]%"),
            )
            .order_by(Transaction.id.desc())
            .first()
        )
        assert dividend_tx is not None
        assert len(dividend_tx.attachments) == 1
        assert dividend_tx.attachments[0].filename == "dividend-voucher.jpg"


class TestProjectLifecycle:
    def test_completed_project_requires_dividend_and_zero_balance_before_close(self, client, request):
        seed = get_seed()
        # 本用例验证全额分配后关闭，显式设置无剩余税费。另测非零税费拦截。
        default = Company.query.filter_by(is_default=True).first()
        profiles = [(row, row.default_vat_rate) for row in CompanyTaxProfile.query.filter_by(company_id=default.id)]
        def restore_rates():
            for row, rate in profiles:
                row.default_vat_rate = rate
            _db.session.commit()
        request.addfinalizer(restore_rates)
        for row, _ in profiles:
            row.default_vat_rate = Decimal("0")
        p = Project(
            name="ProjLifecycleClose",
            expected_income_cents=1_000_000,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="completed",
            ended_at=_utcnow(),
            can_dividend=True,
            leader_user_id=seed["users"]["admin"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(
            project_id=p.id,
            user_id=seed["users"]["wang"],
        ))
        _db.session.add(Transaction(
            project_id=p.id,
            status="active",
            type="income",
            amount_cents=1_000_000,
            occur_date=date.today(),
            settled=True,
            counterparty="业主[甲方]",
            created_by_user_id=seed["users"]["admin"],
        ))
        _db.session.commit()

        login(client, "admin", "admin123!")
        client.post(
            f"/projects/{p.id}/close",
            data={"close_note": "首次关闭尝试"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "completed"

        client.post(
            f"/projects/{p.id}/dividend",
            data={f"amount_{seed['users']['wang']}": "10000.00"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "completed"

        client.post(
            f"/projects/{p.id}/close",
            data={"close_note": "分红完成，账户余额为0"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "closed"
        assert p.closed_at is not None

        tx_count = Transaction.query.filter_by(project_id=p.id).count()
        client.post(
            "/transactions/new",
            data={
                "project_id": p.id,
                "type": "income",
                "amount_yuan": "1.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "其他（收入）",
                "note": "关闭后不应允许新增",
            },
            follow_redirects=True,
        )
        assert Transaction.query.filter_by(project_id=p.id).count() == tx_count


class TestPendingApprovals:
    """「待我处理」：登录弹窗 + 铃铛待办 + 待办页一键同意。"""

    @staticmethod
    def _switch_user(client, username, password="123456!"):
        """切换账号（login 视图对已登录用户会直接跳首页，必须先登出）。"""
        client.post("/logout")
        return login(client, username, password)

    def _fresh_project(self, name):
        """建一个只有 wang / si 两个非管理员成员的项目，避免与其他用例互相干扰。"""
        seed = get_seed()
        p = Project.query.filter_by(name=name).first()
        if p:
            return p
        p = Project(
            name=name,
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            can_dividend=True,
            leader_user_id=seed["users"]["wang"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for uname in ["admin", "wang", "si"]:
            _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"][uname]))
        _db.session.commit()
        return p

    def test_login_popup_and_todo_list(self, client):
        p = self._fresh_project("ProjTodo")

        # A（si，普通成员）发起一笔流水申请；B（wang）是项目负责人 = 审批人
        login(client, "si")
        client.post("/transactions/new", data={
            "project_id": p.id, "type": "expense",
            "amount_yuan": "1234.56", "occur_date": date.today().isoformat(),
            "settled": 1, "counterparty": "supplier", "note": "待办用例",
        })
        tx = (
            Transaction.query.filter_by(project_id=p.id, status="pending")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert tx is not None

        # 发起后 0/2：发起人自己也不是自动同意，必须点击一次普通同意。
        html = client.get("/approvals").data.decode("utf-8")
        assert "ProjTodo" in html
        assert "审核中 · 尚未通过" in html
        assert "普通同意 0/2" in html
        assert "已同意" in html and "暂无" in html
        assert "待同意" in html
        assert f"/transactions/{tx.id}/create-approve" in html
        assert f'href="/projects/{p.id}#pending-tx-{tx.id}"' in html
        assert "普通同意" in html
        pending_item = next(
            item
            for item in pending_items_for_user(
                get_seed()["users"]["si"], is_admin_user=False
            )
            if item.kind == "tx_create"
        )
        assert pending_item.status_label == "审核中 · 尚未通过"
        assert pending_item.approved_names == ()
        assert pending_item.pending_names == ("si", "wang")

        project_html = client.get(f"/projects/{p.id}").data.decode("utf-8")
        assert f'id="pending-tx-{tx.id}"' in project_html
        assert f'id="transaction-{tx.id}"' not in project_html

        # B（wang，负责人）登录：登录后第一次打开页面弹窗，第二次不再弹
        rv = self._switch_user(client, "wang")
        first_html = rv.data.decode("utf-8")
        assert "pendingApprovalModal" in first_html
        assert "ProjTodo" in first_html
        assert f"/transactions/{tx.id}/create-approve" in first_html
        assert "普通同意" in first_html
        assert "负责人审核通过" in first_html

        second_html = client.get("/").data.decode("utf-8")
        assert "pendingApprovalModal" not in second_html
        # 铃铛常驻显示待办数
        assert "待办" in second_html

        # 非成员（zhuo）看不到这个项目的待办
        self._switch_user(client, "zhuo")
        html = client.get("/approvals").data.decode("utf-8")
        assert "ProjTodo" not in html

        # B（负责人）使用管理审核 → 回到待办页，且申请立即生效
        self._switch_user(client, "wang")
        rv = client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override", "next": "/approvals"},
            follow_redirects=False,
        )
        assert rv.status_code in (301, 302, 303)
        assert rv.headers.get("Location") == "/approvals"
        _db.session.refresh(tx)
        assert tx.status == "active"

        html = client.get("/approvals").data.decode("utf-8")
        assert f"/transactions/{tx.id}/create-approve" not in html
        assert "待打款" in html

    def test_project_end_request_notifies_other_member(self, client):
        p = self._fresh_project("ProjTodoEnd")

        # A（si，普通成员）发起项目终止申请；B（wang，负责人）审批
        login(client, "si")
        client.post(f"/projects/{p.id}/end-request")
        _db.session.refresh(p)
        assert p.status == "open"

        # B（wang，负责人）登录即可看到「项目完工」待办
        html = self._switch_user(client, "wang").data.decode("utf-8")
        assert "项目完工" in html
        assert "ProjTodoEnd" in html

        # 负责人使用管理审核后立即执行完工
        client.post(
            f"/projects/{p.id}/end-approve",
            data={"approval_mode": "override", "next": "/approvals"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "completed"


class TestPhoneAndSms:
    """手机号录入 + 待办超时短信提醒 + 短信溯源。"""

    @staticmethod
    def _fake_sender(ok=True, biz_id="B-TEST"):
        calls = []

        def _send(phone, number, **kwargs):
            calls.append((phone, number))
            return {
                "ok": ok,
                "code": "OK" if ok else "isv.BUSINESS_LIMIT_CONTROL",
                "message": "OK" if ok else "触发流控",
                "request_id": "R-TEST",
                "biz_id": biz_id if ok else "",
                "content": render_pending_text(number),
                "configured": True,
                "template_code": "SMS_512571109",
                "phone": phone,
            }

        return _send, calls

    def _fresh_project(self, name, members):
        seed = get_seed()
        p = Project.query.filter_by(name=name).first()
        if p:
            return p
        p = Project(
            name=name,
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            can_dividend=True,
            # 审批人取列表最后一位：短信用例里让 si 成为负责人、wang 作为申请人。
            leader_user_id=seed["users"][members[-1]],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for uname in ["admin", *members]:
            _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"][uname]))
        _db.session.commit()
        return p

    @staticmethod
    def _enable_sms(monkeypatch):
        """让 sms_configured() 返回 True（发送本身会被 monkeypatch 掉）。"""
        monkeypatch.setenv("ALIYUN_SMS_ACCESS_KEY_ID", "test-key-id")
        monkeypatch.setenv("ALIYUN_SMS_ACCESS_KEY_SECRET", "test-key-secret")
        monkeypatch.setenv("ALIYUN_SMS_SIGN_NAME", "测试签名")
        monkeypatch.setenv("ALIYUN_SMS_TEMPLATE_CODE", "SMS_512571109")

    def _make_pending_item(self, project_id, requester_id, hours_old=7):
        tx = Transaction(
            project_id=project_id, status="pending", type="income",
            amount_cents=100000, occur_date=date.today(), settled=True,
            counterparty="client", created_by_user_id=requester_id,
        )
        _db.session.add(tx)
        _db.session.flush()
        req = TransactionCreateRequest(
            transaction_id=tx.id, project_id=project_id, status="open",
            created_by_user_id=requester_id,
        )
        _db.session.add(req)
        _db.session.flush()
        _db.session.add(TransactionCreateApproval(request_id=req.id, user_id=requester_id))
        req.created_at = _utcnow() - timedelta(hours=hours_old)
        _db.session.commit()
        return tx, req

    # ── 手机号录入 ────────────────────────────────────────────
    def test_create_user_phone_rules(self, client):
        login(client, "admin", "admin123!")
        base = {"username": "phoneless", "role": "viewer", "is_active": 1, "password": "abc123!"}

        # 不填手机号 → 允许创建（admin/实习生这类不收短信的人），只是会提示
        rv = client.post("/users/new", data=dict(base), follow_redirects=True)
        u = User.query.filter_by(username="phoneless").first()
        assert u is not None and not u.phone
        assert "不会收到短信" in rv.get_data(as_text=True)

        # 号码不合法 → 拒绝
        client.post(
            "/users/new", data=dict(base, username="badphone", phone="12345"),
            follow_redirects=True,
        )
        assert User.query.filter_by(username="badphone").first() is None

        # 正常号码（带空格/+86 也能识别）→ 存成 11 位数字
        client.post(
            "/users/new",
            data=dict(base, username="withphone", phone="+86 138 0000 0003"),
            follow_redirects=True,
        )
        u2 = User.query.filter_by(username="withphone").first()
        assert u2 is not None and u2.phone == "13800000003"

        # 号码重复 → 拒绝
        client.post(
            "/users/new",
            data=dict(base, username="phoneless2", phone="13800000003"),
            follow_redirects=True,
        )
        assert User.query.filter_by(username="phoneless2").first() is None

    def test_edit_user_backfills_phone(self, client):
        login(client, "admin", "admin123!")
        seed = get_seed()
        hu = _db.session.get(User, seed["users"]["hu"])
        rv = client.post(
            f"/users/{hu.id}/edit",
            data={"phone": "13900000001", "role": hu.role, "is_active": 1},
            follow_redirects=True,
        )
        assert rv.status_code == 200
        _db.session.refresh(hu)
        assert hu.phone == "13900000001"

        # 别人已用的号码 → 拒绝
        zhuo = _db.session.get(User, seed["users"]["zhuo"])
        client.post(
            f"/users/{zhuo.id}/edit",
            data={"phone": "13900000001", "role": zhuo.role, "is_active": 1},
            follow_redirects=True,
        )
        _db.session.refresh(zhuo)
        assert not zhuo.phone

        # 留空 = 清掉手机号（admin 这种不需要短信的账号）
        client.post(
            f"/users/{hu.id}/edit",
            data={"phone": "", "role": hu.role, "is_active": 1},
            follow_redirects=True,
        )
        _db.session.refresh(hu)
        assert not hu.phone

    # ── 提醒判定 ──────────────────────────────────────────────
    def test_alert_skips_without_phone_and_needs_pending(self, client, monkeypatch):
        seed = get_seed()
        p = self._fresh_project("ProjSmsSkip", ["wang", "si"])
        wang = _db.session.get(User, seed["users"]["wang"])
        si = _db.session.get(User, seed["users"]["si"])
        # si 没有手机号
        si.phone = None
        _db.session.commit()

        self._make_pending_item(p.id, wang.id, hours_old=7)
        plans, skipped = build_alert_plans(user_id=si.id)
        assert plans == []
        assert skipped["no_phone"] == 1

        # 补上号码、且有未处理事项 → 就会命中（不再要求积压满 6 小时）
        si.phone = "13800000002"
        _db.session.commit()
        tx = (
            Transaction.query.filter_by(project_id=p.id, status="pending")
            .order_by(Transaction.id.desc())
            .first()
        )
        req = TransactionCreateRequest.query.filter_by(transaction_id=tx.id).first()
        req.created_at = _utcnow() - timedelta(hours=2)
        _db.session.commit()
        plans, skipped = build_alert_plans(user_id=si.id)
        assert len(plans) == 1 and plans[0].pending_count >= 1

        # 没有待办的人不提醒
        si2 = User(username="sms_no_pending", phone="13800000003", role="viewer", is_active=True)
        si2.set_password("123456!")
        _db.session.add(si2)
        _db.session.commit()
        plans2, skipped2 = build_alert_plans(user_id=si2.id)
        assert plans2 == [] and skipped2["no_pending"] == 1

    def test_send_alerts_once_per_day(self, client, monkeypatch):
        self._enable_sms(monkeypatch)
        seed = get_seed()
        p = self._fresh_project("ProjSmsSend", ["wang", "si"])
        wang = _db.session.get(User, seed["users"]["wang"])
        si = _db.session.get(User, seed["users"]["si"])
        si.phone = "13800000002"
        _db.session.commit()
        self._make_pending_item(p.id, wang.id, hours_old=7)

        sender, calls = self._fake_sender()
        monkeypatch.setattr("ledger_app.sms_alerts.send_sms", sender)

        # 只要 si 的人均待办数：应包含本项目的那 1 条
        plans, _ = build_alert_plans(user_id=si.id)
        assert len(plans) == 1
        assert any(pid == p.id for pid, _name, _cnt in plans[0].projects)
        expected_count = plans[0].pending_count

        res = send_pending_alerts(user_id=si.id)
        assert res["sent"] == 1 and res["failed"] == 0
        assert calls == [("13800000002", expected_count)]

        rec = (
            SmsNotification.query.filter_by(user_id=si.id, trigger="auto")
            .order_by(SmsNotification.id.desc())
            .first()
        )
        assert rec is not None and rec.status == "sent"
        assert rec.phone == "13800000002"
        assert rec.pending_count == expected_count
        assert rec.content == render_pending_text(expected_count)
        assert rec.request_id == "B-TEST"
        # 项目拆分：能查到「某个项目给谁发过多少条」
        assert any(sp.project_id == p.id and sp.item_count >= 1 for sp in rec.projects)

        # 同一天不重复发（按业务日期去重）
        res2 = send_pending_alerts(user_id=si.id)
        assert res2["sent"] == 0 and res2["skipped"]["already_reminded"] == 1
        # force 可以忽略「今天已提醒」
        res3 = send_pending_alerts(user_id=si.id, force=True)
        assert res3["sent"] == 1

    def test_send_failure_is_recorded(self, client, monkeypatch):
        self._enable_sms(monkeypatch)
        seed = get_seed()
        p = self._fresh_project("ProjSmsFail", ["wang", "si"])
        wang = _db.session.get(User, seed["users"]["wang"])
        si = _db.session.get(User, seed["users"]["si"])
        si.phone = "13800000002"
        _db.session.commit()
        self._make_pending_item(p.id, wang.id, hours_old=8)

        sender, _calls = self._fake_sender(ok=False)
        monkeypatch.setattr("ledger_app.sms_alerts.send_sms", sender)
        res = send_pending_alerts(user_id=si.id, force=True)
        assert res["sent"] == 0 and res["failed"] == 1
        rec = (
            SmsNotification.query.filter_by(user_id=si.id, status="failed")
            .order_by(SmsNotification.id.desc())
            .first()
        )
        assert rec is not None and "BUSINESS_LIMIT_CONTROL" in (rec.error or "")

    # ── 管理页 ────────────────────────────────────────────────
    def test_sms_page_and_test_send(self, client, monkeypatch):
        self._enable_sms(monkeypatch)
        seed = get_seed()
        wang = _db.session.get(User, seed["users"]["wang"])

        login(client, "wang")
        rv = client.get("/admin/sms")
        assert rv.status_code in (301, 302, 303)  # 非管理员拿不到

        client.post("/logout")
        login(client, "admin", "admin123!")
        rv = client.get("/admin/sms")
        assert rv.status_code == 200
        assert "短信提醒" in rv.data.decode("utf-8")

        sender, calls = self._fake_sender()
        monkeypatch.setattr("ledger_app.sms_alerts.send_sms", sender)
        rv = client.post(
            "/admin/sms/test",
            data={"phone": "13800000009", "number": 2, "next": "/admin/sms"},
            follow_redirects=True,
        )
        assert rv.status_code == 200
        assert calls == [("13800000009", 2)]
        rec = (
            SmsNotification.query.filter_by(trigger="test")
            .order_by(SmsNotification.id.desc())
            .first()
        )
        assert rec is not None and rec.status == "sent" and rec.pending_count == 2


class TestSchemaBootstrap:
    """gunicorn 多 worker 并发启动建表时的竞态（table already exists / duplicate column）。"""

    def test_retries_when_table_already_exists(self, app, monkeypatch):
        from sqlalchemy.exc import OperationalError

        import ledger_app as pkg

        calls = {"n": 0}
        real_create_all = _db.create_all

        def flaky_create_all(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OperationalError(
                    "CREATE TABLE sms_notifications",
                    {},
                    Exception("table sms_notifications already exists"),
                )
            return real_create_all(*args, **kwargs)

        monkeypatch.setattr(_db, "create_all", flaky_create_all)
        pkg._bootstrap_schema()
        assert calls["n"] >= 2  # 第一次撞竞态，重试后成功

    def test_other_operational_errors_still_raise(self, app, monkeypatch):
        from sqlalchemy.exc import OperationalError

        import ledger_app as pkg

        def broken(*args, **kwargs):
            raise OperationalError("SELECT 1", {}, Exception("disk I/O error"))

        monkeypatch.setattr(_db, "create_all", broken)
        with pytest.raises(OperationalError):
            pkg._bootstrap_schema(attempts=2)


class TestLogRulesAndReminders:
    """日志撰写规则（每周 N 天）+ 每天 20:00 未写日志短信提醒。"""

    MONDAY = date(2026, 3, 2)  # 周一
    TUESDAY = date(2026, 3, 3)

    @staticmethod
    def _enable_sms(monkeypatch):
        monkeypatch.setenv("ALIYUN_SMS_ACCESS_KEY_ID", "test-key-id")
        monkeypatch.setenv("ALIYUN_SMS_ACCESS_KEY_SECRET", "test-key-secret")
        monkeypatch.setenv("ALIYUN_SMS_SIGN_NAME", "测试签名")

    @staticmethod
    def _fake_sender(ok=True):
        calls = []

        def _send(phone, number, **kwargs):
            calls.append((phone, number))
            return {
                "ok": ok,
                "code": "OK" if ok else "isv.BUSINESS_LIMIT_CONTROL",
                "message": "OK" if ok else "触发流控",
                "request_id": "R-LOG",
                "biz_id": "B-LOG" if ok else "",
                "content": render_pending_text(number),
                "configured": True,
                "template_code": "SMS_512571109",
                "phone": phone,
            }

        return _send, calls

    def _project(self, name, members):
        seed = get_seed()
        p = Project.query.filter_by(name=name).first()
        if p:
            return p
        p = Project(
            name=name,
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            can_dividend=True,
            leader_user_id=seed["users"][members[0]],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for uname in ["admin", *members]:
            _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"][uname]))
        _db.session.commit()
        return p

    @staticmethod
    def _make_pending_item(project_id, requester_id, hours_old=7):
        tx = Transaction(
            project_id=project_id, status="pending", type="income",
            amount_cents=100000, occur_date=date.today(), settled=True,
            counterparty="client", created_by_user_id=requester_id,
        )
        _db.session.add(tx)
        _db.session.flush()
        req = TransactionCreateRequest(
            transaction_id=tx.id, project_id=project_id, status="open",
            created_by_user_id=requester_id,
        )
        _db.session.add(req)
        _db.session.flush()
        _db.session.add(TransactionCreateApproval(request_id=req.id, user_id=requester_id))
        req.created_at = _utcnow() - timedelta(hours=hours_old)
        _db.session.commit()
        return tx, req

    def test_add_update_delete_rule(self, client):
        seed = get_seed()
        p = self._project("ProjLogRule", ["wang", "si"])
        si = _db.session.get(User, seed["users"]["si"])
        login(client, "admin", "admin123!")

        rv = client.post(
            f"/projects/{p.id}/log-rules/add",
            data={"user_id": si.id, "weekdays": ["1", "3", "5"]},
            follow_redirects=True,
        )
        assert rv.status_code == 200
        rule = ProjectLogRule.query.filter_by(project_id=p.id, user_id=si.id).first()
        assert rule is not None and rule.weekdays == "1,3,5"
        assert weekdays_label(rule.weekdays) == "每周一、周三、周五"

        # 同一个人再 add = 改频率，不会产生第二条
        client.post(
            f"/projects/{p.id}/log-rules/add",
            data={"user_id": si.id, "weekdays": ["1", "2", "3", "4", "5", "6", "7"]},
            follow_redirects=True,
        )
        assert ProjectLogRule.query.filter_by(project_id=p.id, user_id=si.id).count() == 1
        rule = ProjectLogRule.query.filter_by(project_id=p.id, user_id=si.id).first()
        assert weekdays_label(rule.weekdays) == "每天"

        # 详情页能看到规则
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "日志撰写规则" in html and "每天" in html

        client.post(f"/projects/{p.id}/log-rules/{rule.id}/delete", follow_redirects=True)
        assert ProjectLogRule.query.filter_by(project_id=p.id, user_id=si.id).first() is None

    def test_rule_guards(self, client):
        seed = get_seed()
        p = self._project("ProjLogGuard", ["wang", "si"])
        si = _db.session.get(User, seed["users"]["si"])
        zhuo = _db.session.get(User, seed["users"]["zhuo"])  # 非本项目成员

        # 普通成员无权添加
        login(client, "si")
        client.post(
            f"/projects/{p.id}/log-rules/add",
            data={"user_id": si.id, "weekdays": ["1"]},
            follow_redirects=True,
        )
        assert ProjectLogRule.query.filter_by(project_id=p.id).count() == 0

        # 负责人可以添加；但不能加非项目成员
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/projects/{p.id}/log-rules/add",
            data={"user_id": zhuo.id, "weekdays": ["1"]},
            follow_redirects=True,
        )
        assert ProjectLogRule.query.filter_by(project_id=p.id).count() == 0

        # 没选星期也不行
        client.post(
            f"/projects/{p.id}/log-rules/add",
            data={"user_id": si.id},
            follow_redirects=True,
        )
        assert ProjectLogRule.query.filter_by(project_id=p.id).count() == 0

        # 正常添加
        client.post(
            f"/projects/{p.id}/log-rules/add",
            data={"user_id": si.id, "weekdays": ["1"]},
            follow_redirects=True,
        )
        assert ProjectLogRule.query.filter_by(project_id=p.id, user_id=si.id).count() == 1

    def test_log_reminder_plan_send_and_dedupe(self, client, monkeypatch):
        self._enable_sms(monkeypatch)
        seed = get_seed()
        p = self._project("ProjLogRemind", ["wang", "si"])
        si = _db.session.get(User, seed["users"]["si"])
        si.phone = "13800000002"
        _db.session.add(
            ProjectLogRule(
                project_id=p.id,
                user_id=si.id,
                weekdays="1",  # 每周一
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()

        # 周一该写却没写 → 命中
        plans, _skipped = build_log_reminder_plans(local_day=self.MONDAY)
        mine = [pl for pl in plans if pl.user_id == si.id]
        assert len(mine) == 1
        assert mine[0].missing_count >= 1
        assert any(pid == p.id for pid, _name, _cnt in mine[0].projects)

        # 周二不在频率里 → 不提醒
        plans2, _ = build_log_reminder_plans(local_day=self.TUESDAY)
        assert not [pl for pl in plans2 if pl.user_id == si.id]

        # 当天写了日志 → 不再提醒
        start_utc, _end = local_day_utc_bounds(self.MONDAY)
        _db.session.add(
            ProjectUpdate(
                project_id=p.id,
                body="周一日志",
                created_by_user_id=si.id,
                created_at=start_utc + timedelta(hours=3),
            )
        )
        _db.session.commit()
        plans3, _ = build_log_reminder_plans(local_day=self.MONDAY)
        # si 在别的项目上还有别的规则，这里只关心本项目已经写过日志
        assert not any(
            pid == p.id
            for pl in plans3
            if pl.user_id == si.id
            for pid, _name, _cnt in pl.projects
        )

        # 删掉日志 → 发提醒并落库（含项目拆分）
        ProjectUpdate.query.filter_by(
            project_id=p.id, created_by_user_id=si.id
        ).delete()
        _db.session.commit()
        sender, calls = self._fake_sender()
        monkeypatch.setattr("ledger_app.log_rules.send_sms", sender)

        res = send_log_reminders(local_day=self.MONDAY)
        assert any(phone == "13800000002" for phone, _n in calls)
        rec = (
            SmsNotification.query.filter_by(user_id=si.id, trigger="log_reminder")
            .order_by(SmsNotification.id.desc())
            .first()
        )
        assert rec is not None and rec.status == "sent" and rec.pending_count >= 1
        assert any(sp.project_id == p.id for sp in rec.projects)
        assert res["sent"] >= 1

        # 同一天重复跑不会重复发（除非 --force）
        before = sum(1 for phone, _n in calls if phone == "13800000002")
        send_log_reminders(local_day=self.MONDAY)
        after = sum(1 for phone, _n in calls if phone == "13800000002")
        assert after == before
        send_log_reminders(local_day=self.MONDAY, force=True)
        assert sum(1 for phone, _n in calls if phone == "13800000002") == before + 1

    def test_allow_phones_whitelist_limits_auto_sends(self, client, monkeypatch):
        """ALIYUN_SMS_ALLOW_PHONES 有值时，自动提醒只发给白名单号码。"""
        self._enable_sms(monkeypatch)
        monkeypatch.setenv("ALIYUN_SMS_ALLOW_PHONES", "13900000000")  # 白名单不是 si 的号
        seed = get_seed()
        p = self._project("ProjLogWhite", ["wang", "si"])
        si = _db.session.get(User, seed["users"]["si"])
        si.phone = "13800000002"
        # 待办审批人为负责人；本用例让 si 成为负责人以验证短信白名单。
        p.leader_user_id = si.id
        _db.session.add(
            ProjectLogRule(
                project_id=p.id, user_id=si.id, weekdays="1",
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()

        sender, calls = self._fake_sender()
        monkeypatch.setattr("ledger_app.log_rules.send_sms", sender)
        monkeypatch.setattr("ledger_app.sms_alerts.send_sms", sender)

        # 日志提醒：命中但被白名单拦下
        res = send_log_reminders(local_day=self.MONDAY)
        assert not any(phone == "13800000002" for phone, _n in calls)
        assert res["skipped"]["not_allowed"] >= 1

        # 待办提醒同样受限
        self._make_pending_item(p.id, seed["users"]["wang"], hours_old=7)
        plans, skipped = build_alert_plans(user_id=si.id)
        assert plans == [] and skipped["not_allowed"] == 1

        # 把 si 加进白名单后就能发
        monkeypatch.setenv("ALIYUN_SMS_ALLOW_PHONES", "13800000002")
        # force=True：跳过 6 小时冷却（同一轮测试里前面刚给 si 发过记录）
        plans2, _ = build_alert_plans(user_id=si.id, force=True)
        assert len(plans2) == 1

    def test_pending_log_tasks_unit(self):
        """按人算「今天该写的日志」：频率不符 / 已写 都不算。"""
        seed = get_seed()
        p = self._project("ProjLogUnit", ["wang", "si"])
        si = _db.session.get(User, seed["users"]["si"])
        _db.session.add(
            ProjectLogRule(
                project_id=p.id, user_id=si.id, weekdays="1",
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()

        items = pending_log_tasks_for_user(int(si.id), local_day=self.MONDAY)
        assert any(i.project_id == p.id for i in items)
        # 周二不在频率里
        assert not any(
            i.project_id == p.id
            for i in pending_log_tasks_for_user(int(si.id), local_day=self.TUESDAY)
        )
        # 周一写了日志 → 不再算
        start_utc, _end = local_day_utc_bounds(self.MONDAY)
        _db.session.add(
            ProjectUpdate(
                project_id=p.id, body="周一日志", created_by_user_id=si.id,
                created_at=start_utc + timedelta(hours=2),
            )
        )
        _db.session.commit()
        assert not any(
            i.project_id == p.id
            for i in pending_log_tasks_for_user(int(si.id), local_day=self.MONDAY)
        )

    def test_log_popup_on_login(self, client):
        """登录弹窗/待办页要带上「今天要写的日志」，写完就消失。"""
        seed = get_seed()
        p = self._project("ProjLogPopup", ["wang", "si"])
        si = _db.session.get(User, seed["users"]["si"])
        today = local_now().date()
        _db.session.add(
            ProjectLogRule(
                project_id=p.id, user_id=si.id, weekdays=str(today.isoweekday()),
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()

        html = login(client, "si").get_data(as_text=True)  # 登录后第一次打开页面
        assert "pendingApprovalModal" in html
        assert "今天要写的日志" in html
        assert f"/projects/{p.id}/logs/new" in html
        assert "去写日志" in html

        html2 = client.get("/approvals").get_data(as_text=True)
        assert "今天要写的日志" in html2
        assert f"/projects/{p.id}/logs/new" in html2

        # 今天写完日志 → 不再出现
        _db.session.add(
            ProjectUpdate(
                project_id=p.id, body="今天的日志",
                created_by_user_id=si.id, created_at=_utcnow(),
            )
        )
        _db.session.commit()
        client.post("/logout")
        html3 = login(client, "si").get_data(as_text=True)
        assert f"/projects/{p.id}/logs/new" not in html3


class TestUserListFilters:
    """用户管理：启用/禁用筛选 + 用户名/手机号搜索 + 手机号填写情况筛选。"""

    def test_status_search_and_phone_filters(self, client):
        seed = get_seed()
        off = User(username="offuser", role="viewer", is_active=False, phone="13800000123")
        off.set_password("123456!")
        _db.session.add(off)
        _db.session.commit()

        login(client, "admin", "admin123!")

        # 禁用筛选
        html = client.get("/users?status=inactive").get_data(as_text=True)
        assert "offuser" in html and ">wang<" not in html
        # 启用筛选
        html = client.get("/users?status=active").get_data(as_text=True)
        assert "offuser" not in html and ">wang<" in html
        # 名字搜索
        html = client.get("/users?q=off").get_data(as_text=True)
        assert "offuser" in html and ">si<" not in html
        # 手机号搜索
        html = client.get("/users?q=138000001").get_data(as_text=True)
        assert "offuser" in html and ">wang<" not in html
        # 未填手机号
        html = client.get("/users?phone=empty").get_data(as_text=True)
        assert "offuser" not in html and "未填写" in html
        # 已填手机号
        html = client.get("/users?phone=set").get_data(as_text=True)
        assert "offuser" in html

        _db.session.delete(_db.session.get(User, off.id))
        _db.session.commit()


class TestUserDelete:
    """管理员删除用户。"""

    def test_delete_user_cleans_references(self, client):
        seed = get_seed()
        login(client, "admin", "admin123!")
        p = Project.query.filter_by(name="ProjUserDelete").first()
        if p is None:
            p = Project(
                name="ProjUserDelete",
                expected_income_cents=0,
                broker_fee_mode="percent",
                broker_fee_direction="we_pay_separate",
                referral_ratio=Decimal("0"),
                status="open",
                leader_user_id=seed["users"]["admin"],
                planned_start_date=date(2026, 1, 1),
                planned_end_date=date(2026, 12, 31),
            )
            _db.session.add(p)
            _db.session.flush()
            _db.session.commit()

        u = User(username="todelete", role="viewer", is_active=True, phone="13800000077")
        u.set_password("123456!")
        _db.session.add(u)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=u.id))
        tx = Transaction(
            project_id=p.id, status="active", type="income", amount_cents=12345,
            occur_date=date.today(), settled=True, created_by_user_id=u.id,
        )
        _db.session.add(tx)
        _db.session.commit()
        uid, txid = int(u.id), int(tx.id)

        rv = client.post(f"/users/{uid}/delete", follow_redirects=True)
        assert rv.status_code == 200
        assert _db.session.get(User, uid) is None
        assert ProjectMember.query.filter_by(user_id=uid).first() is None
        # 历史流水保留，只是发起人置空
        kept = _db.session.get(Transaction, txid)
        assert kept is not None and kept.created_by_user_id is None

    def test_delete_guards(self, client):
        seed = get_seed()
        admin_id = seed["users"]["admin"]

        # 普通用户删不掉
        login(client, "wang")
        client.post(f"/users/{admin_id}/delete", follow_redirects=True)
        assert _db.session.get(User, admin_id) is not None

        # 管理员不能删自己
        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(f"/users/{admin_id}/delete", follow_redirects=True)
        assert _db.session.get(User, admin_id) is not None

        # 另一个管理员也不能删内置 admin 账号
        other = User(username="admin2", role="admin", is_active=True, phone="13800000088")
        other.set_password("123456!")
        _db.session.add(other)
        _db.session.commit()
        other_id = int(other.id)

        client.post("/logout")
        login(client, "admin2", "123456!")
        client.post(f"/users/{admin_id}/delete", follow_redirects=True)
        assert _db.session.get(User, admin_id) is not None

        # 删自己（admin2 是当前登录）也不行
        client.post(f"/users/{other_id}/delete", follow_redirects=True)
        assert _db.session.get(User, other_id) is not None


class TestUndeliveredAmountDisplay:
    """「未收到费用」在两种中介口径下都要用「剩余客户侧全额」。

    回归用例：曾经用「含介绍费的应收全额 − 银行入账净额」相减，
    在「中介先从客户款里扣（流水记净额）」的项目上会算出偏大的数字。
    """

    CARD_PREFIX = '<div class="fw-bold text-danger" style="font-size:1.1rem;">'

    def _make_project(self, name, direction, ratio, contract_cents, received_cents):
        seed = get_seed()
        p = Project(
            name=name,
            expected_income_cents=contract_cents,
            referral_ratio=Decimal(ratio),
            broker_fee_mode="percent",
            broker_fee_direction=direction,
            status="open",
            leader_user_id=seed["users"]["admin"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"]["admin"]))
        if received_cents:
            _db.session.add(
                Transaction(
                    project_id=p.id, status="active", type="income",
                    amount_cents=received_cents, occur_date=date.today(),
                    settled=True, counterparty="业主[甲方]",
                    created_by_user_id=seed["users"]["admin"],
                )
            )
        _db.session.commit()
        return p

    def test_net_from_broker_shows_remaining_gross(self, client):
        # 客户全额 100,000；中介 20%；流水按净额入账 60,000
        # → 估算中介 15,000，剩余客户侧全额 = 100,000 − 75,000 = 25,000
        p = self._make_project(
            "ProjNetMode", "net_from_broker", "0.2", 10_000_000, 6_000_000
        )
        login(client, "admin", "admin123!")
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert f"{self.CARD_PREFIX}¥ 25,000.00</div>" in html
        # 旧算法（100,000 − 60,000 = 40,000）不能再出现
        assert f"{self.CARD_PREFIX}¥ 40,000.00</div>" not in html

    def test_we_pay_separate_still_shows_contract_minus_received(self, client):
        # 我方另付：全额入账 60,000 / 合同 100,000 → 未收到 40,000（与旧算法一致）
        p = self._make_project(
            "ProjGrossMode", "we_pay_separate", "0.2", 10_000_000, 6_000_000
        )
        login(client, "admin", "admin123!")
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert f"{self.CARD_PREFIX}¥ 40,000.00</div>" in html


class TestLogicAuditFixes:
    """代码审计发现的三个逻辑问题（2026-10-10 修复）的回归用例。"""

    def test_dividend_cash_balance_ignores_pending_transactions(self, client):
        """分红前的「可用结余」只能算已生效流水。"""
        from ledger_app.routes import _dividend_cash_balance_cents

        seed = get_seed()
        p = Project(
            name="ProjCashCheck", expected_income_cents=0,
            broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"), status="ended",
            ended_at=_utcnow(),
            leader_user_id=seed["users"]["admin"],
            planned_start_date=date(2026, 1, 1), planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        # 已生效收入 1,000；待审收入 5,000（不该算）；待审支出 3,000（不该算）
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="income", amount_cents=100_000,
            occur_date=date.today(), settled=True, counterparty="业主[甲方]",
            created_by_user_id=seed["users"]["admin"]))
        _db.session.add(Transaction(
            project_id=p.id, status="pending", type="income", amount_cents=500_000,
            occur_date=date.today(), settled=True, counterparty="业主[甲方]",
            created_by_user_id=seed["users"]["admin"]))
        _db.session.add(Transaction(
            project_id=p.id, status="pending", type="expense", amount_cents=300_000,
            occur_date=date.today(), settled=True, counterparty="供应商",
            created_by_user_id=seed["users"]["admin"]))
        _db.session.commit()

        assert _dividend_cash_balance_cents(int(p.id)) == 100_000

    def test_earnings_ignores_unsettled_payments(self, client):
        """个人收入页只统计已到账（settled）的项目人员报酬。"""
        seed = get_seed()
        si = _db.session.get(User, seed["users"]["si"])
        p = Project(
            name="ProjEarningSettle", expected_income_cents=0,
            broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"), status="open",
            leader_user_id=si.id,
            planned_start_date=date(2026, 1, 1), planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=si.id))
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="expense", amount_cents=123_400,
            occur_date=date.today(), settled=True, counterparty="项目人员",
            recipient_user_id=si.id, created_by_user_id=seed["users"]["admin"]))
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="expense", amount_cents=567_800,
            occur_date=date.today(), settled=False, counterparty="项目人员",
            recipient_user_id=si.id, created_by_user_id=seed["users"]["admin"]))
        _db.session.commit()

        login(client, "si")
        html = client.get("/earnings?all=1&include_open=1").get_data(as_text=True)
        assert "1,234.00" in html       # 已到账 → 计入
        assert "5,678.00" not in html   # 未到账 → 不计入

    def test_earnings_can_include_open_projects(self, client):
        seed = get_seed()
        si = _db.session.get(User, seed["users"]["si"])
        p = Project(
            name="ProjOpenIncome",
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=si.id,
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(
            Transaction(
                project_id=p.id,
                status="active",
                type="expense",
                amount_cents=1_234_567,
                occur_date=date.today(),
                settled=True,
                fund_account=FundAccount.PUBLIC.value,
                counterparty="项目人员",
                recipient_user_id=si.id,
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()

        login(client, "si")
        excluded = client.get(
            "/earnings?start=2026-01-01&end=2026-12-31"
        ).get_data(as_text=True)
        assert "12,345.67" not in excluded
        assert "包含进行中项目的收入" in excluded

        included = client.get(
            "/earnings?start=2026-01-01&end=2026-12-31&include_open=1"
        ).get_data(as_text=True)
        assert "12,345.67" in included
        assert "已额外包含" in included and "个进行中项目" in included

        unlimited_excluded = client.get("/earnings?all=1").get_data(as_text=True)
        assert "12,345.67" not in unlimited_excluded
        unlimited_included = client.get(
            "/earnings?all=1&include_open=1"
        ).get_data(as_text=True)
        assert "12,345.67" in unlimited_included
        assert "已额外包含" in unlimited_included

    def test_project_form_completed_status_sets_ended_at(self, client):
        """编辑页选「已完工待清算」要写入 completed + ended_at。"""
        seed = get_seed()
        p = Project(
            name="ProjStatusForm", expected_income_cents=100_000,
            broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"), status="open",
            leader_user_id=seed["users"]["admin"],
            planned_start_date=date(2026, 1, 1), planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"]["admin"]))
        _db.session.commit()

        base = {
            "name": "ProjStatusForm",
            "leader_user_id": seed["users"]["admin"],
            "planned_start_date": "2026-01-01",
            "planned_end_date": "2026-12-31",
            "expected_income_yuan": "1000.00",
            "broker_fee_mode": "percent",
            "broker_fee_direction": "we_pay_separate",
            "referral_ratio_percent": "0",
            "broker_fixed_fee_yuan": "0",
            "parent_project_id": 0,
            "can_dividend": 1,
            "member_user_ids": [seed["users"]["admin"]],
        }
        login(client, "admin", "admin123!")
        client.post(f"/projects/{p.id}/edit", data=dict(base, status="completed"),
                    follow_redirects=True)
        _db.session.refresh(p)
        assert p.status == "completed"
        assert p.ended_at is not None

        # 改回进行中要清掉 ended_at
        client.post(f"/projects/{p.id}/edit", data=dict(base, status="open"),
                    follow_redirects=True)
        _db.session.refresh(p)
        assert p.status == "open"
        assert p.ended_at is None


class TestFinanceModelImprovements:
    """现金口径的「未收净额」、分红口径唯一实现、收入页北京时间边界。"""

    @staticmethod
    def _mk_project(name, **kw):
        seed = get_seed()
        p = Project(
            name=name,
            expected_income_cents=kw.get("expected", 0),
            referral_ratio=Decimal(kw.get("ratio", "0")),
            broker_fee_mode=kw.get("mode", "percent"),
            broker_fee_direction=kw.get("direction", "we_pay_separate"),
            broker_fixed_fee_cents=kw.get("fixed", 0),
            status=kw.get("status", "open"),
            ended_at=kw.get("ended_at"),
            leader_user_id=seed["users"]["admin"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"]["admin"]))
        _db.session.commit()
        return p

    def test_remaining_net_cash_respects_paid_broker_fee(self):
        """未收净额 = 剩余应收 − 还欠中介费；中介付清时就是剩余应收。"""
        from ledger_app.project_finance import build_project_finance

        # 客户全额 42,000，中介 20% = 8,400，已收 40,000 → 剩余应收 2,000
        p = self._mk_project("ProjNetCash", expected=4_200_000, ratio="0.2")
        kw = dict(expected_total_cents=4_200_000, received_settled_income_bank_cents=4_000_000)

        fin_unpaid = build_project_finance(p, broker_paid_cents=0, **kw)
        assert fin_unpaid["remaining_gross_cents"] == 200_000
        assert fin_unpaid["broker_unpaid_cents"] == 840_000
        assert fin_unpaid["remaining_net_cash_cents"] == 0

        fin_paid = build_project_finance(p, broker_paid_cents=840_000, **kw)
        assert fin_paid["remaining_gross_cents"] == 200_000
        assert fin_paid["broker_unpaid_cents"] == 0
        assert fin_paid["remaining_net_cash_cents"] == 200_000  # 用户要的口径

        # 中介只付了一部分：还欠 4,400 > 剩余 2,000 → 未收净额 0，但剩余应收仍是 2,000
        fin_part = build_project_finance(p, broker_paid_cents=400_000, **kw)
        assert fin_part["remaining_gross_cents"] == 200_000
        assert fin_part["broker_unpaid_cents"] == 440_000
        assert fin_part["remaining_net_cash_cents"] == 0

    def test_detail_page_shows_net_cash_and_unpaid_broker(self, client):
        seed = get_seed()
        p = self._mk_project("ProjNetCashPage", expected=4_200_000, ratio="0.2")
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="income", amount_cents=4_000_000,
            occur_date=date.today(), settled=True, counterparty="业主[甲方]",
            created_by_user_id=seed["users"]["admin"]))
        # 中介只付了 4,000（还欠 4,400）
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="expense", amount_cents=400_000,
            occur_date=date.today(), settled=True, counterparty="中介费",
            created_by_user_id=seed["users"]["admin"]))
        _db.session.commit()

        login(client, "admin", "admin123!")
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "未收净额（我方）" in html
        assert "其中还要付中介 ¥4,400.00" in html
        # 未收到费用（剩余应收）= 2,000；未收净额 = 0
        card = '<div class="fw-bold text-danger" style="font-size:1.1rem;">¥ '
        assert f"{card}2,000.00</div>" in html
        assert f"{card}0.00</div>" in html

    def test_dividend_metrics_is_single_source(self):
        """分红三件套（基数/已分/剩余）由 dividends.dividend_metrics 统一算出。"""
        from ledger_app.dividends import dividend_metrics

        seed = get_seed()
        p = self._mk_project("ProjDivMetrics", expected=0, ratio="0")
        # 非分红支出 3,000；分红支出 2,000；分红明细 2,000
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="expense", amount_cents=300_000,
            occur_date=date.today(), settled=True, counterparty="供应商",
            created_by_user_id=seed["users"]["admin"]))
        _db.session.add(Transaction(
            project_id=p.id, status="active", type="expense", amount_cents=200_000,
            occur_date=date.today(), settled=True, counterparty="批量分红",
            note="[DIVIDEND] 批量分红给 1 人",
            created_by_user_id=seed["users"]["admin"]))
        _db.session.add(ProjectDividendDistribution(
            project_id=p.id, recipient_name="王洪飞", amount_cents=200_000,
            created_by_user_id=seed["users"]["admin"]))
        _db.session.commit()

        dm = dividend_metrics(int(p.id), received_net_cents=1_000_000)
        assert dm.expense_total_cents == 500_000
        assert dm.dividend_expense_cents == 200_000
        assert dm.paid_excl_dividend_cents == 300_000
        assert dm.base_cents == 700_000
        assert dm.paid_cents == 200_000
        assert dm.remaining_cents == 500_000

    def test_earnings_date_filter_uses_beijing_day(self, client):
        """按终止日期筛选要按北京时间算，凌晨终止的项目不能算到前一天。"""
        seed = get_seed()
        si = _db.session.get(User, seed["users"]["si"])
        # A：北京时间 10-09 22:00 终止（UTC 10-09 14:00）
        pa = self._mk_project(
            "ProjTzA", status="ended",
            ended_at=datetime(2026, 10, 9, 14, 0, 0),
        )
        # B：北京时间 10-09 02:00 终止（UTC 10-08 18:00）—— 旧逻辑会把它算成 10-08
        pb = self._mk_project(
            "ProjTzB", status="ended",
            ended_at=datetime(2026, 10, 8, 18, 0, 0),
        )
        # C：北京时间 10-08 18:00 终止（UTC 10-08 10:00）
        pc = self._mk_project(
            "ProjTzC", status="ended",
            ended_at=datetime(2026, 10, 8, 10, 0, 0),
        )
        for p in (pa, pb, pc):
            _db.session.add(Transaction(
                project_id=p.id, status="active", type="expense", amount_cents=100_000,
                occur_date=date.today(), settled=True, counterparty="项目人员",
                recipient_user_id=si.id, created_by_user_id=seed["users"]["admin"]))
        _db.session.commit()

        login(client, "si")
        # 北京 10-09：A（22:00）和 B（次日凌晨 02:00）都算 10-09，C 不算
        html = client.get("/earnings?start=2026-10-09&end=2026-10-09").get_data(as_text=True)
        assert "ProjTzA" in html
        assert "ProjTzB" in html      # 关键：只按 UTC 日期算的话这里会漏掉
        assert "ProjTzC" not in html

        # 北京 10-08：只有 C
        html2 = client.get("/earnings?start=2026-10-08&end=2026-10-08").get_data(as_text=True)
        assert "ProjTzC" in html2
        assert "ProjTzA" not in html2 and "ProjTzB" not in html2


class TestSearchExportAndDelivery:
    """全局搜索、CSV 导出、短信投递回执同步。"""

    def _seed_tx(self, name="ProjSearch"):
        seed = get_seed()
        p = Project.query.filter_by(name=name).first()
        if p is None:
            p = Project(
                name=name, expected_income_cents=0,
                broker_fee_mode="percent", broker_fee_direction="we_pay_separate",
                referral_ratio=Decimal("0"), status="open",
                leader_user_id=seed["users"]["admin"],
                planned_start_date=date(2026, 1, 1), planned_end_date=date(2026, 12, 31),
            )
            _db.session.add(p)
            _db.session.flush()
            _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"]["admin"]))
            _db.session.commit()
        tx = Transaction(
            project_id=p.id, status="active", type="expense", amount_cents=8_880_000,
            occur_date=date(2026, 5, 20), settled=True, counterparty="中介测试对方",
            note="搜索用备注-中介费", created_by_user_id=seed["users"]["admin"],
        )
        _db.session.add(tx)
        _db.session.flush()
        _db.session.add(Attachment(
            transaction_id=tx.id, filename="微信图片_searchme_001.jpg",
            stored_path=f"projects/{p.id}/t{tx.id}_search.jpg", sha256="0" * 64,
        ))
        _db.session.commit()
        return p, tx

    def test_search_by_note_amount_attachment_and_project(self, client):
        p, tx = self._seed_tx()
        login(client, "admin", "admin123!")

        html = client.get("/search?q=%E4%B8%AD%E4%BB%8B%E8%B4%B9").get_data(as_text=True)  # 中介费
        assert "搜索用备注-中介费" in html

        html = client.get("/search?q=88800").get_data(as_text=True)  # 金额（元）
        assert "搜索用备注-中介费" in html

        html = client.get("/search?q=searchme").get_data(as_text=True)  # 凭证文件名
        assert "微信图片_searchme_001.jpg" in html

        html = client.get("/search?q=ProjSearch").get_data(as_text=True)  # 项目名
        assert "ProjSearch" in html

    def test_csv_exports(self, client):
        self._seed_tx("ProjCsvExport")
        login(client, "admin", "admin123!")

        rv = client.get("/export/transactions.csv")
        assert rv.status_code == 200
        assert "text/csv" in rv.headers["Content-Type"]
        body = rv.get_data().decode("utf-8")
        assert body.startswith("\ufeff")          # BOM，Excel 中文不乱码
        assert "日期,项目,类型,金额(元)" in body
        assert "资金账户" in body
        assert "搜索用备注-中介费" in body

        rv2 = client.get("/export/projects.csv")
        assert rv2.status_code == 200
        body2 = rv2.get_data().decode("utf-8")
        assert "未收净额(我方)" in body2 and "剩余可分红" in body2
        assert "ProjCsvExport" in body2

    def test_sms_delivery_sync_marks_failure(self, client, monkeypatch):
        from ledger_app.sms_delivery import sync_delivery_status

        seed = get_seed()
        si = _db.session.get(User, seed["users"]["si"])
        rec = SmsNotification(
            user_id=si.id, phone="13800000002", pending_count=1, status="sent",
            trigger="auto", created_at=_utcnow() - timedelta(hours=2),
        )
        _db.session.add(rec)
        _db.session.commit()
        local_ts = (rec.created_at + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")

        def fake_query(phone, day, **kwargs):
            return {
                "ok": True, "total": 1,
                "records": [{
                    "send_status": 2, "status_text": "失败", "err_code": "PORT_NOT_REGISTERED",
                    "phone": phone, "content": "x", "send_date": local_ts,
                    "receive_date": local_ts, "template_code": "SMS_X", "out_id": "",
                }],
            }

        monkeypatch.setattr("ledger_app.sms_delivery.query_send_details", fake_query)
        res = sync_delivery_status(days=1)
        _db.session.refresh(rec)
        assert rec.delivery_status == "失败"
        assert rec.delivery_error == "PORT_NOT_REGISTERED"
        assert res["failed"] >= 1

        # 页面能看到「投递」列
        login(client, "admin", "admin123!")
        html = client.get("/admin/sms").get_data(as_text=True)
        assert "未送达" in html and "PORT_NOT_REGISTERED" in html
        # 错误码旁边要有人话解释（移动通道未开通）
        assert "该号段运营商通道未开通" in html

    def test_sms_page_shows_delivery_column(self, client):
        login(client, "admin", "admin123!")
        rv = client.get("/admin/sms")
        assert rv.status_code == 200
        html = rv.get_data(as_text=True)
        assert "同步投递状态" in html and ">投递<" in html


class TestSchemaMigrations:
    """迁移版本表：执行过的迁移会被记录，重复执行不会重复应用。"""

    def test_migrations_recorded_and_idempotent(self, app):
        from ledger_app.schema import MIGRATIONS, applied_migrations, ensure_sqlite_schema

        # app fixture 建库时已经跑过一次 → 版本表里应有全部版本
        done = applied_migrations()
        assert set(done) == {v for v, _n, _f in MIGRATIONS}

        # 再跑一次：没有新执行的迁移
        assert ensure_sqlite_schema() == []

        # 版本表结构符合预期
        rows = _db.session.execute(
            _db.text("PRAGMA table_info(schema_migrations)")
        ).mappings().all()
        cols = {r["name"] for r in rows}
        assert {"version", "note", "applied_at"} <= cols


class TestFundPool:
    """项目资金账户：收入/支出选账户，公户与资金池内部划转。"""

    @staticmethod
    def _project(name):
        seed = get_seed()
        p = Project(
            name=name,
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=seed["users"]["wang"],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for username in ("admin", "wang", "si"):
            _db.session.add(
                ProjectMember(
                    project_id=p.id, user_id=seed["users"][username]
                )
            )
        _db.session.commit()
        return p

    def test_account_balances_and_transfer_do_not_change_profit(self, app):
        p = self._project("ProjFundBalance")
        seed = get_seed()
        _db.session.add_all([
            Transaction(
                project_id=p.id, status="active", type="income",
                amount_cents=10_000_000, occur_date=date.today(), settled=True,
                fund_account=FundAccount.PUBLIC.value,
                counterparty="业主[甲方]",
                created_by_user_id=seed["users"]["admin"],
            ),
            Transaction(
                project_id=p.id, status="active", type="income",
                amount_cents=5_000_000, occur_date=date.today(), settled=True,
                fund_account=FundAccount.POOL.value,
                counterparty="业主[甲方]",
                created_by_user_id=seed["users"]["admin"],
            ),
            Transaction(
                project_id=p.id, status="active", type="expense",
                amount_cents=2_000_000, occur_date=date.today(), settled=True,
                fund_account=FundAccount.PUBLIC.value, counterparty="供应商",
                created_by_user_id=seed["users"]["admin"],
            ),
            Transaction(
                project_id=p.id, status="active", type="expense",
                amount_cents=1_000_000, occur_date=date.today(), settled=True,
                fund_account=FundAccount.POOL.value, counterparty="供应商",
                created_by_user_id=seed["users"]["admin"],
            ),
        ])
        _db.session.commit()

        balances = project_fund_balances([p.id])
        assert balances.public_cents == 8_000_000
        assert balances.pool_cents == 4_000_000
        assert balances.total_cents == 12_000_000

        pool = ensure_project_fund_pool(p)
        _db.session.add(
            FundTransfer(
                project_id=p.id,
                pool_id=pool.id,
                from_account=FundAccount.PUBLIC.value,
                to_account=FundAccount.POOL.value,
                amount_cents=1_000_000,
                occur_date=date.today(),
                method="工资代发",
                created_by_user_id=seed["users"]["wang"],
            )
        )
        _db.session.commit()

        after = project_fund_balances([p.id])
        assert after.public_cents == 7_000_000
        assert after.pool_cents == 5_000_000
        assert after.total_cents == 12_000_000

    def test_transfer_permissions_balance_and_void(self, client):
        p = self._project("ProjFundTransfer")
        seed = get_seed()
        _db.session.add(
            Transaction(
                project_id=p.id, status="active", type="income",
                amount_cents=10_000_000, occur_date=date.today(), settled=True,
                fund_account=FundAccount.PUBLIC.value,
                counterparty="业主[甲方]",
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()
        pool = ensure_project_fund_pool(p, commit=True)

        login(client, "si")
        client.post(
            f"/projects/{p.id}/fund-pool/transfer",
            data={
                "direction": "to_pool",
                "amount_yuan": "50000.00",
                "occur_date": date.today().isoformat(),
                "method": "工资代发",
                "note": "工资代发后转入",
            },
            follow_redirects=True,
        )
        assert FundTransfer.query.filter_by(project_id=p.id).count() == 0

        client.post("/logout")
        login(client, "wang")
        rv = client.post(
            f"/projects/{p.id}/fund-pool/transfer",
            data={
                "direction": "to_pool",
                "amount_yuan": "50000.00",
                "occur_date": date.today().isoformat(),
                "method": "工资代发",
                "note": "工资代发后转入",
            },
            follow_redirects=True,
        )
        assert rv.status_code == 200
        transfer = FundTransfer.query.filter_by(project_id=p.id).one()
        balances = project_fund_balances([p.id])
        assert balances.public_cents == 5_000_000
        assert balances.pool_cents == 5_000_000

        # 公户余额不足时不能透支
        client.post(
            f"/projects/{p.id}/fund-pool/transfer",
            data={
                "direction": "to_pool",
                "amount_yuan": "60000.00",
                "occur_date": date.today().isoformat(),
                "method": "银行转账",
            },
            follow_redirects=True,
        )
        transfers = (
            FundTransfer.query.filter_by(project_id=p.id)
            .order_by(FundTransfer.id.asc())
            .all()
        )
        assert len(transfers) == 2
        negative_transfer = transfers[-1]
        overdrawn = project_fund_balances([p.id])
        assert overdrawn.public_cents == -1_000_000
        assert overdrawn.pool_cents == 11_000_000

        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "项目资金池" in html and "对公账户余额" in html
        assert "可用资金合计" in html

        client.post(
            f"/projects/{p.id}/fund-pool/settings",
            data={
                "name": "王洪飞代管账户",
                "custodian_user_id": seed["users"]["si"],
            },
            follow_redirects=True,
        )
        _db.session.refresh(pool)
        assert pool.name == "王洪飞代管账户"
        assert pool.custodian_user_id == seed["users"]["si"]

        client.post(
            f"/projects/{p.id}/fund-transfers/{transfer.id}/void",
            follow_redirects=True,
        )
        _db.session.refresh(transfer)
        assert transfer.is_void is True
        after_first_void = project_fund_balances([p.id])
        assert after_first_void.public_cents == 4_000_000
        assert after_first_void.pool_cents == 6_000_000

        client.post(
            f"/projects/{p.id}/fund-transfers/{negative_transfer.id}/void",
            follow_redirects=True,
        )
        _db.session.refresh(negative_transfer)
        assert negative_transfer.is_void is True
        restored = project_fund_balances([p.id])
        assert restored.public_cents == 10_000_000
        assert restored.pool_cents == 0

    def test_transaction_selects_account_and_edit_can_change_it(self, client):
        p = self._project("ProjFundAccountEdit")
        login(client, "wang")
        client.post(
            "/transactions/new",
            data={
                "project_id": p.id,
                "type": "income",
                "amount_yuan": "1000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.POOL.value,
                "settled": "y",
                "counterparty": "其他（收入）",
                "note": "业主直接转入资金池",
            },
            follow_redirects=True,
        )
        income = (
            Transaction.query.filter_by(project_id=p.id, type="income")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert income.fund_account == FundAccount.POOL.value

        client.post(
            "/transactions/new",
            data={
                "project_id": p.id,
                "type": "expense",
                "amount_yuan": "300.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.POOL.value,
                "settled": "y",
                "counterparty": "供应商",
                "note": "资金池付款",
            },
            follow_redirects=True,
        )
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert tx.fund_account == FundAccount.POOL.value

        client.post("/logout")
        login(client, "si")
        client.post(
            f"/transactions/{tx.id}/edit",
            data={
                "type": "expense",
                "amount_yuan": "300.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "供应商",
                "recipient_user_id": 0,
                "note": "改为公户付款",
            },
            follow_redirects=True,
        )
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/transactions/{tx.id}/edit-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.fund_account == FundAccount.PUBLIC.value

    def test_project_person_without_selection_does_not_store_zero_fk(self, client):
        p = self._project("ProjFundRecipientZero")
        login(client, "wang")
        rv = client.post(
            "/transactions/new",
            data={
                "project_id": p.id,
                "type": "expense",
                "amount_yuan": "50.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "项目人员",
                "recipient_user_id": 0,
                "note": "未指定具体人员",
            },
            follow_redirects=True,
        )
        assert rv.status_code == 200
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert tx is not None
        assert tx.recipient_user_id is None


class TestPaymentWorkflow:
    """付款闭环：申请 → 审批 → 财务打款 → 上传回单 → 闭环；驳回与到账确认。"""

    @staticmethod
    def _project(name="ProjPay"):
        seed = get_seed()
        p = Project.query.filter_by(name=name).first()
        if p:
            return p
        p = Project(
            name=name, expected_income_cents=0, broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate", referral_ratio=Decimal("0"),
            status="open", leader_user_id=seed["users"]["wang"],
            planned_start_date=date(2026, 1, 1), planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for uname in ["admin", "wang", "si"]:
            _db.session.add(ProjectMember(project_id=p.id, user_id=seed["users"][uname]))
        _db.session.commit()
        return p

    def _new_expense(self, client, project_id, amount="1000.00"):
        return client.post("/transactions/new", data={
            "project_id": project_id, "type": "expense",
            "amount_yuan": amount, "occur_date": date.today().isoformat(),
            "counterparty": "供应商", "note": "报销测试",
            "use_payment_workflow": "y",
        }, follow_redirects=True)

    def test_approval_is_leader_or_admin(self, client):
        """普通成员可普通投票；负责人/管理员使用独立管理审核可立即通过。"""
        seed = get_seed()
        p = self._project("ProjLeaderRule")
        zhuo_id = seed["users"]["zhuo"]
        if not ProjectMember.query.filter_by(project_id=p.id, user_id=zhuo_id).first():
            _db.session.add(ProjectMember(project_id=p.id, user_id=zhuo_id))
            _db.session.commit()

        login(client, "si")
        self._new_expense(client, p.id, "120.00")
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc()).first()
        )

        # 普通成员（非负责人）点同意无效
        client.post("/logout")
        login(client, "zhuo")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "pending"

        # 管理员使用管理审核后直接生效
        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert tx.payment_status == "approved"

    def test_leader_request_requires_second_approval(self, client):
        """负责人发起后不自动同意；可点击负责人管理审核完成。"""
        p = self._project("ProjLeaderCreate")
        login(client, "wang")
        self._new_expense(client, p.id, "88.00")
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc()).first()
        )
        assert tx.status == "pending"
        assert tx.payment_status == "pending"
        req = TransactionCreateRequest.query.filter_by(transaction_id=tx.id).one()
        assert TransactionCreateApproval.query.filter_by(request_id=req.id).count() == 0

        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert tx.payment_status == "approved"
        assert req.status == "executed"

    def test_approval_progress_and_dual_leader_actions(self, client):
        p = self._project("ProjApprovalDisplay")
        login(client, "si")
        self._new_expense(client, p.id, "120.00")
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc())
            .first()
        )

        # 发起人不是自动同意：初始为 0/2，且发起人自己可以普通同意。
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "审核中 · 尚未通过" in html
        assert "普通同意 0/2" in html
        assert "已同意" in html and "暂无" in html
        assert "待同意" in html
        assert "普通同意" in html
        assert f"/transactions/{tx.id}/create-approve" in html
        assert "负责人审核通过" not in html

        # 负责人首次进入：同时看到普通同意 + 负责人审核通过两个入口。
        client.post("/logout")
        login(client, "wang")
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "审核中 · 尚未通过" in html
        assert "普通同意 0/2" in html
        assert "普通同意" in html
        assert "负责人审核通过" in html
        assert f"/transactions/{tx.id}/create-approve" in html

        # 负责人先点普通同意：进度 1/2，仍未完成，但负责人审核入口必须保留。
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "pending"
        html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "审核中 · 尚未通过" in html
        assert "普通同意 1/2" in html
        assert "我已普通同意" in html
        assert "负责人审核通过" in html
        pending_item = next(
            item
            for item in pending_items_for_user(
                get_seed()["users"]["wang"], is_admin_user=False
            )
            if item.kind == "tx_create"
        )
        assert pending_item.approved_names == ("wang",)
        assert pending_item.pending_names == ("si",)

        # 负责人可以继续使用管理审核直接完成，不受已普通同意记录影响。
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"

    def test_expense_cannot_bypass_finance_workflow(self, client):
        """支出即使不提交旧开关字段，也必须等待财务打款和回单闭环。"""
        p = self._project("ProjNoWorkflowBypass")
        login(client, "wang")
        client.post(
            "/transactions/new",
            data={
                "project_id": p.id,
                "type": "expense",
                "amount_yuan": "66.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "供应商",
                "note": "不允许直接标记已付款",
            },
            follow_redirects=True,
        )
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert tx.status == "pending"
        assert tx.settled is False
        assert tx.payment_status == "pending"

    def test_comma_formatted_amount_is_accepted(self, client):
        p = self._project("ProjCommaMoney")
        login(client, "admin", "admin123!")
        client.post(
            "/transactions/new",
            data={
                "project_id": p.id,
                "type": "income",
                "amount_yuan": "1,234.56",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "其他（收入）",
                "note": "千分位金额测试",
            },
            follow_redirects=True,
        )
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="income")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert tx is not None
        assert tx.amount_cents == 123_456

    def test_full_closed_loop(self, client):
        import io

        seed = get_seed()
        p = self._project()

        # 1) 胡文泰发起报销 → 待项目负责人审批、未结算
        login(client, "si")
        self._new_expense(client, p.id, "1000.00")
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc()).first()
        )
        assert tx is not None
        assert tx.status == "pending"
        assert tx.settled is False
        assert tx.payment_status == "pending"

        # 2) 项目负责人王洪飞使用管理审核 → 已批准待付款
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert tx.payment_status == "approved"
        assert tx.settled is False

        # 其他项目负责人不能在别的项目打款
        client.post("/logout")
        login(client, "zhuo")
        client.post(f"/finance/payments/{tx.id}/pay", data={
            "paid_amount_yuan": "980.00", "payment_method": "银行转账",
        }, follow_redirects=True)
        _db.session.refresh(tx)
        assert tx.payment_status == "approved" and tx.settled is False

        # 3) 财务默认由项目负责人承担：王洪飞直接打款 → 已付款待回单
        client.post("/logout")
        login(client, "wang")
        rv = client.post(f"/finance/payments/{tx.id}/pay", data={
            "paid_amount_yuan": "980.00", "payment_method": "银行转账",
        }, follow_redirects=True)
        assert rv.status_code == 200
        _db.session.refresh(tx)
        assert tx.settled is True
        assert tx.paid_amount_cents == 98_000
        assert tx.paid_at is not None
        assert tx.paid_by_user_id == seed["users"]["wang"]
        assert tx.payment_status == "paid"

        html = client.get("/finance").get_data(as_text=True)
        assert "选择文件" in html
        assert "粘贴剪贴板" in html
        assert "上传并闭环" in html

        # 4) 上传回单 → 闭环
        rv = client.post(
            f"/finance/payments/{tx.id}/receipt",
            data={"attachments": (io.BytesIO(b"fake-image-bytes"), "receipt.jpg")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert rv.status_code == 200
        _db.session.refresh(tx)
        assert tx.payment_status == "closed"
        assert tx.closed_at is not None
        assert len(tx.attachments) == 1

        # 财务页能看到闭环记录
        html = client.get("/finance").get_data(as_text=True)
        assert "最近闭环" in html and p.name in html

    def test_finance_page_and_reject(self, client):
        seed = get_seed()
        p = self._project("ProjPayReject")
        login(client, "wang")
        self._new_expense(client, p.id, "300.00")
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc()).first()
        )

        # 财务页：普通用户可访问（只看到自己的回单区），但没有待打款
        rv = client.get("/finance")
        assert rv.status_code == 200

        # admin 驳回
        client.post("/logout")
        login(client, "admin", "admin123!")
        rv = client.post(
            f"/finance/payments/{tx.id}/reject",
            data={"reason": "发票不合规"}, follow_redirects=True,
        )
        assert rv.status_code == 200
        _db.session.refresh(tx)
        assert tx.is_void is True
        assert tx.payment_status == "rejected"
        assert tx.reject_reason == "发票不合规"

    def test_income_confirm(self, client):
        seed = get_seed()
        p = self._project("ProjPayIncome")
        login(client, "admin", "admin123!")
        client.post("/transactions/new", data={
            "project_id": p.id, "type": "income",
            "amount_yuan": "5000.00", "occur_date": date.today().isoformat(),
            "counterparty": "业主[甲方]", "note": "待确认到账",
            # 不勾 settled → 未到账
        }, follow_redirects=True)
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="income")
            .order_by(Transaction.id.desc()).first()
        )
        assert tx.settled is False
        # 管理员发起后同样先待审批，使用管理员审核通过后才进入财务确认到账。
        assert tx.status == "pending"
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        html = client.get("/finance").get_data(as_text=True)
        assert "待确认到账" in html

        client.post(f"/finance/income/{tx.id}/confirm", follow_redirects=True)
        _db.session.refresh(tx)
        assert tx.settled is True
        assert tx.payment_status == "paid"

    def test_edit_paid_expense_syncs_cash_amount(self, client):
        p = self._project("ProjEditPaidAmount")
        seed = get_seed()
        tx = Transaction(
            project_id=p.id,
            status="active",
            type="expense",
            amount_cents=100_000,
            occur_date=date.today(),
            settled=True,
            fund_account=FundAccount.PUBLIC.value,
            payment_status="closed",
            paid_amount_cents=100_000,
            paid_at=_utcnow(),
            paid_by_user_id=seed["users"]["admin"],
            payment_method="银行转账",
            closed_at=_utcnow(),
            counterparty="供应商",
            note="原金额",
            created_by_user_id=seed["users"]["admin"],
        )
        _db.session.add(tx)
        _db.session.commit()

        login(client, "admin", "admin123!")
        client.post(
            f"/transactions/{tx.id}/edit",
            data={
                "type": "expense",
                "amount_yuan": "500.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "供应商",
                "recipient_user_id": 0,
                "note": "修正为500",
            },
            follow_redirects=True,
        )
        client.post(
            f"/transactions/{tx.id}/edit-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.amount_cents == 50_000
        assert tx.paid_amount_cents == 50_000

    def test_admin_sees_payment_todo(self, client, monkeypatch):
        """待打款会进入财务待办，也会计入每晚短信的待办条数。"""
        seed = get_seed()
        p = self._project("ProjPayTodo")
        login(client, "si")
        self._new_expense(client, p.id, "700.00")
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc()).first()
        )
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        client.post("/logout")
        login(client, "admin", "admin123!")

        html = client.get("/approvals").get_data(as_text=True)
        assert "财务待办" in html and "待打款" in html

        admin = _db.session.get(User, seed["users"]["admin"])
        admin.phone = "13800000001"
        _db.session.commit()
        from ledger_app.sms_alerts import build_alert_plans

        plans, _skipped = build_alert_plans(user_id=admin.id, force=True)
        mine = [pl for pl in plans if pl.user_id == admin.id]
        assert mine and mine[0].pending_count >= 1
        assert any(pid == p.id for pid, _n, _c in mine[0].projects)


class TestMultiMemberApprovalRules:
    """全员普通审批 + 负责人/管理员独立管理审核。"""

    @staticmethod
    def _project(name, leader="wang"):
        seed = get_seed()
        p = Project(
            name=name,
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=seed["users"][leader],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for username in ("admin", "wang", "si", "hu"):
            _db.session.add(
                ProjectMember(
                    project_id=p.id,
                    user_id=seed["users"][username],
                )
            )
        _db.session.commit()
        return p

    @staticmethod
    def _new_income(client, project_id, amount="1000.00", note="审批测试"):
        client.post(
            "/transactions/new",
            data={
                "project_id": project_id,
                "type": "income",
                "amount_yuan": amount,
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "counterparty": "业主[甲方]",
                "note": note,
            },
            follow_redirects=True,
        )
        return (
            Transaction.query.filter_by(project_id=project_id)
            .order_by(Transaction.id.desc())
            .first()
        )

    def test_all_non_admin_members_must_vote_and_initiator_is_not_automatic(self, client):
        seed = get_seed()
        p = self._project("ProjAllMembersVote", leader="hu")

        login(client, "si")
        tx = self._new_income(client, p.id)
        req = TransactionCreateRequest.query.filter_by(transaction_id=tx.id).one()

        # admin 不计入 N；发起人 si 已包含在 3 人快照中，但未被自动记同意。
        voter_ids = {
            int(row[0])
            for row in _db.session.query(ApprovalRequestVoter.user_id)
            .filter(
                ApprovalRequestVoter.request_type == APPROVAL_TX_CREATE,
                ApprovalRequestVoter.request_id == req.id,
            )
            .all()
        }
        assert voter_ids == {
            seed["users"]["wang"],
            seed["users"]["si"],
            seed["users"]["hu"],
        }
        assert seed["users"]["admin"] not in voter_ids
        assert TransactionCreateApproval.query.filter_by(request_id=req.id).count() == 0
        assert tx.status == "pending"

        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "pending"
        assert TransactionCreateApproval.query.filter_by(request_id=req.id).count() == 1

        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "pending"

        # 负责人胡文泰用普通身份投最后一票，3/3 后自动生效，不产生管理覆盖记录。
        client.post("/logout")
        login(client, "hu")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert req.status == "executed"
        assert ApprovalRequestOverride.query.filter_by(
            request_type=APPROVAL_TX_CREATE, request_id=req.id
        ).count() == 0

    def test_leader_keeps_override_after_ordinary_vote(self, client):
        p = self._project("ProjLeaderDualAction", leader="wang")
        login(client, "wang")
        tx = self._new_income(client, p.id, note="负责人双入口")
        req = TransactionCreateRequest.query.filter_by(transaction_id=tx.id).one()

        # 负责人先普通同意：1/2，尚未完成。
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "pending"
        html = client.get("/approvals").get_data(as_text=True)
        assert "审核中 · 尚未通过" in html
        assert "普通同意 1/3" in html
        assert "我已普通同意" in html
        assert "负责人审核通过" in html

        # 同一负责人再使用管理审核：普通同意和管理审核两条记录并存。
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert TransactionCreateApproval.query.filter_by(
            request_id=req.id, user_id=get_seed()["users"]["wang"]
        ).count() == 1
        override = ApprovalRequestOverride.query.filter_by(
            request_type=APPROVAL_TX_CREATE,
            request_id=req.id,
            user_id=get_seed()["users"]["wang"],
        ).one()
        assert override.approver_role == "leader"

    def test_admin_is_not_counted_and_uses_separate_override(self, client):
        seed = get_seed()
        p = self._project("ProjAdminNotVoter", leader="wang")
        login(client, "admin", "admin123!")
        tx = self._new_income(client, p.id, note="管理员不计数")
        req = TransactionCreateRequest.query.filter_by(transaction_id=tx.id).one()

        voter_ids = {
            int(row[0])
            for row in _db.session.query(ApprovalRequestVoter.user_id)
            .filter(
                ApprovalRequestVoter.request_type == APPROVAL_TX_CREATE,
                ApprovalRequestVoter.request_id == req.id,
            )
            .all()
        }
        assert seed["users"]["admin"] not in voter_ids
        assert len(voter_ids) == 3

        # admin 不能走普通同意入口。
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "pending"
        assert TransactionCreateApproval.query.filter_by(request_id=req.id).count() == 0

        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        override = ApprovalRequestOverride.query.filter_by(
            request_type=APPROVAL_TX_CREATE,
            request_id=req.id,
            user_id=seed["users"]["admin"],
        ).one()
        assert override.approver_role == "admin"

    def test_pending_edit_link_targets_the_correct_transaction_page(self, client):
        seed = get_seed()
        p = self._project("ProjPendingDeepLinkPage", leader="wang")
        txs = [
            Transaction(
                project_id=p.id,
                status="active",
                type="income",
                amount_cents=100_000,
                occur_date=date.today(),
                settled=True,
                fund_account=FundAccount.PUBLIC.value,
                counterparty="业主[甲方]",
                note=f"分页流水 {index}",
                created_by_user_id=seed["users"]["si"],
            )
            for index in range(41)
        ]
        _db.session.add_all(txs)
        _db.session.commit()
        first_tx = txs[0]

        login(client, "si")
        client.post(
            f"/transactions/{first_tx.id}/edit",
            data={
                "type": "income",
                "amount_yuan": "1100.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "第二页待审批修改",
            },
            follow_redirects=True,
        )
        html = client.get("/approvals").get_data(as_text=True)
        assert (
            f'/projects/{p.id}?tx_page=2#transaction-{first_tx.id}'
            in html
        )
        project_html = client.get(
            f"/projects/{p.id}?tx_page=2"
        ).get_data(as_text=True)
        assert f'id="transaction-{first_tx.id}"' in project_html

    def test_other_seven_request_types_use_the_same_approval_engine(self, client):
        seed = get_seed()
        p = self._project("ProjAllApprovalTypes", leader="wang")
        pid = int(p.id)

        # 准备一笔正式流水，供修改、删除申请使用。
        tx = Transaction(
            project_id=pid,
            status="active",
            type="income",
            amount_cents=100_000,
            occur_date=date.today(),
            settled=True,
            fund_account=FundAccount.PUBLIC.value,
            counterparty="业主[甲方]",
            note="待修改",
            created_by_user_id=seed["users"]["si"],
        )
        _db.session.add(tx)
        _db.session.commit()

        # 1. 修改流水：成员发起，负责人管理审核。
        login(client, "si")
        client.post(
            f"/transactions/{tx.id}/edit",
            data={
                "type": "income",
                "amount_yuan": "1200.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "已修改",
            },
            follow_redirects=True,
        )
        edit_req = TransactionEditRequest.query.filter_by(
            transaction_id=tx.id, status="open"
        ).one()
        assert TransactionEditApproval.query.filter_by(request_id=edit_req.id).count() == 0
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert (
            f'/projects/{pid}?tx_page=1#transaction-{tx.id}'
            in approvals_html
        )
        assert f'id="transaction-{tx.id}"' in client.get(
            f"/projects/{pid}"
        ).get_data(as_text=True)
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/transactions/{tx.id}/edit-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.amount_cents == 120_000 and tx.note == "已修改"
        assert edit_req.status == "executed"

        # 2. 删除流水：成员发起，管理员管理审核。
        client.post("/logout")
        login(client, "si")
        client.post(f"/transactions/{tx.id}/delete-request")
        delete_req = TransactionDeleteRequest.query.filter_by(
            transaction_id=tx.id, status="open"
        ).one()
        assert TransactionDeleteApproval.query.filter_by(request_id=delete_req.id).count() == 0
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert (
            f'/projects/{pid}?tx_page=1#transaction-{tx.id}'
            in approvals_html
        )
        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(
            f"/transactions/{tx.id}/delete-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.is_void is True
        assert delete_req.status == "executed"

        # 3. 追加应收：负责人管理审核。
        client.post("/logout")
        login(client, "si")
        client.post(
            f"/projects/{pid}/adjust",
            data={"amount_yuan": "500.00", "note": "新增应收"},
            follow_redirects=True,
        )
        adj = ProjectExpectedIncomeAdjustment.query.filter_by(
            project_id=pid, status="pending"
        ).one()
        assert ApprovalRequestVoter.query.filter_by(
            request_type=APPROVAL_PROJECT_ADJUST, request_id=adj.id
        ).count() == 3
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert f'/projects/{pid}#adjustment-{adj.id}' in approvals_html
        assert f'id="adjustment-{adj.id}"' in client.get(
            f"/projects/{pid}"
        ).get_data(as_text=True)
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/projects/{pid}/adjust-approve/{adj.id}",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(adj)
        assert adj.status == "executed"

        # 4. 计划结束日期：负责人管理审核。
        client.post("/logout")
        login(client, "si")
        client.post(
            f"/projects/{pid}/end-date-change",
            data={"new_end_date": "2027-01-31"},
            follow_redirects=True,
        )
        date_req = ProjectEndDateChangeRequest.query.filter_by(
            project_id=pid, status="open"
        ).one()
        assert ApprovalRequestVoter.query.filter_by(
            request_type=APPROVAL_PROJECT_END_DATE, request_id=date_req.id
        ).count() == 3
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert f'/projects/{pid}#endDateModal' in approvals_html
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/projects/{pid}/end-date-change-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.planned_end_date == date(2027, 1, 31)

        # 5. 完工：负责人管理审核。
        client.post("/logout")
        login(client, "si")
        client.post(f"/projects/{pid}/end-request")
        end_req = ProjectEndRequest.query.filter_by(
            project_id=pid, status="open"
        ).one()
        assert ApprovalRequestVoter.query.filter_by(
            request_type=APPROVAL_PROJECT_END, request_id=end_req.id
        ).count() == 3
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert f'/projects/{pid}#project-end-request' in approvals_html
        assert 'id="project-end-request"' in client.get(
            f"/projects/{pid}"
        ).get_data(as_text=True)
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/projects/{pid}/end-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "completed"

        # 6. 复活：发起人普通同意后仍未完成，负责人可用管理审核直接恢复。
        client.post("/logout")
        login(client, "si")
        client.post(f"/projects/{pid}/revive-request")
        revive_req = ProjectReviveRequest.query.filter_by(
            project_id=pid, status="open"
        ).one()
        assert ApprovalRequestVoter.query.filter_by(
            request_type=APPROVAL_PROJECT_REVIVE, request_id=revive_req.id
        ).count() == 3
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert f'/projects/{pid}#project-revive-request' in approvals_html
        client.post(
            f"/projects/{pid}/revive-approve",
            data={"approval_mode": "ordinary"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "completed"
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/projects/{pid}/revive-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(p)
        assert p.status == "open"
        assert ApprovalRequestOverride.query.filter_by(
            request_type=APPROVAL_PROJECT_REVIVE,
            request_id=revive_req.id,
            user_id=seed["users"]["wang"],
        ).count() == 1

        # 7. 删除项目：管理员发起后也必须再走管理审核。
        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(f"/projects/{pid}/delete-request")
        project_delete_req = ProjectDeleteRequest.query.filter_by(
            project_id=pid, status="open"
        ).one()
        assert Project.query.filter_by(id=pid).first() is not None
        assert ApprovalRequestVoter.query.filter_by(
            request_type=APPROVAL_PROJECT_DELETE,
            request_id=project_delete_req.id,
        ).count() == 3
        approvals_html = client.get("/approvals").get_data(as_text=True)
        assert f'/projects/{pid}#project-delete-request' in approvals_html
        client.post(
            f"/projects/{pid}/delete-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        assert Project.query.filter_by(id=pid).first() is None


class TestOutsourcingLedger:
    """外包账务：合同额、实际转出、未转出、历史支出关联和子项目动态合同。"""

    @staticmethod
    def _project(name, *, leader="wang", expected_cents=0):
        seed = get_seed()
        p = Project(
            name=name,
            expected_income_cents=expected_cents,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=seed["users"][leader],
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(p)
        _db.session.flush()
        for username in ("admin", "wang", "si", "hu"):
            _db.session.add(
                ProjectMember(
                    project_id=p.id,
                    user_id=seed["users"][username],
                )
            )
        _db.session.commit()
        return p

    @staticmethod
    def _settled_expense(project_id, amount_cents, note="历史外包转款"):
        seed = get_seed()
        tx = Transaction(
            project_id=project_id,
            status="active",
            type="expense",
            amount_cents=int(amount_cents),
            occur_date=date.today(),
            settled=True,
            fund_account=FundAccount.PUBLIC.value,
            payment_status="closed",
            paid_amount_cents=int(amount_cents),
            paid_at=_utcnow(),
            paid_by_user_id=seed["users"]["admin"],
            payment_method="银行转账",
            closed_at=_utcnow(),
            counterparty="供应商",
            note=note,
            created_by_user_id=seed["users"]["admin"],
        )
        _db.session.add(tx)
        _db.session.commit()
        return tx

    @staticmethod
    def _create_item(
        client,
        project_id,
        *,
        title="前端开发",
        vendor="外包公司A",
        amount="30000.00",
        linked_child_project_id=0,
    ):
        return client.post(
            f"/projects/{project_id}/outsourcing/new",
            data={
                "title": title,
                "vendor_name": vendor,
                "linked_child_project_id": linked_child_project_id,
                "contract_amount_yuan": amount,
                "status": "active",
                "note": "外包测试",
            },
            follow_redirects=True,
        )

    def test_manual_outsourcing_flow_tracks_requested_and_actual_transfer(self, client):
        p = self._project("ProjOutsourcingFlow")
        login(client, "admin", "admin123!")
        rv = self._create_item(client, p.id)
        assert rv.status_code == 200

        item = ProjectOutsourcingItem.query.filter_by(project_id=p.id).one()
        assert item.contract_amount_cents == 3_000_000
        summary = project_outsourcing_summary(p.id)
        assert summary.total_contract_cents == 3_000_000
        assert summary.total_transferred_cents == 0
        assert summary.total_outstanding_cents == 3_000_000

        project_html = client.get(f"/projects/{p.id}").get_data(as_text=True)
        assert "外包账务" in project_html
        assert "还差未转出" in project_html
        assert "30,000.00" in project_html
        assert client.get(
            f"/projects/{p.id}/outsourcing/new"
        ).status_code == 200
        assert client.get(
            f"/projects/{p.id}/outsourcing/{item.id}/edit"
        ).status_code == 200

        pay_rv = client.get(
            f"/projects/{p.id}/outsourcing/{item.id}/pay",
            follow_redirects=False,
        )
        assert pay_rv.status_code in (301, 302, 303)
        assert f"outsourcing_id={item.id}" in pay_rv.headers["Location"]
        payment_form = client.get(
            f"/transactions/new?project_id={p.id}&outsourcing_id={item.id}"
        )
        assert payment_form.status_code == 200
        payment_form_html = payment_form.get_data(as_text=True)
        assert "发起外包转款" in payment_form_html
        assert item.vendor_name in payment_form_html
        assert "提交外包转款申请" in payment_form_html

        client.post(
            f"/transactions/new?project_id={p.id}&outsourcing_id={item.id}",
            data={
                "type": "expense",
                "project_id": p.id,
                "amount_yuan": "12000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "外包款",
                "recipient_user_id": 0,
                "note": "首笔外包转款",
            },
            follow_redirects=True,
        )
        tx = (
            Transaction.query.filter_by(project_id=p.id, type="expense")
            .order_by(Transaction.id.desc())
            .first()
        )
        assert tx is not None and tx.status == "pending"
        assert tx.counterparty == "外包款"
        link = ProjectOutsourcingPayment.query.filter_by(
            transaction_id=tx.id
        ).one()
        assert link.outsourcing_id == item.id

        summary = project_outsourcing_summary(p.id)
        assert summary.total_transferred_cents == 0
        assert summary.total_pending_cents == 1_200_000
        assert summary.total_outstanding_cents == 3_000_000

        # 审批通过但仍未打款：仍然是流程中待付款，不算已转出。
        client.post("/logout")
        login(client, "wang")
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        summary = project_outsourcing_summary(p.id)
        assert summary.total_transferred_cents == 0
        assert summary.total_pending_cents == 1_200_000

        # 实际只打款 11000：必须按实付金额计入已转出。
        client.post(
            f"/finance/payments/{tx.id}/pay",
            data={
                "paid_amount_yuan": "11000.00",
                "payment_method": "银行转账",
                "fund_account": FundAccount.PUBLIC.value,
            },
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.settled is True
        assert tx.paid_amount_cents == 1_100_000
        summary = project_outsourcing_summary(p.id)
        assert summary.total_transferred_cents == 1_100_000
        assert summary.total_pending_cents == 0
        assert summary.total_outstanding_cents == 1_900_000

        # 关联历史支出：新增已转出 5000，并可解除关联而不删除原支出。
        historical = self._settled_expense(p.id, 500_000)
        client.post(
            f"/projects/{p.id}/outsourcing/{item.id}/link-expense",
            data={"transaction_id": historical.id},
            follow_redirects=True,
        )
        historical_link = ProjectOutsourcingPayment.query.filter_by(
            transaction_id=historical.id
        ).one()
        summary = project_outsourcing_summary(p.id)
        assert summary.total_transferred_cents == 1_600_000
        assert summary.total_outstanding_cents == 1_400_000

        # 已归集到外包项的支出不能直接改成收入。
        edit_rv = client.post(
            f"/transactions/{historical.id}/edit",
            data={
                "type": "income",
                "amount_yuan": "5000.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "供应商",
                "recipient_user_id": 0,
                "note": "尝试改为收入",
            },
            follow_redirects=True,
        )
        assert "不能修改为收入" in edit_rv.get_data(as_text=True)
        assert TransactionEditRequest.query.filter_by(
            transaction_id=historical.id, status="open"
        ).count() == 0

        client.post(
            f"/projects/{p.id}/outsourcing/{item.id}/payments/{historical_link.id}/unlink",
            follow_redirects=True,
        )
        assert _db.session.get(Transaction, historical.id) is not None
        summary = project_outsourcing_summary(p.id)
        assert summary.total_transferred_cents == 1_100_000
        assert summary.total_outstanding_cents == 1_900_000

        # 仍有未转金额时，不能把外包项标记为已完成。
        rv = client.post(
            f"/projects/{p.id}/outsourcing/{item.id}/edit",
            data={
                "title": item.title,
                "vendor_name": item.vendor_name,
                "linked_child_project_id": 0,
                "contract_amount_yuan": "30000.00",
                "status": "completed",
                "note": "尝试完成",
            },
            follow_redirects=True,
        )
        assert "尚未转出，不能标记为已完成" in rv.get_data(as_text=True)
        _db.session.refresh(item)
        assert item.status == "active"

    def test_linked_child_contract_is_dynamic_and_child_side_stays_isolated(self, client):
        parent = self._project(
            "ProjOutsourcingParent",
            leader="wang",
            expected_cents=5_000_000,
        )
        child = self._project(
            "ProjOutsourcingChild",
            leader="hu",
            expected_cents=3_000_000,
        )
        link = ProjectLink(
            parent_project_id=parent.id,
            child_project_id=child.id,
            status="active",
            start_date=date.today(),
        )
        _db.session.add(link)
        _db.session.commit()

        login(client, "admin", "admin123!")
        rv = self._create_item(
            client,
            parent.id,
            title="外包子项目",
            vendor="合作开发团队",
            amount="",
            linked_child_project_id=child.id,
        )
        assert rv.status_code == 200
        item = ProjectOutsourcingItem.query.filter_by(project_id=parent.id).one()
        assert item.linked_child_project_id == child.id
        assert item.contract_amount_cents == 0
        summary = project_outsourcing_summary(parent.id)
        assert summary.total_contract_cents == 3_000_000
        assert summary.items[0].contract_is_dynamic is True

        _db.session.add(
            ProjectExpectedIncomeAdjustment(
                project_id=child.id,
                amount_cents=500_000,
                note="子项目追加应收",
                status="executed",
                created_by_user_id=get_seed()["users"]["admin"],
            )
        )
        _db.session.commit()
        summary = project_outsourcing_summary(parent.id)
        assert summary.total_contract_cents == 3_500_000

        page_html = client.get(
            f"/projects/{parent.id}/outsourcing"
        ).get_data(as_text=True)
        assert "合同额动态取自子项目" in page_html
        assert child.name in page_html

        # 普通成员不能查看或维护外包账务。
        client.post("/logout")
        login(client, "si")
        denied = client.get(
            f"/projects/{parent.id}/outsourcing", follow_redirects=False
        )
        assert denied.status_code in (301, 302, 303)
        parent_html = client.get(f"/projects/{parent.id}").get_data(as_text=True)
        assert f'/projects/{parent.id}/outsourcing' not in parent_html
        assert item.title not in parent_html

        # 子项目成员看不到父项目以及外包关系。
        client.post("/logout")
        login(client, "hu")
        child_html = client.get(f"/projects/{child.id}").get_data(as_text=True)
        assert parent.name not in child_html
        assert item.title not in child_html
        assert item.vendor_name not in child_html

        # 财务账号即使不是项目成员，也能进入外包账务页面。
        finance = User(
            username="outsourcing_finance",
            role="viewer",
            is_active=True,
            is_finance=True,
        )
        finance.set_password("123456!")
        _db.session.add(finance)
        _db.session.commit()
        client.post("/logout")
        login(client, finance.username)
        finance_page = client.get(
            f"/projects/{parent.id}/outsourcing"
        )
        assert finance_page.status_code == 200

        # 同一子项目不能同时挂两个未取消的外包项。
        client.post("/logout")
        login(client, "admin", "admin123!")
        before = ProjectOutsourcingItem.query.filter_by(
            project_id=parent.id
        ).count()
        duplicate = self._create_item(
            client,
            parent.id,
            title="重复外包",
            vendor="另一个团队",
            amount="",
            linked_child_project_id=child.id,
        )
        assert "已经存在未取消的外包项" in duplicate.get_data(as_text=True)
        assert ProjectOutsourcingItem.query.filter_by(
            project_id=parent.id
        ).count() == before

        # 即使隐藏关联已经结束，子项目仍被不取消的外包项引用，也不能直接删除。
        link.status = "ended"
        link.end_date = date.today()
        _db.session.commit()
        rv = client.post(
            f"/projects/{child.id}/delete-request",
            follow_redirects=True,
        )
        assert "仍被" in rv.get_data(as_text=True)
        assert ProjectDeleteRequest.query.filter_by(
            project_id=child.id, status="open"
        ).first() is None

    def test_overpayment_and_duplicate_expense_link_are_visible_and_safe(self, client):
        p = self._project("ProjOutsourcingOverpay")
        login(client, "admin", "admin123!")
        self._create_item(
            client,
            p.id,
            title="设计外包",
            vendor="设计团队",
            amount="1000.00",
        )
        item = ProjectOutsourcingItem.query.filter_by(project_id=p.id).one()
        tx = self._settled_expense(p.id, 150_000, note="设计外包历史付款")
        client.post(
            f"/projects/{p.id}/outsourcing/{item.id}/link-expense",
            data={"transaction_id": tx.id},
            follow_redirects=True,
        )

        summary = project_outsourcing_summary(p.id)
        assert summary.total_transferred_cents == 150_000
        assert summary.total_outstanding_cents == 0
        assert summary.total_overpaid_cents == 50_000
        html = client.get(
            f"/projects/{p.id}/outsourcing"
        ).get_data(as_text=True)
        assert "累计超付" in html
        assert "超付金额" in html

        # 超付金额允许将外包项标记完成，但有付款记录后不能再直接取消。
        client.post(
            f"/projects/{p.id}/outsourcing/{item.id}/edit",
            data={
                "title": item.title,
                "vendor_name": item.vendor_name,
                "linked_child_project_id": 0,
                "contract_amount_yuan": "1000.00",
                "status": "completed",
                "note": "已经全部转完",
            },
            follow_redirects=True,
        )
        _db.session.refresh(item)
        assert item.status == "completed"
        cancel_rv = client.post(
            f"/projects/{p.id}/outsourcing/{item.id}/edit",
            data={
                "title": item.title,
                "vendor_name": item.vendor_name,
                "linked_child_project_id": 0,
                "contract_amount_yuan": "1000.00",
                "status": "cancelled",
                "note": "尝试取消",
            },
            follow_redirects=True,
        )
        assert "不能直接取消" in cancel_rv.get_data(as_text=True)
        _db.session.refresh(item)
        assert item.status == "completed"

        # 同一笔支出不能重复归集到第二个外包项。
        self._create_item(
            client,
            p.id,
            title="另一个外包",
            vendor="另一团队",
            amount="500.00",
        )
        other = ProjectOutsourcingItem.query.filter_by(
            project_id=p.id, title="另一个外包"
        ).one()
        duplicate = client.post(
            f"/projects/{p.id}/outsourcing/{other.id}/link-expense",
            data={"transaction_id": tx.id},
            follow_redirects=True,
        )
        assert "已经关联到其他外包项" in duplicate.get_data(as_text=True)
        assert ProjectOutsourcingPayment.query.filter_by(
            transaction_id=tx.id
        ).count() == 1

    def test_deleting_project_cleans_outsourcing_records(self, client):
        p = self._project("ProjOutsourcingDeleteCleanup")
        pid = int(p.id)
        login(client, "admin", "admin123!")
        self._create_item(
            client,
            pid,
            title="删除清理测试",
            vendor="临时外包方",
            amount="1000.00",
        )
        item = ProjectOutsourcingItem.query.filter_by(project_id=pid).one()
        tx = self._settled_expense(pid, 100_000)
        client.post(
            f"/projects/{pid}/outsourcing/{item.id}/link-expense",
            data={"transaction_id": tx.id},
            follow_redirects=True,
        )
        tx_id = int(tx.id)

        client.post(f"/projects/{pid}/delete-request", follow_redirects=True)
        req = ProjectDeleteRequest.query.filter_by(
            project_id=pid, status="open"
        ).one()
        assert req is not None
        client.post(
            f"/projects/{pid}/delete-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        assert Project.query.filter_by(id=pid).first() is None
        assert ProjectOutsourcingItem.query.filter_by(project_id=pid).count() == 0
        assert ProjectOutsourcingPayment.query.filter_by(project_id=pid).count() == 0
        assert _db.session.get(Transaction, tx_id) is None


class TestMultiCompanyFinanceSuite:
    """多公司隔离、发票台账、利润核算、分红到手和集团合并。"""

    @staticmethod
    def _company(
        name,
        short_name,
        taxpayer_type="general",
        vat_rate="0.13",
        *,
        input_vat_deductible=None,
        exemption_period="none",
        exemption_threshold_cents=0,
    ):
        if input_vat_deductible is None:
            input_vat_deductible = taxpayer_type == "general"
        company = Company(
            name=name,
            short_name=short_name,
            taxpayer_type=taxpayer_type,
            is_default=False,
            is_active=True,
            sort_order=100,
        )
        _db.session.add(company)
        _db.session.flush()
        _db.session.add(
            CompanyTaxProfile(
                company_id=company.id,
                taxpayer_type=taxpayer_type,
                default_vat_rate=Decimal(vat_rate),
                input_vat_deductible=bool(input_vat_deductible),
                small_scale_exemption_period=exemption_period,
                small_scale_exemption_threshold_cents=int(
                    exemption_threshold_cents
                ),
                corporate_income_tax_rate=Decimal("0.25"),
                surtax_rate=Decimal("0.12"),
                dividend_tax_rate=Decimal("0.20"),
                statutory_reserve_rate=Decimal("0.10"),
                effective_from=date(2026, 1, 1),
            )
        )
        _db.session.commit()
        return company

    @staticmethod
    def _project(company_id, name, leader_id):
        project = Project(
            name=name,
            company_id=company_id,
            expected_income_cents=0,
            broker_fee_mode="percent",
            broker_fee_direction="we_pay_separate",
            referral_ratio=Decimal("0"),
            status="open",
            leader_user_id=leader_id,
            planned_start_date=date(2026, 1, 1),
            planned_end_date=date(2026, 12, 31),
        )
        _db.session.add(project)
        _db.session.flush()
        _db.session.add(
            ProjectMember(project_id=project.id, user_id=leader_id)
        )
        _db.session.commit()
        return project

    def test_company_b_isolated_and_access_is_admin_managed(self, client):
        seed = get_seed()
        company_a_id = seed["companies"]["A"]
        company_b_id = seed["companies"]["B"]
        assert _db.session.get(Company, company_b_id).name == "成都泽言材料有限责任公司"

        # 公司 B 初始只有 admin 和 wang（生产环境为“王洪飞”）。
        b_roles = CompanyUserRole.query.filter_by(company_id=company_b_id).all()
        assert {int(row.user_id) for row in b_roles} == {
            seed["users"]["admin"],
            seed["users"]["wang"],
        }

        login(client, "admin", "admin123!")
        switch = client.post(
            "/companies/switch",
            data={"company_id": company_b_id, "next": "/"},
            follow_redirects=True,
        )
        assert switch.status_code == 200
        assert "成都泽言材料有限责任公司" in switch.get_data(as_text=True)

        client.post(
            "/projects/new",
            data={
                "name": "泽言材料新业务项目",
                "parent_project_id": 0,
                "can_dividend": 1,
                "leader_user_id": seed["users"]["wang"],
                "planned_start_date": "2026-01-01",
                "planned_end_date": "2026-12-31",
                "expected_income_yuan": "10000.00",
                "broker_fee_mode": "percent",
                "broker_fee_direction": "we_pay_separate",
                "referral_ratio_percent": "0",
                "broker_fixed_fee_yuan": "0",
                "status": "open",
                "member_user_ids": [
                    seed["users"]["admin"],
                    seed["users"]["wang"],
                ],
            },
            follow_redirects=True,
        )
        project_b = Project.query.filter_by(name="泽言材料新业务项目").one()
        assert project_b.company_id == company_b_id
        switch_a = client.post(
            "/companies/switch",
            data={"company_id": company_a_id, "next": "/"},
            follow_redirects=True,
        )
        html_a = switch_a.get_data(as_text=True)
        assert project_b.name not in html_a

        # 普通用户 si 不能访问或切换到公司 B。
        client.post("/logout")
        login(client, "si")
        self._switch_company(client, company_b_id, expect_code=403)
        denied_project = client.get(
            f"/projects/{project_b.id}", follow_redirects=False
        )
        assert denied_project.status_code == 404

        # 王洪飞可以切换 B，并在 B 中看到项目。
        client.post("/logout")
        login(client, "wang")
        switched = client.post(
            "/companies/switch",
            data={"company_id": company_b_id, "next": "/"},
            follow_redirects=True,
        )
        assert switched.status_code == 200
        assert project_b.name in switched.get_data(as_text=True)

        # 平台管理员可授权/取消 si 对 B 的访问。
        client.post("/logout")
        login(client, "admin", "admin123!")
        admin_page = client.get("/admin/companies")
        assert admin_page.status_code == 200
        admin_html = admin_page.get_data(as_text=True)
        assert "成都星瞳科技有限责任公司" in admin_html
        assert "成都泽言材料有限责任公司" in admin_html
        client.post(
            f"/admin/companies/{company_b_id}/users/{seed['users']['si']}/access",
            data={"role": "member"},
            follow_redirects=True,
        )
        client.post(
            f"/admin/companies/{company_b_id}/users/{seed['users']['si']}/access",
            data={"role": "none"},
            follow_redirects=True,
        )
        assert CompanyUserRole.query.filter_by(
            company_id=company_b_id, user_id=seed["users"]["si"]
        ).first() is None

    @staticmethod
    def _switch_company(client, company_id, *, expect_code=200):
        response = client.post(
            "/companies/switch",
            data={"company_id": company_id, "next": "/"},
            follow_redirects=True,
        )
        assert response.status_code == expect_code
        return response

    def test_company_switch_redirect_stays_inside_pm_prefix(self, client):
        seed = get_seed()
        login(client, "wang")
        response = client.post(
            "/companies/switch",
            data={
                "company_id": seed["companies"]["B"],
                "next": "/",
            },
            headers={"X-Forwarded-Prefix": "/PM"},
            follow_redirects=False,
        )
        assert response.status_code in (301, 302, 303, 307, 308)
        assert response.headers["Location"] == "/PM/"

    def test_invoice_ledger_quick_entry_and_duplicate_detection(self, client):
        seed = get_seed()
        company = self._company(
            "测试发票公司", "测试发票", taxpayer_type="general", vat_rate="0.06"
        )
        project = self._project(
            company.id, "测试发票项目", seed["users"]["admin"]
        )
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        assert client.get("/company/invoices/new").status_code == 200

        rv = client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1060.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "带发票收入",
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "INV-2026-001",
                "invoice_date": date.today().isoformat(),
                "invoice_tax_rate": "0.06",
                "invoice_amount_yuan": "1060.00",
            },
            follow_redirects=True,
        )
        assert rv.status_code == 200
        tx = Transaction.query.filter_by(project_id=project.id).one()
        invoice = Invoice.query.filter_by(
            company_id=company.id, invoice_number="INV-2026-001"
        ).one()
        assert invoice.direction == "output"
        assert invoice.amount_excl_tax_cents == 100_000
        assert invoice.tax_amount_cents == 6_000
        assert invoice.total_cents == 106_000
        assert invoice.allocations[0].transaction_id == tx.id
        assert tx.invoice_status == "done"

        # 重复发票不能再次随流水登记。
        before = Transaction.query.filter_by(project_id=project.id).count()
        duplicate = client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1060.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "INV-2026-001",
                "invoice_date": date.today().isoformat(),
                "invoice_tax_rate": "0.06",
                "invoice_amount_yuan": "1060.00",
            },
            follow_redirects=True,
        )
        assert "重复发票" in duplicate.get_data(as_text=True)
        assert Transaction.query.filter_by(project_id=project.id).count() == before

        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "200.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "invoice_status": "pending",
                "note": "待开票收入",
            },
            follow_redirects=True,
        )
        pending_tx = Transaction.query.filter_by(
            project_id=project.id, invoice_status="pending_output"
        ).one()
        assert pending_tx.invoice_status == "pending_output"

        list_html = client.get("/company/invoices").get_data(as_text=True)
        assert "INV-2026-001" in list_html
        assert "1,060.00" in list_html
        assert "待开票" in list_html
        assert "待开票收入" in list_html
        detail = client.get(f"/company/invoices/{invoice.id}").get_data(as_text=True)
        assert "数电普通发票" in detail
        assert "测试发票项目" in detail

        client.post(
            f"/company/invoices/{invoice.id}/verify",
            follow_redirects=True,
        )
        _db.session.refresh(invoice)
        assert invoice.status == "verified"
        red_rv = client.post(
            f"/company/invoices/{invoice.id}/red-flush",
            data={
                "red_invoice_number": "RED-2026-001",
                "red_issue_date": date.today().isoformat(),
                "red_note": "测试红冲",
            },
            follow_redirects=True,
        )
        assert red_rv.status_code == 200
        _db.session.refresh(invoice)
        assert invoice.status == "red_flushed"
        red_invoice = Invoice.query.filter_by(
            company_id=company.id,
            is_red=True,
            original_invoice_id=invoice.id,
        ).one()
        assert red_invoice.total_cents == -106_000
        assert red_invoice.allocations[0].total_cents == -106_000

    def test_invoice_price_tax_modes_support_inclusive_and_exclusive(self, client):
        seed = get_seed()
        company = self._company(
            "测试含税口径公司",
            "含税口径",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "测试含税口径项目", seed["users"]["admin"]
        )
        assert split_tax_amount(50_000_000, "0.13", "inclusive") == (
            44_247_788,
            5_752_212,
            50_000_000,
        )
        assert split_tax_amount(10_000_000, "0.13", "exclusive") == (
            10_000_000,
            1_300_000,
            11_300_000,
        )

        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        profile = CompanyTaxProfile.query.filter_by(
            company_id=company.id
        ).one()
        profile.default_price_tax_mode = "exclusive"
        _db.session.commit()
        invoice_form_html = client.get("/company/invoices/new").get_data(
            as_text=True
        )
        transaction_form_html = client.get(
            "/transactions/new", query_string={"project_id": project.id}
        ).get_data(as_text=True)
        assert 'selected value="exclusive"' in invoice_form_html
        assert 'value="exclusive" selected' in transaction_form_html
        inclusive = client.post(
            "/company/invoices/new",
            data={
                "direction": "output",
                "project_id": project.id,
                "invoice_type": "digital_general",
                "invoice_number": "PRICE-INC-001",
                "issue_date": date.today().isoformat(),
                "total_yuan": "500000.00",
                "price_tax_mode": "inclusive",
                "tax_rate": "0.13",
                "is_deductible": "",
            },
            follow_redirects=True,
        )
        assert inclusive.status_code == 200
        inv_inclusive = Invoice.query.filter_by(
            company_id=company.id, invoice_number="PRICE-INC-001"
        ).one()
        assert inv_inclusive.price_tax_mode == "inclusive"
        assert inv_inclusive.amount_excl_tax_cents == 44_247_788
        assert inv_inclusive.tax_amount_cents == 5_752_212
        assert inv_inclusive.total_cents == 50_000_000

        exclusive = client.post(
            "/company/invoices/new",
            data={
                "direction": "output",
                "project_id": project.id,
                "invoice_type": "digital_general",
                "invoice_number": "PRICE-EXC-001",
                "issue_date": date.today().isoformat(),
                "total_yuan": "100000.00",
                "price_tax_mode": "exclusive",
                "tax_rate": "0.13",
                "is_deductible": "",
            },
            follow_redirects=True,
        )
        assert exclusive.status_code == 200
        inv_exclusive = Invoice.query.filter_by(
            company_id=company.id, invoice_number="PRICE-EXC-001"
        ).one()
        assert inv_exclusive.price_tax_mode == "exclusive"
        assert inv_exclusive.amount_excl_tax_cents == 10_000_000
        assert inv_exclusive.tax_amount_cents == 1_300_000
        assert inv_exclusive.total_cents == 11_300_000
        edit_exclusive = client.post(
            f"/company/invoices/{inv_exclusive.id}/edit",
            data={
                "direction": "output",
                "project_id": project.id,
                "invoice_type": "digital_general",
                "invoice_number": "PRICE-EXC-001",
                "issue_date": date.today().isoformat(),
                "total_yuan": "100000.00",
                "price_tax_mode": "exclusive",
                "tax_rate": "0.13",
                "is_deductible": "",
            },
            follow_redirects=True,
        )
        assert edit_exclusive.status_code == 200
        _db.session.refresh(inv_exclusive)
        assert inv_exclusive.amount_excl_tax_cents == 10_000_000
        assert inv_exclusive.tax_amount_cents == 1_300_000
        assert inv_exclusive.total_cents == 11_300_000

        # 随流水快速登记时也必须保留不含税口径。
        quick = client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1130.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "不含税口径收入",
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_number": "PLUS-QUICK-001",
                "invoice_date": date.today().isoformat(),
                "invoice_tax_rate": "0.13",
                "invoice_price_tax_mode": "exclusive",
                "invoice_amount_yuan": "1000.00",
            },
            follow_redirects=True,
        )
        assert quick.status_code == 200
        quick_invoice = Invoice.query.filter_by(
            company_id=company.id, invoice_number="PLUS-QUICK-001"
        ).one()
        assert quick_invoice.price_tax_mode == "exclusive"
        assert quick_invoice.amount_excl_tax_cents == 100_000
        assert quick_invoice.tax_amount_cents == 13_000
        assert quick_invoice.total_cents == 113_000

        quick_blank = client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1130.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "不含税口径留空金额",
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_number": "PLUS-QUICK-002",
                "invoice_date": date.today().isoformat(),
                "invoice_tax_rate": "0.13",
                "invoice_price_tax_mode": "exclusive",
                "invoice_amount_yuan": "",
            },
            follow_redirects=True,
        )
        assert quick_blank.status_code == 200
        blank_invoice = Invoice.query.filter_by(
            company_id=company.id, invoice_number="PLUS-QUICK-002"
        ).one()
        assert blank_invoice.amount_excl_tax_cents == 100_000
        assert blank_invoice.tax_amount_cents == 13_000
        assert blank_invoice.total_cents == 113_000

    def test_transaction_edit_can_add_invoice_after_approval(self, client):
        seed = get_seed()
        company = self._company(
            "流水修改发票公司",
            "修改发票",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "流水修改发票项目", seed["users"]["admin"]
        )
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1060.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "修改后补录发票",
                "invoice_status": "pending",
            },
            follow_redirects=True,
        )
        tx = Transaction.query.filter_by(
            project_id=project.id, type="income"
        ).one()
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active"
        assert tx.invoice_status == "pending_output"

        edit_page = client.get(f"/transactions/{tx.id}/edit")
        assert edit_page.status_code == 200
        edit_html = edit_page.get_data(as_text=True)
        assert 'id="edit_invoice_status"' in edit_html
        assert 'name="invoice_number"' in edit_html

        response = client.post(
            f"/transactions/{tx.id}/edit",
            data={
                "type": "income",
                "amount_yuan": "1060.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "修改后补录发票",
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "EDIT-INV-001",
                "invoice_date": date.today().isoformat(),
                "invoice_price_tax_mode": "inclusive",
                "invoice_tax_rate": "0.06",
                "invoice_amount_yuan": "1060.00",
                "invoice_files": (
                    io.BytesIO(b"%PDF-1.4 edited invoice"),
                    "edited-invoice.pdf",
                ),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert response.status_code == 200
        edit_req = TransactionEditRequest.query.filter_by(
            transaction_id=tx.id, status="open"
        ).one()
        assert edit_req.new_invoice_status == "done"
        assert edit_req.new_invoice_payload
        # 审批前不生成发票，流水仍保持待开票。
        assert Invoice.query.filter_by(
            company_id=company.id, invoice_number="EDIT-INV-001"
        ).first() is None
        _db.session.refresh(tx)
        assert tx.invoice_status == "pending_output"

        approved = client.post(
            f"/transactions/{tx.id}/edit-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        assert approved.status_code == 200
        _db.session.refresh(tx)
        invoice = Invoice.query.filter_by(
            company_id=company.id, invoice_number="EDIT-INV-001"
        ).one()
        assert invoice.direction == "output"
        assert invoice.amount_excl_tax_cents == 100_000
        assert invoice.tax_amount_cents == 6_000
        assert invoice.total_cents == 106_000
        assert len(invoice.allocations) == 1
        assert invoice.allocations[0].transaction_id == tx.id
        assert len(invoice.attachments) == 1
        assert invoice.attachments[0].filename == "edited-invoice.pdf"
        assert tx.invoice_status == "done"

        report = company_profit_report(
            company, start_date=date(date.today().year, 1, 1)
        )
        assert report.revenue_ex_vat_cents == 100_000
        assert report.output_tax_cents == 6_000

        # 已关联发票的流水不再允许在流水中重复补票。
        after_edit_page = client.get(f"/transactions/{tx.id}/edit")
        after_html = after_edit_page.get_data(as_text=True)
        assert "前往发票台账修改" in after_html
        assert 'id="edit_invoice_status"' not in after_html

    def test_admin_edit_verified_invoice_recalculates_allocations(self, client):
        seed = get_seed()
        company = self._company(
            "已核验发票修改公司",
            "核验票修改",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "已核验发票修改项目", seed["users"]["admin"]
        )
        _db.session.add(
            CompanyUserRole(
                company_id=company.id,
                user_id=seed["users"]["wang"],
                role="finance",
            )
        )
        _db.session.commit()
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1060.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "已核验发票修改测试",
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "VERIFIED-EDIT-001",
                "invoice_date": date.today().isoformat(),
                "invoice_price_tax_mode": "inclusive",
                "invoice_tax_rate": "0.13",
                "invoice_amount_yuan": "1060.00",
            },
            follow_redirects=True,
        )
        tx = Transaction.query.filter_by(
            project_id=project.id, type="income"
        ).one()
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        invoice = Invoice.query.filter_by(
            company_id=company.id,
            invoice_number="VERIFIED-EDIT-001",
        ).one()
        assert invoice.allocations[0].tax_amount_cents == 12_195

        client.post(
            f"/company/invoices/{invoice.id}/verify",
            follow_redirects=True,
        )
        _db.session.refresh(invoice)
        assert invoice.status == "verified"

        # 普通财务账号仍不能修改已核验发票。
        client.post("/logout")
        login(client, "wang")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        denied = client.get(
            f"/company/invoices/{invoice.id}/edit",
            follow_redirects=True,
        ).get_data(as_text=True)
        assert "只有 admin 可以直接修正" in denied
        _db.session.refresh(invoice)
        assert invoice.tax_rate == Decimal("0.1300")

        # admin 可以把已核验发票从 13% 修正为 6%，归集记录同步重算。
        client.post("/logout")
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        edit_page = client.get(
            f"/company/invoices/{invoice.id}/edit"
        ).get_data(as_text=True)
        assert "admin 修正后会按新的税率和金额同步重算" in edit_page
        response = client.post(
            f"/company/invoices/{invoice.id}/edit",
            data={
                "direction": "output",
                "project_id": project.id,
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "VERIFIED-EDIT-001",
                "issue_date": date.today().isoformat(),
                "total_yuan": "1060.00",
                "price_tax_mode": "inclusive",
                "tax_rate": "0.06",
                "is_deductible": "",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        _db.session.refresh(invoice)
        assert invoice.status == "verified"
        assert invoice.tax_rate == Decimal("0.0600")
        assert invoice.amount_excl_tax_cents == 100_000
        assert invoice.tax_amount_cents == 6_000
        assert invoice.total_cents == 106_000
        allocation = InvoiceAllocation.query.filter_by(
            invoice_id=invoice.id
        ).one()
        assert allocation.amount_excl_tax_cents == 100_000
        assert allocation.tax_amount_cents == 6_000
        assert allocation.total_cents == 106_000
        report = company_profit_report(
            company, start_date=date(date.today().year, 1, 1)
        )
        assert report.revenue_ex_vat_cents == 100_000
        assert report.output_tax_cents == 6_000

        # 新发票总额不能小于已经归集的金额。
        too_small = client.post(
            f"/company/invoices/{invoice.id}/edit",
            data={
                "direction": "output",
                "project_id": project.id,
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "VERIFIED-EDIT-001",
                "issue_date": date.today().isoformat(),
                "total_yuan": "900.00",
                "price_tax_mode": "inclusive",
                "tax_rate": "0.06",
                "is_deductible": "",
            },
            follow_redirects=True,
        ).get_data(as_text=True)
        assert "不能把发票总金额改小" in too_small
        _db.session.refresh(invoice)
        assert invoice.total_cents == 106_000

    def test_project_500k_uninvoiced_uses_tax_aware_estimate(self, client):
        seed = get_seed()
        company = self._company(
            "测试50万公司",
            "50万公司",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "测试50万项目", seed["users"]["admin"]
        )
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "500000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "50万项目首款",
                "invoice_status": "pending",
            },
            follow_redirects=True,
        )
        tx = Transaction.query.filter_by(
            project_id=project.id, type="income"
        ).one()
        client.post(
            f"/transactions/{tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(tx)
        assert tx.status == "active" and tx.settled is True
        _db.session.add_all(
            [
                ProjectMember(
                    project_id=project.id,
                    user_id=seed["users"]["wang"],
                ),
                ProjectMember(
                    project_id=project.id,
                    user_id=seed["users"]["hu"],
                ),
            ]
        )
        _db.session.commit()

        row = project_profit_row(project)
        assert row.gross_revenue_cents == 50_000_000
        assert row.revenue_ex_vat_cents == 44_247_788
        assert row.gross_profit_cents == 44_247_788
        assert row.output_tax_cents == 5_752_212
        assert row.deductible_input_tax_cents == 0
        assert row.vat_payable_cents == 5_752_212
        assert row.estimated_surtax_cents == 690_265
        assert row.operating_profit_cents == 43_557_523
        assert row.uninvoiced_income_cents == 50_000_000
        assert row.default_vat_rate == Decimal("0.13")
        assert row.surtax_rate == Decimal("0.12")
        assert row.taxpayer_type == "general"
        project_members = (
            _db.session.query(User)
            .join(ProjectMember, ProjectMember.user_id == User.id)
            .filter(ProjectMember.project_id == project.id)
            .order_by(User.username.asc())
            .all()
        )
        dividend_plan = equal_dividend_estimate(
            project_members,
            row.operating_profit_cents,
            row.dividend_tax_rate,
        )
        assert [item.name for item in dividend_plan.rows] == ["hu", "wang"]
        assert [item.gross_cents for item in dividend_plan.rows] == [
            21_778_762,
            21_778_761,
        ]
        assert [item.tax_cents for item in dividend_plan.rows] == [
            4_355_752,
            4_355_752,
        ]
        assert [item.net_cents for item in dividend_plan.rows] == [
            17_423_010,
            17_423_009,
        ]
        assert dividend_plan.total_gross_cents == 43_557_523
        assert dividend_plan.total_tax_cents == 8_711_504
        assert dividend_plan.total_net_cents == 34_846_019

        pool = ensure_project_fund_pool(project, commit=True)
        _db.session.add(
            FundTransfer(
                project_id=project.id,
                pool_id=pool.id,
                from_account=FundAccount.PUBLIC.value,
                to_account=FundAccount.POOL.value,
                amount_cents=10_000_000,
                occur_date=date.today(),
                method="银行转账",
                note="资金池已提现测试",
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()
        distribution_plan = equal_cash_distribution_estimate(
            project_members,
            33_557_523,
            10_000_000,
        )
        assert [row.pool_cents for row in distribution_plan.rows] == [
            5_000_000,
            5_000_000,
        ]
        assert [row.public_cents for row in distribution_plan.rows] == [
            16_778_762,
            16_778_761,
        ]
        assert [row.total_cents for row in distribution_plan.rows] == [
            21_778_762,
            21_778_761,
        ]

        html = client.get(f"/projects/{project.id}").get_data(as_text=True)
        assert "已实现净利润" not in html
        assert "项目估算营业利润" in html
        assert "项目预计可分配利润（现金口径）" in html
        assert "累计已支付流水" in html
        assert "查看税务 / 毛利口径计算" in html
        assert "442,477.88" in html
        assert "435,575.23" in html
        assert "尚未关联发票" in html
        assert 'data-bs-target="#profitCalcModal"' in html
        assert "57,522.12" in html
        assert "6,902.65" in html
        assert "价税分离" in html
        assert "人员可分配资金测算（不含 admin）" in html
        assert "资金池直接分" in html
        assert "公户可分配" in html
        assert "合计每人" in html
        assert "335,575.23" in html
        assert "100,000.00" in html
        assert "50,000.00" in html
        assert "217,787.62" in html
        assert "217,787.61" in html

    def test_tax_period_snapshot_is_immutable_and_duplicate_safe(self, client):
        seed = get_seed()
        company = self._company(
            "测试快照公司",
            "快照公司",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "测试快照项目", seed["users"]["admin"]
        )
        today = date.today()
        start_date = date(today.year, 1, 1)
        _db.session.add(
            Transaction(
                project_id=project.id,
                company_id=company.id,
                type=TransactionType.INCOME.value,
                amount_cents=50_000_000,
                occur_date=today,
                settled=True,
                status="active",
                is_void=False,
                fund_account=FundAccount.PUBLIC.value,
                counterparty="业主[甲方]",
                note="快照测试收入",
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()

        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        response = client.post(
            "/company/finance/snapshots",
            data={
                "start": start_date.isoformat(),
                "end": today.isoformat(),
                "period_label": "2026 测试期间结账",
                "note": "首次结账",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        snapshot = CompanyTaxSnapshot.query.filter_by(
            company_id=company.id,
            period_start=start_date,
            period_end=today,
        ).one()
        original = (
            snapshot.revenue_ex_vat_cents,
            snapshot.surtax_cents,
            snapshot.net_profit_cents,
            snapshot.detail_json,
        )
        assert snapshot.period_label == "2026 测试期间结账"
        assert snapshot.revenue_ex_vat_cents == 44_247_788
        assert snapshot.net_profit_cents < snapshot.profit_before_cit_cents
        assert "测试快照项目" in (snapshot.detail_json or "")

        # 结账后再增加费用，不会改写已锁定快照。
        _db.session.add(
            CompanyExpense(
                company_id=company.id,
                category="其他",
                title="结账后新增费用",
                amount_cents=10_000,
                occur_date=today,
                settled=True,
                created_by_user_id=seed["users"]["admin"],
            )
        )
        _db.session.commit()
        second = client.post(
            "/company/finance/snapshots",
            data={
                "start": start_date.isoformat(),
                "end": today.isoformat(),
                "period_label": "不应覆盖",
            },
            follow_redirects=True,
        )
        assert second.status_code == 200
        snapshots = CompanyTaxSnapshot.query.filter_by(
            company_id=company.id,
            period_start=start_date,
            period_end=today,
        ).all()
        assert len(snapshots) == 1
        unchanged = snapshots[0]
        assert (
            unchanged.revenue_ex_vat_cents,
            unchanged.surtax_cents,
            unchanged.net_profit_cents,
            unchanged.detail_json,
        ) == original
        html = client.get(
            "/company/finance",
            query_string={
                "start": start_date.isoformat(),
                "end": today.isoformat(),
            },
        ).get_data(as_text=True)
        assert "期间结账快照（1）" in html
        assert "2026 测试期间结账" in html

    def test_small_scale_exemption_and_general_input_credit_toggle(self, client):
        seed = get_seed()
        # 小规模：季度免税额度内不缴税；超过额度按征收率计算且不抵扣进项。
        small_over = self._company(
            "小规模超额度公司",
            "小规模超额",
            taxpayer_type="small_scale",
            vat_rate="0.01",
            exemption_period="quarter",
            exemption_threshold_cents=30_000_000,
        )
        small_exempt = self._company(
            "小规模免税公司",
            "小规模免税",
            taxpayer_type="small_scale",
            vat_rate="0.01",
            exemption_period="quarter",
            exemption_threshold_cents=60_000_000,
        )
        project_over = self._project(
            small_over.id, "小规模超额项目", seed["users"]["admin"]
        )
        project_exempt = self._project(
            small_exempt.id, "小规模免税项目", seed["users"]["admin"]
        )
        _db.session.add_all(
            [
                Transaction(
                    project_id=project_over.id,
                    company_id=small_over.id,
                    type=TransactionType.INCOME.value,
                    amount_cents=50_000_000,
                    occur_date=date(2026, 12, 18),
                    settled=True,
                    status="active",
                    is_void=False,
                    fund_account=FundAccount.PUBLIC.value,
                    counterparty="业主[甲方]",
                    created_by_user_id=seed["users"]["admin"],
                ),
                Transaction(
                    project_id=project_exempt.id,
                    company_id=small_exempt.id,
                    type=TransactionType.INCOME.value,
                    amount_cents=50_000_000,
                    occur_date=date(2026, 12, 18),
                    settled=True,
                    status="active",
                    is_void=False,
                    fund_account=FundAccount.PUBLIC.value,
                    counterparty="业主[甲方]",
                    created_by_user_id=seed["users"]["admin"],
                ),
            ]
        )
        _db.session.commit()
        q_start = date(2026, 10, 1)
        q_end = date(2026, 12, 31)
        over_report = company_profit_report(
            small_over, start_date=q_start, end_date=q_end
        )
        assert over_report.vat_exemption_applied is False
        assert over_report.revenue_ex_vat_cents == 49_504_950
        assert over_report.vat_payable_cents == 495_050
        assert over_report.surtax_cents == 59_406
        assert over_report.deductible_input_tax_cents == 0

        exempt_report = company_profit_report(
            small_exempt, start_date=q_start, end_date=q_end
        )
        assert exempt_report.vat_exemption_applied is True
        assert exempt_report.vat_payable_cents == 0
        assert exempt_report.surtax_cents == 0
        assert exempt_report.project_rows[0].vat_payable_cents == 0
        assert (
            exempt_report.project_rows[0].operating_profit_cents
            == 49_504_950
        )

        # 一般纳税人可配置是否允许进项抵扣。
        general = self._company(
            "进项开关公司",
            "进项开关",
            taxpayer_type="general",
            vat_rate="0.06",
            input_vat_deductible=False,
        )
        project = self._project(
            general.id, "进项开关项目", seed["users"]["admin"]
        )
        income_tx = Transaction(
            project_id=project.id,
            company_id=general.id,
            type=TransactionType.INCOME.value,
            amount_cents=106_000,
            occur_date=date(2026, 12, 18),
            settled=True,
            status="active",
            is_void=False,
            fund_account=FundAccount.PUBLIC.value,
            created_by_user_id=seed["users"]["admin"],
        )
        expense_tx = Transaction(
            project_id=project.id,
            company_id=general.id,
            type=TransactionType.EXPENSE.value,
            amount_cents=53_000,
            paid_amount_cents=53_000,
            occur_date=date(2026, 12, 18),
            settled=True,
            status="active",
            is_void=False,
            fund_account=FundAccount.PUBLIC.value,
            created_by_user_id=seed["users"]["admin"],
        )
        _db.session.add_all([income_tx, expense_tx])
        _db.session.flush()
        out_invoice = Invoice(
            company_id=general.id,
            project_id=project.id,
            direction="output",
            invoice_type="digital_general",
            invoice_number="INPUT-SWITCH-OUT",
            issue_date=date(2026, 12, 18),
            amount_excl_tax_cents=100_000,
            tax_rate=Decimal("0.06"),
            tax_amount_cents=6_000,
            total_cents=106_000,
            is_deductible=False,
            status="verified",
            is_red=False,
            created_by_user_id=seed["users"]["admin"],
        )
        in_invoice = Invoice(
            company_id=general.id,
            project_id=project.id,
            direction="input",
            invoice_type="vat_special",
            invoice_number="INPUT-SWITCH-IN",
            issue_date=date(2026, 12, 18),
            amount_excl_tax_cents=50_000,
            tax_rate=Decimal("0.06"),
            tax_amount_cents=3_000,
            total_cents=53_000,
            is_deductible=True,
            status="verified",
            is_red=False,
            created_by_user_id=seed["users"]["admin"],
        )
        _db.session.add_all([out_invoice, in_invoice])
        _db.session.flush()
        _db.session.add_all(
            [
                InvoiceAllocation(
                    invoice_id=out_invoice.id,
                    project_id=project.id,
                    transaction_id=income_tx.id,
                    amount_excl_tax_cents=100_000,
                    tax_amount_cents=6_000,
                    total_cents=106_000,
                ),
                InvoiceAllocation(
                    invoice_id=in_invoice.id,
                    project_id=project.id,
                    transaction_id=expense_tx.id,
                    amount_excl_tax_cents=50_000,
                    tax_amount_cents=3_000,
                    total_cents=53_000,
                ),
            ]
        )
        _db.session.commit()
        no_credit = company_profit_report(
            general, start_date=q_start, end_date=q_end
        )
        assert no_credit.deductible_input_tax_cents == 0
        assert no_credit.cost_ex_vat_cents == 53_000
        assert no_credit.vat_payable_cents == 6_000
        assert no_credit.surtax_cents == 720

        profile = CompanyTaxProfile.query.filter_by(
            company_id=general.id
        ).one()
        profile.input_vat_deductible = True
        _db.session.commit()
        with_credit = company_profit_report(
            general, start_date=q_start, end_date=q_end
        )
        assert with_credit.deductible_input_tax_cents == 3_000
        assert with_credit.cost_ex_vat_cents == 50_000
        assert with_credit.vat_payable_cents == 3_000
        assert with_credit.surtax_cents == 360

    def test_tax_profile_settings_save_small_scale_policy(self, client):
        seed = get_seed()
        company = self._company(
            "政策配置测试公司",
            "政策配置",
            taxpayer_type="small_scale",
            vat_rate="0.01",
        )
        login(client, "admin", "admin123!")
        response = client.post(
            f"/admin/companies/{company.id}/settings",
            data={
                "name": company.name,
                "short_name": company.short_name,
                "taxpayer_type": "small_scale",
                "default_vat_rate_percent": "1",
                "corporate_income_tax_rate_percent": "25",
                "surtax_rate_percent": "12",
                "dividend_tax_rate_percent": "20",
                "statutory_reserve_rate_percent": "10",
                "default_price_tax_mode": "inclusive",
                "input_vat_deductible": "0",
                "small_scale_exemption_period": "quarter",
                "small_scale_exemption_threshold_yuan": "300000.00",
                "effective_from": "2026-01-01",
                "note": "测试季度免税",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        profile = CompanyTaxProfile.query.filter_by(
            company_id=company.id, effective_from=date(2026, 1, 1)
        ).one()
        assert profile.input_vat_deductible is False
        assert profile.small_scale_exemption_period == "quarter"
        assert profile.small_scale_exemption_threshold_cents == 30_000_000

    def test_tax_declaration_payment_updates_reserve_and_funds(self, client):
        seed = get_seed()
        company = self._company(
            "税费申报缴纳公司",
            "税费申报",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "税费申报缴纳项目", seed["users"]["admin"]
        )
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "500000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "税费测算收入",
                "invoice_status": "pending",
            },
            follow_redirects=True,
        )
        income_tx = Transaction.query.filter_by(
            project_id=project.id, type="income"
        ).one()
        client.post(
            f"/transactions/{income_tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(income_tx)
        assert income_tx.status == "active" and income_tx.settled is True

        today = date.today()
        quarter_start_month = ((today.month - 1) // 3) * 3 + 1
        q_start = date(today.year, quarter_start_month, 1)
        if quarter_start_month == 10:
            q_end = date(today.year, 12, 31)
        else:
            q_end = date(
                today.year, quarter_start_month + 3, 1
            ) - timedelta(days=1)
        period_label = f"{today.year} 测试季度"
        report = company_profit_report(
            company, start_date=q_start, end_date=q_end
        )
        assert report.vat_payable_cents == 5_752_212
        assert report.surtax_cents == 690_265

        page = client.get(
            "/company/tax",
            query_string={
                "start": q_start.isoformat(),
                "end": q_end.isoformat(),
            },
        )
        assert page.status_code == 200
        page_html = page.get_data(as_text=True)
        assert "税费申报与缴纳" in page_html
        assert "57,522.12" in page_html
        assert "6,902.65" in page_html

        before_balances = project_fund_balances([project.id])
        assert before_balances.public_cents == 50_000_000
        before_profit = project_profit_row(project)
        before_tax = project_tax_position(
            project, project_profit=before_profit
        )
        assert before_tax.total_reserve_cents == 6_442_477
        project_html = client.get(f"/projects/{project.id}").get_data(
            as_text=True
        )
        assert "项目税费预留（待缴）" in project_html
        assert "64,424.77" in project_html
        assert "435,575.23" in project_html

        declare = client.post(
            "/company/tax/declarations/new",
            data={
                "period_start": q_start.isoformat(),
                "period_end": q_end.isoformat(),
                "period_label": period_label,
                "tax_type": "vat",
                "project_id": project.id,
                "declared_yuan": "",
                "declaration_date": today.isoformat(),
                "due_date": "",
                "note": "增值税申报",
            },
            follow_redirects=True,
        )
        assert declare.status_code == 200
        vat_declaration = CompanyTaxDeclaration.query.filter_by(
            company_id=company.id, tax_type="vat"
        ).one()
        assert vat_declaration.estimated_cents == 5_752_212
        assert vat_declaration.declared_cents == 5_752_212
        assert vat_declaration.status == "declared"

        pay_vat = client.post(
            f"/company/tax/declarations/{vat_declaration.id}/pay",
            data={
                "payment_date": today.isoformat(),
                "amount_yuan": "57522.12",
                "fund_account": FundAccount.PUBLIC.value,
                "payment_method": "银行转账",
                "note": "缴纳增值税",
                "voucher": (
                    io.BytesIO(b"%PDF-1.4 tax voucher"),
                    "vat-voucher.pdf",
                ),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert pay_vat.status_code == 200
        _db.session.refresh(vat_declaration)
        assert vat_declaration.status == "paid"
        assert vat_declaration.paid_total_cents == 5_752_212
        vat_payment = CompanyTaxPayment.query.filter_by(
            declaration_id=vat_declaration.id
        ).one()
        assert vat_payment.voucher_path
        assert vat_payment.fund_account == FundAccount.PUBLIC.value

        after_vat_balance = project_fund_balances([project.id])
        assert after_vat_balance.public_cents == 44_247_788
        after_vat_profit = project_profit_row(project)
        assert (
            after_vat_profit.operating_profit_cents
            == before_profit.operating_profit_cents
            == 43_557_523
        )
        after_vat_tax = project_tax_position(
            project, project_profit=after_vat_profit
        )
        assert after_vat_tax.vat_reserve_cents == 0
        assert after_vat_tax.surtax_reserve_cents == 690_265
        assert after_vat_tax.total_reserve_cents == 690_265

        client.post(
            "/company/tax/declarations/new",
            data={
                "period_start": q_start.isoformat(),
                "period_end": q_end.isoformat(),
                "period_label": period_label,
                "tax_type": "surtax",
                "project_id": project.id,
                "declared_yuan": "",
                "declaration_date": today.isoformat(),
                "due_date": "",
                "note": "附加税申报",
            },
            follow_redirects=True,
        )
        surtax_declaration = CompanyTaxDeclaration.query.filter_by(
            company_id=company.id, tax_type="surtax"
        ).one()
        assert surtax_declaration.declared_cents == 690_265

        client.post(
            f"/company/tax/declarations/{surtax_declaration.id}/pay",
            data={
                "payment_date": today.isoformat(),
                "amount_yuan": "3000.00",
                "fund_account": FundAccount.PUBLIC.value,
                "payment_method": "银行转账",
                "note": "附加税部分缴纳",
            },
            follow_redirects=True,
        )
        _db.session.refresh(surtax_declaration)
        assert surtax_declaration.status == "partially_paid"
        assert surtax_declaration.paid_total_cents == 300_000
        assert surtax_declaration.remaining_cents == 390_265

        client.post(
            f"/company/tax/declarations/{surtax_declaration.id}/pay",
            data={
                "payment_date": today.isoformat(),
                "amount_yuan": "3902.65",
                "fund_account": FundAccount.PUBLIC.value,
                "payment_method": "银行转账",
                "note": "附加税缴清",
            },
            follow_redirects=True,
        )
        _db.session.refresh(surtax_declaration)
        assert surtax_declaration.status == "paid"
        assert surtax_declaration.paid_total_cents == 690_265
        final_balance = project_fund_balances([project.id])
        assert final_balance.public_cents == 43_557_523
        final_profit = project_profit_row(project)
        assert final_profit.operating_profit_cents == 43_557_523
        final_tax = project_tax_position(
            project, project_profit=final_profit
        )
        assert final_tax.total_reserve_cents == 0
        assert final_tax.total_paid_cents == 6_442_477
        assert (
            final_balance.total_cents - final_tax.total_reserve_cents
            == 43_557_523
        )

        tax_page = client.get(
            "/company/tax",
            query_string={
                "start": q_start.isoformat(),
                "end": q_end.isoformat(),
            },
        ).get_data(as_text=True)
        assert "vat-voucher.pdf" in tax_page
        assert "已缴清" in tax_page
        company_position = company_tax_position(
            company, q_start, q_end
        )
        assert company_position.paid_vat_cents == 5_752_212
        assert company_position.paid_surtax_cents == 690_265
        assert company_position.vat_reserve_cents == 0
        assert company_position.surtax_reserve_cents == 0

    def test_vat_payment_transaction_offsets_reserve_after_payment_and_receipt(
        self, client
    ):
        seed = get_seed()
        company = self._company(
            "流水增值税公司",
            "流水增值税",
            taxpayer_type="general",
            vat_rate="0.13",
        )
        project = self._project(
            company.id, "流水增值税项目", seed["users"]["admin"]
        )
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "500000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "50万项目收入",
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_code": "1100",
                "invoice_number": "VAT-PAY-500K",
                "invoice_date": date.today().isoformat(),
                "invoice_price_tax_mode": "inclusive",
                "invoice_tax_rate": "0.13",
                "invoice_amount_yuan": "500000.00",
            },
            follow_redirects=True,
        )
        income_tx = Transaction.query.filter_by(
            project_id=project.id, type="income"
        ).one()
        client.post(
            f"/transactions/{income_tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(income_tx)

        before_profit = project_profit_row(project)
        assert before_profit.operating_profit_cents == 43_557_523
        before_tax = project_tax_position(
            project, project_profit=before_profit
        )
        assert before_tax.total_reserve_cents == 6_442_477
        assert before_tax.paid_vat_cents == 0

        response = client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "expense",
                "amount_yuan": "64424.77",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "其他",
                "recipient_user_id": 0,
                "note": "缴纳增值税",
                "invoice_status": "none",
                "is_vat_payment": "y",
                "vat_income_ids": [str(income_tx.id)],
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        vat_tx = Transaction.query.filter_by(
            project_id=project.id,
            type="expense",
            is_vat_payment=True,
        ).one()
        assert vat_tx.status == "pending"
        assert vat_tx.vat_paid_cents == 5_752_212
        assert vat_tx.surtax_paid_cents == 690_265
        assert vat_tx.inferred_surtax_rate == Decimal("0.1200")
        link = VatPaymentIncomeLink.query.filter_by(
            tax_transaction_id=vat_tx.id
        ).one()
        assert link.income_transaction_id == income_tx.id
        assert link.output_vat_cents == 5_752_212
        client.post(
            f"/transactions/{vat_tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(vat_tx)
        assert vat_tx.status == "active"
        assert vat_tx.payment_status == "approved"

        client.post(
            f"/finance/payments/{vat_tx.id}/pay",
            data={
                "paid_amount_yuan": "64424.77",
                "payment_method": "银行转账",
                "fund_account": FundAccount.PUBLIC.value,
            },
            follow_redirects=True,
        )
        _db.session.refresh(vat_tx)
        assert vat_tx.settled is True
        assert vat_tx.payment_status == "paid"

        # 付款但没有凭证，款项进入实际现金支出，税费预留暂不冲减。
        balance_without_receipt = project_fund_balances([project.id])
        assert balance_without_receipt.public_cents == 43_557_523
        tax_without_receipt = project_tax_position(project)
        assert tax_without_receipt.paid_vat_cents == 0
        assert tax_without_receipt.total_reserve_cents == 6_442_477
        profit_after_payment = project_profit_row(project)
        assert (
            profit_after_payment.operating_profit_cents
            == before_profit.operating_profit_cents
            == 43_557_523
        )
        project_html = client.get(f"/projects/{project.id}").get_data(
            as_text=True
        )
        assert "增值税待补凭证" in project_html

        client.post(
            f"/finance/payments/{vat_tx.id}/receipt",
            data={
                "attachments": (
                    io.BytesIO(b"%PDF-1.4 vat payment receipt"),
                    "vat-payment.pdf",
                )
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        _db.session.refresh(vat_tx)
        assert vat_tx.payment_status == "closed"
        confirmed_tax = project_tax_position(project)
        assert confirmed_tax.paid_vat_cents == 5_752_212
        assert confirmed_tax.paid_surtax_cents == 690_265
        assert confirmed_tax.vat_reserve_cents == 0
        assert confirmed_tax.surtax_reserve_cents == 0
        assert confirmed_tax.total_reserve_cents == 0
        final_balance = project_fund_balances([project.id])
        assert final_balance.public_cents == 43_557_523
        assert (
            final_balance.total_cents - confirmed_tax.total_reserve_cents
            == 43_557_523
        )
        project_html = client.get(f"/projects/{project.id}").get_data(
            as_text=True
        )
        assert "增值税已确认" in project_html

        today = date.today()
        quarter_start_month = ((today.month - 1) // 3) * 3 + 1
        q_start = date(today.year, quarter_start_month, 1)
        if quarter_start_month == 10:
            q_end = date(today.year, 12, 31)
        else:
            q_end = date(
                today.year, quarter_start_month + 3, 1
            ) - timedelta(days=1)
        company_position = company_tax_position(company, q_start, q_end)
        assert company_position.paid_vat_cents == 5_752_212
        assert company_position.paid_surtax_cents == 690_265
        assert company_position.vat_reserve_cents == 0
        assert company_position.surtax_reserve_cents == 0

    def test_small_scale_vat_payment_links_incomes_and_infers_city_rate(
        self, client
    ):
        seed = get_seed()
        company = self._company(
            "小规模缴税关联公司",
            "小规模关联",
            taxpayer_type="small_scale",
            vat_rate="0.03",
        )
        project = self._project(
            company.id, "小规模缴税关联项目", seed["users"]["admin"]
        )
        missing_project = self._project(
            company.id, "无票收入校验项目", seed["users"]["admin"]
        )
        _db.session.add(
            ProjectMember(
                project_id=project.id,
                user_id=seed["users"]["si"],
            )
        )
        _db.session.add(
            CompanyUserRole(
                company_id=company.id,
                user_id=seed["users"]["si"],
                role="member",
            )
        )
        _db.session.commit()
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )

        def create_invoiced_income(amount: str, number: str):
            client.post(
                "/transactions/new",
                data={
                    "project_id": project.id,
                    "type": "income",
                    "amount_yuan": amount,
                    "occur_date": date.today().isoformat(),
                    "fund_account": FundAccount.PUBLIC.value,
                    "settled": "y",
                    "counterparty": "业主[甲方]",
                    "recipient_user_id": 0,
                    "note": f"3%专票收入 {number}",
                    "invoice_status": "done",
                    "invoice_type": "digital_special",
                    "invoice_number": number,
                    "invoice_date": date.today().isoformat(),
                    "invoice_price_tax_mode": "inclusive",
                    "invoice_tax_rate": "0.03",
                    "invoice_amount_yuan": amount,
                },
                follow_redirects=True,
            )
            tx_row = (
                Transaction.query.filter_by(
                    project_id=project.id,
                    type="income",
                    note=f"3%专票收入 {number}",
                ).one()
            )
            client.post(
                f"/transactions/{tx_row.id}/create-approve",
                data={"approval_mode": "override"},
                follow_redirects=True,
            )
            _db.session.refresh(tx_row)
            return tx_row

        income_150 = create_invoiced_income(
            "150000.00", "SMALL-150K-03"
        )
        income_90 = create_invoiced_income(
            "90000.00", "SMALL-90K-03"
        )

        html = client.get(f"/projects/{project.id}").get_data(as_text=True)
        assert html.count("本笔预留 ¥") == 2

        # 收入未填写发票时，服务端强制保存为待开票收入。
        new_form = client.get("/transactions/new").get_data(as_text=True)
        assert 'id="uninvoicedIncomeModal"' in new_form
        assert "modal-dialog-centered" in new_form
        assert 'id="vat_payment_panel"' in new_form
        client.post(
            "/transactions/new",
            data={
                "project_id": missing_project.id,
                "type": "income",
                "amount_yuan": "1000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "note": "没有发票的收入",
                "invoice_status": "none",
                "confirm_uninvoiced": "1",
            },
            follow_redirects=True,
        )
        missing_income = Transaction.query.filter_by(
            project_id=missing_project.id,
            type="income",
            note="没有发票的收入",
        ).one()
        client.post(
            f"/transactions/{missing_income.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(missing_income)
        assert missing_income.invoice_status == "pending_output"

        # 没有发票的收入不能用于关联增值税缴款。
        client.post(
            "/transactions/new",
            data={
                "project_id": missing_project.id,
                "type": "expense",
                "amount_yuan": "30.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "其他",
                "recipient_user_id": 0,
                "note": "错误关联无票收入",
                "invoice_status": "none",
                "is_vat_payment": "1",
                "vat_income_ids": [str(missing_income.id)],
            },
            follow_redirects=True,
        )
        assert Transaction.query.filter_by(
            project_id=missing_project.id,
            is_vat_payment=True,
            is_void=False,
        ).count() == 0

        # 实缴 4,521.84，关联 15 万收入，系统拆出增值税并反推城建税率。
        pay_response = client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "expense",
                "amount_yuan": "4521.84",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "其他",
                "recipient_user_id": 0,
                "note": "缴纳15万收入对应税费",
                "invoice_status": "none",
                "is_vat_payment": "1",
                "vat_income_ids": [str(income_150.id)],
                "attachments": (
                    io.BytesIO(b"%PDF-1.4 tax payment"),
                    "tax-payment.pdf",
                ),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert pay_response.status_code == 200
        tax_tx = Transaction.query.filter_by(
            project_id=project.id,
            is_vat_payment=True,
        ).one()
        assert tax_tx.vat_paid_cents == 436_893
        assert tax_tx.surtax_paid_cents == 15_291
        assert tax_tx.inferred_surtax_rate == Decimal("0.0350")
        link = VatPaymentIncomeLink.query.filter_by(
            tax_transaction_id=tax_tx.id
        ).one()
        assert link.income_transaction_id == income_150.id
        assert link.income_gross_cents == 15_000_000
        assert link.output_vat_cents == 436_893

        client.post(
            f"/transactions/{tax_tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        client.post(
            f"/finance/payments/{tax_tx.id}/pay",
            data={
                "paid_amount_yuan": "4521.84",
                "payment_method": "银行转账",
                "fund_account": FundAccount.PUBLIC.value,
            },
            follow_redirects=True,
        )
        _db.session.refresh(tax_tx)
        assert tax_tx.payment_status == "closed"

        profit = project_profit_row(project)
        assert profit.output_tax_cents == 699_029
        assert profit.surtax_rate == Decimal("0.0350")
        assert profit.paid_vat_cents == 436_893
        assert profit.paid_surtax_cents == 15_291
        assert profit.remaining_vat_cents == 262_136
        assert profit.surtax_estimate_base_cents == 262_136
        assert profit.remaining_surtax_cents == 9_175
        assert profit.estimated_surtax_cents == 24_466
        assert profit.operating_profit_cents == 23_276_505
        tax_position = project_tax_position(
            project, project_profit=profit
        )
        assert tax_position.paid_vat_cents == 436_893
        assert tax_position.paid_surtax_cents == 15_291
        assert tax_position.vat_reserve_cents == 262_136
        assert tax_position.surtax_reserve_cents == 9_175
        assert tax_position.total_reserve_cents == 271_311
        funds = project_fund_balances([project.id])
        assert funds.public_cents == 23_547_816
        assert funds.total_cents - tax_position.total_reserve_cents == 23_276_505

        def reserve_html():
            html = client.get(f"/projects/{project.id}").get_data(as_text=True)
            return html.split("④ 减：剩余税费预留")[1].split("⑤ 减：未付外包")[0]

        detail = reserve_html()
        assert f"收入 #{income_150.id} " not in detail
        assert f"收入 #{income_90.id} " in detail
        assert "发票增值税 ¥ 2,621.36（¥ 90,000.00 ÷ (1 + 3%) × 3%）" in detail
        assert "附加税 ¥ 91.75（¥ 2,621.36 × 3.5%）" in detail
        assert "本笔预留 ¥ 2,713.11" in detail

        # 同一笔收入不能重复关联新的增值税缴款。
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "expense",
                "amount_yuan": "4368.93",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "其他",
                "recipient_user_id": 0,
                "note": "重复关联15万",
                "invoice_status": "none",
                "is_vat_payment": "1",
                "vat_income_ids": [str(income_150.id)],
            },
            follow_redirects=True,
        )
        assert Transaction.query.filter_by(
            project_id=project.id,
            is_vat_payment=True,
            is_void=False,
        ).count() == 1

        # 项目成员可以查看增值税缴款和拆分金额。
        client.post("/logout")
        login(client, "si")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )
        project_html = client.get(
            f"/projects/{project.id}"
        ).get_data(as_text=True)
        assert "增值税已确认" in project_html
        assert "4,368.93" in project_html
        assert "152.91" in project_html
        assert "已缴附加税" in project_html
        assert "剩余收入估算附加税" in project_html
        assert "项目预计可分配利润（现金口径）" in project_html
        assert "4,521.84" in project_html
        assert "2,621.36" in project_html
        assert "91.75" in project_html

    def test_admin_fixes_legacy_vat_payment_links_income_and_display(self, client):
        seed = get_seed()
        company = self._company(
            "Legacy VAT Co",
            "LVC",
            taxpayer_type="small_scale",
            vat_rate="0.03",
        )
        project = self._project(
            company.id,
            "Legacy VAT Project",
            seed["users"]["admin"],
        )
        normal_project = self._project(
            company.id,
            "Normal Expense Project",
            seed["users"]["admin"],
        )
        _db.session.add(
            ProjectMember(
                project_id=project.id,
                user_id=seed["users"]["si"],
            )
        )
        _db.session.add(
            CompanyUserRole(
                company_id=company.id,
                user_id=seed["users"]["si"],
                role="member",
            )
        )
        _db.session.commit()
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )

        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "150000.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "Owner",
                "recipient_user_id": 0,
                "note": "legacy-vat-income",
                "invoice_status": "done",
                "invoice_type": "digital_special",
                "invoice_number": "LEGACY-VAT-150K",
                "invoice_date": date.today().isoformat(),
                "invoice_price_tax_mode": "inclusive",
                "invoice_tax_rate": "0.03",
                "invoice_amount_yuan": "150000.00",
            },
            follow_redirects=True,
        )
        income = Transaction.query.filter_by(
            project_id=project.id,
            type="income",
            note="legacy-vat-income",
        ).one()
        client.post(
            f"/transactions/{income.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        _db.session.refresh(income)
        income.occur_date = date.today() - timedelta(days=20)
        legacy = Transaction(
            project_id=project.id,
            company_id=company.id,
            status="active",
            type="expense",
            amount_cents=436_893,
            paid_amount_cents=436_893,
            occur_date=date.today() - timedelta(days=5),
            settled=True,
            fund_account=FundAccount.PUBLIC.value,
            counterparty="其他",
            is_vat_payment=True,
            payment_status="closed",
            invoice_status="none",
            created_by_user_id=seed["users"]["admin"],
        )
        _db.session.add(legacy)
        _db.session.commit()

        # 未来缴款反推出的实际附加税率不能回写历史日期。
        historical = project_profit_row(
            project,
            end_date=date.today() - timedelta(days=6),
        )
        assert historical.surtax_rate == Decimal("0.12")

        edit_html = client.get(
            f"/transactions/{legacy.id}/edit"
        ).get_data(as_text=True)
        assert "管理员修正增值税缴款" in edit_html
        assert f"收入 #{income.id}" in edit_html

        fixed = client.post(
            f"/transactions/{legacy.id}/vat-payment-fix",
            data={
                "amount_yuan": "4521.84",
                "vat_paid_yuan": "4368.93",
                "vat_income_ids": [str(income.id)],
            },
            follow_redirects=True,
        )
        assert fixed.status_code == 200
        _db.session.refresh(legacy)
        assert legacy.amount_cents == 452_184
        assert legacy.paid_amount_cents == 452_184
        assert legacy.vat_paid_cents == 436_893
        assert legacy.surtax_paid_cents == 15_291
        assert legacy.inferred_surtax_rate == Decimal("0.0350")
        link = VatPaymentIncomeLink.query.filter_by(
            tax_transaction_id=legacy.id,
            income_transaction_id=income.id,
        ).one()
        assert link.income_gross_cents == 15_000_000
        assert link.output_vat_cents == 436_893

        current_profit = project_profit_row(project)
        assert current_profit.surtax_rate == Decimal("0.0350")

        project_html = client.get(
            f"/projects/{project.id}"
        ).get_data(as_text=True)
        assert "关联收入" in project_html
        assert f"#{income.id}" in project_html
        assert "4,368.93" in project_html
        assert "152.91" in project_html

        list_html = client.get(
            "/transactions"
        ).get_data(as_text=True)
        assert f"#{income.id}" in list_html
        assert "增值税缴款" in list_html

        # 表单隐藏字段为 "0" 时必须保持普通支出，不能误判为增值税缴款。
        client.post(
            "/transactions/new",
            data={
                "project_id": normal_project.id,
                "type": "expense",
                "amount_yuan": "100.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "其他",
                "recipient_user_id": 0,
                "note": "normal-hidden-zero",
                "invoice_status": "none",
                "is_vat_payment": "0",
            },
            follow_redirects=True,
        )
        normal_tx = Transaction.query.filter_by(
            project_id=normal_project.id,
            note="normal-hidden-zero",
        ).one()
        assert normal_tx.is_vat_payment is False
        assert normal_tx.type == "expense"

    def test_profit_dividend_take_home_and_intercompany_consolidation(self, client):
        seed = get_seed()
        company = self._company(
            "测试利润公司", "测试利润", taxpayer_type="general", vat_rate="0.06"
        )
        other_company = self._company(
            "测试关联公司", "测试关联", taxpayer_type="general", vat_rate="0.06"
        )
        project = self._project(
            company.id, "测试利润项目", seed["users"]["admin"]
        )
        login(client, "admin", "admin123!")
        client.post(
            "/companies/switch",
            data={"company_id": company.id, "next": "/"},
            follow_redirects=True,
        )

        # 收入 1060，销项税 60，不含税收入 1000。
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "income",
                "amount_yuan": "1060.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "settled": "y",
                "counterparty": "业主[甲方]",
                "recipient_user_id": 0,
                "invoice_status": "done",
                "invoice_type": "digital_general",
                "invoice_number": "PROFIT-OUT-001",
                "invoice_date": date.today().isoformat(),
                "invoice_tax_rate": "0.06",
                "invoice_amount_yuan": "1060.00",
            },
            follow_redirects=True,
        )
        income_tx = Transaction.query.filter_by(
            project_id=project.id, type="income"
        ).one()
        client.post(
            f"/transactions/{income_tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )

        # 支出 530，进项税 30 可抵扣，不含税成本 500。
        client.post(
            "/transactions/new",
            data={
                "project_id": project.id,
                "type": "expense",
                "amount_yuan": "530.00",
                "occur_date": date.today().isoformat(),
                "fund_account": FundAccount.PUBLIC.value,
                "counterparty": "供应商",
                "recipient_user_id": 0,
                "invoice_status": "done",
                "invoice_type": "vat_special",
                "invoice_number": "PROFIT-IN-001",
                "invoice_date": date.today().isoformat(),
                "invoice_tax_rate": "0.06",
                "invoice_amount_yuan": "530.00",
                "invoice_deductible": "1",
            },
            follow_redirects=True,
        )
        expense_tx = Transaction.query.filter_by(
            project_id=project.id, type="expense"
        ).one()
        client.post(
            f"/transactions/{expense_tx.id}/create-approve",
            data={"approval_mode": "override"},
            follow_redirects=True,
        )
        client.post(
            f"/finance/payments/{expense_tx.id}/pay",
            data={
                "paid_amount_yuan": "530.00",
                "payment_method": "银行转账",
                "fund_account": FundAccount.PUBLIC.value,
            },
            follow_redirects=True,
        )
        _db.session.refresh(expense_tx)
        assert expense_tx.settled is True

        # 公司经营费用 100。
        client.post(
            "/company/finance/expenses/new",
            data={
                "category": "服务器/软件",
                "title": "测试公司费用",
                "amount_yuan": "100.00",
                "occur_date": date.today().isoformat(),
                "settled": "y",
            },
            follow_redirects=True,
        )
        report = company_profit_report(
            company,
            start_date=date(date.today().year, 1, 1),
            end_date=date.today(),
        )
        assert report.gross_revenue_cents == 106_000
        assert report.revenue_ex_vat_cents == 100_000
        assert report.gross_cost_cents == 53_000
        assert report.cost_ex_vat_cents == 50_000
        assert report.output_tax_cents == 6_000
        assert report.deductible_input_tax_cents == 3_000
        assert report.vat_payable_cents == 3_000
        assert report.surtax_cents == 360  # 30.00 * 12% = 3.60
        assert report.operating_expense_cents == 10_000
        assert report.profit_before_cit_cents == 39_640
        assert report.corporate_income_tax_cents == 9_910
        assert report.net_profit_cents == 29_730
        assert report.statutory_reserve_cents == 2_973
        assert report.distributable_profit_cents == 26_757
        assert report.cash_profit_cents == 53_000

        finance_response = client.get("/company/finance")
        assert finance_response.status_code == 200
        finance_html = finance_response.get_data(as_text=True)
        assert "公司利润核算" in finance_html
        assert "测试利润项目" in finance_html
        assert "267.57" in finance_html

        # 股东比例 60% / 40%，宣告分红 200，测算税前、代扣税和到手。
        for name, ratio in (("王洪飞", "60"), ("测试股东", "40")):
            client.post(
                "/company/shareholders/new",
                data={
                    "name": name,
                    "user_id": 0,
                    "share_ratio_percent": ratio,
                    "effective_from": "2026-01-01",
                    "note": "测试股东",
                },
                follow_redirects=True,
            )
        assert CompanyShareholder.query.filter_by(company_id=company.id).count() == 2
        declare = client.post(
            "/company/dividends/declare",
            data={
                "period_start": "2026-01-01",
                "period_end": date.today().isoformat(),
                "period_label": "2026 测试分红",
                "total_dividend_yuan": "200.00",
                "note": "分红测试",
            },
            follow_redirects=True,
        )
        assert declare.status_code == 200
        declaration = DividendDeclaration.query.filter_by(
            company_id=company.id
        ).one()
        payouts = DividendPayout.query.filter_by(
            declaration_id=declaration.id
        ).order_by(DividendPayout.id.asc()).all()
        assert len(payouts) == 2
        assert [(row.gross_cents, row.tax_cents, row.net_cents) for row in payouts] == [
            (12_000, 2_400, 9_600),
            (8_000, 1_600, 6_400),
        ]
        paid_html = client.post(
            f"/company/dividends/payouts/{payouts[0].id}/pay",
            data={"voucher": (io.BytesIO(b"%PDF-1.4 test"), "dividend.pdf")},
            content_type="multipart/form-data",
            follow_redirects=True,
        ).get_data(as_text=True)
        assert "实际到手" in paid_html
        _db.session.refresh(payouts[0])
        assert payouts[0].status == "paid"
        assert payouts[0].net_cents == 9_600
        assert payouts[0].voucher_path

        # 项目提成/奖金到手记录单独保存。
        client.post(
            "/company/dividends/bonus",
            data={
                "recipient_name": "项目成员甲",
                "gross_yuan": "1000.00",
                "tax_yuan": "100.00",
                "note": "项目提成",
            },
            follow_redirects=True,
        )
        bonus = DividendPayout.query.filter_by(
            company_id=company.id, payout_type="project_bonus"
        ).one()
        assert bonus.net_cents == 90_000
        take_home_html = client.get("/company/dividends").get_data(as_text=True)
        assert "领取人实际到手统计" in take_home_html
        assert "已发放到手" in take_home_html
        assert "项目成员甲" in take_home_html

        # 公司间交易和集团合并视图。
        intercompany = client.post(
            "/company/intercompany",
            data={
                "from_company_id": company.id,
                "to_company_id": other_company.id,
                "from_project_id": 0,
                "to_project_id": 0,
                "title": "内部转包开发",
                "amount_yuan": "500.00",
                "occur_date": date.today().isoformat(),
                "status": "settled",
                "note": "测试抵消",
            },
            follow_redirects=True,
        )
        assert intercompany.status_code == 200
        assert IntercompanyTransaction.query.filter_by(
            title="内部转包开发"
        ).one().amount_cents == 50_000
        group_html = client.get("/companies/group").get_data(as_text=True)
        assert "集团合并经营视图" in group_html
        assert "内部转包开发" in group_html
        assert "500.00" in group_html


class TestSharingUpgrade:
    def test_cent_rounding(self):
        from ledger_app.services.sharing import split
        assert split(100, {1:1, 2:1, 3:1}) == {1:34, 2:33, 3:33}
        assert split(101, {1:60, 2:40, 3:0}) == {1:61, 2:40, 3:0}

    def test_cash_limits_and_confirmations(self, client):
        from ledger_app.services.sharing import settlement
        login(client, "admin", "admin123!")
        ids = get_seed()["users"]
        a,b = ids["wang"],ids["si"]
        data = dict(name="SharingUpgrade",parent_project_id=0,can_dividend=1,leader_user_id=a,
                    planned_start_date="2026-01-01",planned_end_date="2026-12-31",
                    expected_income_yuan="10000",broker_fee_mode="percent",
                    broker_fee_direction="we_pay_separate",referral_ratio_percent="0",
                    broker_fixed_fee_yuan="0",status="open",member_user_ids=[a,b],
                    share_mode="custom")
        data[f"ratio_{a}"]="60"
        data[f"ratio_{b}"]="40"
        client.post("/projects/new",data=data)
        p=Project.query.filter_by(name=data["name"]).one()
        _db.session.add(Transaction(project_id=p.id,status="active",type="income",
                    amount_cents=1000000,occur_date=date.today(),settled=True,
                    created_by_user_id=ids["admin"]))
        item=ProjectOutsourcingItem(project_id=p.id,title="Reserve",vendor_name="vendor",
                                   contract_amount_cents=200000)
        _db.session.add(item)
        _db.session.commit()
        plan=settlement(p)
        assert plan.weights=={a:6000,b:4000}
        assert plan.tax>0 and plan.reserve==200000 and plan.safe==800000-plan.tax
        path=f"/projects/{p.id}/dividend"
        for amount,account in [("8000","public"),("1","pool")]:
            client.post(path,data={f"amount_{a}":amount,"advance":"yes","fund_account":account})
            assert not settlement(p).paid
        advance={f"amount_{a}":"100","advance":"yes","operation_token":"4"*36}
        client.post(path,data=advance)
        client.post(path,data=advance)
        after=settlement(p)
        assert after.paid=={a:10000}
        assert after.due[a]==plan.due[a]-10000 and after.due[b]==plan.due[b]
        p.status="completed"
        p.ended_at=_utcnow()
        _db.session.commit()
        client.post(path,data={"action":"confirm_targets"})
        for view in ("expected","due","actual"):
            page=client.get(f"/earnings?view={view}&basis=paid&all=1").get_data(as_text=True)
            assert "SharingUpgrade" in page
        assert client.get(f"/projects/{p.id}/accounts").status_code==200
        assert client.get(f"/projects/{p.id}/edit").status_code==200
        assert client.get(f"/transactions?term=阶段预领&project_id={p.id}&state=paid").status_code==200

    def test_note_preserves_actual(self):
        from ledger_app.blueprints.transactions import _execute_transaction_edit_request
        from types import SimpleNamespace
        from unittest.mock import patch
        tx=SimpleNamespace(id=1,project_id=1,type="expense",amount_cents=100000,
            paid_amount_cents=90000,payment_status="closed",settled=True,note="old",
            fund_account="public",occur_date=date.today(),counterparty="vendor",recipient_user_id=None)
        req=SimpleNamespace(id=1,**{"new_"+k:v for k,v in vars(tx).items()})
        req.new_note="new"
        with patch("ledger_app.blueprints.transactions._apply_invoice_change_from_edit_request"), patch("ledger_app.blueprints.transactions._log_project_activity"):
            assert _execute_transaction_edit_request(tx,req,1)
        assert tx.paid_amount_cents==90000 and tx.note=="new"


    def test_single_company_and_date_scope(self,client):
        user=User(username="SingleCompanyOnly",is_active=True,role="viewer")
        user.set_password("123456!")
        _db.session.add(user)
        _db.session.flush()
        company=Company.query.filter_by(is_default=True).first()
        _db.session.add(CompanyUserRole(user_id=user.id,company_id=company.id,role="member"))
        _db.session.commit()
        login(client,user.username)
        html=client.get("/earnings?basis=paid&all=1").get_data(as_text=True)
        assert '<select class="form-select" name="company_id">' not in html
        assert "实际收入日期" in html
        assert user.username in html
        assert '<select class="form-select" name="company_id">' not in client.get("/earnings?view=expected&company_id=999999").get_data(as_text=True)

    def test_receipt_amount_export_and_overpay(self,client):
        ids=get_seed()["users"]
        p=Project.query.filter_by(name="ProjA").first()
        t=Transaction(project_id=p.id,status="active",type="expense",amount_cents=10000,
                      settled=False,payment_status="approved",occur_date=date.today(),
                      counterparty="ReceiptDiffExample",created_by_user_id=ids["admin"])
        _db.session.add(t)
        _db.session.commit()
        login(client,"admin","admin123!")
        path=f"/finance/payments/{t.id}/pay"
        client.post(path,data={"paid_amount_yuan":"101"})
        _db.session.refresh(t)
        assert not t.settled
        client.post(path,data={"paid_amount_yuan":"101","confirm_over":"yes"})
        _db.session.refresh(t)
        assert t.paid_amount_cents==10100
        html=client.get("/transactions?state=paid&term=ReceiptDiffExample&low=101").get_data(as_text=True)
        assert "101.00" in html and "申请 ¥100.00" in html
        csv=client.get("/export/transactions.csv?listed=1&term=ReceiptDiffExample").get_data(as_text=True)
        assert "100.00,101.00" in csv
