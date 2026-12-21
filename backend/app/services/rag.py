from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import select, text

from config import Config
from app.extensions import db
from app.models import Chunk
from app.services.embeddings import get_embedding_model
from app.services.llm import get_llm


def retrieve_chunks(workspace_id, query, k=None):
    """Vector-search the chunks table for the chunks most relevant to
    `query`, restricted to this workspace's documents (cosine distance via
    pgvector). Used for chat answers and, when enabled, flashcard
    generation (see app/services/topics.py)."""
    query_vector = get_embedding_model().embed_query(query)

    # The HNSW index is searched first and the workspace filter applied
    # after; without iterative scan a workspace holding a small share of
    # all chunks could get fewer than k results back. Recent pgvector
    # versions already default to this; stating it keeps behaviour
    # independent of the server's default. Scoped to this transaction.
    db.session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    stmt = (
        select(Chunk.text)
        .where(Chunk.workspace_id == workspace_id)
        .order_by(Chunk.embedding.cosine_distance(query_vector))
        .limit(k or Config.RETRIEVAL_K)
    )
    return list(db.session.scalars(stmt))


def answer_question(workspace_id, question):
    """Core RAG step: retrieve relevant chunks, then ask the LLM to answer
    using only that context (grounds the answer, discourages hallucination)."""
    chunks = retrieve_chunks(workspace_id, question)

    if not chunks:
        return "I don't have enough information to answer that question based on the provided documents."

    context = "\n\n".join(f"- {c}" for c in chunks)
    prompt = f"""Based on the following documents, please answer this question: {question}

Documents:
{context}

Provide a clear, helpful answer using only the information from these documents. If you can't find the answer in the documents, say "I don't have enough information to answer that question based on the provided documents."
"""

    llm = get_llm()
    messages = [
        SystemMessage(content="You are a helpful study assistant that answers questions based only on the provided documents."),
        HumanMessage(content=prompt),
    ]
    result = llm.invoke(messages)
    return result.content
