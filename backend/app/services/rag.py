from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import select, text

from config import Config
from app.extensions import db
from app.models import Chunk, ResourceFile
from app.services.embeddings import get_embedding_model
from app.services.llm import get_llm


def retrieve_chunk_records(workspace_id, query, k=None):
    """Vector-search the chunks table for the chunks most relevant to
    `query`, restricted to this workspace's documents (cosine distance via
    pgvector). Returns dicts: {"text", "filename", "chunk_index"}, best
    match first."""
    query_vector = get_embedding_model().embed_query(query)

    # The HNSW index is searched first and the workspace filter applied
    # after; without iterative scan a workspace holding a small share of
    # all chunks could get fewer than k results back. Recent pgvector
    # versions already default to this; stating it keeps behaviour
    # independent of the server's default. Scoped to this transaction.
    db.session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    stmt = (
        select(Chunk.text, Chunk.chunk_index, ResourceFile.filename)
        .join(ResourceFile, ResourceFile.id == Chunk.file_id)
        .where(Chunk.workspace_id == workspace_id)
        .order_by(Chunk.embedding.cosine_distance(query_vector))
        .limit(k or Config.RETRIEVAL_K)
    )
    return [
        {"text": row.text, "filename": row.filename, "chunk_index": row.chunk_index}
        for row in db.session.execute(stmt)
    ]


def retrieve_chunks(workspace_id, query, k=None):
    """Just the chunk texts (used by flashcard generation, see
    app/services/topics.py)."""
    return [r["text"] for r in retrieve_chunk_records(workspace_id, query, k)]


NO_ANSWER = "I don't have enough information to answer that question based on the provided documents."


def answer_question(workspace_id, question, on_stage=None):
    """Core RAG step: retrieve relevant chunks, then ask the LLM to answer
    using only that context (grounds the answer, discourages hallucination).
    Returns {"answer": str, "sources": [{"filename", "chunk_index", "text"}]}
    — the sources are exactly the chunks the model was shown.
    `on_stage(stage)` (optional) is called with "retrieving" and "generating"
    so callers can report live progress."""
    if on_stage:
        on_stage("retrieving")
    records = retrieve_chunk_records(workspace_id, question)

    if not records:
        return {"answer": NO_ANSWER, "sources": []}

    context = "\n\n".join(f"- {r['text']}" for r in records)
    prompt = f"""Based on the following documents, please answer this question: {question}

Documents:
{context}

Provide a clear, helpful answer using only the information from these documents. If you can't find the answer in the documents, say "{NO_ANSWER}"
"""

    if on_stage:
        on_stage("generating")
    llm = get_llm()
    messages = [
        SystemMessage(content="You are a helpful study assistant that answers questions based only on the provided documents."),
        HumanMessage(content=prompt),
    ]
    result = llm.invoke(messages)
    return {"answer": result.content, "sources": records}
