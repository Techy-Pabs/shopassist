"""When the knowledge base can't be searched (as when the embedding model was
retired): loud errors, replies recorded as search_failed, the dashboard's
warning, and recovery once the documents are re-embedded."""
import re
import zlib
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
from alembic import command
from sqlalchemy import func, select, text, update

from app.cli import ingest as ingest_cli
from app.core.config import settings
from app.models import Chunk, Message
from app.models.message import OUTCOME_ANSWERED, OUTCOME_NO_INFO, OUTCOME_SEARCH_FAILED
from app.services import ai
from app.services.ai import AIServiceError
from app.services.ingestion import ingest_knowledge
from app.services.outcomes import detect_outcome
from tests.conftest import vector
from tests.test_admin_api import admin  # noqa: F401 (fixture)
from tests.test_failed_messages import migration_db  # noqa: F401 (fixture)

KNOWLEDGE = Path(__file__).resolve().parent.parent / "knowledge"
QUESTION = "How many business days does delivery to other states such as Abuja take?"


def word_embedder(texts, mode):
    """A fake embedder that works: texts sharing words get similar vectors."""
    vectors = []
    for t in texts:
        v = [0.0] * settings.embedding_dimensions
        for word in set(re.findall(r"[a-z]{4,}", t.lower())):
            v[zlib.crc32(word.encode()) % len(v)] = 1.0
        vectors.append(v)
    return vectors


def broken(texts, mode):
    raise AIServiceError("provider error")


@pytest.fixture
def search(monkeypatch):
    """search(fn): use fn as the embedding provider."""
    return lambda fn: monkeypatch.setitem(ai._EMBEDDING_PROVIDERS, "openrouter", fn)


@pytest.fixture
def ask(client, auth_headers):
    headers = auth_headers("customer@example.com")
    cid = client.post("/conversations", headers=headers).json()["id"]

    def _ask(question=QUESTION):
        response = client.post(f"/conversations/{cid}/messages", json={"content": question}, headers=headers)
        assert response.status_code == 201

    return _ask


def outcomes(db):
    db.expire_all()
    return list(db.scalars(select(Message.outcome).where(Message.role == "assistant").order_by(Message.id)))


def health(client, admin):  # noqa: F811
    return client.get("/admin/stats?range=today", headers=admin).json()["knowledge_search"]


# The provider's errors --------------------------------------------------------


def provider_raising(monkeypatch, exc):
    def create(**kwargs):
        raise exc

    monkeypatch.setattr(ai, "_openrouter_client", lambda: SimpleNamespace(embeddings=SimpleNamespace(create=create)))


REQUEST = httpx.Request("POST", "https://openrouter.test/embeddings")


@pytest.mark.parametrize("exc, said", [
    (openai.NotFoundError("gone", response=httpx.Response(404, request=REQUEST), body=None), "HTTP 404"),
    (openai.APIConnectionError(request=REQUEST), "APIConnectionError"),
])
def test_an_embedding_error_is_logged_as_an_error_naming_the_model(monkeypatch, caplog, exc, said):
    monkeypatch.setattr(settings, "embedding_model", "some/retired-model:free")
    provider_raising(monkeypatch, exc)

    with pytest.raises(AIServiceError):
        ai._openrouter_embed(["a customer's words"], "query")

    [record] = [r for r in caplog.records if r.name == "app.services.ai"]
    assert record.levelname == "ERROR"
    assert said in record.getMessage() and "some/retired-model:free" in record.getMessage()
    assert "a customer's words" not in caplog.text


def test_texts_are_sent_as_they_are_with_no_prefix(monkeypatch):
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=vector(d0=1.0))])

    monkeypatch.setattr(ai, "_openrouter_client", lambda: SimpleNamespace(embeddings=SimpleNamespace(create=create)))

    ai._openrouter_embed(["Do you deliver?"], "query")

    assert sent == {"model": settings.embedding_model, "input": ["Do you deliver?"]}


