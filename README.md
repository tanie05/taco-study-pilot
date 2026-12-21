# Taco Study Pilot

An AI study companion that turns your PDFs into a chatbot and flashcards.

## Features

- **Upload PDFs** — drop in your course materials to create a workspace.
- **Chat with your documents** — ask questions and get answers grounded in the uploaded PDFs (RAG-powered).
- **Auto-generated topics** — the app extracts key topics from your materials automatically.
- **Flashcards** — generate question/answer flashcards for any topic, on demand.
- **Accounts** — sign up with an email and password; each account gets its own private workspace.
- **Live progress updates** — track upload, ingestion, and topic-generation status in real time.

## Tech Stack

- **Backend:** Flask, Celery, SQLAlchemy + Alembic, PostgreSQL with pgvector (tables and vector search), Redis (Celery broker + live status over SSE)
- **Frontend:** React + Vite

## Getting Started

```bash
# Backend
cd backend
pip install -r requirements.txt
python run.py

# or, from the repo root, bring up everything the backend needs
# (Redis, Postgres, migrations, Ollama, Celery worker, Flask API) in one command:
./scripts/dev.sh

# Frontend
cd frontend
npm install
npm run dev
```

See `backend/.env.example` for required environment variables.

### Database

Postgres (with the pgvector extension) runs via `docker compose up -d postgres` on host port 5433 and holds
users, workspaces, files and chunk embeddings. The schema is managed by Alembic:

```bash
cd backend
flask --app app:create_app db upgrade                      # apply migrations
flask --app app:create_app db migrate -m "describe change"  # generate one after editing models.py
```

> Moving from the old SQLite + Qdrant setup? Existing data is not migrated — upload your PDFs again.
