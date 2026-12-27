# Taco Study Pilot — Product & Technical Documentation

> "Explain taco-study-pilot to me." This is the long answer.
> Part 1 covers the product (what and why). Part 2 covers the architecture. Part 3 covers how to run, operate and extend it.
> Everything here was written from the code as it stands on `master`. Where the code and the original plan differ, both are noted.

---

## Table of contents

**Part 1 — Product**
1. [The one-minute pitch](#1-the-one-minute-pitch)
2. [Who it's for and the problem it solves](#2-who-its-for-and-the-problem-it-solves)
3. [User journey](#3-user-journey)
4. [Feature status](#4-feature-status)
5. [Product rules and constraints](#5-product-rules-and-constraints)
6. [Roadmap: original vision vs. today](#6-roadmap-original-vision-vs-today)

**Part 2 — Technical architecture**
7. [System overview](#7-system-overview)
8. [Tech stack](#8-tech-stack)
9. [Repository layout](#9-repository-layout)
10. [Data model](#10-data-model)
11. [The ingestion pipeline](#11-the-ingestion-pipeline-upload--searchable)
12. [The RAG chat flow](#12-the-rag-chat-flow-question--grounded-answer)
13. [Live progress: SSE over Redis pub/sub](#13-live-progress-sse-over-redis-pubsub)
14. [Authentication and security](#14-authentication-and-security)
15. [API reference](#15-api-reference)
16. [Frontend architecture](#16-frontend-architecture)
17. [Topics and flashcards (feature-flagged off)](#17-topics-and-flashcards-feature-flagged-off)
18. [Reliability design](#18-reliability-design)

**Part 3 — Running and extending**
19. [Configuration reference](#19-configuration-reference)
20. [Running locally](#20-running-locally)
21. [Operations and troubleshooting](#21-operations-and-troubleshooting)
22. [Known limitations and gaps](#22-known-limitations-and-gaps)
23. [Where to extend next](#23-where-to-extend-next)

---

# Part 1 — Product

## 1. The one-minute pitch

**Taco Study Pilot** is an AI study companion. You upload your course PDFs (lecture notes, textbooks, papers). It reads and indexes them, and you can then **ask questions in plain English and get answers grounded in your own material**. Answers come only from your documents, not from the model's general knowledge. A second feature generates **study topics and flashcards** from the same material. That feature is built but currently switched off.

It runs fully locally. The LLM is served by **Ollama** on your machine, embeddings are computed on your CPU, and your documents live in your own Postgres. Nothing is sent to a third-party AI API.

The mascot and brand is "taco": the assistant introduces itself as *"Hi, I am taco, your AI study assistant."*

## 2. Who it's for and the problem it solves

**Target user:** a student or self-learner preparing for an exam or an interview. They have a pile of PDFs and limited time.

**Problems today:**
- Searching through 300 pages of notes for one definition is slow.
- General chatbots (ChatGPT etc.) don't know *your* course material. They may confidently answer from outside it, which is risky when you're studying exactly what *your* professor said.
- Making flashcards by hand is tedious.

**What taco does differently:**
| Need | How taco addresses it |
|---|---|
| "Find it in my notes" | Semantic (meaning-based) search over your uploaded PDFs, not keyword matching |
| "Don't make things up" | The model is instructed to answer *only* from retrieved passages and to say "I don't have enough information…" otherwise |
| "I need to review, not just look up" | Auto-generated topics → on-demand flashcards (flagged off for now) |
| "My notes are private" | Local LLM, local embeddings, per-user accounts, strict ownership checks on every resource |

## 3. User journey

```
Sign up / Log in
      │
      ▼
 No workspace yet? ──► Upload screen: "Upload study materials and I'll help with the prep"
      │                       │ drag & drop / attach PDFs → "Upload & Start"
      │                       ▼
      │               Loading screen with live status text
      │               ("Reading 3 file(s)..." → "Embedding notes.pdf (2/3)..." → ready)
      │                       │
      ▼                       ▼
 Chat screen  ◄───────────────┘   (chat unlocks as soon as ingestion is ready)
   • Ask questions, get answers grounded in the PDFs
   • Sidebar → "⋯" menu on the workspace card:
        - Add files  (more PDFs join the same workspace; only new ones are processed)
        - Delete workspace (permanent: files, vectors, everything)
   • Reload the page → you land back in your workspace (state restored from the session)
```

Details worth knowing:
- **One workspace per account.** A workspace is the unit of knowledge: a bag of PDFs plus the embeddings derived from them. To start fresh you delete it.
- **Reloading is safe.** On load the app asks the backend "do I already have a workspace?" and resumes in the right state (loading, ready, or failed).
- **Partial failure is tolerated.** If you upload 5 PDFs and 1 is corrupt, the other 4 are indexed and chat works. The workspace shows a note naming the file that failed.
- **Duplicates are detected.** Re-uploading an identical file (same bytes) is silently skipped. Re-uploading a file that previously *failed* is treated as "retry".

## 4. Feature status

| Feature | Status | Notes |
|---|---|---|
| Email + password accounts | **Live** | Signed-cookie sessions, rate-limited, CSRF-hardened |
| PDF upload (multi-file, drag & drop) | **Live** | PDF only |
| Background ingestion with live progress | **Live** | Celery worker, SSE progress stream, per-file status |
| Add files to an existing workspace | **Live** | Incremental, only new files are embedded |
| Delete workspace | **Live** | Cascades to files on disk, DB rows, vectors |
| RAG chat (single turn) | **Live** | Top-5 chunk retrieval → local LLM |
| Source citations returned by API | **Live in API, not shown in UI** | `/chat` returns `sources`; `ChatWindow` currently renders only `answer` |
| Topic extraction | **Built, disabled** | `TOPICS_ENABLED=false` |
| Flashcard generation | **Built, disabled** | Same flag (plus `VITE_TOPICS_ENABLED` on the frontend) |
| Conversation history / multi-turn | Not built | Each question is answered independently |
| Streaming (token-by-token) responses | Not built | Full response returned at once |
| Other file types (DOCX, PPTX, URLs…) | Not built | |
| Mock interview / assessment agent | Not built | In the original plan |
| Hosted deployment | Not built | Currently local-dev oriented |

## 5. Product rules and constraints

These are deliberate behaviours enforced by the backend, not accidents:

1. **Login required for everything** except sign-up/login/logout/me. There is no guest mode.
2. **One workspace per user.** `POST /upload` returns `409` (with the existing `workspace_id`) if you already own one.
3. **Only PDFs.** Non-PDF files are filtered out; if none remain the request fails with `400`.
4. **Passwords:** 8–128 characters. Emails are case-insensitive and unique.
5. **Chat messages:** non-empty, max 2,000 characters.
6. **No edits while busy.** You cannot add files to, or delete, a workspace that is `processing` (`409`).
7. **Chat requires `ready`.** If ingestion is still running (or failed) chat returns `409`.
8. **Ownership is hidden.** Touching someone else's workspace returns `404`, never `403`. A wrong ID and a forbidden ID look identical, so IDs can't be probed.

## 6. Roadmap: original vision vs. today

The repo root contains `phases introduction.pdf` plus per-phase PDFs describing the original plan. The implementation has diverged in several deliberate ways:

| Area | Original plan (phases PDFs) | What's actually built |
|---|---|---|
| Backend framework | FastAPI | **Flask** (+ blueprints) |
| Auth | JWT login/signup | **Server-side session cookie** (Flask signed session) |
| Vector DB | Qdrant (separate service) | **pgvector inside Postgres** (one fewer service; chunks cascade-delete with their file) |
| Workspace mutability | Immutable after creation ("no adding files later in MVP") | **Mutable**: add files, delete workspace |
| File types | PDF, DOCX, PPTX, TXT, MD, CSV, URLs | PDF only |
| Topics (Phase 2) / Flashcards (Phase 3) | Core MVP | Built, **feature-flagged off** |
| Chat (Phase 4) | Multi-conversation, history, WebSocket streaming | Single-turn, request/response |
| Assessment agent (Phase 5) | LangGraph mock interviewer | Not started |
| Deployment (Phase 6) | Vercel + Render/Railway + Neon + Qdrant Cloud + Groq/Gemini | Local-only (Docker for Redis/Postgres; Ollama for the LLM) |

So the project today is **Phases 1–3 largely done (with changes), Phase 4 partially (basic RAG chat), Phases 5–6 not started.**

---

# Part 2 — Technical architecture

## 7. System overview

```
┌────────────────────┐     HTTPS/JSON + SSE      ┌────────────────────────┐
│  React + Vite SPA  │ ───────────────────────►  │   Flask API (:5001)    │
│  (:5173)           │ ◄───────────────────────  │  blueprints: auth,     │
│  axios, EventSource│   session cookie (CORS    │  upload, workspace,    │
└────────────────────┘   with credentials)       │  chat, (topics)        │
                                                 └──┬───────┬──────────┬──┘
                                                    │       │          │
                              enqueue task          │       │ SQL      │ vector search + LLM call
                         (process_workspace.delay)  │       │          │ (in-request, synchronous)
                                                    ▼       ▼          ▼
                                            ┌─────────┐ ┌──────────────────┐   ┌──────────────┐
                                            │  Redis  │ │ PostgreSQL 16 +  │   │ Ollama       │
                                            │ broker, │ │ pgvector         │   │ (qwen3:4b)   │
                                            │ pub/sub,│ │ users, workspaces│   │ local LLM    │
                                            │ rate-   │ │ files, chunks +  │   └──────────────┘
                                            │ limits  │ │ embeddings       │          ▲
                                            └────┬────┘ └──────────────────┘          │
                                                 │ task                ▲              │ (topics/flashcards only,
                                                 ▼                     │ writes       │  when enabled)
                                            ┌────────────────────────┐ │              │
                                            │   Celery worker        │─┘──────────────┘
                                            │ extract → chunk →      │
                                            │ embed (bge-small, CPU) │
                                            │ → store; publish       │
                                            │ progress to Redis      │
                                            └────────────────────────┘
                                          PDFs on disk: backend/storage/<workspace_id>/
```

Redis plays **three** roles:
1. **Celery broker/result backend** (job queue for ingestion)
2. **Pub/sub bus** for live progress events (worker → API → browser)
3. **Rate-limit counter store** (shared across API workers)

Postgres is the **single source of truth**: relational data *and* vectors.

## 8. Tech stack

| Layer | Technology | Why it's here |
|---|---|---|
| Frontend | React 19, Vite 8, axios, oxlint | Fast dev loop; plain React state (no router, no state library) |
| API | Flask 3, Flask-CORS, Flask-Limiter | Simple, blueprint-per-feature |
| ORM / migrations | Flask-SQLAlchemy, Alembic (Flask-Migrate) | Schema versioned in `backend/migrations` |
| Database | PostgreSQL 16 + **pgvector** (`pgvector/pgvector:pg16` image) | Relational data and vector similarity in one DB |
| Background jobs | Celery 5.4 + Redis | Ingestion can take minutes; must not block HTTP |
| PDF parsing | `pypdf` | Text extraction |
| Chunking | `langchain-text-splitters` (`RecursiveCharacterTextSplitter`) | 1000-char chunks, 100 overlap |
| Embeddings | `BAAI/bge-small-en-v1.5` via `langchain-huggingface` / sentence-transformers | 384-dim, 33M params, runs on CPU |
| LLM | **Ollama** `qwen3:4b` via `langchain-ollama`, temperature 0 | Local, private, deterministic |
| Live updates | Server-Sent Events + Redis pub/sub | One-way push, simpler than WebSockets |

## 9. Repository layout

```
taco-study-pilot/
├── README.md                     Quick-start and feature summary
├── docker-compose.yml            Redis (host :6380) + Postgres/pgvector (host :5433)
├── docker/postgres-init/         01-enable-pgvector.sql — CREATE EXTENSION vector on first boot
├── scripts/dev.sh                One-command launcher (compose, Ollama, migrate, Celery, Flask)
├── docs/                         This documentation (+ docs/superpowers specs/plans placeholders)
├── backend/
│   ├── run.py                    Dev-server entry (port 5001, threaded for SSE, runs startup checks)
│   ├── config.py                 All settings, env-driven (single Config class)
│   ├── Procfile                  web: python run.py / worker: celery ...
│   ├── requirements.txt
│   ├── .env.example
│   ├── app/
│   │   ├── __init__.py           create_app() factory: config, CORS, blueprints, auth hooks
│   │   ├── extensions.py         db, migrate, limiter singletons
│   │   ├── models.py             User, Workspace, ResourceFile, Chunk, Topic, Flashcard
│   │   ├── celery_app.py         Celery instance + worker-startup health log
│   │   ├── api/                  HTTP layer (thin): auth, upload, workspace, chat, topics
│   │   ├── services/             Business logic: auth, ingestion, embeddings, rag, llm, events, topics
│   │   └── tasks/celery_tasks.py The process_workspace ingestion job
│   ├── migrations/               Alembic (initial schema + per-file status)
│   ├── scripts/check_services.py Preflight health check for Redis/Postgres/Ollama/Celery
│   └── storage/                  Uploaded PDFs (created at runtime; <workspace_id>/<hash12>_<name>.pdf)
└── frontend/
    └── src/
        ├── App.jsx               Auth gate + StudyApp state machine
        ├── features.js           VITE_TOPICS_ENABLED flag
        ├── services/api.js       The only file that talks to the backend (axios + EventSource)
        ├── pages/                AuthPage, ChatPage, FlashcardsPage
        └── components/           Sidebar, ChatWindow, UploadDropzone, AddFilesModal,
                                  ConfirmDialog, FlashcardViewer, TopicSidebar
```

Layering rule of thumb: **`api/` parses requests and checks ownership → `services/` holds logic → `models.py` is data.** Celery tasks call the same services.

## 10. Data model

Six tables. All primary keys are UUID strings (36 chars).

```
users ──< workspaces ──< resource_files ──< chunks (vector store)
              │
              └──< topics ──< flashcards
```

| Table | Key columns | Notes |
|---|---|---|
| **users** | `email` (unique, case-insensitive index on `lower(email)`), `password_hash` | Salted werkzeug hash; never the raw password |
| **workspaces** | `user_id`, `status`, `stage`, `stage_message`, `error_message`, `topics_stage/_message/_error` | See "Two independent state machines" below |
| **resource_files** | `workspace_id`, `filename`, `storage_path`, `content_hash` (sha256), `status`, `error_message` | Per-file ingestion state |
| **chunks** | `workspace_id`, `file_id`, `chunk_index`, `text`, `chunk_hash`, `embedding_model`, `embedding vector(384)` | The vector store. `ON DELETE CASCADE` from both workspace and file |
| **topics** | `workspace_id`, `title` | LLM-generated (flagged off) |
| **flashcards** | `topic_id`, `question`, `answer` | Cached after first generation (flagged off) |

**Vector index:** `chunks.embedding` has an **HNSW** index (`m=16, ef_construction=64`, cosine ops). Queries use cosine distance.

**Idempotency key:** `UNIQUE(file_id, chunk_hash)`. `chunk_hash = sha256(embedding_model | chunker_version | text)`. This gives:
- Re-running ingestion never duplicates chunks.
- Changing the embedding model *or* `CHUNKER_VERSION` produces different hashes, so content is re-embedded instead of mixing old and new vectors in one index.

### Status state machines

**Per file** (`resource_files.status`):
```
pending → extracting → embedding → ready
                          └────────→ failed   (with error_message)
```
**Per workspace** (`workspaces.status` is the coarse gate for chat; `stage` is the fine-grained progress):
```
status: processing → ready | failed
stage:  queued → extracting → embedding → ready | failed
```
A workspace becomes `ready` if **at least one** file is `ready`. It fails only when nothing is searchable.

**Topics track** (independent; `workspaces.topics_stage`):
```
pending → generating → ready | failed
```
A topics failure **never** touches `status`/`stage`. Chat stays usable.

## 11. The ingestion pipeline (upload → searchable)

### Step A: HTTP request (`POST /upload` or `POST /workspace/<id>/files`)
Code: [backend/app/api/upload.py](../backend/app/api/upload.py)

1. Enforce one workspace per user (upload only), filter to `.pdf`.
2. For each PDF: read bytes → **sha256**. If the hash already exists in the workspace, skip it (or reset it to `pending` if it previously `failed`).
3. Save to `storage/<workspace_id>/<first12ofhash>_<secure_filename>`. Prefixing with the hash means two different files with the same name can't overwrite each other.
4. Insert `ResourceFile` rows, commit, then `process_workspace.delay(workspace_id)`.
5. Return immediately: `{workspace_id, status: "processing"}`. The browser then opens the SSE stream.

When adding files, any existing topics are deleted (one-by-one so the ORM cascade also removes flashcards) because they'd be stale relative to the new combined content. Workspace stage fields are reset to `queued`.

### Step B: Celery task `process_workspace`
Code: [backend/app/tasks/celery_tasks.py](../backend/app/tasks/celery_tasks.py)

```
process_workspace(workspace_id)
  └─ _ingest_workspace
       todo = files whose status not in (ready, failed)
       for each file:
          extracting → pypdf text → RecursiveCharacterTextSplitter(1000/100)
          embedding  → skip chunks already stored (by hash) → bge-small embeddings (CPU)
                     → INSERT ... ON CONFLICT DO NOTHING into chunks
          ready      (or failed with a human-readable error, others continue)
       if no file is ready → fail the workspace
       else workspace.status = ready; stage = ready (with a note listing any failed files)
  └─ if TOPICS_ENABLED: _generate_topics_phase (never affects chat)
```

Each state change is **both** written to Postgres **and** published to Redis (see §13).

Edge cases handled:
- PDFs with zero extractable text (scanned images) → file fails with *"No extractable text found in this file"*. There is no OCR.
- Corrupt or password-protected PDFs → *"Couldn't read this PDF…"*.
- Repeated paragraphs within a file are de-duplicated by hash.
- A worker has one Flask app (and DB pool) per process, cached with `lru_cache`.

### Step C: Retries and crash safety
- **Transient errors** (Postgres `OperationalError`, Redis connection/timeouts, `requests` connection/timeouts) → task retries with exponential backoff **5s, 10s, 20s** (max 3). The UI shows *"Temporary problem, retrying (1/3)…"*.
- **Permanent errors** (bad PDF, etc.) fail immediately: retrying wouldn't help.
- `acks_late=True` + `reject_on_worker_lost=True`: if the worker is killed mid-task the job is redelivered. This is safe *because ingestion is idempotent*.

## 12. The RAG chat flow (question → grounded answer)

Code: [backend/app/api/chat.py](../backend/app/api/chat.py), [backend/app/services/rag.py](../backend/app/services/rag.py)

```
POST /chat {workspace_id, message}
  1. validate (non-empty, ≤ 2000 chars), ownership check (404), status == ready (409)
  2. embed the question with the same bge-small model
  3. SET LOCAL hnsw.iterative_scan = strict_order
  4. SELECT chunk text, index, filename
       FROM chunks JOIN resource_files
      WHERE chunks.workspace_id = :ws
      ORDER BY embedding <=> :query_vec        -- cosine distance
      LIMIT 5
  5. Build prompt: "Based on the following documents… answer: {q}\n Documents: - {chunk}…
                    use only the information from these documents; otherwise say
                    'I don't have enough information…'"
  6. ChatOllama(qwen3:4b, temperature=0).invoke([system, human])
  7. return {answer, sources: [{filename, chunk_index, text}, …]}
```

Design points:
- **Workspace isolation is in the SQL `WHERE`**: a user can only ever retrieve their own workspace's chunks.
- **Why `iterative_scan`?** The HNSW index is scanned first and the workspace filter applied afterwards. Without iterative scanning, a workspace that owns a small share of all chunks could get fewer than *k* results back. This makes the behaviour explicit instead of relying on the server default.
- **Grounding** comes from prompt instructions plus temperature 0. It's a soft guarantee (prompting), not a hard one.
- **Stateless:** no conversation history is sent. "What about the second one?" won't work.
- **Failures** (Ollama down, etc.) are logged server-side and returned as a `502` with a friendly message, so internals aren't leaked.

## 13. Live progress: SSE over Redis pub/sub

Code: [backend/app/services/events.py](../backend/app/services/events.py), `stream_events` in [backend/app/api/workspace.py](../backend/app/api/workspace.py)

The problem: ingestion happens in a *different process* (Celery) from the one holding the browser's connection (Flask). They need a channel.

- **Channel:** `workspace:<id>:events` on Redis.
- **Event shape:** `{track, stage, message, error, [file_id, filename]}`
- **Tracks:** `ingestion` (whole workspace), `file` (one file), `topics` (only if enabled).
- **Endpoint:** `GET /workspace/<id>/events` → `text/event-stream`.

**Race-free ordering** (the clever bit): the endpoint does
1. **Subscribe** to Redis first,
2. **then** read the current state from Postgres and replay it,
3. **then** forward live events.

Any update lands either in the DB read or in the already-open subscription. It can't fall in the gap. A duplicate is possible but harmless because stage updates are idempotent.

Other behaviours:
- The Postgres columns remain the **source of truth**. Pub/sub is a convenience for live push. `publish_stage` never raises, so a Redis hiccup can't fail ingestion.
- Keepalive comment (`: keepalive`) every 15s so proxies don't drop idle connections. `X-Accel-Buffering: no` disables nginx buffering.
- Stream closes when every tracked track reaches `ready`/`failed`, or after a 30-minute safety cap.
- Ownership is verified *before* the generator starts (Flask's `g` isn't valid inside a lazily-run streaming generator).
- Dev server runs `threaded=True` so open SSE connections don't block other requests.

## 14. Authentication and security

Code: [backend/app/services/auth.py](../backend/app/services/auth.py), [backend/app/api/auth.py](../backend/app/api/auth.py)

**Session model.** On login the server stores `user_id` in Flask's signed session cookie (30-day lifetime, `HttpOnly`, `SameSite=Lax`, `Secure` when `SESSION_COOKIE_SECURE=true`). `login_user` calls `session.clear()` first so no pre-login session data carries over (session-fixation hygiene).

**Request pipeline** (two `before_request` hooks, in order):
1. `check_origin`: for state-changing methods, if an `Origin` header is present it must equal `FRONTEND_ORIGIN`, else `403`. This is CSRF defence in depth on top of `SameSite=Lax`. Requests with no `Origin` (curl, server-to-server) pass.
2. `require_login`: loads `g.current_user` from the session; `401` for everything except `PUBLIC_ENDPOINTS` (`signup`, `login`, `logout`, `me`) and CORS `OPTIONS` preflights.

**Hardening checklist already in the code:**
| Concern | Mitigation |
|---|---|
| Brute force | Flask-Limiter on login (10/min) and signup (5/min), per IP, counted in Redis; friendly `429` JSON |
| User enumeration via timing | Login always runs a password hash check (against a dummy hash if the email is unknown) |
| User enumeration via errors | Single message "Invalid email or password" for both cases |
| Duplicate-email races | Unique index on `lower(email)` + `IntegrityError` → clean `409` |
| Insecure secret in prod | `create_app()` refuses to boot if `SECRET_KEY` is the dev default while `APP_ENV != development` |
| CORS | Single explicit origin + `supports_credentials` (never `*`) |
| IDOR / ID probing | Every workspace/topic lookup checks `user_id`; mismatches return `404`, same as missing |
| Path traversal in uploads | `secure_filename` + hash-prefixed storage names |
| Deleting a workspace mid-ingest | Blocked (`409`) so the worker doesn't write into rows being deleted |
| Stale cookie for a deleted user | Session is cleared and treated as logged-out |

The frontend has a global axios interceptor: any `401` outside `/auth/*` flips the app back to the login screen (e.g. expired session or logout in another tab). `StudyApp` is mounted with `key={user.id}` so one account's in-memory state can never leak into the next login on the same tab.

> Note: `localhost` must be used consistently (not `127.0.0.1`) on both frontend and API so the browser treats the cookie as same-site. `api.js` hardcodes `http://localhost:5001`.

## 15. API reference

All routes require login unless marked **public**. Errors are JSON: `{"error": "message"}`. Base URL in dev: `http://localhost:5001`.

### Auth
| Method & path | Body | Success | Errors |
|---|---|---|---|
| `POST /auth/signup` **public** | `{email, password}` | `201` `{id, email}` + session cookie | `400` bad email/password length, `409` email exists, `429` |
| `POST /auth/login` **public** | `{email, password}` | `200` `{id, email}` | `401` invalid credentials, `429` |
| `POST /auth/logout` **public** | — | `200` `{status:"logged_out"}` | |
| `GET /auth/me` **public** | — | `200` `{id, email}` | `401` if nobody is logged in |

### Workspace & files
| Method & path | Purpose | Success | Errors |
|---|---|---|---|
| `POST /upload` (multipart, field `files`) | Create the user's workspace from PDFs and start ingestion | `200` `{workspace_id, status:"processing"}` | `400` no/only-non-PDF files, `409` workspace already exists (returns its id) |
| `POST /workspace/<id>/files` (multipart) | Add PDFs, re-run ingestion for new ones | `200` `{workspace_id, status, added[], skipped[]}` | `404`, `409` already processing, `400` |
| `GET /workspace/mine` | The caller's workspace (state restore on page load) | `200` workspace JSON | `404` none |
| `GET /workspace/<id>/status` | One-off status | `200` workspace JSON | `404` |
| `GET /workspace/<id>/events` | **SSE** live progress | event stream | `404`, `503` Redis unavailable |
| `DELETE /workspace/<id>` | Delete files on disk + DB rows + vectors | `200` `{status:"deleted"}` | `404`, `409` while processing |
| `GET /workspace/<id>/topics` | List topics *(only when `TOPICS_ENABLED`)* | `200` `[{id,title}]` | `404` |

Workspace JSON: `{id, status, stage, stage_message, error_message, topics_stage, topics_message, topics_error, file_count, files:[{id,filename,status,error_message}], created_at}`

### Chat
| Method & path | Body | Success | Errors |
|---|---|---|---|
| `POST /chat` | `{workspace_id, message}` | `200` `{answer, sources:[{filename, chunk_index, text}]}` | `400` empty/too long, `404`, `409` not ready, `502` LLM unavailable |

### Topics (registered only when `TOPICS_ENABLED=true`)
| Method & path | Purpose |
|---|---|
| `POST /topics/<topic_id>/generate` | Generate (or return cached) flashcards for a topic: `{topic, flashcards:[{question,answer}]}` |

## 16. Frontend architecture

Code: [frontend/src/](../frontend/src/). It's a deliberately small SPA with **no router and no global store**; state lives in `App.jsx`.

**Top-level gate (`App`)**: `user` is `undefined` (checking session → spinner), `null` (→ `AuthPage`), or an object (→ `StudyApp`).

**`StudyApp` state machine** — one `stage` variable drives the main view:
```
checking → (GET /workspace/mine) → upload | loading | ready | failed
upload  --upload--> loading --SSE "ready"--> ready
                       └─────SSE "failed"──> failed
ready --Add files--> loading        ready --Delete--> upload
```
`ChatPage` renders a different panel per stage: spinner / upload dropzone / loading text / error + "Try again" / `ChatWindow`.

**Notable implementation choices**
- **`ChatPage` subscribes to SSE** only while `stage === "loading"` and reacts to the `ingestion` track only. Callbacks passed from `App` are wrapped in `useCallback` so opening a modal doesn't tear down and reopen the `EventSource` mid-ingestion.
- **Pages stay mounted** and are hidden with the `hidden` attribute instead of conditional rendering, so switching pages doesn't lose chat history held in component state.
- **`ChatWindow`** keeps message history in local React state (lost on reload; the backend stores no history). It shows "Thinking…" while waiting and surfaces backend `error` strings as assistant messages.
- **`services/api.js`** is the single integration point: axios with `withCredentials`, a 401 interceptor, and `subscribeToWorkspaceEvents` wrapping `EventSource` (also `withCredentials`).
- **Feature flag:** `VITE_TOPICS_ENABLED=true` reveals the Flashcards nav item, `FlashcardsPage`, topic list and viewer. The backend flag must match.
- **Sidebar** shows the workspace card (file count, status), a "⋯" menu (Add files / Delete workspace), a "Recent" list that today only ever has one entry, and the user's email with Log out. It is laid out so multi-workspace support would add entries without a redesign.

## 17. Topics and flashcards (feature-flagged off)

Everything is implemented and gated by one flag so it can be switched on without code changes.

1. After chat-ready ingestion, `_generate_topics_phase` samples the first 20 chunks (by creation time), asks the LLM for the 8 most important topics as a **JSON array of strings**, and stores `Topic` rows.
2. When the user opens a topic, `POST /topics/<id>/generate` retrieves `RETRIEVAL_K × 2` = 10 chunks relevant to the topic title (same vector search as chat), asks for 15 flashcards as a JSON array of `{question, answer}`, stores them, and returns them. A second request returns the cached cards without touching the LLM.
3. LLM output is parsed with a tolerant regex (`\[.*\]`) that extracts the first JSON array out of any surrounding prose or markdown fences. Cards missing `question` or `answer` are dropped.
4. Topic generation runs on its **own track** so it can fail, or be slow, without affecting chat.

To enable: backend `TOPICS_ENABLED=true`, frontend `VITE_TOPICS_ENABLED=true`, restart both.

## 18. Reliability design

A summary of the patterns that make the pipeline robust (each was visible in the code above):

| Pattern | Where | Effect |
|---|---|---|
| Idempotent ingestion (chunk hash + unique constraint + `ON CONFLICT DO NOTHING`) | `ingestion.py`, `models.py` | Safe retries/redelivery; adding a file costs only that file |
| Per-file status | `ResourceFile.status` | One bad PDF never blocks the rest |
| Transient vs. permanent error split | `celery_tasks.py` | Retry only what retrying can fix |
| DB is source of truth, pub/sub is best-effort | `events.py` | Redis blips don't corrupt state; late clients still see correct stage |
| Subscribe-then-read-then-forward | `stream_events` | No lost updates in SSE |
| Independent topics track | `Workspace.topics_*` | Optional feature can't break core feature |
| Startup preflight checks | `scripts/check_services.py` | Loud warning when Redis/Postgres(+pgvector)/Ollama(+model)/Celery are down, instead of uploads hanging forever |
| Cascade deletes | FK `ON DELETE CASCADE` + ORM cascades | No orphan vectors or rows; no separate cleanup job |

---

# Part 3 — Running and extending

## 19. Configuration reference

Defined in [backend/config.py](../backend/config.py); override via environment or `backend/.env` (see `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `SQLALCHEMY_DATABASE_URI` | `postgresql+psycopg://taco:taco_dev_pw@localhost:5433/taco` | Postgres connection |
| `REDIS_URL` | `redis://localhost:6379/0` | Broker, pub/sub, rate limits (**`.env.example` sets port 6380** to match docker-compose) |
| `SECRET_KEY` | insecure dev key | Signs session cookies. **Must** be set outside development |
| `APP_ENV` | `development` | Anything else enforces a real `SECRET_KEY` |
| `FRONTEND_ORIGIN` | `http://localhost:5173` | CORS + CSRF origin allow-list |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` behind HTTPS |
| `RATELIMIT_LOGIN` / `RATELIMIT_SIGNUP` | `10 per minute` / `5 per minute` | Flask-Limiter syntax |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | `http://localhost:11434` / `qwen3:4b` | LLM |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Must output `EMBEDDING_DIM`=384 or the `vector(384)` column and migration must change |
| `STORAGE_DIR` | `storage` (relative to `backend/`) | Uploaded PDFs |
| `TOPICS_ENABLED` | `false` | Topics/flashcards on the backend |
| Hard-coded in `Config` | `CHUNK_SIZE=1000`, `CHUNK_OVERLAP=100`, `RETRIEVAL_K=5`, `NUM_TOPICS=8`, `FLASHCARDS_PER_TOPIC=15`, `CHUNKER_VERSION="v1"` | Bump `CHUNKER_VERSION` whenever chunking logic changes |
| Frontend | `VITE_TOPICS_ENABLED` | Shows flashcards UI |

**Ports at a glance:** frontend `5173` · Flask API `5001` · Postgres `5433` (host) · Redis `6380` (host) · Ollama `11434`.

## 20. Running locally

**Prerequisites:** Docker, Python 3 with a virtualenv at the repo root (`.venv`, which `dev.sh` expects), Node, and [Ollama](https://ollama.com) with the model pulled (`ollama pull qwen3:4b`).

**Fast path (backend, everything at once):**
```bash
# one-time
python -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env       # then set SECRET_KEY
ollama pull qwen3:4b

./scripts/dev.sh        # docker compose (Redis+Postgres) → Ollama → db upgrade → Celery worker → Flask on :5001
```
**Frontend:**
```bash
cd frontend && npm install && npm run dev      # http://localhost:5173
```
Open `http://localhost:5173` (use `localhost`, not `127.0.0.1`), sign up, upload a PDF, wait for "ready", ask a question.

**Manual path** (what `dev.sh` does): `docker compose up -d --wait` → `ollama serve` → `flask --app app:create_app db upgrade` (in `backend/`) → `celery -A app.celery_app worker --loglevel=info` → `python run.py`.

**Database migrations**
```bash
cd backend
flask --app app:create_app db upgrade                       # apply
flask --app app:create_app db migrate -m "describe change"  # generate after editing models.py
```
Two migrations exist: `732a05f59d18` (initial schema) and `a1c4e7b90d21` (per-file status; backfills existing files that already have chunks to `ready`).

> Upgrading from the older SQLite + Qdrant setup does **not** migrate data. Re-upload your PDFs.

## 21. Operations and troubleshooting

**First step for anything weird:**
```bash
cd backend && python scripts/check_services.py
```
It reports Redis, Postgres (and whether the `vector` extension exists), Ollama (and whether the configured model is pulled), and whether a Celery worker answers a ping.

| Symptom | Likely cause | Fix |
|---|---|---|
| Upload stuck on "Getting ready…" forever | No Celery worker running | Start the worker (the API logs a startup warning when it's missing) |
| Ingestion fails on every file with a connection error | Postgres/Redis down | `docker compose up -d`; transient errors retry 3× first |
| Chat returns "The assistant is unavailable right now" (502) | Ollama not running or model not pulled | `ollama serve`, `ollama pull qwen3:4b` |
| Login works but immediately logged out / 401 on everything | Cookie not sent: `127.0.0.1` vs `localhost` mismatch, or `FRONTEND_ORIGIN` differs from the real origin | Use `localhost` consistently; align `FRONTEND_ORIGIN` |
| App refuses to start: "SECRET_KEY is unset…" | `APP_ENV` isn't `development` and key is default | Set `SECRET_KEY` |
| 429 on login | Rate limit hit | Wait a minute |
| "No extractable text found" | Scanned/image-only PDF | OCR it first (no OCR in the app) |
| Embedding crash with "Cannot copy out of meta tensor" | Embedding model on Apple MPS under multi-process use | Already prevented: model is pinned to CPU in `embeddings.py` |

## 22. Known limitations and gaps

Honest list, drawn from reading the code:

**Product gaps**
- **Single-turn chat.** No history or follow-up awareness; history in the UI is lost on refresh.
- **Citations not shown.** The API returns `sources`, but `ChatWindow` ignores them. This is the cheapest high-value UI win.
- **PDF only**, text-based only (no OCR, no tables/figures understanding).
- **One workspace per user.** No way to keep separate subjects side by side.
- **Plain-text answers.** No Markdown rendering or streaming.

**Technical gaps / things to watch**
- **"Try again" after a failed workspace is a dead end.** `handleRetry` sends the user back to the upload screen, but `POST /upload` returns `409` because the failed workspace still exists. The working paths today are *Add files* (re-uploading a failed file resets it to `pending`) or *Delete workspace* then upload again. Worth fixing.
- **Chat is synchronous in the request thread**, so a slow local model holds a Flask worker. The dev server runs Flask's built-in server with `debug=True`. A production deployment would need gunicorn (or similar) with enough workers/threads for SSE.
- **Stale comment/doc in `api.js`:** the `subscribeToWorkspaceEvents` docstring lists a `generating_topics` stage and an event shape without `track`. The real payload includes `track`, and topics use the `topics` track.
- **Hard-coded API URL** in `frontend/src/services/api.js` (`http://localhost:5001`). It needs to become an env var for any deployment.
- **Uploaded PDFs live on local disk** (`backend/storage`). That's fine for one machine, but multi-instance deployments would need shared/object storage.
- **No automated tests** are in the repo, and no CI configuration.
- **Embedding model is global config.** Switching it (or `CHUNKER_VERSION`) re-embeds new/changed work, but old chunks from the previous model remain in the table until the file is re-ingested or the workspace deleted; search currently doesn't filter by `embedding_model`.
- **Workspace `status` vs. `stage`** are partly redundant (documented as intentional: `status` gates chat, `stage` drives UI progress).

## 23. Where to extend next

Ordered roughly by value-for-effort:

1. **Show sources in chat** (UI only): render `sources` as collapsible citations (filename + snippet).
2. **Fix the failed-workspace retry flow**: make "Try again" reset failed files and re-enqueue, or delete and return to upload.
3. **Conversation memory** (original Phase 4): add `conversations`/`messages` tables, send the last N turns plus retrieved context, and consider token streaming via SSE (the SSE plumbing already exists).
4. **Turn on topics/flashcards** and polish: flip both flags, then add flashcard review state (known/unknown) for real spaced repetition.
5. **More file types** (DOCX, PPTX, TXT, MD, URLs): add extractors beside `extract_text`; everything downstream (chunk → embed → store) is format-agnostic.
6. **Multiple workspaces per user**: remove the 409 in `/upload`, add a workspace list endpoint (the sidebar was designed for it).
7. **Assessment / mock-interview agent** (original Phase 5, LangGraph).
8. **Deployment** (original Phase 6): env-driven API URL, production WSGI server, object storage, hosted Postgres with pgvector, and an optional hosted LLM provider behind the existing `get_llm()` seam (`services/llm.py` is the single place the model is constructed, which makes swapping providers a small change).
9. **Tests**: ingestion idempotency, ownership checks and the SSE ordering guarantee are the highest-risk logic to lock down.

---

*Source of truth for any detail above is the code. Start at `backend/app/__init__.py` (wiring), `backend/app/tasks/celery_tasks.py` (ingestion), `backend/app/services/rag.py` (chat), and `frontend/src/App.jsx` (UI state).*
