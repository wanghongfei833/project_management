from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import text

from .extensions import db

SCHEMA_VERSION_TABLE = "schema_migrations"


def ensure_migrations_table() -> None:
    """迁移版本表：记录每段迁移是否已执行（SQLite 没有内置的迁移机制，自己记）。"""
    if not _table_exists(SCHEMA_VERSION_TABLE):
        db.session.execute(
            text(
                f"""
                CREATE TABLE {SCHEMA_VERSION_TABLE} (
                  version VARCHAR(64) PRIMARY KEY,
                  note VARCHAR(255),
                  applied_at DATETIME NOT NULL
                )
                """
            )
        )


def applied_migrations() -> dict[str, str]:
    """已应用的迁移：{version: applied_at}。"""
    ensure_migrations_table()
    rows = (
        db.session.execute(
            text(
                f"SELECT version, applied_at FROM {SCHEMA_VERSION_TABLE} "
                "ORDER BY version ASC"
            )
        )
        .mappings()
        .all()
    )
    return {str(r["version"]): str(r["applied_at"]) for r in rows}


def _record_migration(version: str, note: str) -> None:
    db.session.execute(
        text(
            f"INSERT OR IGNORE INTO {SCHEMA_VERSION_TABLE} (version, note, applied_at) "
            "VALUES (:v, :n, :t)"
        ),
        {
            "v": version,
            "n": note,
            "t": datetime.now(timezone.utc).replace(tzinfo=None),
        },
    )


def _table_exists(table_name: str) -> bool:
    sql = text(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=:name LIMIT 1"
    )
    return db.session.execute(sql, {"name": table_name}).scalar() is not None


def _column_exists(table_name: str, column_name: str) -> bool:
    rows = db.session.execute(text(f"PRAGMA table_info({table_name})")).mappings().all()
    return any(r.get("name") == column_name for r in rows)


