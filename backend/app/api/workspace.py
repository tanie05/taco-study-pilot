import json
import logging
import os
import shutil
import time

from flask import Blueprint, Response, g, jsonify

from config import Config
from app.extensions import db
from app.models import Topic, Workspace
from app.services.events import listen, open_subscription

workspace_bp = Blueprint("workspace", __name__)

logger = logging.getLogger(__name__)

TERMINAL_STAGES = {"ready", "failed"}
KEEPALIVE_SECONDS = 15
STREAM_MAX_SECONDS = 30 * 60  # a stream never stays open longer than this


def _get_owned_workspace(workspace_id):
    """Look up a workspace and verify it belongs to the caller. Returns
    None (not the workspace) on any mismatch — callers should respond 404
    either way so a wrong/guessed id doesn't reveal whether it exists."""
    workspace = db.session.get(Workspace, workspace_id)
    if workspace is None or workspace.user_id != g.current_user.id:
        return None
    return workspace


@workspace_bp.route("/workspace/mine", methods=["GET"])
def get_mine():
    """Returns the caller's single workspace, if any — used by the
    frontend on load to restore state across reloads via the login
    session instead of always starting at the upload screen."""
    workspace = Workspace.query.filter_by(user_id=g.current_user.id).first()
    if workspace is None:
        return jsonify({"error": "No workspace"}), 404
    return jsonify(workspace.to_dict())


@workspace_bp.route("/workspace/<workspace_id>/status", methods=["GET"])
def get_status(workspace_id):
    """One-off status check (status: processing -> ready or failed). The
    frontend now uses GET /workspace/<id>/events for live updates instead
    of polling this in a loop."""
    workspace = _get_owned_workspace(workspace_id)
    if workspace is None:
        return jsonify({"error": "Workspace not found"}), 404
    return jsonify(workspace.to_dict())


@workspace_bp.route("/workspace/<workspace_id>", methods=["DELETE"])
def delete_workspace(workspace_id):
    """Permanently delete a workspace: uploaded files on disk and DB rows.
    ResourceFile/Topic/Flashcard cascade via the ORM relationships, and
    chunks (the vectors) via ON DELETE CASCADE in the database."""
    workspace = _get_owned_workspace(workspace_id)
    if workspace is None:
        return jsonify({"error": "Workspace not found"}), 404
    if workspace.status == "processing":
        # The in-flight Celery task holds a reference to this workspace_id
        # and would otherwise keep writing to rows/vectors being deleted
        # out from under it.
        return jsonify({"error": "Cannot delete while processing"}), 409

    workspace_dir = os.path.join(Config.STORAGE_DIR, workspace_id)
    shutil.rmtree(workspace_dir, ignore_errors=True)

    db.session.delete(workspace)
    db.session.commit()

    return jsonify({"status": "deleted"}), 200


def _sse_event(payload):
    return f"data: {json.dumps(payload)}\n\n"


@workspace_bp.route("/workspace/<workspace_id>/events", methods=["GET"])
def stream_events(workspace_id):
    """Server-Sent Events stream of ingestion progress. Event payloads
    carry a `track`:
      - "ingestion": whole workspace — queued -> extracting -> embedding ->
        ready/failed (gates chat availability).
      - "file": one file's status (payload also has file_id + filename).
      - "topics": only when the topics feature is enabled.

    Ordering matters: we subscribe to Redis FIRST, then read the current
    state from the database and replay it, then forward live events. An
    update published at any moment is either already in the DB read or
    queued on our subscription — it can't slip through the gap. (A live
    event may repeat one that was just replayed; stage updates are
    idempotent, so clients don't care.)

    The stream ends once every workspace-level track has reached a
    terminal stage, or after STREAM_MAX_SECONDS as a safety net."""
    # Ownership check happens here, before entering generate()'s streaming
    # closure — flask.g is only valid within this request context, and the
    # generator runs lazily once the response starts streaming.
    workspace = _get_owned_workspace(workspace_id)
    if workspace is None:
        return jsonify({"error": "Workspace not found"}), 404

    try:
        pubsub = open_subscription(workspace_id)
    except Exception:
        logger.exception("workspace %s: could not subscribe to events", workspace_id)
        return jsonify({"error": "Live updates are temporarily unavailable"}), 503

    try:
        db.session.refresh(workspace)  # state as of *after* subscribing
        initial_events = [
            {"track": "ingestion", "stage": workspace.stage or workspace.status, "message": workspace.stage_message, "error": workspace.error_message},
        ]
        if Config.TOPICS_ENABLED:
            initial_events.append(
                {"track": "topics", "stage": workspace.topics_stage, "message": workspace.topics_message, "error": workspace.topics_error}
            )
        # Workspace-level tracks that must finish before the stream closes.
        tracked = {e["track"] for e in initial_events}
        for f in workspace.files:
            initial_events.append(
                {"track": "file", "stage": f.status, "message": None, "error": f.error_message,
                 "file_id": f.id, "filename": f.filename}
            )
    except Exception:
        pubsub.close()
        raise

    def generate():
        terminal = set()
        deadline = time.monotonic() + STREAM_MAX_SECONDS
        try:
            for event in initial_events:
                yield _sse_event(event)
                if event["track"] in tracked and event["stage"] in TERMINAL_STAGES:
                    terminal.add(event["track"])
            if tracked <= terminal:
                return

            for payload in listen(pubsub, poll_timeout=KEEPALIVE_SECONDS):
                if time.monotonic() > deadline:
                    break
                if payload is None:
                    yield ": keepalive\n\n"
                    continue
                yield _sse_event(payload)
                if payload.get("track") in tracked and payload.get("stage") in TERMINAL_STAGES:
                    terminal.add(payload["track"])
                    if tracked <= terminal:
                        break
        except GeneratorExit:
            raise
        except Exception:
            logger.exception("workspace %s: SSE stream error", workspace_id)
        finally:
            pubsub.close()  # also runs when the client disconnects

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@workspace_bp.route("/workspace/<workspace_id>/topics", methods=["GET"])
def get_topics(workspace_id):
    """List the topics the LLM generated for this workspace once ingestion finished."""
    if not Config.TOPICS_ENABLED:
        return jsonify({"error": "Topics are disabled"}), 404
    workspace = _get_owned_workspace(workspace_id)
    if workspace is None:
        return jsonify({"error": "Workspace not found"}), 404
    topics = Topic.query.filter_by(workspace_id=workspace_id).all()
    return jsonify([t.to_dict() for t in topics])
