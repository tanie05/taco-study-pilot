import os

# Must be set before `config` is imported: tests never touch Redis.
os.environ.setdefault("RATELIMIT_STORAGE_URI", "memory://")
os.environ.setdefault("STORAGE_DIR", "storage_test")

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402


class FakeLLM:
    """Stands in for ChatOllama: returns canned replies and records the
    messages it was called with."""

    def __init__(self, replies=("fake answer",)):
        self.replies = list(replies)
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return SimpleNamespace(content=reply)


@pytest.fixture
def fake_llm(monkeypatch):
    """Patch every module that calls get_llm(). Tests set `.replies`."""
    llm = FakeLLM()
    monkeypatch.setattr("app.services.rag.get_llm", lambda: llm)
    monkeypatch.setattr("app.services.chat_history.get_llm", lambda: llm)
    return llm


@pytest.fixture
def client():
    from app import create_app

    app = create_app()
    app.config.update(TESTING=True)
    return app.test_client()
