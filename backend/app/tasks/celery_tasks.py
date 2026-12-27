import logging
from functools import lru_cache

import redis
import requests
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.celery_app import celery_app
from config import Config
from app.extensions import db
from app.models import ChatMessage, Chunk, ResourceFile, Topic, Workspace
from app.services.chat_history import get_history, update_summary
from app.services.events import publish_chat_stage, publish_stage
from app.services.ingestion import chunk_text, embed_and_store, extract_text
from app.services.rag import answer_question
from app.services.topics import generate_topics

logger = logging.getLogger(__name__)

# Errors that say "the infrastructure hiccuped", not "this input is bad":
# worth retrying. Anything else (corrupt PDF, no text, model error) fails
# the file straight away — retrying wouldn't change the outcome.
TRANSIENT_ERRORS = (
    OperationalError,  # Postgres connection dropped / restarting
    redis.exceptions.ConnectionError,
    redis.exceptions.TimeoutError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)
MAX_RETRIES = 3
RETRY_BASE_SECONDS = 5  # waits 5s, 10s, 20s


@lru_cache(maxsize=1)
def _get_app():
    """One Flask app (and so one DB connection pool) per worker process,
    created lazily on the first task. Building a fresh app per task would
    open a new pool every time."""
    from app import create_app

    return create_app()


def _set_ingestion_stage(workspace, stage, message=None, error=None):
    """Persist the workspace-level stage (gates chat availability) and
    publish it over Redis pub/sub (live push to clients streaming
    GET /workspace/<id>/events)."""
    workspace.stage = stage
    workspace.stage_message = message
    db.session.commit()
    publish_stage(workspace.id, "ingestion", stage, message=message, error=error)


def _set_file_status(file, status, error=None):
    """Persist one file's status and publish it on the "file" track."""
    file.status = status
    file.error_message = error
    db.session.commit()
    publish_stage(
        file.workspace_id,
        "file",
        status,
        error=error,
        extra={"file_id": file.id, "filename": file.filename},
    )


def _set_topics_stage(workspace, stage, message=None, error=None):
    """Persist the topics-track stage. Independent of the ingestion track
    above — a topics failure never touches workspace.status/stage, so chat
    stays usable even if topic generation fails."""
    workspace.topics_stage = stage
    workspace.topics_message = message
    workspace.topics_error = error
    db.session.commit()
    publish_stage(workspace.id, "topics", stage, message=message, error=error)


def _ingest_file(workspace, file, position, total):
    """extract -> chunk -> embed -> store for a single file. Safe to run
    again after a crash or retry: embed_and_store skips chunks that are
    already stored."""
    _set_file_status(file, "extracting")
    try:
        text = extract_text(file.storage_path)
    except TRANSIENT_ERRORS:
        raise
    except Exception as exc:
        raise ValueError(f"Couldn't read this PDF — it may be corrupt or password-protected ({exc})") from exc
    chunks = chunk_text(text)
    logger.info("workspace %s: %s -> %d chunk(s)", workspace.id, file.filename, len(chunks))
    if not chunks:
        raise ValueError("No extractable text found in this file")

    _set_file_status(file, "embedding")
    _set_ingestion_stage(workspace, "embedding", f"Embedding {file.filename} ({position}/{total})...")
    embed_and_store(workspace.id, file.id, chunks)
    _set_file_status(file, "ready")


def _ingest_workspace(workspace):
    """Process every file that isn't finished yet (new, re-uploaded after a
    failure, or interrupted mid-run). Files already indexed are not touched, so adding a
    file costs only that file. One file failing doesn't stop the others;
    the workspace is usable as long as at least one file is ready."""
    files = ResourceFile.query.filter_by(workspace_id=workspace.id).order_by(ResourceFile.filename).all()
    # "failed" files stay failed until the user re-uploads them (which
    # resets them to "pending", see app/api/upload.py) — otherwise every
    # "add files" would re-run a file that is known to be broken.
    todo = [f for f in files if f.status not in ("ready", "failed")]
    if todo:
        _set_ingestion_stage(workspace, "extracting", f"Reading {len(todo)} file(s)...")

    for position, file in enumerate(todo, 1):
        try:
            _ingest_file(workspace, file, position, len(todo))
        except TRANSIENT_ERRORS:
            raise  # let process_workspace retry the whole run
        except Exception as exc:
            logger.exception("workspace %s: file %s failed", workspace.id, file.filename)
            db.session.rollback()
            _set_file_status(file, "failed", error=str(exc))

    db.session.expire_all()
    files = ResourceFile.query.filter_by(workspace_id=workspace.id).order_by(ResourceFile.filename).all()
    failed = [f for f in files if f.status == "failed"]
    if not any(f.status == "ready" for f in files):
        # Nothing is searchable, so there's nothing to chat with.
        raise ValueError(failed[0].error_message if failed else "No files to process")

    workspace.status = "ready"
    workspace.error_message = None
    db.session.commit()
    note = None
    if failed:
        note = f"{len(failed)} file(s) couldn't be processed: " + ", ".join(f.filename for f in failed)
    _set_ingestion_stage(workspace, "ready", note)


def _fail_workspace(workspace, exc):
    workspace.status = "failed"
    workspace.error_message = str(exc)
    db.session.commit()
    _set_ingestion_stage(workspace, "failed", error=str(exc))


