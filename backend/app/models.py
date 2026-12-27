import uuid
from datetime import datetime, timezone

from pgvector.sqlalchemy import Vector
from sqlalchemy import Index, func

from app.extensions import db
from config import Config


def utcnow():
    return datetime.now(timezone.utc)


def gen_uuid():
    return str(uuid.uuid4())


class User(db.Model):
    """A registered account. Every user signs up with an email + password;
    there is no anonymous/guest access. password_hash is a salted hash
    (werkzeug), never the raw password."""

    __tablename__ = "users"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)

    # Emails are unique case-insensitively (the API lowercases them, this
    # makes the database enforce it too).
    __table_args__ = (Index("uq_users_email_lower", func.lower(email), unique=True),)

    # No cascade here — deleting a User isn't a supported flow yet, so we
    # don't want an accidental User delete to silently wipe workspaces.
    workspaces = db.relationship("Workspace", backref="user")

    def to_dict(self):
        return {"id": self.id, "email": self.email}


class Workspace(db.Model):
    """One upload session: a set of PDFs plus the topics generated from them.
    status moves processing -> ready (or failed) as the Celery task runs."""

    __tablename__ = "workspaces"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    user_id = db.Column(db.String(36), db.ForeignKey("users.id"), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="processing")
    # Ingestion pipeline stage: queued -> extracting -> embedding ->
    # ready/failed. This alone gates chat availability. Kept in sync with
    # the "ingestion" track published over pub/sub (see
    # app/services/events.py) so a client that connects late still sees the
    # current stage.
    stage = db.Column(db.String(30), nullable=False, default="queued")
    stage_message = db.Column(db.Text, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    # Topic/flashcard generation runs after ingestion and is tracked
    # independently: pending -> generating -> ready/failed. A topics
    # failure never touches `status`/`stage` above — chat stays usable
    # even if topic generation fails. Published as the "topics" track.
    topics_stage = db.Column(db.String(20), nullable=False, default="pending")
    topics_message = db.Column(db.Text, nullable=True)
    topics_error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)

    files = db.relationship("ResourceFile", backref="workspace", cascade="all, delete-orphan")
    topics = db.relationship("Topic", backref="workspace", cascade="all, delete-orphan")
    conversations = db.relationship("Conversation", backref="workspace", cascade="all, delete-orphan")

    def to_dict(self):
        return {
            "id": self.id,
            "status": self.status,
            "stage": self.stage,
            "stage_message": self.stage_message,
            "error_message": self.error_message,
            "topics_stage": self.topics_stage,
            "topics_message": self.topics_message,
            "topics_error": self.topics_error,
            "file_count": len(self.files),
            "files": [f.to_dict() for f in self.files],
            "created_at": self.created_at.isoformat(),
        }


