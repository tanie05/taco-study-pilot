"""Conversation memory for the RAG chat.

The prompt must stay small for the local model, so a conversation is
represented as:

  summary (rolling LLM summary of older turns)  +  the last few turns verbatim

`get_history` loads both. `update_summary` runs after an answer is saved and
folds turns that fell out of the verbatim window into the summary.
"""
import logging
import re

from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import select, update
from sqlalchemy.orm import aliased

from config import Config
from app.extensions import db
from app.models import ChatMessage, Conversation
from app.services.llm import get_llm

logger = logging.getLogger(__name__)

# Each past answer is cut to this many characters before it goes into a
# summarization prompt, so one long answer can't blow the context window.
SUMMARY_INPUT_ANSWER_CHARS = 1500
SUMMARY_MAX_CHARS = 2000

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_think(text):
    """Some local models emit a <think>...</think> block before the real output."""
    return _THINK_RE.sub("", text or "").strip()


def _finished_turns(conversation_id, after=None, before=None):
    """Answered turns of a conversation as (user_content, assistant_content,
    assistant_created_at), oldest first. Only turns whose assistant row is
    "ready" count; a failed or still-running answer is not history.
    `after`/`before` filter on the assistant row's created_at."""
    user = aliased(ChatMessage)
    stmt = (
        select(user.content, ChatMessage.content, ChatMessage.created_at)
        .join(user, user.id == ChatMessage.parent_id)
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == "assistant",
            ChatMessage.status == "ready",
        )
        .order_by(ChatMessage.created_at)
    )
    if after is not None:
        stmt = stmt.where(ChatMessage.created_at > after)
    if before is not None:
        stmt = stmt.where(ChatMessage.created_at < before)
    return db.session.execute(stmt).all()


def get_history(conversation_id, before=None, turns=None):
    """What the model should remember about this conversation.
    Returns {"summary": str | None, "messages": [{"role", "content"}, ...]}:
    the rolling summary of old turns plus the most recent un-summarized
    turns (at most `turns`, default CHAT_HISTORY_TURNS) oldest first, as
    alternating user/assistant messages. `before` (a datetime) excludes the
    current turn and anything newer, so a question sent while an earlier one
    is still running can't see it."""
    turns = turns or Config.CHAT_HISTORY_TURNS
    conversation = db.session.get(Conversation, conversation_id)
    if conversation is None:
        return {"summary": None, "messages": []}

    rows = _finished_turns(conversation_id, after=conversation.summary_through, before=before)[-turns:]
    messages = []
    for question, answer, _ in rows:
        messages.append({"role": "user", "content": question})
        messages.append({"role": "assistant", "content": answer})
    return {"summary": conversation.summary, "messages": messages}


def _summarize(previous_summary, turns):
    """One LLM call: merge `turns` into `previous_summary`. Returns the new
    summary text, or None if the model produced nothing usable."""
    transcript = "\n\n".join(
        f"User: {question}\nAssistant: {answer[:SUMMARY_INPUT_ANSWER_CHARS]}"
        for question, answer, _ in turns
    )
    instructions = (
        "You maintain a running summary of a conversation between a student and a study assistant. "
        "Merge the new exchanges into the existing summary. Keep the topics discussed, key facts and "
        "conclusions, and anything the student said they want or are confused about. Write plain "
        "prose in under 200 words. Output only the updated summary."
    )
    prompt = (
        f"Existing summary:\n{previous_summary or '(none yet)'}\n\n"
        f"New exchanges:\n{transcript}\n\nUpdated summary:"
    )
    result = get_llm().invoke([SystemMessage(content=instructions), HumanMessage(content=prompt)])
    summary = strip_think(result.content)
    return summary[:SUMMARY_MAX_CHARS] if summary else None


def update_summary(conversation_id, keep_turns=None):
    """Fold every answered turn older than the last `keep_turns` (default
    CHAT_HISTORY_TURNS) into the conversation's rolling summary. Called
    after an answer is saved, so the user never waits on it. Safe to call
    any time and to call concurrently: the write only lands if nobody else
    advanced the summary in the meantime. Returns True if the summary changed."""
    keep_turns = keep_turns or Config.CHAT_HISTORY_TURNS
    conversation = db.session.get(Conversation, conversation_id)
    if conversation is None:
        return False
    old_through = conversation.summary_through
    old_summary = conversation.summary

    turns = _finished_turns(conversation_id, after=old_through)
    if len(turns) <= keep_turns:
        return False
    to_fold = turns[:-keep_turns]

    new_summary = _summarize(old_summary, to_fold)
    if not new_summary:
        return False

    # Compare-and-set instead of holding a row lock across the LLM call.
    result = db.session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.summary_through.is_not_distinct_from(old_through),
        )
        .values(summary=new_summary, summary_through=to_fold[-1][2])
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    return result.rowcount == 1