# Retries when the API starts -------------------------------------------------------


def status_error(code):
    return openai.APIStatusError("error", response=httpx.Response(code, request=REQUEST), body=None)


@pytest.fixture
def startup(monkeypatch, db, session_factory, tmp_path):
    """startup(*errors) -> (exit code, requests made, seconds waited): runs the
    real ingest command, whose embedding requests fail with each error in turn
    and then work."""
    (tmp_path / "returns.md").write_text("# Returns\n\n## Window\n\n14 days.\n")

    def _startup(*errors):
        left, requests, waits = list(errors), [], []

        def create(**kwargs):
            requests.append(kwargs)
            if left:
                raise left.pop(0)
            return SimpleNamespace(data=[
                SimpleNamespace(index=i, embedding=vector(d0=1.0)) for i in range(len(kwargs["input"]))
            ])

        monkeypatch.setattr(ai, "_openrouter_client", lambda: SimpleNamespace(embeddings=SimpleNamespace(create=create)))
        monkeypatch.setitem(ai._EMBEDDING_PROVIDERS, "openrouter", ai._openrouter_embed)
        monkeypatch.setattr(ingest_cli, "SessionLocal", session_factory)
        monkeypatch.setattr(ingest_cli.time, "sleep", waits.append)
        monkeypatch.setattr("sys.argv", ["ingest", "--knowledge-dir", str(tmp_path)])
        return ingest_cli.main(), len(requests), waits

    return _startup


@pytest.mark.parametrize("error", [
    openai.APIConnectionError(request=REQUEST), openai.APITimeoutError(request=REQUEST), status_error(500), status_error(503),
])
def test_startup_retries_a_temporary_failure(startup, db, error):
    assert startup(error) == (0, 2, [2])
    assert db.scalar(select(func.count(Chunk.id))) == 1


def test_startup_waits_longer_each_time_then_gives_up(startup, db):
    assert startup(*[status_error(503)] * 10) == (1, 4, [2, 5, 10])
    assert db.scalar(select(func.count(Chunk.id))) == 0


@pytest.mark.parametrize("code", [400, 401, 404, 429])
def test_startup_never_retries_a_4xx(startup, code):
    assert startup(status_error(code)) == (1, 1, [])


def test_a_customers_question_is_never_retried(ask, search, monkeypatch):
    calls = []

    def down(texts, mode):
        calls.append(mode)
        raise AIServiceError("provider call failed", temporary=True)

    search(down)
    ask()
    assert calls == ["query"]


# The reply's outcome ------------------------------------------------------------


@pytest.mark.parametrize("reply", ["I don't have information about that.", "Please email our support team."])
def test_a_failed_search_is_the_outcome_whatever_the_reply_says(reply):
    assert detect_outcome(reply, [], search_failed=True) == OUTCOME_SEARCH_FAILED


def test_a_reply_after_a_failed_search_isnt_answered_or_couldnt_answer(client, db, ask, admin, search, fake_ai, caplog):  # noqa: F811
    search(broken)
    fake_ai.reply = "I don't have information about that. Please email support."

    ask()

    assert outcomes(db) == [OUTCOME_SEARCH_FAILED]
    stats = client.get("/admin/stats?range=today", headers=admin).json()
    assert (stats["questions"], stats["answered"]) == (1, 0)
    assert stats["needs_attention"] == {"total": 0, "couldnt_answer": 0, "unanswered": 0}
    errors = [r for r in caplog.records if r.name == "app.services.retrieval" and r.levelname == "ERROR"]
    assert settings.embedding_model in errors[0].getMessage()
    # The admin sees it on the reply itself too
    [item] = client.get("/admin/conversations", headers=admin).json()["items"]
    messages = client.get(f"/admin/conversations/{item['id']}", headers=admin).json()["messages"]
    assert messages[-1]["outcome"] == OUTCOME_SEARCH_FAILED