class ResourceFile(db.Model):
    """A single uploaded PDF belonging to a workspace; storage_path points
    into Config.STORAGE_DIR on disk."""

    __tablename__ = "resource_files"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    workspace_id = db.Column(db.String(36), db.ForeignKey("workspaces.id"), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    storage_path = db.Column(db.String(500), nullable=False)
    # sha256 of the PDF bytes; lets later steps recognise a re-upload of the
    # same file (incremental ingestion).
    content_hash = db.Column(db.String(64), nullable=True)
    # Per-file ingestion state: pending -> extracting -> embedding -> ready,
    # or failed (with error_message). Only files that aren't "ready" are
    # (re)processed, so one bad PDF doesn't block the others and adding a
    # file never re-reads the files that are already indexed.
    status = db.Column(db.String(20), nullable=False, default="pending", server_default="pending")
    error_message = db.Column(db.Text, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "filename": self.filename,
            "status": self.status,
            "error_message": self.error_message,
        }


class Chunk(db.Model):
    """A text chunk of an uploaded file plus its embedding. This table is
    the vector store (pgvector). Rows disappear with their file/workspace
    via ON DELETE CASCADE, so no separate vector cleanup is ever needed.

    chunk_hash identifies "this text, chunked and embedded this way" (see
    app/services/ingestion.py:chunk_hash); UNIQUE(file_id, chunk_hash) is
    what makes ingestion idempotent."""

    __tablename__ = "chunks"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    workspace_id = db.Column(
        db.String(36), db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_id = db.Column(
        db.String(36), db.ForeignKey("resource_files.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index = db.Column(db.Integer, nullable=False)
    text = db.Column(db.Text, nullable=False)
    chunk_hash = db.Column(db.String(64), nullable=False)
    embedding_model = db.Column(db.String(100), nullable=False)
    embedding = db.Column(Vector(Config.EMBEDDING_DIM), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        db.UniqueConstraint("file_id", "chunk_hash", name="uq_chunks_file_hash"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class Topic(db.Model):
    """An LLM-generated study topic for a workspace. Flashcards are generated
    on demand from a topic (see app/services/topics.py) and cached in the
    flashcards table so repeat requests don't hit the LLM again."""

    __tablename__ = "topics"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    workspace_id = db.Column(db.String(36), db.ForeignKey("workspaces.id"), nullable=False)
    title = db.Column(db.String(255), nullable=False)

    flashcards = db.relationship("Flashcard", backref="topic", cascade="all, delete-orphan")

    def to_dict(self):
        return {"id": self.id, "title": self.title}


class Flashcard(db.Model):
    """A single question/answer flashcard generated for a topic."""

    __tablename__ = "flashcards"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    topic_id = db.Column(db.String(36), db.ForeignKey("topics.id"), nullable=False)
    question = db.Column(db.Text, nullable=False)
    answer = db.Column(db.Text, nullable=False)

    def to_dict(self):
        return {"question": self.question, "answer": self.answer}


class Conversation(db.Model):
    """One chat thread inside a workspace (like one entry in ChatGPT's
    sidebar). A workspace can hold many. `summary` is a rolling LLM summary
    of the older turns and `summary_through` is the created_at of the last
    message it covers; turns newer than that are replayed verbatim in the
    prompt (see app/services/chat_history.py)."""

    __tablename__ = "conversations"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    workspace_id = db.Column(
        db.String(36), db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = db.Column(db.String(120), nullable=True)
    summary = db.Column(db.Text, nullable=True)
    summary_through = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    messages = db.relationship(
        "ChatMessage", backref="conversation", cascade="all, delete-orphan", order_by="ChatMessage.created_at"
    )

    def to_dict(self):
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "title": self.title,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class ChatMessage(db.Model):
    """One message of a conversation: role "user" (the question) or
    "assistant" (the answer). A question creates both rows at once. The user
    row is already status "ready"; the assistant row is answered
    asynchronously by a Celery task and moves queued -> retrieving ->
    generating -> ready/failed, with `content` and `sources` filled in at
    the end. `parent_id` links an assistant row to the user message it
    answers. The row is the source of truth for clients that connect late;
    live progress is also pushed over Redis pub/sub (see
    app/services/events.py), keyed by the assistant message id."""

    __tablename__ = "chat_messages"

    id = db.Column(db.String(36), primary_key=True, default=gen_uuid)
    conversation_id = db.Column(
        db.String(36), db.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    parent_id = db.Column(db.String(36), db.ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=True)
    role = db.Column(db.String(20), nullable=False)  # "user" | "assistant"
    content = db.Column(db.Text, nullable=True)  # NULL for an assistant row until it is answered
    status = db.Column(db.String(20), nullable=False, default="ready")
    sources = db.Column(db.JSON, nullable=True)  # assistant rows only: the chunks the answer was based on
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_chat_messages_conversation_created", "conversation_id", "created_at"),)

    def to_dict(self):
        return {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "parent_id": self.parent_id,
            "role": self.role,
            "content": self.content,
            "status": self.status,
            "sources": self.sources,
            "error": self.error_message,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
