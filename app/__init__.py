import logging
import logging.config
import os
import sys
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from config import DATABASE_URL, SECRET_KEY, LOG_PATH, FLASK_ENV

db = SQLAlchemy()


def setup_logging() -> None:
    """Configure root logger once at startup. Safe to call multiple times."""
    if logging.getLogger().handlers:
        return  # already configured (gunicorn/waitress may have set up handlers)

    log_dir = os.path.dirname(LOG_PATH) or "logs"
    os.makedirs(log_dir, exist_ok=True)

    root_level = "DEBUG" if FLASK_ENV != "production" else "INFO"

    logging.config.dictConfig({
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "standard": {
                "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                "datefmt": "%Y-%m-%dT%H:%M:%S",
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "stream": "ext://sys.stderr",
                "formatter": "standard",
                "level": root_level,
            },
            "file": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": LOG_PATH,
                "maxBytes": 10_485_760,  # 10 MB
                "backupCount": 5,
                "encoding": "utf-8",
                "formatter": "standard",
                "level": "DEBUG",
            },
        },
        "root": {
            "handlers": ["console", "file"],
            "level": root_level,
        },
    })


def create_app():
    setup_logging()
    app = Flask(__name__)
    app.config["SECRET_KEY"] = SECRET_KEY

    # 🔧 Force psycopg3 instead of psycopg2
    if DATABASE_URL.startswith("postgresql://"):
        db_url = DATABASE_URL.replace(
            "postgresql://",
            "postgresql+psycopg://",
            1
        )
    else:
        db_url = DATABASE_URL

    app.config["SQLALCHEMY_DATABASE_URI"] = db_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # ✅ NEW: Force DB session timezone to IST (Asia/Kolkata)
    # This ensures Postgres NOW(), displays, and timestamptz behavior align with IST
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "connect_args": {
            "options": "-c timezone=Asia/Kolkata"
        }
    }

    db.init_app(app)

    from app.routes import bp
    app.register_blueprint(bp)

    return app
