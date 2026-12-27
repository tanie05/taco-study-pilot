import json
import logging
import time

from flask import Blueprint, Response, g, jsonify, request

from app.extensions import db
from app.models import ChatMessage, Workspace
from app.services.events import listen, open_chat_subscription
from app.tasks.celery_tasks import answer_chat_message

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)

MAX_MESSAGE_CHARS = 2000
TERMINAL_STAGES = {"ready", "failed"}
KEEPALIVE_SECONDS = 15
STREAM_MAX_SECONDS = 5 * 60



@chat_bp.route("/chat", methods=["POST"])
def chat():
    """Ask a question. Returns 202 immediately with a message_id; the answer
    is produced by a Celery worker (RAG, see app/services/rag.py). Follow
    progress via GET /chat/<message_id>/events (SSE) or fetch the result
    with GET /chat/<message_id>."""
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

    chat_message = ChatMessage(workspace_id=workspace_id, question=message)
    db.session.add(chat_message)
    db.session.commit()

    try:
        answer_chat_message.delay(chat_message.id)
    except Exception:
        logger.exception("chat: could not enqueue message %s", chat_message.id)
        chat_message.status = "failed"
        chat_message.error_message = "The assistant is unavailable right now. Please try again in a moment."
        db.session.commit()
        return jsonify({"error": chat_message.error_message}), 503

    return jsonify({"message_id": chat_message.id, "status": chat_message.status}), 202


def _get_owned_message(message_id):
    chat_message = db.session.get(ChatMessage, message_id)
    if chat_message is None or chat_message.workspace.user_id != g.current_user.id:
        return None
    return chat_message


@chat_bp.route("/chat/<message_id>", methods=["GET"])
def get_chat_message(message_id):
    """One-off status/result check for a chat message."""
    chat_message = _get_owned_message(message_id)
    if chat_message is None:
        return jsonify({"error": "Message not found"}), 404
    return jsonify(chat_message.to_dict())


def _state_event(chat_message):
    event = {"stage": chat_message.status, "message": None, "error": chat_message.error_message}
    if chat_message.status == "ready":
        event.update(answer=chat_message.answer, sources=chat_message.sources)
    return event


@chat_bp.route("/chat/<message_id>/events", methods=["GET"])
def stream_chat_events(message_id):
    """SSE stream of one chat answer's progress: queued -> retrieving ->
    generating -> ready (payload carries answer + sources) or failed.
    Same ordering trick as the workspace events stream: subscribe to Redis
    first, then replay the DB state, then forward live events."""
    chat_message = _get_owned_message(message_id)
    if chat_message is None:
        return jsonify({"error": "Message not found"}), 404

    try:
        pubsub = open_chat_subscription(message_id)
    except Exception:
        logger.exception("chat %s: could not subscribe to events", message_id)
        return jsonify({"error": "Live updates are temporarily unavailable"}), 503

    try:
        db.session.refresh(chat_message)
        initial = _state_event(chat_message)
    except Exception:
        pubsub.close()
        raise

    def sse(payload):
        return f"data: {json.dumps(payload)}\n\n"

    def generate():
        deadline = time.monotonic() + STREAM_MAX_SECONDS
        try:
            yield sse(initial)
            if initial["stage"] in TERMINAL_STAGES:
                return
            for payload in listen(pubsub, poll_timeout=KEEPALIVE_SECONDS):
                if time.monotonic() > deadline:
                    break
                if payload is None:
                    yield ": keepalive\n\n"
                    continue
                yield sse(payload)
                if payload.get("stage") in TERMINAL_STAGES:
                    break
        except GeneratorExit:
            raise
        except Exception:
            logger.exception("chat %s: SSE stream error", message_id)
        finally:
            pubsub.close()

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
