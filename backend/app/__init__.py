import logging
import os

from flask import Flask
from flask_cors import CORS

from config import Config
from app.extensions import db, limiter, migrate

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(run_checks=False):
    """Flask application factory. Also called from the Celery worker
    (see app/tasks/celery_tasks.py) to get a DB-bound app context.

    run_checks: log a preflight health check of Postgres/Redis/Ollama/Celery
    on startup. Only enabled for the actual API server (run.py) — the
    Celery task also calls create_app() per-task, and re-running the
    check there would just add latency to every single task.
    """
    app = Flask(__name__)
    app.config.from_object(Config)

    if app.config["SECRET_KEY"] == Config.INSECURE_DEV_SECRET_KEY and app.config["APP_ENV"] != "development":
        raise RuntimeError(
            "SECRET_KEY is unset (or still the dev default) while APP_ENV="
            f"{app.config['APP_ENV']!r}. Set SECRET_KEY to a long random value."
        )

    # Make sure the folder for uploaded PDFs exists.
    os.makedirs(Config.STORAGE_DIR, exist_ok=True)

    # supports_credentials + an explicit origin (not "*") are required for
    # the session cookie (see app/services/auth.py) to flow with
    # cross-origin requests from the Vite dev server.
    CORS(app, supports_credentials=True, origins=[app.config["FRONTEND_ORIGIN"]])
    db.init_app(app)
    limiter.init_app(app)
    migrate.init_app(app, db)

    # Blueprints are the API route groups, one per feature area.
    from app.api.auth import auth_bp
    from app.api.upload import upload_bp
    from app.api.workspace import workspace_bp
    from app.api.chat import chat_bp
    from app.api.topics import topics_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(upload_bp)
    app.register_blueprint(workspace_bp)
    app.register_blueprint(chat_bp)
    if app.config["TOPICS_ENABLED"]:  # feature switched off for now; see config.py
        app.register_blueprint(topics_bp)

    # Resolves g.current_user from the login session on every request and
    # rejects unauthenticated calls with 401; see app/services/auth.py.
    from app.services.auth import check_origin, require_login

    app.before_request(check_origin)
    app.before_request(require_login)

    if run_checks:
        from scripts.check_services import run_checks as _run_checks

        failed = _run_checks()
        if failed:
            logging.warning(
                "Startup check found %d problem(s): %s. Uploads will hang until these "
                "are fixed — see `python scripts/check_services.py` for details.",
                len(failed),
                ", ".join(failed),
            )

    return app
