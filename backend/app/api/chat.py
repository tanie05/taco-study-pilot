import logging

from flask import Blueprint, g, jsonify, request

from app.extensions import db
from app.models import Workspace
from app.services.rag import answer_question

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)

MAX_MESSAGE_CHARS = 2000


@chat_bp.route("/chat", methods=["POST"])
def chat():
    """RAG chat endpoint (single turn, no conversation history yet):
    answers a question using only chunks retrieved from the workspace's
    documents (see app/services/rag.py). Responds with the answer plus the
    source chunks the model was shown."""
    data = request.get_json(silent=True) or {}
    workspace_id = data.get("workspace_id")
    message = data.get("message")

    if not workspace_id or not isinstance(message, str) or not message.strip():
        return jsonify({"error": "workspace_id and message are required"}), 400
    message = message.strip()
    if len(message) > MAX_MESSAGE_CHARS:
        return jsonify({"error": f"Message is too long (max {MAX_MESSAGE_CHARS} characters)"}), 400

    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None or workspace.user_id != g.current_user.id:
        return jsonify({"error": "Workspace not found"}), 404
    if workspace.status != "ready":
        return jsonify({"error": f"Workspace is not ready (status: {workspace.status})"}), 409

    try:
        result = answer_question(workspace_id, message)
    except Exception:
        logger.exception("chat: failed to answer for workspace %s", workspace_id)
        return jsonify({"error": "The assistant is unavailable right now. Please try again in a moment."}), 502
    return jsonify(result)
