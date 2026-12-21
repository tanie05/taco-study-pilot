import hashlib
import logging

from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from config import Config
from app.extensions import db
from app.models import Chunk, gen_uuid
from app.services.embeddings import get_embedding_model

logger = logging.getLogger(__name__)


def extract_text(file_path):
    """Pull raw text out of a PDF, page by page (pages with no extractable text are skipped)."""
    reader = PdfReader(file_path)
    pages = reader.pages
    text = "\n".join(page.extract_text() or "" for page in pages)
    logger.info("extract_text: %s -> %d page(s), %d char(s)", file_path, len(pages), len(text))
    return text


def chunk_text(text):
    """Split extracted text into overlapping chunks sized for embedding/retrieval."""
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=Config.CHUNK_SIZE,
        chunk_overlap=Config.CHUNK_OVERLAP,
    )
    return [c for c in splitter.split_text(text) if c.strip()]


def chunk_hash(text):
    """Identity of "this text, chunked and embedded this way". Includes the
    embedding model and chunker version so changing either produces new
    hashes — chunks get re-embedded on purpose instead of old and new
    vectors silently mixing in one index."""
    key = f"{Config.EMBEDDING_MODEL}|{Config.CHUNKER_VERSION}|{text}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def embed_and_store(workspace_id, file_id, chunks):
    """Embed `chunks` (list of text) for one file and insert them into the
    chunks table. Idempotent: chunks whose hash is already stored for this
    file are skipped *before* embedding (no wasted compute), and the insert
    itself is ON CONFLICT DO NOTHING so a concurrent/retried run can't
    create duplicates. Returns the number of newly stored chunks."""
    if not chunks:
        return 0

    # (index, text, hash) with within-file duplicates dropped — the same
    # boilerplate paragraph repeated in a PDF only needs one row.
    seen = set()
    candidates = []
    for index, text in enumerate(chunks):
        h = chunk_hash(text)
        if h not in seen:
            seen.add(h)
            candidates.append((index, text, h))

    existing = set(db.session.scalars(select(Chunk.chunk_hash).where(Chunk.file_id == file_id)))
    new = [c for c in candidates if c[2] not in existing]
    if not new:
        logger.info("embed_and_store: file %s already fully embedded, skipping", file_id)
        return 0

    logger.info(
        "embed_and_store: embedding %d new chunk(s) for file %s (%d already stored)",
        len(new), file_id, len(candidates) - len(new),
    )
    vectors = get_embedding_model().embed_documents([text for _, text, _ in new])

    rows = [
        {
            "id": gen_uuid(),
            "workspace_id": workspace_id,
            "file_id": file_id,
            "chunk_index": index,
            "text": text,
            "chunk_hash": h,
            "embedding_model": Config.EMBEDDING_MODEL,
            "embedding": vector,
        }
        for (index, text, h), vector in zip(new, vectors)
    ]
    stmt = pg_insert(Chunk).values(rows).on_conflict_do_nothing(constraint="uq_chunks_file_hash")
    db.session.execute(stmt)
    db.session.commit()
    return len(rows)

