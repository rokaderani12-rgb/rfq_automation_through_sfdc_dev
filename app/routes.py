import os
import secrets
from flask import Blueprint, jsonify, request

bp = Blueprint("api", __name__)


def _check_api_key() -> bool:
    """
    Validate the X-Api-Key header using constant-time comparison to prevent
    timing-based key enumeration.
    Returns True if the key is valid or if no API_KEY is configured (dev mode).
    """
    expected = os.getenv("API_KEY", "").strip()
    if not expected:
        # API_KEY not set — allow in development but log a warning
        import logging
        logging.getLogger(__name__).warning(
            "API_KEY is not set. /run-once is unprotected. Set API_KEY in .env for production."
        )
        return True
    provided = request.headers.get("X-Api-Key", "")
    return secrets.compare_digest(expected, provided)


@bp.get("/health")
def health():
    return jsonify({"status": "ok"})


@bp.post("/run-once")
def run_once():
    if not _check_api_key():
        return jsonify({"error": "Unauthorized"}), 401
    from app.services.email_fetcher import fetch_and_process_rfq_emails
    return jsonify(fetch_and_process_rfq_emails())