def test_a_search_that_works_but_finds_nothing_is_still_couldnt_answer(client, db, ask, admin, search, fake_ai):  # noqa: F811
    ingest_knowledge(KNOWLEDGE, db, embed=word_embedder)
    search(word_embedder)
    fake_ai.reply = "I don't have information about laptops."

    ask("Zebra xylophone?")

    assert outcomes(db) == [OUTCOME_NO_INFO]
    assert health(client, admin)["failed_replies"] == 0


# The dashboard's warning ----------------------------------------------------------


def test_the_warning_counts_24_hours_of_failures_and_notices_recovery(client, db, ask, admin, search):  # noqa: F811
    assert health(client, admin) == {
        "failed_replies": 0, "last_failed_at": None, "failing": False, "embedding_model": settings.embedding_model,
    }

    search(broken)
    ask()
    ask()
    now = health(client, admin)
    assert (now["failed_replies"], now["failing"]) == (2, True)
    assert now["last_failed_at"] is not None

    search(word_embedder)
    ask()
    assert outcomes(db)[-1] == OUTCOME_ANSWERED
    now = health(client, admin)
    assert (now["failed_replies"], now["failing"]) == (2, False)  # working again

    db.execute(update(Message).values(created_at=func.now() - timedelta(hours=25)))
    db.commit()
    assert health(client, admin)["failed_replies"] == 0


# A changed model, end to end ---------------------------------------------------------


def test_a_model_change_fails_loudly_until_unchanged_documents_are_re_embedded(
    client, db, ask, admin, search, fake_ai, monkeypatch, caplog,  # noqa: F811
):
    monkeypatch.setattr(settings, "embedding_model", "old/model:free")
    ingest_knowledge(KNOWLEDGE, db, embed=word_embedder)
    assert set(db.scalars(select(Chunk.embedding_model))) == {"old/model:free"}
    monkeypatch.setattr(settings, "embedding_model", "new/model:free")
    search(word_embedder)

    # The question embeds, but every stored chunk is the old model's: no search can work
    ask()
    assert outcomes(db) == [OUTCOME_SEARCH_FAILED]
    assert "no chunks were made by model=new/model:free" in caplog.text
    assert health(client, admin)["failing"] is True

    # What startup does: the files haven't changed, only the model
    calls = []
    summary = ingest_knowledge(KNOWLEDGE, db, embed=lambda texts, mode: calls.append(len(texts)) or word_embedder(texts, mode))
    assert len(summary.updated) == len(list(KNOWLEDGE.glob("*.md"))) and summary.unchanged == []
    assert len(calls) == 1 and calls[0] <= ai.EMBEDDING_BATCH_SIZE  # one request
    db.expire_all()
    assert set(db.scalars(select(Chunk.embedding_model))) == {"new/model:free"}

    ask()
    assert outcomes(db)[-1] == OUTCOME_ANSWERED
    assert "Abuja" in fake_ai.calls[-1]["system_prompt"]
    assert health(client, admin)["failing"] is False


# The migration -------------------------------------------------------------------------


def test_the_migration_allows_search_failed_and_can_be_undone(migration_db):  # noqa: F811
    config, engine = migration_db
    command.upgrade(config, "head")
    with engine.begin() as conn:
        user = conn.execute(text("INSERT INTO users (email, hashed_password) VALUES ('a@example.com', 'h') RETURNING id")).scalar()
        cid = conn.execute(text("INSERT INTO conversations (user_id) VALUES (:u) RETURNING id"), {"u": user}).scalar()
        conn.execute(text(
            "INSERT INTO messages (conversation_id, role, content, outcome) "
            "VALUES (:c, 'assistant', 'a', 'search_failed'), (:c, 'assistant', 'b', 'no_info')"
        ), {"c": cid})

    command.downgrade(config, "32b660620262")
    with engine.connect() as conn:
        assert list(conn.execute(text("SELECT outcome FROM messages ORDER BY id")).scalars()) == [None, "no_info"]
    command.upgrade(config, "head")
