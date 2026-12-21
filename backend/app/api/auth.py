import re

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db, limiter
from app.models import User
from app.services.auth import login_user, logout_user

auth_bp = Blueprint("auth", __name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

# Compared against when the email doesn't exist so a login attempt takes
# about as long either way (doesn't reveal which emails are registered).
_DUMMY_HASH = generate_password_hash("not-a-real-password")


def _credentials():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    password = data.get("password")
    return email, password if isinstance(password, str) else ""


@auth_bp.route("/auth/signup", methods=["POST"])
@limiter.limit(lambda: current_app.config["RATELIMIT_SIGNUP"])
def signup():
    email, password = _credentials()

    if not EMAIL_RE.match(email) or len(email) > 255:
        return jsonify({"error": "Enter a valid email address"}), 400
    if not (MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH):
        return jsonify({"error": f"Password must be {MIN_PASSWORD_LENGTH}-{MAX_PASSWORD_LENGTH} characters"}), 400

    if User.query.filter_by(email=email).first() is not None:
        return jsonify({"error": "An account with this email already exists"}), 409

    user = User(email=email, password_hash=generate_password_hash(password))
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:  # lost a race with a concurrent signup for the same email
        db.session.rollback()
        return jsonify({"error": "An account with this email already exists"}), 409

    login_user(user)
    return jsonify(user.to_dict()), 201


@auth_bp.route("/auth/login", methods=["POST"])
@limiter.limit(lambda: current_app.config["RATELIMIT_LOGIN"])
def login():
    email, password = _credentials()
    user = User.query.filter_by(email=email).first() if email else None

    password_ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, password)
    if user is None or not password_ok:
        return jsonify({"error": "Invalid email or password"}), 401

    login_user(user)
    return jsonify(user.to_dict())


@auth_bp.route("/auth/logout", methods=["POST"])
def logout():
    logout_user()
    return jsonify({"status": "logged_out"})


@auth_bp.route("/auth/me", methods=["GET"])
def me():
    """Who is logged in? 401 if nobody — the frontend calls this on load
    to decide between the login screen and the app."""
    if g.current_user is None:
        return jsonify({"error": "Authentication required"}), 401
    return jsonify(g.current_user.to_dict())


@auth_bp.app_errorhandler(429)
def rate_limited(_e):
    return jsonify({"error": "Too many attempts. Please wait a minute and try again."}), 429
