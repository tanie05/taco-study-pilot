import os
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Config:
    # PostgreSQL (with the pgvector extension) holds everything: users,
    # workspaces, files, and the chunk embeddings used for retrieval.
    # Schema is managed by Alembic migrations (`flask --app app:create_app db upgrade`).
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "SQLALCHEMY_DATABASE_URI", "postgresql+psycopg://taco:taco_dev_pw@localhost:5433/taco"
    )
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Signs the login session cookie. MUST be set to a long random value in
    # any real deployment (anyone who knows it can forge a login); the
    # fallback only exists so local dev works out of the box.
    INSECURE_DEV_SECRET_KEY = "dev-only-insecure-secret-key"
    SECRET_KEY = os.getenv("SECRET_KEY", INSECURE_DEV_SECRET_KEY)
    # "development" allows the insecure fallback key above; anything else
    # (e.g. "production") refuses to start with it — see create_app().
    APP_ENV = os.getenv("APP_ENV", "development")
    # The one browser origin allowed to call the API (CORS + Origin check).
    FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")

    # Rate limits for the credential endpoints (Flask-Limiter syntax).
    # Counters live in Redis so they're shared across workers.
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    RATELIMIT_LOGIN = os.getenv("RATELIMIT_LOGIN", "10 per minute")
    RATELIMIT_SIGNUP = os.getenv("RATELIMIT_SIGNUP", "5 per minute")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"  # set true behind HTTPS
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 30  # 30 days

    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")  # Celery broker/result backend

    OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3:4b")  # local LLM used for chat/topics/flashcards
    EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
    EMBEDDING_DIM = 384  # bge-small-en-v1.5 output dimension; must match chunks.embedding vector(N) in the DB schema

    STORAGE_DIR = os.path.join(BASE_DIR, os.getenv("STORAGE_DIR", "storage"))  # uploaded PDFs live here

    # Ingestion / RAG tuning knobs.
    CHUNK_SIZE = 1000
    CHUNK_OVERLAP = 100
    # Bumped whenever chunking logic changes; part of each chunk's hash so a
    # new chunker re-embeds instead of silently mixing old and new chunks.
    CHUNKER_VERSION = "v1"
    RETRIEVAL_K = 5  # number of chunks retrieved per query
    # Chat memory: this many of the most recent turns (question + answer) are
    # replayed verbatim in the prompt; older turns are folded into a rolling
    # summary (see app/services/chat_history.py).
    CHAT_HISTORY_TURNS = int(os.getenv("CHAT_HISTORY_TURNS", "4"))
    # Topics/flashcards are switched off for now (roadmap step 12 re-enables
    # them). All the code stays in place; this one flag gates the blueprint,
    # the Celery topics phase, the SSE "topics" track and the /topics route.
    TOPICS_ENABLED = os.getenv("TOPICS_ENABLED", "false").lower() == "true"
    NUM_TOPICS = 8  # topics generated per workspace
    FLASHCARDS_PER_TOPIC = 15
