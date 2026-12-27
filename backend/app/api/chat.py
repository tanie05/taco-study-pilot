import json
import logging
import time
from datetime import datetime, timedelta

from flask import Blueprint, Response, g, jsonify, request

from app.extensions import db
from app.models import ChatMessage, Conversation, Workspace, gen_uuid, utcnow
from app.services.events import listen, open_chat_subscription
from app.tasks.celery_tasks import answer_chat_message

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)

MAX_MESSAGE_CHARS = 2000
TERMINAL_STAGES = {"ready", "failed"}
KEEPALIVE_SECONDS = 15
STREAM_MAX_SECONDS = 5 * 60
TITLE_MAX_CHARS = 60
HISTORY_DEFAULT_LIMIT = 50
HISTORY_MAX_LIMIT = 200


def _title_from(message):
    text = " ".join(message.split())
    return text if len(text) <= TITLE_MAX_CHARS else text[: TITLE_MAX_CHARS - 1].rstrip() + "…"


@chat_bp.route("/chat", methods=["POST"])
def chat():
    """Ask a question. Returns 202 immediately with a message_id (the
    assistant message that will hold the answer); the answer is produced by
    a Celery worker (RAG, see app/services/rag.py). Follow progress via
    GET /chat/<message_id>/events (SSE) or fetch the result with
    GET /chat/<message_id>.
    Body: {workspace_id, message, conversation_id?}. Without a
    conversation_id a new conversation is started."""
    data = request.get_json(silent=True) or {}
    workspace_id = data.get("workspace_id")
    message = data.get("message")
    conversation_id = data.get("conversation_id")

    if not workspace_id or not isinstance(message, str) or not message.strip():
        return jsonify({"error": "workspace_id and message are required"}), 400
    if conversation_id is not None and not isinstance(conversation_id, str):
        return jsonify({"error": "conversation_id must be a string"}), 400
    message = message.strip()
    if len(message) > MAX_MESSAGE_CHARS:
        return jsonify({"error": f"Message is too long (max {MAX_MESSAGE_CHARS} characters)"}), 400

    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None or workspace.user_id != g.current_user.id:
        return jsonify({"error": "Workspace not found"}), 404
    if workspace.status != "ready":
        return jsonify({"error": f"Workspace is not ready (status: {workspace.status})"}), 409

    if conversation_id:
        conversation = db.session.get(Conversation, conversation_id)
        if conversation is None or conversation.workspace_id != workspace.id:
            return jsonify({"error": "Conversation not found"}), 404
    else:
        conversation = Conversation(workspace_id=workspace.id, title=_title_from(message))
        db.session.add(conversation)

    # Both rows are created now. The question is stamped 1ms before the
    # answer so ordering by created_at always reads user -> assistant.
    now = utcnow()
    user_message = ChatMessage(
        id=gen_uuid(), conversation=conversation, role="user", content=message, status="ready", created_at=now
    )
    assistant_message = ChatMessage(
        id=gen_uuid(),
        conversation=conversation,
        parent_id=user_message.id,
        role="assistant",
        status="queued",
        created_at=now + timedelta(milliseconds=1),
    )
    conversation.updated_at = now
    db.session.add_all([user_message, assistant_message])
    db.session.commit()

    try:
        answer_chat_message.delay(assistant_message.id)
    except Exception:
        logger.exception("chat: could not enqueue message %s", assistant_message.id)
        assistant_message.status = "failed"
        assistant_message.error_message = "The assistant is unavailable right now. Please try again in a moment."
        db.session.commit()
        return jsonify({"error": assistant_message.error_message}), 503

    return (
        jsonify(
            {
                "message_id": assistant_message.id,
                "user_message_id": user_message.id,
                "conversation_id": conversation.id,
                "status": assistant_message.status,
            }
        ),
        202,
    )


def _get_owned_conversation(conversation_id):
    conversation = db.session.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace.user_id != g.current_user.id:
        return None
    return conversation


@chat_bp.route("/conversations", methods=["GET"])
def list_conversations():
    """A workspace's conversations, most recently active first."""
    workspace_id = request.args.get("workspace_id")
    if not workspace_id:
        return jsonify({"error": "workspace_id is required"}), 400
    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None or workspace.user_id != g.current_user.id:
        return jsonify({"error": "Workspace not found"}), 404

    conversations = db.session.scalars(
        db.select(Conversation)
        .where(Conversation.workspace_id == workspace.id)
        .order_by(Conversation.updated_at.desc())
    ).all()
    return jsonify({"conversations": [c.to_dict() for c in conversations]})


@chat_bp.route("/conversations/<conversation_id>/messages", methods=["GET"])
def list_conversation_messages(conversation_id):
    """Messages of one conversation, oldest first. Returns the newest
    `limit` (default 50); pass `before` (an ISO timestamp, e.g. the first
    message's created_at) to load the page before that. Includes unfinished
    assistant messages: open /chat/<id>/events to follow one to the end."""
    conversation = _get_owned_conversation(conversation_id)
    if conversation is None:
        return jsonify({"error": "Conversation not found"}), 404

    try:
        limit = min(max(int(request.args.get("limit", HISTORY_DEFAULT_LIMIT)), 1), HISTORY_MAX_LIMIT)
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400

    stmt = db.select(ChatMessage).where(ChatMessage.conversation_id == conversation.id)
    before = request.args.get("before")
    if before:
        try:
            before_dt = datetime.fromisoformat(before)
        except ValueError:
            return jsonify({"error": "before must be an ISO timestamp"}), 400
        if before_dt.tzinfo is None:
            return jsonify({"error": "before must include a timezone offset"}), 400
        stmt = stmt.where(ChatMessage.created_at < before_dt)

    rows = db.session.scalars(stmt.order_by(ChatMessage.created_at.desc()).limit(limit)).all()
    rows.reverse()
    return jsonify({"conversation": conversation.to_dict(), "messages": [m.to_dict() for m in rows]})


def _get_owned_message(message_id):
    """An assistant message the current user owns (via its conversation's
    workspace). User-role rows have no answer or event stream, so they 404."""
    chat_message = db.session.get(ChatMessage, message_id)
    if (
        chat_message is None
        or chat_message.role != "assistant"
        or chat_message.conversation.workspace.user_id != g.current_user.id
    ):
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
        event.update(answer=chat_message.content, sources=chat_message.sources)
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
