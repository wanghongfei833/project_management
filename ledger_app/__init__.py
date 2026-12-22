import os
import time
from pathlib import Path

from flask import Flask
from flask_wtf import CSRFProtect
import sqlite3
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

from sqlalchemy import event
from sqlalchemy.engine import Engine

from .extensions import db, login_manager
from .models import Role
from .schema import ensure_sqlite_schema
from .seed import ensure_seed_data
from .middleware import PrefixMiddleware

csrf = CSRFProtect()

_SQLITE_CONNECT_HOOK_INSTALLED = False


def _bootstrap_schema(attempts: int = 6) -> None:
    """建表 + 补列。

    gunicorn 用多个 worker 启动时会**并发**执行建表/补列，后启动的进程可能撞上
    「table ... already exists」「duplicate column name ...」。这类竞态不是真错误
    （另一个进程已经建好了），重试即可；其它 OperationalError 仍然抛出。
    """
    last_exc = None
    for attempt in range(attempts):
        try:
            db.create_all()
            ensure_sqlite_schema()
            return
        except OperationalError as exc:
            db.session.rollback()
            message = str(exc).lower()
            if "already exists" not in message and "duplicate column" not in message:
                raise
            last_exc = exc
            time.sleep(0.3 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def create_app():
    project_root = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(project_root / "templates"),
        static_folder=str(project_root / "static"),
    )

    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-key-change-me")
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "DATABASE_URL", "sqlite:///ledger.db"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["UPLOAD_FOLDER"] = os.environ.get(
        "UPLOAD_FOLDER", str(Path(app.root_path).parent / "uploads")
    )
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024

    # If you deploy under a subpath (方案A), set URL_PREFIX like "/PM".
    # Nginx should also set X-Forwarded-Prefix to the same prefix.
    url_prefix = (os.environ.get("URL_PREFIX") or "").strip()
    if url_prefix and not url_prefix.startswith("/"):
        url_prefix = "/" + url_prefix
    url_prefix = url_prefix.rstrip("/")
    app.config["URL_PREFIX"] = url_prefix

    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    # Respect reverse proxy headers (scheme/host) and prefix.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
    app.wsgi_app = PrefixMiddleware(app.wsgi_app)

    # Keep session cookie scoped to the prefix to avoid conflicts under same domain.
    if url_prefix:
        app.config["SESSION_COOKIE_PATH"] = url_prefix + "/"

    db.init_app(app)

    # Register SQLite pragmas AFTER init_app (db.engine requires app context)
    global _SQLITE_CONNECT_HOOK_INSTALLED
    if not _SQLITE_CONNECT_HOOK_INSTALLED:

        @event.listens_for(Engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, connection_record):  # pragma: no cover
            if not isinstance(dbapi_connection, sqlite3.Connection):
                return
            try:
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                # WAL：读写不互相阻塞；busy_timeout 避免偶发 database is locked
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.close()
            except Exception:
                pass

        _SQLITE_CONNECT_HOOK_INSTALLED = True

    login_manager.init_app(app)
    csrf.init_app(app)

    # 「分」-> 带千分位的元字符串，模板里用 {{ cents|money }} 展示
    from .utils import format_cents, format_dt_local

    app.jinja_env.filters["money"] = format_cents
    app.jinja_env.filters["dt"] = format_dt_local

    from .routes import bp as main_bp

    app.register_blueprint(main_bp)
    from .services.sharing import policy
    app.jinja_env.globals["share_policy"] = policy

    from flask import request, flash, redirect, url_for
    from .models import SubmittedOperation
    from sqlalchemy.exc import IntegrityError

    @app.before_request
    def prevent_repeat():
        if request.method != "POST":
            return
        token = request.form.get("operation_token", "")
        if len(token) != 36:
            return
        # 与账务更新同一事务，未提交或校验失败时随请求回滚。
        try:
            db.session.add(SubmittedOperation(token=token))
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            flash("此操作已处理，请核对原记录。", "warning")
            return redirect(url_for("main.dashboard"))

    @app.context_processor
    def inject_nav_flags():
        from flask import g
        from flask_login import current_user
        from .services.companies import (
            accessible_companies,
            can_access_company_finance,
            can_manage_company_access,
            get_active_company,
        )
        from .services.projects import project_status_label

        authenticated = bool(
            getattr(current_user, "is_authenticated", False)
        )
        active_company = (
            getattr(g, "active_company", None)
            or (get_active_company() if authenticated else None)
        )
        can_company_finance = bool(
            authenticated
            and active_company is not None
            and can_access_company_finance(
                current_user, int(active_company.id)
            )
        )
        return {
            "project_status_label": project_status_label,
            "active_company": active_company,
            "accessible_companies": (
                accessible_companies(current_user)
                if authenticated
                else []
            ),
            "can_manage_companies": (
                can_manage_company_access(current_user)
                if authenticated
                else False
            ),
            "can_company_finance": can_company_finance,
            "is_admin": getattr(current_user, "role", None) == Role.ADMIN.value,
            "is_super_admin": bool(
                getattr(current_user, "is_authenticated", False)
                and getattr(current_user, "username", None) == "admin"
            ),
            "can_finance": getattr(g, "can_finance", False),
            "pending_count": getattr(g, "pending_count", 0),
            "pending_items": getattr(g, "pending_items", []),
            "pending_waiting": getattr(g, "pending_waiting", []),
            "log_todo_items": getattr(g, "log_todo_items", []),
            "log_todo_count": getattr(g, "log_todo_count", 0),
            "pay_todo_items": getattr(g, "pay_todos", []),
            "receipt_todo_items": getattr(g, "receipt_todos", []),
            "income_todo_items": getattr(g, "income_todos", []),
            "pay_todo_count": getattr(g, "pay_todo_count", 0),
            "show_pending_modal": getattr(g, "show_pending_modal", False),
        }

    with app.app_context():
        # 建表 + 给已有 SQLite 库补列（多 worker 并发启动时容忍竞态）
        _bootstrap_schema()
        if not app.config.get("TESTING"):
            ensure_seed_data()

    return app