def _migration_0001_historical_catchup() -> None:
    """
    历史兜底迁移（建表 / 补列汇总）。

    This keeps the project simple (no Alembic/Migrate) while preventing
    OperationalError when models add new columns/tables.

    每一步都自带「存在就跳过」的判断，所以对已经跑过的库重复执行也安全——
    第一次引入版本表时，老库会在这里全部命中「已存在」，然后被登记为已应用。
    """
    # Add projects.referral_ratio if missing
    if _table_exists("projects") and not _column_exists("projects", "referral_ratio"):
        db.session.execute(
            text("ALTER TABLE projects ADD COLUMN referral_ratio NUMERIC NOT NULL DEFAULT 0")
        )

    if _table_exists("projects") and not _column_exists("projects", "broker_fee_mode"):
        db.session.execute(
            text(
                "ALTER TABLE projects ADD COLUMN broker_fee_mode VARCHAR(16) "
                "NOT NULL DEFAULT 'percent'"
            )
        )
    if _table_exists("projects") and not _column_exists("projects", "broker_fee_direction"):
        db.session.execute(
            text(
                "ALTER TABLE projects ADD COLUMN broker_fee_direction VARCHAR(32) "
                "NOT NULL DEFAULT 'we_pay_separate'"
            )
        )
    if _table_exists("projects") and not _column_exists("projects", "broker_fixed_fee_cents"):
        db.session.execute(
            text(
                "ALTER TABLE projects ADD COLUMN broker_fixed_fee_cents BIGINT NOT NULL DEFAULT 0"
            )
        )

    # Create project_expected_income_adjustments table if missing
    if not _table_exists("project_expected_income_adjustments"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_expected_income_adjustments (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  amount_cents BIGINT NOT NULL,
                  note TEXT,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id),
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_expected_income_adjustments_project_id "
                "ON project_expected_income_adjustments (project_id)"
            )
        )

    # Project members
    if not _table_exists("project_members"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_members (
                  project_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  created_at DATETIME NOT NULL,
                  PRIMARY KEY (project_id, user_id),
                  FOREIGN KEY(project_id) REFERENCES projects(id),
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(text("CREATE INDEX ix_project_members_project_id ON project_members (project_id)"))
        db.session.execute(text("CREATE INDEX ix_project_members_user_id ON project_members (user_id)"))

    # Delete request + approvals
    if not _table_exists("project_delete_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_delete_requests (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(project_id) REFERENCES projects(id),
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(text("CREATE INDEX ix_project_delete_requests_project_id ON project_delete_requests (project_id)"))

    if not _table_exists("project_delete_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_delete_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES project_delete_requests(id),
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    # Transaction edit requests + approvals
    if not _table_exists("transaction_edit_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE transaction_edit_requests (
                  id INTEGER PRIMARY KEY,
                  transaction_id INTEGER NOT NULL,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  new_type VARCHAR(16) NOT NULL,
                  new_amount_cents BIGINT NOT NULL,
                  new_occur_date DATE NOT NULL,
                  new_settled BOOLEAN NOT NULL,
                  new_counterparty VARCHAR(256),
                  new_note TEXT,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_transaction_edit_requests_transaction_id "
                "ON transaction_edit_requests (transaction_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_transaction_edit_requests_project_id "
                "ON transaction_edit_requests (project_id)"
            )
        )

    if not _table_exists("transaction_edit_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE transaction_edit_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES transaction_edit_requests(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    # Add transactions.status if missing (active/pending)
    if _table_exists("transactions") and not _column_exists("transactions", "status"):
        db.session.execute(
            text(
                "ALTER TABLE transactions ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'active'"
            )
        )
        db.session.execute(
            text("CREATE INDEX IF NOT EXISTS ix_transactions_status ON transactions (status)")
        )

    # Transaction delete requests + approvals
    if not _table_exists("transaction_delete_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE transaction_delete_requests (
                  id INTEGER PRIMARY KEY,
                  transaction_id INTEGER NOT NULL,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_transaction_delete_requests_transaction_id "
                "ON transaction_delete_requests (transaction_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_transaction_delete_requests_project_id "
                "ON transaction_delete_requests (project_id)"
            )
        )

    if not _table_exists("transaction_delete_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE transaction_delete_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES transaction_delete_requests(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    # Transaction create requests + approvals (for pending transactions)
    if not _table_exists("transaction_create_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE transaction_create_requests (
                  id INTEGER PRIMARY KEY,
                  transaction_id INTEGER NOT NULL,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_transaction_create_requests_transaction_id "
                "ON transaction_create_requests (transaction_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_transaction_create_requests_project_id "
                "ON transaction_create_requests (project_id)"
            )
        )

    if not _table_exists("transaction_create_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE transaction_create_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES transaction_create_requests(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    admin_id = None
    # Backfill: ensure every existing project has at least one member (admin).
    if _table_exists("project_members") and _table_exists("projects") and _table_exists("users"):
        admin_id = db.session.execute(
            text("SELECT id FROM users WHERE username='admin' LIMIT 1")
        ).scalar()
        if admin_id is not None:
            db.session.execute(
                text(
                    """
                    INSERT INTO project_members (project_id, user_id, created_at)
                    SELECT p.id, :admin_id, CURRENT_TIMESTAMP
                    FROM projects p
                    WHERE NOT EXISTS (
                      SELECT 1 FROM project_members pm WHERE pm.project_id=p.id
                    )
                    """
                ),
                {"admin_id": int(admin_id)},
            )

    # Projects: leader + planned dates
    if _table_exists("projects"):
        if not _column_exists("projects", "leader_user_id"):
            db.session.execute(
                text("ALTER TABLE projects ADD COLUMN leader_user_id INTEGER REFERENCES users(id)")
            )
        if not _column_exists("projects", "planned_start_date"):
            db.session.execute(text("ALTER TABLE projects ADD COLUMN planned_start_date DATE"))
        if not _column_exists("projects", "planned_end_date"):
            db.session.execute(text("ALTER TABLE projects ADD COLUMN planned_end_date DATE"))

        # Backfill planned dates for legacy rows
        db.session.execute(
            text(
                """
                UPDATE projects
                SET planned_start_date = DATE(created_at)
                WHERE planned_start_date IS NULL
                """
            )
        )
        db.session.execute(
            text(
                """
                UPDATE projects
                SET planned_end_date = DATE(created_at, '+30 day')
                WHERE planned_end_date IS NULL
                """
            )
        )

        # Backfill leader to admin if missing
        if admin_id is not None:
            db.session.execute(
                text(
                    """
                    UPDATE projects
                    SET leader_user_id = :admin_id
                    WHERE leader_user_id IS NULL
                    """
                ),
                {"admin_id": int(admin_id)},
            )

    # Project end-date change workflow
    if not _table_exists("project_end_date_change_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_end_date_change_requests (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  old_end_date DATE NOT NULL,
                  new_end_date DATE NOT NULL,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_end_date_change_requests_project_id "
                "ON project_end_date_change_requests (project_id)"
            )
        )

    if not _table_exists("project_end_date_change_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_end_date_change_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES project_end_date_change_requests(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    # Project updates (progress) + attachments
    if not _table_exists("project_updates"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_updates (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  body TEXT NOT NULL,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(text("CREATE INDEX ix_project_updates_project_id ON project_updates (project_id)"))

    if not _table_exists("project_update_attachments"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_update_attachments (
                  id INTEGER PRIMARY KEY,
                  update_id INTEGER NOT NULL,
                  filename VARCHAR(256) NOT NULL,
                  stored_path VARCHAR(512) NOT NULL,
                  sha256 VARCHAR(64) NOT NULL,
                  uploaded_at DATETIME NOT NULL,
                  uploaded_by_user_id INTEGER,
                  FOREIGN KEY(update_id) REFERENCES project_updates(id) ON DELETE CASCADE,
                  FOREIGN KEY(uploaded_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_update_attachments_update_id "
                "ON project_update_attachments (update_id)"
            )
        )

    if not _table_exists("project_dividend_distributions"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_dividend_distributions (
                  id INTEGER PRIMARY KEY,
                  transaction_id INTEGER,
                  project_id INTEGER NOT NULL,
                  recipient_user_id INTEGER,
                  recipient_name VARCHAR(128),
                  amount_cents BIGINT NOT NULL,
                  note TEXT,
                  created_at DATETIME NOT NULL,
                  created_by_user_id INTEGER,
                  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(recipient_user_id) REFERENCES users(id),
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_dividend_distributions_project_id "
                "ON project_dividend_distributions (project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_dividend_distributions_transaction_id "
                "ON project_dividend_distributions (transaction_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_dividend_distributions_recipient_user_id "
                "ON project_dividend_distributions (recipient_user_id)"
            )
        )
    else:
        # add columns if table already exists
        if not _column_exists("project_dividend_distributions", "transaction_id"):
            db.session.execute(
                text("ALTER TABLE project_dividend_distributions ADD COLUMN transaction_id INTEGER")
            )
        if not _column_exists("project_dividend_distributions", "recipient_user_id"):
            db.session.execute(
                text("ALTER TABLE project_dividend_distributions ADD COLUMN recipient_user_id INTEGER")
            )
        if not _column_exists("project_dividend_distributions", "recipient_name"):
            db.session.execute(
                text("ALTER TABLE project_dividend_distributions ADD COLUMN recipient_name VARCHAR(128)")
            )

    if not _table_exists("project_dividend_recipients"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_dividend_recipients (
                  project_id INTEGER NOT NULL,
                  name VARCHAR(128) NOT NULL,
                  created_at DATETIME NOT NULL,
                  created_by_user_id INTEGER,
                  PRIMARY KEY (project_id, name),
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_dividend_recipients_project_id "
                "ON project_dividend_recipients (project_id)"
            )
        )

    if not _table_exists("project_activity_logs"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_activity_logs (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER,
                  action VARCHAR(64) NOT NULL,
                  summary VARCHAR(512) NOT NULL,
                  detail TEXT,
                  actor_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL,
                  FOREIGN KEY(actor_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_activity_logs_project_id "
                "ON project_activity_logs (project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_activity_logs_created "
                "ON project_activity_logs (project_id, created_at)"
            )
        )

    if not _table_exists("project_adjustment_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_adjustment_approvals (
                  id INTEGER PRIMARY KEY,
                  adjustment_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  FOREIGN KEY(adjustment_id) REFERENCES project_expected_income_adjustments(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_adjustment_approvals_adjustment_id "
                "ON project_adjustment_approvals (adjustment_id)"
            )
        )

    # Add status column to project_expected_income_adjustments
    if _table_exists("project_expected_income_adjustments") and not _column_exists("project_expected_income_adjustments", "status"):
        db.session.execute(
            text("ALTER TABLE project_expected_income_adjustments ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'active'")
        )

    # Project end-request workflow
    if not _table_exists("project_end_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_end_requests (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(project_id) REFERENCES projects(id),
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text("CREATE INDEX ix_project_end_requests_project_id ON project_end_requests (project_id)")
        )

    if not _table_exists("project_end_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_end_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES project_end_requests(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    # Add ended_at to projects
    if _table_exists("projects") and not _column_exists("projects", "ended_at"):
        db.session.execute(
            text("ALTER TABLE projects ADD COLUMN ended_at DATETIME")
        )

    # Project revive workflow
    if not _table_exists("project_revive_requests"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_revive_requests (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'open',
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  executed_at DATETIME,
                  executed_by_user_id INTEGER,
                  FOREIGN KEY(project_id) REFERENCES projects(id),
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id),
                  FOREIGN KEY(executed_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text("CREATE INDEX ix_project_revive_requests_project_id ON project_revive_requests (project_id)")
        )

    if not _table_exists("project_revive_approvals"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_revive_approvals (
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_id, user_id),
                  FOREIGN KEY(request_id) REFERENCES project_revive_requests(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )

    # Add parent_project_id to projects
    if _table_exists("projects") and not _column_exists("projects", "parent_project_id"):
        db.session.execute(
            text("ALTER TABLE projects ADD COLUMN parent_project_id INTEGER REFERENCES projects(id)")
        )
        db.session.execute(
            text("CREATE INDEX ix_projects_parent_project_id ON projects (parent_project_id)")
        )

    # Add can_dividend to projects
    if _table_exists("projects") and not _column_exists("projects", "can_dividend"):
        db.session.execute(
            text("ALTER TABLE projects ADD COLUMN can_dividend BOOLEAN NOT NULL DEFAULT 1")
        )

    # Add recipient_user_id to transactions
    if _table_exists("transactions") and not _column_exists("transactions", "recipient_user_id"):
        db.session.execute(
            text("ALTER TABLE transactions ADD COLUMN recipient_user_id INTEGER REFERENCES users(id)")
        )
        db.session.execute(
            text("CREATE INDEX ix_transactions_recipient_user_id ON transactions (recipient_user_id)")
        )

    # Add new_recipient_user_id to transaction_edit_requests
    if _table_exists("transaction_edit_requests") and not _column_exists("transaction_edit_requests", "new_recipient_user_id"):
        db.session.execute(
            text("ALTER TABLE transaction_edit_requests ADD COLUMN new_recipient_user_id INTEGER REFERENCES users(id)")
        )

    # Add title to project_updates
    if _table_exists("project_updates") and not _column_exists("project_updates", "title"):
        db.session.execute(
            text("ALTER TABLE project_updates ADD COLUMN title VARCHAR(256)")
        )

    # Add phone to users（待办超时短信提醒用）
    if _table_exists("users") and not _column_exists("users", "phone"):
        db.session.execute(text("ALTER TABLE users ADD COLUMN phone VARCHAR(32)"))

    # 项目日志撰写规则
    if not _table_exists("project_log_rules"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_log_rules (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  weekdays VARCHAR(32) NOT NULL DEFAULT '1,2,3,4,5,6,7',
                  is_active BOOLEAN NOT NULL DEFAULT 1,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(user_id) REFERENCES users(id),
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text("CREATE INDEX ix_project_log_rules_project_id ON project_log_rules (project_id)")
        )
        db.session.execute(
            text("CREATE INDEX ix_project_log_rules_user_id ON project_log_rules (user_id)")
        )

    # 短信发送记录
    if not _table_exists("sms_notifications"):
        db.session.execute(
            text(
                """
                CREATE TABLE sms_notifications (
                  id INTEGER PRIMARY KEY,
                  user_id INTEGER,
                  username VARCHAR(64),
                  phone VARCHAR(32) NOT NULL,
                  pending_count INTEGER NOT NULL DEFAULT 0,
                  content TEXT,
                  status VARCHAR(16) NOT NULL DEFAULT 'sent',
                  provider VARCHAR(32) NOT NULL DEFAULT 'aliyun',
                  template_code VARCHAR(64),
                  request_id VARCHAR(64),
                  error TEXT,
                  "trigger" VARCHAR(16) NOT NULL DEFAULT 'auto',
                  alert_date DATE,
                  delivery_status VARCHAR(16),
                  delivery_error VARCHAR(64),
                  delivered_at DATETIME,
                  created_at DATETIME NOT NULL,
                  FOREIGN KEY(user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text("CREATE INDEX ix_sms_notifications_user_id ON sms_notifications (user_id)")
        )
        db.session.execute(
            text("CREATE INDEX ix_sms_notifications_status ON sms_notifications (status)")
        )
        db.session.execute(
            text("CREATE INDEX ix_sms_notifications_trigger ON sms_notifications (trigger)")
        )
        db.session.execute(
            text("CREATE INDEX ix_sms_notifications_created_at ON sms_notifications (created_at)")
        )

    if _table_exists("sms_notifications") and not _column_exists("sms_notifications", "alert_date"):
        db.session.execute(
            text("ALTER TABLE sms_notifications ADD COLUMN alert_date DATE")
        )

    # 投递回执字段
    for col, ddl in (
        ("delivery_status", "VARCHAR(16)"),
        ("delivery_error", "VARCHAR(64)"),
        ("delivered_at", "DATETIME"),
    ):
        if _table_exists("sms_notifications") and not _column_exists("sms_notifications", col):
            db.session.execute(text(f"ALTER TABLE sms_notifications ADD COLUMN {col} {ddl}"))

    if not _table_exists("sms_notification_projects"):
        db.session.execute(
            text(
                """
                CREATE TABLE sms_notification_projects (
                  id INTEGER PRIMARY KEY,
                  notification_id INTEGER NOT NULL,
                  project_id INTEGER,
                  project_name VARCHAR(256),
                  item_count INTEGER NOT NULL DEFAULT 0,
                  FOREIGN KEY(notification_id) REFERENCES sms_notifications(id) ON DELETE CASCADE
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_sms_notification_projects_notification_id "
                "ON sms_notification_projects (notification_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_sms_notification_projects_project_id "
                "ON sms_notification_projects (project_id)"
            )
        )

    db.session.commit()


# 迁移清单：(版本号, 说明, 执行函数)。新增迁移请往后追加，不要改历史条目。
def _migration_0002_payment_workflow() -> None:
    """付款闭环：用户财务权限 + 流水的付款/回单字段。"""
    if _table_exists("users") and not _column_exists("users", "is_finance"):
        db.session.execute(
            text("ALTER TABLE users ADD COLUMN is_finance BOOLEAN NOT NULL DEFAULT 0")
        )
    tx_columns = [
        ("payment_status", "VARCHAR(16)"),
        ("paid_amount_cents", "BIGINT"),
        ("paid_at", "DATETIME"),
        ("paid_by_user_id", "INTEGER REFERENCES users(id)"),
        ("payment_method", "VARCHAR(32)"),
        ("closed_at", "DATETIME"),
        ("reject_reason", "VARCHAR(255)"),
    ]
    if _table_exists("transactions"):
        for name, ddl in tx_columns:
            if not _column_exists("transactions", name):
                db.session.execute(
                    text(f"ALTER TABLE transactions ADD COLUMN {name} {ddl}")
                )
        db.session.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_transactions_payment_status "
                "ON transactions (payment_status)"
            )
        )
    db.session.commit()


def _migration_0003_fund_pool() -> None:
    """资金账户与项目资金池：历史流水默认归入对公账户。"""
    if _table_exists("transactions") and not _column_exists(
        "transactions", "fund_account"
    ):
        db.session.execute(
            text(
                "ALTER TABLE transactions ADD COLUMN fund_account "
                "VARCHAR(16) NOT NULL DEFAULT 'public'"
            )
        )
    if _table_exists("transactions"):
        db.session.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_transactions_fund_account "
                "ON transactions (fund_account)"
            )
        )

    if _table_exists("transaction_edit_requests") and not _column_exists(
        "transaction_edit_requests", "new_fund_account"
    ):
        db.session.execute(
            text(
                "ALTER TABLE transaction_edit_requests ADD COLUMN "
                "new_fund_account VARCHAR(16) NOT NULL DEFAULT 'public'"
            )
        )

    if not _table_exists("project_fund_pools"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_fund_pools (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL UNIQUE,
                  name VARCHAR(128) NOT NULL DEFAULT '项目资金池',
                  custodian_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  updated_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(custodian_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_fund_pools_project_id "
                "ON project_fund_pools (project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_fund_pools_custodian_user_id "
                "ON project_fund_pools (custodian_user_id)"
            )
        )

    if not _table_exists("fund_transfers"):
        db.session.execute(
            text(
                """
                CREATE TABLE fund_transfers (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  pool_id INTEGER NOT NULL,
                  from_account VARCHAR(16) NOT NULL,
                  to_account VARCHAR(16) NOT NULL,
                  amount_cents BIGINT NOT NULL,
                  occur_date DATE NOT NULL,
                  method VARCHAR(32) NOT NULL DEFAULT '银行转账',
                  note TEXT,
                  is_void BOOLEAN NOT NULL DEFAULT 0,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(pool_id) REFERENCES project_fund_pools(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_fund_transfers_project_id "
                "ON fund_transfers (project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_fund_transfers_pool_id "
                "ON fund_transfers (pool_id)"
            )
        )

    if not _table_exists("fund_transfer_attachments"):
        db.session.execute(
            text(
                """
                CREATE TABLE fund_transfer_attachments (
                  id INTEGER PRIMARY KEY,
                  transfer_id INTEGER NOT NULL,
                  filename VARCHAR(256) NOT NULL,
                  stored_path VARCHAR(512) NOT NULL,
                  sha256 VARCHAR(64) NOT NULL,
                  uploaded_at DATETIME NOT NULL,
                  uploaded_by_user_id INTEGER,
                  FOREIGN KEY(transfer_id) REFERENCES fund_transfers(id) ON DELETE CASCADE,
                  FOREIGN KEY(uploaded_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_fund_transfer_attachments_transfer_id "
                "ON fund_transfer_attachments (transfer_id)"
            )
        )

    # 每个项目预建一个虚拟资金池；历史资金默认全部还在对公账户。
    if _table_exists("projects") and _table_exists("project_fund_pools"):
        db.session.execute(
            text(
                """
                INSERT OR IGNORE INTO project_fund_pools
                  (project_id, name, custodian_user_id, created_at, updated_at)
                SELECT p.id, '项目资金池', p.leader_user_id, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                FROM projects p
                WHERE NOT EXISTS (
                  SELECT 1 FROM project_fund_pools fp WHERE fp.project_id = p.id
                )
                """
            )
        )
    db.session.commit()


def _migration_0004_close_legacy_expenses() -> None:
    """把历史已结算支出补齐为已闭环，避免旧数据缺少付款状态。"""
    if _table_exists("transactions") and _table_exists("projects"):
        db.session.execute(
            text(
                """
                UPDATE transactions
                SET payment_status = 'closed',
                    paid_amount_cents = COALESCE(paid_amount_cents, amount_cents),
                    paid_at = COALESCE(paid_at, created_at),
                    paid_by_user_id = COALESCE(
                      paid_by_user_id,
                      (
                        SELECT p.leader_user_id
                        FROM projects p
                        WHERE p.id = transactions.project_id
                      )
                    ),
                    payment_method = COALESCE(payment_method, '历史记录'),
                    closed_at = COALESCE(closed_at, created_at)
                WHERE type = 'expense'
                  AND status = 'active'
                  AND is_void = 0
                  AND settled = 1
                  AND payment_status IS NULL
                """
            )
        )
    db.session.commit()


def _migration_0005_subcontract_settlements() -> None:
    """主合同项目与分包项目的内部结算。"""
    if not _table_exists("project_subcontract_settlements"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_subcontract_settlements (
                  id INTEGER PRIMARY KEY,
                  parent_project_id INTEGER NOT NULL,
                  child_project_id INTEGER NOT NULL,
                  parent_transaction_id INTEGER UNIQUE,
                  child_transaction_id INTEGER UNIQUE,
                  amount_cents BIGINT NOT NULL,
                  status VARCHAR(24) NOT NULL DEFAULT 'pending_payment',
                  note TEXT,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  paid_at DATETIME,
                  received_at DATETIME,
                  FOREIGN KEY(parent_project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(child_project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(parent_transaction_id) REFERENCES transactions(id) ON DELETE SET NULL,
                  FOREIGN KEY(child_transaction_id) REFERENCES transactions(id) ON DELETE SET NULL,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_subcontract_settlements_parent_project_id "
                "ON project_subcontract_settlements (parent_project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_subcontract_settlements_child_project_id "
                "ON project_subcontract_settlements (child_project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_subcontract_settlements_status "
                "ON project_subcontract_settlements (status)"
            )
        )
    db.session.commit()


def _migration_0006_hidden_project_links() -> None:
    """把可见的 parent_project_id 关系迁移成仅 admin 可见的关联表。"""
    if not _table_exists("project_links"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_links (
                  id INTEGER PRIMARY KEY,
                  parent_project_id INTEGER NOT NULL,
                  child_project_id INTEGER NOT NULL,
                  status VARCHAR(16) NOT NULL DEFAULT 'active',
                  start_date DATE NOT NULL,
                  end_date DATE,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  ended_at DATETIME,
                  FOREIGN KEY(parent_project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(child_project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_links_parent_project_id "
                "ON project_links (parent_project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_links_child_project_id "
                "ON project_links (child_project_id)"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_project_links_status ON project_links (status)"
            )
        )

    if _table_exists("projects") and _table_exists("project_links"):
        db.session.execute(
            text(
                """
                INSERT INTO project_links
                  (parent_project_id, child_project_id, status, start_date,
                   created_at)
                SELECT p.parent_project_id, p.id, 'active', CURRENT_DATE,
                       CURRENT_TIMESTAMP
                FROM projects p
                WHERE p.parent_project_id IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM project_links pl
                    WHERE pl.child_project_id = p.id AND pl.status = 'active'
                  )
                """
            )
        )
        # 子项目页面和后续代码不再依赖 parent_project_id，避免泄露父项目。
        db.session.execute(
            text(
                "UPDATE projects SET parent_project_id = NULL "
                "WHERE parent_project_id IS NOT NULL"
            )
        )
    db.session.commit()


def _migration_0007_sync_edited_paid_amounts() -> None:
    """修复已付款流水改金额后，实付金额仍保留旧值造成的历史差异。"""
    if not (
        _table_exists("transactions")
        and _table_exists("transaction_edit_requests")
    ):
        return
    condition = """
      t.type = 'expense'
      AND t.settled = 1
      AND t.payment_status IN ('paid', 'closed')
      AND t.paid_amount_cents IS NOT NULL
      AND t.paid_amount_cents <> t.amount_cents
      AND EXISTS (
        SELECT 1 FROM transaction_edit_requests r
        WHERE r.transaction_id = t.id
          AND r.status = 'executed'
          AND r.new_amount_cents = t.amount_cents
      )
    """
    if _table_exists("project_activity_logs"):
        db.session.execute(
            text(
                f"""
                INSERT INTO project_activity_logs
                  (project_id, action, summary, detail, actor_user_id, created_at)
                SELECT t.project_id, 'data_repair.paid_amount',
                       '修正已付款流水实付金额：与编辑后的申请金额同步',
                       'transaction_id=' || t.id, NULL, CURRENT_TIMESTAMP
                FROM transactions t
                WHERE {condition}
                """
            )
        )
    db.session.execute(
        text(
            f"""
            UPDATE transactions AS t
            SET paid_amount_cents = t.amount_cents
            WHERE {condition}
            """
        )
    )
    db.session.commit()


def _migration_0008_project_lifecycle() -> None:
    """项目生命周期：完工待清算、提前终止、最终关闭与关闭说明。"""
    if not _table_exists("projects"):
        return
    for column_name, definition in (
        ("closed_at", "DATETIME"),
        ("terminated_at", "DATETIME"),
        ("close_note", "TEXT"),
    ):
        if not _column_exists("projects", column_name):
            db.session.execute(
                text(f"ALTER TABLE projects ADD COLUMN {column_name} {definition}")
            )
    db.session.execute(
        text(
            """
            UPDATE projects
            SET ended_at = COALESCE(ended_at, CURRENT_TIMESTAMP)
            WHERE status IN ('completed', 'terminated', 'ended')
            """
        )
    )
    db.session.commit()


def _migration_0009_approval_flow() -> None:
    """全员普通审批快照 + 负责人/管理员独立管理审核。

    同时清理旧版开放申请里的「发起人自动同意」记录，避免升级后仍把发起人
    误算成一票；随后为仍在途的申请补齐当前普通审批人快照。
    """
    if not _table_exists("approval_request_voters"):
        db.session.execute(
            text(
                """
                CREATE TABLE approval_request_voters (
                  request_type VARCHAR(32) NOT NULL,
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  created_at DATETIME NOT NULL,
                  PRIMARY KEY (request_type, request_id, user_id),
                  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_approval_request_voters_user_id "
                "ON approval_request_voters (user_id)"
            )
        )

    if not _table_exists("approval_request_overrides"):
        db.session.execute(
            text(
                """
                CREATE TABLE approval_request_overrides (
                  request_type VARCHAR(32) NOT NULL,
                  request_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  approver_role VARCHAR(16) NOT NULL,
                  approved_at DATETIME NOT NULL,
                  PRIMARY KEY (request_type, request_id, user_id),
                  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX ix_approval_request_overrides_user_id "
                "ON approval_request_overrides (user_id)"
            )
        )

    if not (
        _table_exists("project_members")
        and _table_exists("users")
    ):
        db.session.commit()
        return

    # (审批类型, 请求表, 普通审批表, 审批表中的请求列, 请求状态)
    specs = (
        (
            "tx_create",
            "transaction_create_requests",
            "transaction_create_approvals",
            "request_id",
            "open",
        ),
        (
            "tx_edit",
            "transaction_edit_requests",
            "transaction_edit_approvals",
            "request_id",
            "open",
        ),
        (
            "tx_delete",
            "transaction_delete_requests",
            "transaction_delete_approvals",
            "request_id",
            "open",
        ),
        (
            "project_adjust",
            "project_expected_income_adjustments",
            "project_adjustment_approvals",
            "adjustment_id",
            "pending",
        ),
        (
            "project_end",
            "project_end_requests",
            "project_end_approvals",
            "request_id",
            "open",
        ),
        (
            "project_revive",
            "project_revive_requests",
            "project_revive_approvals",
            "request_id",
            "open",
        ),
        (
            "project_delete",
            "project_delete_requests",
            "project_delete_approvals",
            "request_id",
            "open",
        ),
        (
            "project_end_date",
            "project_end_date_change_requests",
            "project_end_date_change_approvals",
            "request_id",
            "open",
        ),
    )

    for request_type, request_table, approval_table, key_column, status in specs:
        if not (
            _table_exists(request_table)
            and _table_exists(approval_table)
        ):
            continue

        # 旧版非负责人发起时会自动写入一条发起人同意；新规则要求发起人也手动点击。
        db.session.execute(
            text(
                f"""
                DELETE FROM {approval_table}
                WHERE {key_column} IN (
                  SELECT id FROM {request_table}
                  WHERE status = :status
                    AND created_by_user_id IS NOT NULL
                )
                  AND user_id = (
                    SELECT r.created_by_user_id
                    FROM {request_table} r
                    WHERE r.id = {approval_table}.{key_column}
                  )
                """
            ),
            {"status": status},
        )

        # 为所有在途申请补齐普通审批人快照（仅启用中的非 admin 项目成员）。
        db.session.execute(
            text(
                f"""
                INSERT OR IGNORE INTO approval_request_voters
                  (request_type, request_id, user_id, created_at)
                SELECT :request_type, r.id, pm.user_id, CURRENT_TIMESTAMP
                FROM {request_table} r
                JOIN project_members pm ON pm.project_id = r.project_id
                JOIN users u ON u.id = pm.user_id
                WHERE r.status = :status
                  AND u.is_active = 1
                  AND u.role <> 'admin'
                """
            ),
            {"request_type": request_type, "status": status},
        )

    db.session.commit()


def _migration_0010_outsourcing_ledger() -> None:
    """项目外包项与真实支出流水的关联台账。"""
    if not _table_exists("project_outsourcing_items"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_outsourcing_items (
                  id INTEGER PRIMARY KEY,
                  project_id INTEGER NOT NULL,
                  title VARCHAR(256) NOT NULL,
                  vendor_name VARCHAR(256) NOT NULL,
                  linked_child_project_id INTEGER,
                  contract_amount_cents BIGINT NOT NULL DEFAULT 0,
                  status VARCHAR(16) NOT NULL DEFAULT 'active',
                  note TEXT,
                  created_by_user_id INTEGER,
                  created_at DATETIME NOT NULL,
                  updated_at DATETIME NOT NULL,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(linked_child_project_id) REFERENCES projects(id) ON DELETE SET NULL,
                  FOREIGN KEY(created_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        for index_name, column in (
            ("ix_project_outsourcing_items_project_id", "project_id"),
            ("ix_project_outsourcing_items_linked_child_project_id", "linked_child_project_id"),
            ("ix_project_outsourcing_items_status", "status"),
        ):
            db.session.execute(
                text(
                    f"CREATE INDEX {index_name} "
                    f"ON project_outsourcing_items ({column})"
                )
            )

    if not _table_exists("project_outsourcing_payments"):
        db.session.execute(
            text(
                """
                CREATE TABLE project_outsourcing_payments (
                  id INTEGER PRIMARY KEY,
                  outsourcing_id INTEGER NOT NULL,
                  project_id INTEGER NOT NULL,
                  transaction_id INTEGER NOT NULL UNIQUE,
                  linked_by_user_id INTEGER,
                  linked_at DATETIME NOT NULL,
                  FOREIGN KEY(outsourcing_id) REFERENCES project_outsourcing_items(id) ON DELETE CASCADE,
                  FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE CASCADE,
                  FOREIGN KEY(linked_by_user_id) REFERENCES users(id)
                )
                """
            )
        )
        for index_name, column in (
            ("ix_project_outsourcing_payments_outsourcing_id", "outsourcing_id"),
            ("ix_project_outsourcing_payments_project_id", "project_id"),
            ("ix_project_outsourcing_payments_transaction_id", "transaction_id"),
        ):
            db.session.execute(
                text(
                    f"CREATE INDEX {index_name} "
                    f"ON project_outsourcing_payments ({column})"
                )
            )
    db.session.commit()


MIGRATIONS: list[tuple[str, str, Callable[[], None]]] = [
    ("0001", "历史建表/补列汇总（v0 → 2026-10 的全部列与表）", _migration_0001_historical_catchup),
    ("0002", "付款闭环：users.is_finance + transactions 付款/回单字段", _migration_0002_payment_workflow),
    ("0003", "资金账户：交易收支账户 + 项目资金池与内部划转", _migration_0003_fund_pool),
    ("0004", "历史已结算支出补齐付款闭环状态", _migration_0004_close_legacy_expenses),
    ("0005", "父子项目严格隔离的内部分包结算", _migration_0005_subcontract_settlements),
    ("0006", "隐藏项目关联并迁移旧父子关系", _migration_0006_hidden_project_links),
    ("0007", "同步已付款流水修改后的实付金额", _migration_0007_sync_edited_paid_amounts),
    ("0008", "项目生命周期：完工待清算、提前终止与最终关闭", _migration_0008_project_lifecycle),
    (
        "0009",
        "审批流程：普通成员全员同意快照 + 负责人/管理员独立管理审核",
        _migration_0009_approval_flow,
    ),
    (
        "0010",
        "项目外包账务：外包项与转款流水关联",
        _migration_0010_outsourcing_ledger,
    ),
]


def ensure_sqlite_schema() -> list[str]:
    """建表 + 补列 + 记录版本。返回本次新执行的迁移版本列表（幂等，可重复调用）。"""
    ensure_migrations_table()
    done = applied_migrations()
    newly: list[str] = []
    for version, note, fn in MIGRATIONS:
        if version in done:
            continue
        fn()
        _record_migration(version, note)
        newly.append(version)
    db.session.commit()
    return newly
