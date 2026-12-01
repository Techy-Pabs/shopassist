"""Retrying a question whose reply failed: POST /conversations/{id}/messages/{message_id}/retry.

(The older POST /conversations/{id}/retry, which retried "the latest
question", was removed in slice 8.3; see test_failed_messages.py.)
"""
from sqlalchemy import select

from app.models import Message


def roles(db, cid):
    db.expire_all()
    return list(db.scalars(select(Message.role).where(Message.conversation_id == cid).order_by(Message.id)))


def start(client, headers):
    return client.post("/conversations", headers=headers).json()["id"]


def ask_and_fail(client, headers, cid, fake_ai, text):
    """Ask, with the AI failing: the question's id (its reply failed)."""
    fake_ai.fail = True
    response = client.post(f"/conversations/{cid}/messages", json={"content": text}, headers=headers)
    assert response.status_code == 502
    fake_ai.fail = False
    return response.json()["message_id"]


def retry(client, headers, cid, message_id):
    return client.post(f"/conversations/{cid}/messages/{message_id}/retry", headers=headers)


def test_retry_answers_the_question_after_a_failed_reply(client, db, auth_headers, fake_ai):
    headers = auth_headers()
    cid = start(client, headers)
    message_id = ask_and_fail(client, headers, cid, fake_ai, "Delivery to Abuja?")
    fake_ai.reply = "Delivery to Abuja takes 3 to 5 business days."

    response = retry(client, headers, cid, message_id)

    assert response.status_code == 201
    assert response.json()["role"] == "assistant"
    assert response.json()["content"] == "Delivery to Abuja takes 3 to 5 business days."
    assert roles(db, cid) == ["user", "assistant"]  # the question is stored once


def test_retry_sends_the_same_history_and_store_information_path(client, db, auth_headers, fake_ai):
    headers = auth_headers()
    cid = start(client, headers)
    message_id = ask_and_fail(client, headers, cid, fake_ai, "Can I return earrings?")

    retry(client, headers, cid, message_id)

    retry_call = fake_ai.calls[-1]
    assert retry_call["history"] == [{"role": "user", "content": "Can I return earrings?"}]
    assert "<store_information>" in retry_call["system_prompt"]


def test_retry_when_the_question_already_has_a_reply_is_409(client, db, auth_headers, fake_ai):
    headers = auth_headers()
    cid = start(client, headers)
    client.post(f"/conversations/{cid}/messages", json={"content": "Hello"}, headers=headers)
    question_id = min(m["id"] for m in client.get(f"/conversations/{cid}/messages", headers=headers).json())
    calls_before = len(fake_ai.calls)

    response = retry(client, headers, cid, question_id)

    assert response.status_code == 409
    assert len(fake_ai.calls) == calls_before  # the AI wasn't asked
    assert roles(db, cid) == ["user", "assistant"]


def test_retry_that_fails_again_is_502_and_saves_nothing(client, db, auth_headers, fake_ai):
    headers = auth_headers()
    cid = start(client, headers)
    message_id = ask_and_fail(client, headers, cid, fake_ai, "Hello?")
    fake_ai.fail = True

    response = retry(client, headers, cid, message_id)

    assert response.status_code == 502
    assert roles(db, cid) == ["user"]


def test_retry_needs_your_own_conversation(client, auth_headers, fake_ai):
    alice, bob = auth_headers("alice@example.com"), auth_headers("bob@example.com")
    cid = start(client, alice)
    message_id = ask_and_fail(client, alice, cid, fake_ai, "Hello?")

    assert retry(client, bob, cid, message_id).status_code == 404
    assert retry(client, alice, 999999, message_id).status_code == 404
    assert client.post(f"/conversations/{cid}/messages/{message_id}/retry").status_code == 401


def test_retry_does_not_change_the_title(client, auth_headers, fake_ai):
    headers = auth_headers()
    cid = start(client, headers)
    message_id = ask_and_fail(client, headers, cid, fake_ai, "First question")

    retry(client, headers, cid, message_id)

    assert client.get("/conversations", headers=headers).json()[0]["title"] == "First question"