def _generate_topics_phase(workspace):
    """Topics/flashcards (disabled unless TOPICS_ENABLED). Failure here
    never takes chat away."""
    try:
        _set_topics_stage(workspace, "generating", "Generating study topics...")
        # Sample a handful of stored chunks to keep the prompt short; the
        # full content is still searchable via chat.
        sample = list(
            db.session.scalars(
                select(Chunk.text).where(Chunk.workspace_id == workspace.id).order_by(Chunk.created_at).limit(20)
            )
        )
        topic_titles = generate_topics(workspace.id, sample)
        for title in topic_titles:
            db.session.add(Topic(workspace_id=workspace.id, title=title))
        db.session.commit()
        _set_topics_stage(workspace, "ready")
    except Exception as exc:
        logger.exception("workspace %s: topic generation failed", workspace.id)
        db.session.rollback()
        _set_topics_stage(workspace, "failed", error=str(exc))


@celery_app.task(
    name="process_workspace",
    bind=True,
    acks_late=True,  # if the worker dies mid-task the job is redelivered...
    reject_on_worker_lost=True,  # ...and that's safe because ingestion is idempotent
    max_retries=MAX_RETRIES,
)
def process_workspace(self, workspace_id):
    """Background job triggered by POST /upload and POST /workspace/<id>/files.

    Ingests each not-yet-ready file (see _ingest_workspace), publishing
    per-file and workspace-level progress. Transient infrastructure errors
    (DB/Redis/Ollama connection problems) are retried with exponential
    backoff up to MAX_RETRIES; everything else fails immediately.
    """
    # Worker runs in its own process, so it needs its own Flask/DB app context.
    app = _get_app()
    with app.app_context():
        workspace = db.session.get(Workspace, workspace_id)
        if workspace is None:
            logger.warning("process_workspace: workspace %s not found", workspace_id)
            return

        logger.info("process_workspace: starting ingestion for workspace %s", workspace_id)
        try:
            _ingest_workspace(workspace)
        except TRANSIENT_ERRORS as exc:
            db.session.rollback()
            attempt = self.request.retries
            if attempt < self.max_retries:
                delay = RETRY_BASE_SECONDS * 2**attempt
                logger.warning(
                    "workspace %s: transient error (%s), retry %d/%d in %ds",
                    workspace_id, exc, attempt + 1, self.max_retries, delay,
                )
                workspace = db.session.get(Workspace, workspace_id)
                _set_ingestion_stage(
                    workspace, workspace.stage,
                    f"Temporary problem, retrying ({attempt + 1}/{self.max_retries})...",
                )
                raise self.retry(exc=exc, countdown=delay)
            logger.exception("workspace %s: giving up after %d retries", workspace_id, self.max_retries)
            _fail_workspace(db.session.get(Workspace, workspace_id), exc)
            return
        except Exception as exc:
            logger.exception("workspace %s: ingestion failed", workspace_id)
            db.session.rollback()
            _fail_workspace(db.session.get(Workspace, workspace_id), exc)
            return

        logger.info("workspace %s: ingestion complete, status=ready (chat unlocked)", workspace_id)
        if Config.TOPICS_ENABLED:
            _generate_topics_phase(workspace)


CHAT_STAGE_MESSAGES = {
    "queued": "Waiting to start...",
    "retrieving": "Searching your documents...",
    "generating": "Writing an answer...",
}


def _set_chat_stage(chat, stage, error=None, extra=None):
    chat.status = stage
    chat.error_message = error
    db.session.commit()
    publish_chat_stage(chat.id, stage, message=CHAT_STAGE_MESSAGES.get(stage), error=error, extra=extra)


@celery_app.task(name="answer_chat_message")
def answer_chat_message(message_id):
    """Background job triggered by POST /chat. `message_id` is the assistant
    row; its parent is the user's question. Runs the RAG pipeline with the
    conversation's history and publishes each stage so
    GET /chat/<id>/events can stream it live."""
    app = _get_app()
    with app.app_context():
        chat = db.session.get(ChatMessage, message_id)
        if chat is None:
            logger.warning("answer_chat_message: message %s not found", message_id)
            return
        conversation_id = chat.conversation_id
        try:
            question = db.session.get(ChatMessage, chat.parent_id)
            workspace_id = chat.conversation.workspace_id
            # Only turns older than this question: a second question sent
            # while an earlier one is still running must not see it.
            history = get_history(conversation_id, before=question.created_at)
            result = answer_question(
                workspace_id,
                question.content,
                history=history["messages"],
                summary=history["summary"],
                on_stage=lambda stage: _set_chat_stage(chat, stage),
            )
            chat.content = result["answer"]
            chat.sources = result["sources"]
            _set_chat_stage(chat, "ready", extra={"answer": chat.content, "sources": chat.sources})
        except Exception:
            logger.exception("chat %s: failed to answer", message_id)
            db.session.rollback()
            chat = db.session.get(ChatMessage, message_id)
            _set_chat_stage(
                chat, "failed", error="The assistant is unavailable right now. Please try again in a moment."
            )
            return

        # After the answer is out, so the user never waits on it. A failure
        # here only means the summary lags behind until the next turn.
        try:
            update_summary(conversation_id)
        except Exception:
            logger.exception("chat %s: could not update conversation summary", message_id)
            db.session.rollback()
