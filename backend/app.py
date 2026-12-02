# app.py
if __name__ == "__main__":
    # Must run before anything else is imported. Flask-SocketIO uses eventlet with a
    # Redis message queue; without patching, every socket connection fails with
    # "Redis requires a monkey patched socket library to work with eventlet".
    import os

    if os.name == "nt":
        # Windows keeps "localhost" out of its hosts file and resolves it inside the OS,
        # so eventlet's own DNS resolver answers "No address found" (error 11001) for a
        # "localhost" Redis URL — one stale line in backend/.env, or a REDIS_URL variable
        # in the OS, is enough — and every request then fails with HTTP 500 in the rate
        # limiter. Use the OS resolver here. eventlet reads this when it is imported, so
        # it has to be set first; an explicit EVENTLET_NO_GREENDNS in the environment wins.
        os.environ.setdefault("EVENTLET_NO_GREENDNS", "yes")
    import eventlet
    eventlet.monkey_patch()

import os
import sys
from urllib.parse import urlsplit
from flask import Flask, jsonify
from flask_cors import CORS
from dotenv import dotenv_values, find_dotenv, load_dotenv

# load_dotenv never overrides a variable the OS already has, and a value written in .env
# beats the defaults in config.py. Startup reports which one supplied each Redis setting
# (see _redis_config_summary), so keep the file's own values to compare against.
_DOTENV_FILE = find_dotenv()
_DOTENV_VALUES = dotenv_values(_DOTENV_FILE) if _DOTENV_FILE else {}
load_dotenv(_DOTENV_FILE or None)

from config import DevConfig, ProdConfig
from extensions import init_extensions, socketio

import models  # noqa: F401 — needed for Flask-Migrate


def _configure_logging(app):
    """Make INFO log lines visible under gunicorn/Docker.

    Nothing else configures logging, so Python's default (WARNING) silently dropped the
    app logger and every proshifts.* logger — including the "[DEV] Password reset OTP"
    line that is the only way to get a reset code when email isn't configured. One handler
    on the "proshifts" parent covers proshifts.ai / .audit / .config (no duplicates); the
    Flask app logger already has its own handler and only needs the level.
    Level comes from LOG_LEVEL (default INFO); AI_LOG_LEVEL still overrides proshifts.ai.
    Other lines carry feature/outcome only — never keys, PINs, passwords or tokens. The one
    deliberate exception is the reset code / verification link, logged only while email
    sending is disabled (startup says so), because there is no other way to deliver it.
    """
    import logging

    def _level(name, default="INFO"):
        value = getattr(logging, os.getenv(name, default).strip().upper(), None)
        return value if isinstance(value, int) else getattr(logging, default)

    parent = logging.getLogger("proshifts")
    if not parent.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        parent.addHandler(handler)
    parent.setLevel(_level("LOG_LEVEL"))
    app.logger.setLevel(_level("LOG_LEVEL"))
    if os.getenv("AI_LOG_LEVEL"):
        logging.getLogger("proshifts.ai").setLevel(_level("AI_LOG_LEVEL"))


def _redis_config_summary(config, environ, dotenv_vals, dotenv_file):
    """One line saying which Redis every part of the backend will use, and why.

    A "localhost" that survives in a local .env (or an OS variable) silently beats the
    127.0.0.1 defaults in config.py, so the source of each value is part of the answer.
    Only host, port and database are shown — never credentials.
    """
    def target(url):
        if not url:
            return "off"
        try:
            parts = urlsplit(url)
            return f"{parts.hostname}:{parts.port or 6379}{parts.path}"
        except ValueError:
            return "unreadable URL"

    def source(*names):
        # Compared with the file's contents rather than tracked while loading: Flask's
        # debug reloader restarts the process with the loaded values already in the
        # environment, so "was it there before load_dotenv?" would mislabel them.
        for name in names:
            if name in environ:
                if dotenv_vals.get(name) == environ[name]:
                    return ".env"
                return "OS environment"
        return "default"

    return (
        f"Redis: rate limits and token blocklist {target(config.get('REDIS_URL'))} "
        f"[{source('REDIS_URL')}]; "
        f"Socket.IO queue {target(config.get('SOCKETIO_MESSAGE_QUEUE'))} "
        f"[{source('SOCKETIO_MESSAGE_QUEUE', 'REDIS_URL')}]; "
        f"Celery broker {target(config.get('CELERY_BROKER_URL'))} [{source('CELERY_BROKER_URL')}], "
        f"results {target(config.get('CELERY_RESULT_BACKEND'))} [{source('CELERY_RESULT_BACKEND')}]. "
        f".env file: {dotenv_file or 'none found'}"
    )


