from flask import Blueprint, jsonify, request
from app.services.email_fetcher import fetch_and_process_rfq_emails

bp = Blueprint("api", __name__)

@bp.get("/health")
def health():
    return jsonify({"status":"ok"})

@bp.post("/run-once")
def run_once():
    return jsonify(fetch_and_process_rfq_emails())
