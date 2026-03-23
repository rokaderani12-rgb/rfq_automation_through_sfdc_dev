# __init__.py (drop-in replacement with IST DB session timezone)
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from config import DATABASE_URL, SECRET_KEY

db = SQLAlchemy()


def create_app():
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
