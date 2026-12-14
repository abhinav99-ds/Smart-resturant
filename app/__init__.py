"""Application factory: builds and configures the Flask app."""
import os

from flask import Flask, flash, jsonify, redirect, request, url_for
from flask_login import current_user
from werkzeug.middleware.proxy_fix import ProxyFix

from config import config_by_name

from .extensions import csrf, db, limiter, login_manager, migrate, socketio
from .utils.money import format_money
from .utils.timefmt import to_nepal_time


def apply_proxy_fix(app):
    """Trust the address a reverse proxy forwards, but only from this many proxies."""
    n = int(app.config.get("TRUSTED_PROXIES") or 0)
    if n > 0:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n, x_prefix=0)
    return app


def create_app(config_name=None):
    config_name = config_name or os.environ.get("APP_ENV", "development")

    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_by_name[config_name])

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY is missing. Add it to your .env file.")

    if config_name == "production":
        if len(app.config["SECRET_KEY"]) < 32:
            raise RuntimeError("SECRET_KEY must be at least 32 characters in production.")
        if not app.config["BASE_URL"].startswith("https://"):
            raise RuntimeError("BASE_URL must start with https:// in production.")

    os.makedirs(app.instance_path, exist_ok=True)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    os.makedirs(app.config["EXPORT_FOLDER"], exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    login_manager.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)
    socketio.init_app(app, async_mode="threading")

    apply_proxy_fix(app)
    if config_name == "production" and not app.config["TRUSTED_PROXIES"]:
        app.logger.warning(
            "TRUSTED_PROXIES is 0. If a proxy sits in front of this app, every visitor "
            "will look like the proxy and the Wi-Fi check will be wrong.")

    from .counter.events import register_events
    register_events(socketio)

    from .cli import create_admin_command, purge_logs_command, reset_password_command
    app.cli.add_command(create_admin_command)
    app.cli.add_command(purge_logs_command)
    app.cli.add_command(reset_password_command)

    app.add_template_filter(format_money, "money")
    app.add_template_filter(to_nepal_time, "npt")

    from . import models  # noqa: F401
    from .models import User

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"

    @login_manager.user_loader
    def load_user(user_id):
        raw_id, _, stamp = str(user_id).partition(":")
        try:
            pk = int(raw_id)
        except ValueError:
            return None
        user = db.session.get(User, pk)
        if user is None or not user.is_active or not user.restaurant.is_active:
            return None
        if stamp != user.session_stamp():
            return None
        return user

    from .admin.menu_items import bp as items_bp
    from .admin.profile import bp as profile_bp
    from .admin.routes import bp as admin_bp
    from .admin.settings import bp as settings_bp
    from .admin.staff import bp as staff_bp
    from .admin.tables import bp as tables_bp
    from .auth.account import bp as account_bp
    from .auth.decorators import role_home_url
    from .auth.routes import bp as auth_bp
    from .counter.bill_requests import bp as counter_bills_bp
    from .counter.billing import bp as billing_bp
    from .counter.history import bp as history_bp
    from .counter.reports import bp as reports_bp
    from .counter.routes import bp as counter_bp
    from .customer.bill_routes import bp as customer_bill_bp
    from .customer.routes import bp as customer_bp
    from .errors import register_error_handlers

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(items_bp)
    app.register_blueprint(tables_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(staff_bp)
    app.register_blueprint(account_bp)
    app.register_blueprint(counter_bp)
    app.register_blueprint(customer_bp)
    app.register_blueprint(customer_bill_bp)
    app.register_blueprint(counter_bills_bp)
    app.register_blueprint(billing_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(history_bp)
    app.register_blueprint(stock_bp)
    app.register_blueprint(recipes_bp)
    register_error_handlers(app)

    # ---- Staff with a temporary password must choose their own first ----
    allowed_while_forced = {"account.password", "auth.logout", "auth.login", "static", "health", None}

    @app.before_request
    def force_password_change():
        if not current_user.is_authenticated or not current_user.must_change_password:
            return None
        if request.endpoint in allowed_while_forced or request.path.startswith("/t/"):
            return None
        if request.path.startswith(("/counter/api/", "/counter/orders/")):
            return jsonify(ok=False, code="password_change_required",
                           message="Please choose a new password first."), 403
        flash("Please choose a new password before you continue.", "info")
        return redirect(url_for("account.password"))

    # ---- Security headers on every response ----
    @app.after_request
    def set_security_headers(response):
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "same-origin")
        headers.setdefault("Permissions-Policy",
                           "geolocation=(self), camera=(), microphone=(), payment=()")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if app.config.get("SESSION_COOKIE_SECURE"):
            headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.endpoint != "static" and current_user.is_authenticated:
            headers["Cache-Control"] = "no-store"
        return response

    # ---- Routes ----
    @app.get("/")
    def index():
        if current_user.is_authenticated:
            return redirect(role_home_url(current_user))
        return redirect(url_for("auth.login"))

    @app.get("/health")
    def health():
        return jsonify(status="ok", environment=config_name)

    return app

from .counter.stock import bp as stock_bp
from .counter.recipes import bp as recipes_bp