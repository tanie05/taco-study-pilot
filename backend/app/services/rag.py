from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from sqlalchemy import select, text

from config import Config
from app.extensions import db
from app.models import Chunk, ResourceFile
from app.services.embeddings import get_embedding_model
from app.services.chat_history import strip_think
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


SYSTEM_PROMPT = "You are a helpful study assistant that answers questions based only on the provided documents."


def _history_messages(history):
    """[{"role", "content"}] -> LangChain messages."""
    return [
        HumanMessage(content=m["content"]) if m["role"] == "user" else AIMessage(content=m["content"])
        for m in history
    ]


def condense_question(question, history, summary=None):
    """Rewrite a follow-up ("explain that more") into a standalone question
    so retrieval searches for the right topic. With no history there is
    nothing to resolve, so the question is returned untouched without an LLM
    call. Falls back to the original question if the model returns nothing
    usable (small local models sometimes ramble)."""
    if not history and not summary:
        return question

    system = (
        "Rewrite the user's latest question as a standalone question, using the conversation for "
        "context. Do not answer it. If it is already standalone, return it unchanged. "
        "Output only the question."
    )
    if summary:
        system += f"\n\nSummary of the earlier conversation:\n{summary}"
    messages = [SystemMessage(content=system), *_history_messages(history), HumanMessage(content=question)]
    rewritten = strip_think(get_llm().invoke(messages).content)

    max_len = min(500, max(200, 3 * len(question)))
    if not rewritten or len(rewritten) > max_len:
        return question
    return rewritten


def answer_question(workspace_id, question, history=None, summary=None, on_stage=None):
    """Core RAG step: retrieve relevant chunks, then ask the LLM to answer
    using only that context (grounds the answer, discourages hallucination).
    `history` ([{"role", "content"}], oldest first) and `summary` (a summary
    of even older turns) give the model the conversation so far; a follow-up
    is first rewritten into a standalone question for retrieval. Only plain
    question/answer text goes into history — each turn retrieves its own
    fresh chunks.
    Returns {"answer": str, "sources": [{"filename", "chunk_index", "text"}]}
    — the sources are exactly the chunks the model was shown.
    `on_stage(stage)` (optional) is called with "retrieving" and "generating"
    so callers can report live progress."""
    history = history or []
    if on_stage:
        on_stage("retrieving")
    standalone = condense_question(question, history, summary)
    records = retrieve_chunk_records(workspace_id, standalone)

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
    system = SYSTEM_PROMPT
    if summary:
        system += f"\n\nSummary of the earlier conversation with this student:\n{summary}"
    messages = [SystemMessage(content=system), *_history_messages(history), HumanMessage(content=prompt)]
    result = llm.invoke(messages)
    return {"answer": result.content, "sources": records}
