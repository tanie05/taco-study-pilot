from app.services import rag
from app.services.chat_history import strip_think

RECORD = {"text": "Mitochondria make ATP.", "filename": "bio.pdf", "chunk_index": 0}


def test_strip_think_removes_reasoning_block():
    assert strip_think("<think>hmm\nlet me see</think>  The answer.") == "The answer."
    assert strip_think(None) == ""


def test_condense_question_skips_llm_without_history(fake_llm):
    assert rag.condense_question("What is ATP?", history=[]) == "What is ATP?"
    assert fake_llm.calls == []


def test_condense_question_rewrites_followup(fake_llm):
    fake_llm.replies = ["<think>x</think>What does the mitochondria do?"]
    history = [{"role": "user", "content": "Tell me about mitochondria"}, {"role": "assistant", "content": "..."}]
    assert rag.condense_question("and what does it do?", history) == "What does the mitochondria do?"
    assert len(fake_llm.calls) == 1


def test_condense_question_falls_back_when_model_rambles(fake_llm):
    fake_llm.replies = ["x" * 1000]
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    assert rag.condense_question("why?", history) == "why?"


def test_answer_question_returns_answer_sources_and_stages(fake_llm, monkeypatch):
    seen = {}
    monkeypatch.setattr(rag, "retrieve_chunk_records", lambda ws, q, k=None: seen.update(ws=ws, q=q) or [RECORD])
    fake_llm.replies = ["ATP is produced by mitochondria."]
    stages = []

    result = rag.answer_question("ws-1", "What makes ATP?", on_stage=stages.append)

    assert result == {"answer": "ATP is produced by mitochondria.", "sources": [RECORD]}
    assert seen == {"ws": "ws-1", "q": "What makes ATP?"}
    assert stages == ["retrieving", "generating"]
    # The retrieved chunk is what the model was shown.
    assert "Mitochondria make ATP." in fake_llm.calls[0][-1].content


def test_answer_question_without_matches_skips_llm(fake_llm, monkeypatch):
    monkeypatch.setattr(rag, "retrieve_chunk_records", lambda *a, **k: [])
    assert rag.answer_question("ws-1", "anything?") == {"answer": rag.NO_ANSWER, "sources": []}
    assert fake_llm.calls == []
