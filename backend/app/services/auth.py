"""Session-based authentication.

Users sign up with an email + password and log in to get a signed session
cookie (Flask's built-in `session`, signed with Config.SECRET_KEY). Every
route except the public ones below requires a logged-in user; there is no
guest/anonymous access.
"""
from flask import g, jsonify, request, session

from flask import current_app

from app.extensions import db
from app.models import User

# Endpoints reachable without being logged in.
PUBLIC_ENDPOINTS = {"auth.signup", "auth.login", "auth.logout", "auth.me"}


def login_user(user):
    """Start a fresh session for `user`. Clearing first drops any prior
    session contents so a pre-login session can't be carried over."""
    session.clear()
    session["user_id"] = user.id
    session.permanent = True


def logout_user():
    session.clear()


def _load_session_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if user is None:
        # Cookie refers to a user that no longer exists — drop it.
        session.clear()
    return user


def require_login():
    """Flask before_request hook: resolve g.current_user from the session
    and reject the request with 401 if there isn't one (except for CORS
    preflights and the public auth endpoints)."""
    g.current_user = _load_session_user()

    if request.method == "OPTIONS" or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if g.current_user is None:
        return jsonify({"error": "Authentication required"}), 401
    return None


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def check_origin():
    """CSRF defence in depth on top of SameSite=Lax: a state-changing
    request that carries an Origin header must come from the configured
    frontend. Requests with no Origin (curl, server-to-server, same-origin
    form posts in some browsers) are allowed — browsers always send Origin
    on cross-site POSTs, which is the case we're blocking."""
    if request.method in SAFE_METHODS:
        return None
    origin = request.headers.get("Origin")
    if origin and origin != current_app.config["FRONTEND_ORIGIN"]:
        return jsonify({"error": "Origin not allowed"}), 403
    return None