def create_app():
    app = Flask(__name__)
    app.config.from_object(
        ProdConfig if os.getenv("FLASK_ENV") == "production" else DevConfig
    )

    if app.config.get("ENV_NAME") == "production":
        secret = app.config.get("JWT_SECRET_KEY") or ""
        if secret == "dev-change-me" or len(secret) < 32:
            raise RuntimeError("JWT_SECRET_KEY must be set to a random value of 32+ characters in production")
        if os.getenv("CORS_ORIGINS", "*").strip() == "*":
            raise RuntimeError("CORS_ORIGINS must list your web app origin(s) in production, not '*'")

    # Behind Caddy/nginx (and the Next.js proxy) the socket peer is the proxy, not the
    # user. Trust X-Forwarded-* only from the configured number of proxy hops, so rate
    # limits and logs see the real client IP without letting clients spoof it.
    proxy_hops = app.config.get("TRUSTED_PROXY_COUNT", 0)
    if proxy_hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops, x_proto=proxy_hops, x_host=proxy_hops)

    init_extensions(app)
    _configure_logging(app)

    import logging as _logging
    _logging.getLogger("proshifts.config").info(
        _redis_config_summary(app.config, os.environ, _DOTENV_VALUES, _DOTENV_FILE))

    # Clock-in PINs need their own key. Missing → PIN features answer 503 with what to set;
    # the rest of the app works. The value itself is never logged.
    with app.app_context():
        from services.kiosk_service import kiosk_secret_problem
        problem = kiosk_secret_problem(app.config.get("KIOSK_PIN_SECRET"))
        if problem:
            import logging as _logging
            _logging.getLogger("proshifts.config").warning(
                "Personal clock-in PINs are disabled: %s. Set it in backend/.env.", problem)

        # Without SMTP the app can't email anything. Say so at startup, because the
        # password-reset code and email-verification link are then written to this log
        # instead (the user still gets the generic "if the account exists…" answer).
        if not app.config.get("EMAIL_SENDING_ENABLED"):
            import logging as _logging
            _logging.getLogger("proshifts.config").warning(
                "Email sending is disabled (EMAIL_SENDING_ENABLED is not true): password-reset "
                "codes and verification links are written to this server log instead of being "
                "emailed. Set EMAIL_SENDING_ENABLED=true and the MAIL_* values for real use.")

    origins =[o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
    CORS(app, resources={r"/*": {"origins": "*" if origins == ["*"] else origins}})

    # REST Blueprints
    from routes.auth          import router as auth_router
    from routes.onboarding    import router as onboarding_router
    from routes.availability  import router as availability_router
    from routes.admin         import admin_bp
    from routes.shifts        import router as shifts_router
    from routes.swaps         import router as swaps_router
    from routes.notifications import router as notifications_router
    from routes.ai            import router as ai_router
    from routes.time_entries  import router as time_entries_router
    from routes.analytics     import analytics_bp
    from routes.drops         import drops_bp
    from routes.time_off import time_off_bp
    from routes.messaging import messaging_bp
    from routes.kiosk import router as kiosk_router
    from routes.compliance import router as compliance_router
    
    app.register_blueprint(auth_router)
    app.register_blueprint(onboarding_router)
    app.register_blueprint(availability_router)
    app.register_blueprint(admin_bp)
    app.register_blueprint(shifts_router)
    app.register_blueprint(swaps_router)
    app.register_blueprint(notifications_router)
    app.register_blueprint(ai_router)
    app.register_blueprint(time_entries_router)
    app.register_blueprint(analytics_bp)
    app.register_blueprint(drops_bp)
    app.register_blueprint(time_off_bp)
    app.register_blueprint(messaging_bp)
    app.register_blueprint(kiosk_router)
    app.register_blueprint(compliance_router)
    
    # GraphQL
    from gql_server.graphql_server import register_graphql_route
    register_graphql_route(app)

    # WebSockets
    from routes.sockets import register_socket_handlers
    register_socket_handlers()

    # Consistent JSON errors — clients always get {"error": ...}, never an HTML page or traceback.
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def handle_http_error(err):
        if err.code is None or err.code < 400:
            return err  # e.g. RequestRedirect (308 to the trailing-slash URL) must keep its Location
        return jsonify({"error": err.description or err.name}), err.code

    import redis as _redis

    @app.errorhandler(_redis.exceptions.ConnectionError)
    def handle_redis_down(err):
        # Sign-in checks (revoked tokens) need Redis. Still refuse while it's down, but say so
        # plainly with 503 so the apps show "try again" instead of "something went wrong".
        app.logger.error("Redis unavailable: %s", err)
        return jsonify({"error": "ProShifts is briefly unavailable. Try again in a minute."}), 503

    @app.errorhandler(Exception)
    def handle_unexpected_error(err):
        app.logger.exception("Unhandled error")
        return jsonify({"error": "Something went wrong"}), 500

    @app.get("/ping")
    def ping():
        return jsonify({"ok": True})

    @app.get("/")
    def root():
        return jsonify({"message": "ProShifts API 🚀", "version": "2.0.0"})

    @app.get("/health")
    def health():
        """Readiness: 200 only when PostgreSQL and Redis both answer (used by Docker/LBs)."""
        from extensions import db, redis_client
        from sqlalchemy import text
        checks = {"database": False, "redis": False}
        try:
            db.session.execute(text("SELECT 1"))
            checks["database"] = True
        except Exception:
            db.session.rollback()
        try:
            checks["redis"] = bool(redis_client and redis_client.ping())
        except Exception:
            pass
        healthy = all(checks.values())
        return jsonify({"status": "ok" if healthy else "degraded", **checks}), 200 if healthy else 503

    # `flask db …` commands must let Alembic own the schema: creating tables here first
    # makes the initial migration fail with "relation already exists" on a fresh database.
    # Matches both `flask db upgrade` and `flask --app app.py db upgrade`.
    # `python -m flask db …` (what Windows needs) runs flask/__main__.py, so check the path too.
    argv0 = sys.argv[0].replace("\\", "/")
    is_flask_cli = os.path.basename(argv0).startswith("flask") or argv0.endswith("flask/__main__.py")
    running_migrations = is_flask_cli and "db" in sys.argv[1:4]
    # Production schema changes go through Alembic only (see the `migrate` service in
    # docker-compose.yml); set AUTO_CREATE_TABLES=false there. Dev keeps the old behaviour.
    auto_create = os.getenv("AUTO_CREATE_TABLES", "true").lower() == "true"
    if auto_create and not running_migrations:
        with app.app_context():
            from extensions import db
            from sqlalchemy import text
            # app_user.user_email uses CITEXT; the type must exist before create_all.
            db.session.execute(text("CREATE EXTENSION IF NOT EXISTS citext"))
            db.session.commit()
            db.create_all()

    return app


app = create_app()

if __name__ == "__main__":
    socketio.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000)),
        debug=os.getenv("FLASK_ENV") != "production",
    )